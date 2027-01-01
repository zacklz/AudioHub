"""One cancellable read-only media scanner. Cache evidence, never edit the book."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid

from app.engine.book_audit import _NUMBER, _raise_walk_error
from app.engine.library import AUDIO_EXTS
from app.engine.manifest import load_manifest

_FORMATS = "aac,mp3,mov,flac,ogg,wav,asf,flv,matroska"
_ARGS = ["-v", "error", "-protocol_whitelist", "file,pipe", "-format_whitelist", _FORMATS]


class Stopped(Exception):
    pass


def _process(args, stop, timeout):
    with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        deadline = time.monotonic() + timeout
        while True:
            if stop.is_set() or time.monotonic() > deadline:
                proc.kill()
                proc.communicate()
                if stop.is_set():
                    raise Stopped()
                raise TimeoutError()
            try:
                out = proc.communicate(timeout=.25)[0]
                return proc.returncode, out
            except subprocess.TimeoutExpired:
                continue


def inspect_audio(path, deep, stop):
    rc, out = _process(["ffprobe", *_ARGS, "-select_streams", "a:0", "-show_entries",
                        "stream=codec_name,duration,sample_rate,bit_rate:format=duration,bit_rate",
                        "-of", "json", str(path)], stop, 20)
    report = {"errors": []}
    if rc:
        report["errors"].append("无法解析音频，文件可能损坏或格式不受支持")
    else:
        info = json.loads(out)
        stream = next(iter(info.get("streams", [])), {})
        fmt = info.get("format", {})
        if not stream.get("codec_name"):
            report["errors"].append("未找到可识别的音轨")
        else:
            report.update(codec=stream["codec_name"], sample_rate=stream.get("sample_rate"),
                          bit_rate=stream.get("bit_rate") or fmt.get("bit_rate"))
            try:
                duration = float(stream.get("duration") or fmt.get("duration") or 0)
            except ValueError:
                duration = 0
            if not math.isfinite(duration) or duration <= 0:
                report["errors"].append("无法确定有效时长")
            else:
                report["duration"] = round(duration, 3)
                if duration <= 10:
                    report["errors"].append("时长不超过 10 秒，请试听")
    if deep:
        if report.get("codec"):
            rc, progress = _process(["ffmpeg", "-nostdin", *_ARGS, "-xerror", "-threads", "1",
                                     "-i", str(path), "-map", "0:a:0", "-progress", "pipe:1",
                                     "-nostats", "-f", "null", "-"], stop, 900)
            times = re.findall(rb"^out_time_us=(\d+)$", progress, re.M)
            decoded = int(times[-1]) / 1e6 if times else 0
            report["decoded"] = round(decoded, 3)
            duration = report.get("duration", 0)
            if rc or decoded <= 0:
                report["errors"].append("完整解码失败")
            elif duration - decoded > max(2, duration * .02):
                report["errors"].append("解码时长短于文件声明，疑似截断")
        digest = hashlib.sha256()
        with path.open("rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                if stop.is_set():
                    raise Stopped()
                digest.update(block)
        report["sha256"] = digest.hexdigest()
    return report


def list_media(folder, first, last):
    for root, dirs, files in os.walk(folder, followlinks=False, onerror=_raise_walk_error):
        parent = Path(root)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (parent / d).is_symlink())
        for filename in sorted(files):
            path = parent / filename
            if filename.startswith(".") or path.suffix.lower() not in AUDIO_EXTS or path.is_symlink():
                continue
            match = _NUMBER.match(path.stem.lstrip("\ufeff\u200b"))
            idx = int(match.group(1) or match.group(2)) if match else None
            if first and (idx is None or not first <= idx <= last):
                continue
            if path.is_file():
                yield path, idx


def _stamp(path):
    if path.resolve() != path or not path.is_file():
        raise OSError("invalid file")
    s = path.stat()
    return ":".join(map(str, (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)))


class AudioCheck:
    def __init__(self, data_dir):
        self.cache = data_dir / "audio-check.sqlite"
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.worker = None
        self.job = {"status": "idle"}

    def status(self):
        with self.lock:
            return {**self.job, "issues": list(self.job.get("issues", []))}

    def start(self, book, folder, mode, first=None, last=None):
        with self.lock:
            if self.worker and self.worker.is_alive():
                raise RuntimeError("已有体检进行中")
            if not shutil.which("ffprobe") or (mode == "deep" and not shutil.which("ffmpeg")):
                raise ValueError("缺少 ffprobe 或 ffmpeg")
            self.stop.clear()
            self.job = dict(id=uuid.uuid4().hex, book_id=book["id"], title=book["title"],
                            mode=mode, first=first, last=last, status="running", total=0,
                            checked=0, cached=0, issues=[], issue_count=0)
            self.worker = threading.Thread(target=self._run, args=(folder, mode == "deep", first, last),
                                           daemon=True, name="audio-check")
            self.worker.start()
            return self.status()

    def cancel(self, job_id):
        with self.lock:
            if job_id == self.job.get("id") and self.job["status"] == "running":
                self.stop.set()
                return True
            return False

    def close(self):
        self.stop.set()
        if self.worker:
            self.worker.join(timeout=4)

    def _run(self, folder, deep, first, last):
        try:
            files = list(list_media(folder, first, last))
            with self.lock:
                self.job["total"] = len(files)
            if not files:
                raise ValueError("没有符合条件的音频")
            if self.cache.is_symlink():
                raise OSError("cache")
            db = sqlite3.connect(self.cache, isolation_level=None)
            try:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA synchronous=NORMAL")
                db.execute("""CREATE TABLE IF NOT EXISTS checks (
                    path TEXT PRIMARY KEY, stamp TEXT, deep INTEGER, data TEXT)""")
                self._scan(db, folder, files, deep)
            finally:
                db.close()
            status = "done"
        except Stopped:
            status = "cancelled"
        except Exception as exc:
            status = "error"
            with self.lock:
                self.job["message"] = ("未找到对应音频" if not self.job["total"] and isinstance(exc, ValueError)
                                       else "无法完成体检，请检查文件及缓存权限")
        with self.lock:
            self.job["status"] = status

    def _scan(self, db, folder, files, deep):
        seen = {}
        rows = (load_manifest(folder) or {}).get("episodes") or []
        expected = {e["file"]: e for e in rows if e.get("file") and e.get("done")}
        for path, idx in files:
            if self.stop.is_set():
                raise Stopped()
            name = path.relative_to(folder).as_posix()
            hit = False
            try:
                stamp = _stamp(path)
                row = db.execute("SELECT data FROM checks WHERE path=? AND stamp=? AND deep>=?",
                                 (str(path), stamp, int(deep))).fetchone()
                hit = row is not None
                result = json.loads(row[0]) if hit else inspect_audio(path, deep, self.stop)
                if stamp != _stamp(path):
                    raise OSError("changed")
                if not hit:
                    db.execute("INSERT OR REPLACE INTO checks VALUES (?,?,?,?)",
                               (str(path), stamp, int(deep), json.dumps(result)))
                errors = list(result["errors"])
                if path.stat().st_size <= 4096:
                    errors.append("音频文件过小")
                ref = expected.get(name, {})
                if ref.get("size") and int(ref["size"]) != path.stat().st_size:
                    errors.append("与清单记录的文件大小不符")
                duration = float(ref.get("duration") or 0)
                if result.get("duration") and duration - result["duration"] > max(2, duration * .02):
                    errors.append("时长短于清单记录，疑似截断")
                if deep:
                    digest = result["sha256"]
                    other = seen.setdefault(digest, name)
                    if other != name:
                        errors.append(f"内容与 {other} 完全相同")
            except (OSError, TimeoutError, ValueError):
                errors = ["读取超时、文件发生变化或不可用，请重查"]
                result = {}
            with self.lock:
                if errors:
                    self.job["issue_count"] += 1
                    if len(self.job["issues"]) < 500:
                        self.job["issues"].append(dict(file=name, index=idx, errors=errors,
                                                       duration=result.get("duration"), codec=result.get("codec")))
                self.job["checked"] += 1
                self.job["cached"] += int(hit)
