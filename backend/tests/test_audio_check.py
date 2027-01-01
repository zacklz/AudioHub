from pathlib import Path
import shutil
import threading
import wave

import pytest
from fastapi.testclient import TestClient

from app.engine import audio_check
from app.engine.audio_check import AudioCheck, inspect_audio
from app.main import AppContainer, create_app


def silent(path, seconds=12):
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", ""))
        wav.writeframes(bytes(seconds * 16000))


@pytest.fixture
def book(tmp_env, monkeypatch):
    cfg, db, guard, _ = tmp_env
    p = guard.library_root / "demo"
    p.mkdir()
    row = db.upsert_book(title="demo", source="local", library_dir=str(p))
    scanner = AudioCheck(cfg.data_dir)
    monkeypatch.setattr(audio_check.shutil, "which", lambda name: name)
    return scanner, row, p


def run(scanner, row, folder, mode="deep", first=None, last=None):
    scanner.start(row, folder, mode, first, last)
    scanner.worker.join(10)
    result = scanner.status()
    assert result["status"] == "done", result
    return result


def test_incremental_cache_duplicates_and_scope(book, monkeypatch):
    scanner, row, folder = book
    for n in [1818, 1819, 1820]:
        silent(folder / f"{n} - demo.wav")
    (folder / "link.wav").symlink_to(folder / "1818 - demo.wav")
    (folder / ".ignored.wav").touch()
    monkeypatch.setattr(audio_check, "_process", lambda args, *_: (
        0, b'{"streams":[{"codec_name":"pcm_s16le","duration":"12"}]}' if args[0] == "ffprobe"
        else b"out_time_us=12000000\n"))
    assert run(*book, "standard")["checked"] == 3
    assert run(*book, "standard")["cached"] == 3
    deep = run(*book)
    assert deep["cached"] == 0 and deep["issue_count"] == 2
    assert run(*book, "standard")["issue_count"] == 0
    silent(folder / "1819 - demo.wav", 18)
    again = run(*book)
    assert again["cached"] == 2 and again["issue_count"] == 1
    assert run(*book, "deep", 1819, 1819)["checked"] == 1


def test_cancellation_single_worker_and_no_partial_cache(book, monkeypatch):
    scanner, row, folder = book
    silent(folder / "01.wav")
    started = threading.Event()

    def wait(path, deep, stop):
        started.set()
        stop.wait(3)
        raise audio_check.Stopped()

    monkeypatch.setattr(audio_check, "inspect_audio", wait)
    job = scanner.start(row, folder, "deep")
    assert started.wait(2)
    with pytest.raises(RuntimeError):
        scanner.start(row, folder, "deep")
    assert not scanner.cancel("stale")
    assert scanner.cancel(job["id"])
    scanner.worker.join(2)
    assert scanner.status()["status"] == "cancelled"
    assert scanner.status()["checked"] == 0


def test_decode_shorter_than_container(tmp_path, monkeypatch):
    p = tmp_path / "1.mp3"
    p.write_bytes(b"d" * 40960)
    replies = iter([(0, b'{"streams":[{"codec_name":"mp3","duration":"705"}]}'),
                    (0, b"out_time_us=20000000\n")])
    monkeypatch.setattr(audio_check, "_process", lambda *args: next(replies))
    assert "截断" in inspect_audio(p, True, threading.Event())["errors"][0]


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg unavailable")
def test_real_ffmpeg_and_corrupt_file(tmp_path):
    wav, broken = tmp_path / "1.wav", tmp_path / "1819 - demo.m4a"
    silent(wav)
    broken.write_bytes(b"\x00" * 40960)
    before = broken.read_bytes()
    result = inspect_audio(wav, True, threading.Event())
    assert result["decoded"] == 12 and not result["errors"]
    assert inspect_audio(broken, False, threading.Event())["errors"]
    assert broken.read_bytes() == before


def test_check_auth_bounds_and_read_only(tmp_env, book, monkeypatch):
    cfg, db, *_ = tmp_env
    _, row, folder = book
    cfg.update_secrets({"auth": {"api_key": "test-only"}})
    (folder / "1819.m4a").write_bytes(bytes(40960))
    monkeypatch.setattr(audio_check, "_process", lambda *a: (1, b""))
    c = AppContainer(config=cfg, enable_cron=False)
    path = "/api/books/" + row["id"] + "/audio-check"
    with TestClient(create_app(c)) as client:
        assert client.get("/api/books/audio-check").status_code == 401
        assert client.post(path, json={"mode": "deep"}).status_code == 401
        client.headers.update({"X-API-Key": "test-only"})
        assert client.post(path, json={"mode": "deep", "first": 2, "last": 1}).status_code == 422
        assert client.post(path, json={"mode": "standard"}).status_code == 202
        c.audio_check.worker.join(2)
        status = client.get("/api/books/audio-check").json()
        assert status["checked"] == 1 and status["issues"][0]["index"] == 1819
        assert len(list(folder.iterdir())) == 1 and not db.list_tasks()
