from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Tuple

from app.adapters.base import (
    AccountHealth,
    AlbumSummary,
    LoginExpired,
    ProbeResult,
    RiskSignalError,
    SourceAdapter,
    TrackDownloadInfo,
    TrackInfo,
)
from app.engine.risk import default_rate_limit
from app.engine.runner import TaskRunner
from app.engine.scheduler import TaskScheduler
from app.engine.transcode import TranscodeResult

SH_TZ = timezone(timedelta(hours=8))


class DummyAdapter(SourceAdapter):
    def __init__(self, source: str, total: int, fail_mode: str = "none") -> None:
        self.name = source
        self.display_name = source
        self.total = total
        self.fail_mode = fail_mode

    def search(self, keyword: str, page: int = 1) -> List[AlbumSummary]:
        return []

    def episodes(self, album_id: str) -> Tuple[str, List[TrackInfo]]:
        return (
            "测试书",
            [TrackInfo(id=f"t{i}", index=i, title=f"第{i}集", duration_sec=600.0) for i in range(1, self.total + 1)],
        )

    def probe(self, album_id: str, sample_n: int = 20) -> ProbeResult:
        return ProbeResult(self.name, album_id, 1, 1, 1.0, "ok")

    def track_url(self, track_id: str, force_refresh: bool = False) -> TrackDownloadInfo:
        if self.fail_mode == "risk":
            raise RiskSignalError("baseInfo ret=1001 系统繁忙")
        if self.fail_mode == "expired":
            raise LoginExpired("token 已失效")
        return TrackDownloadInfo(url=f"https://example/{track_id}.mp3", media_type="mp3", size=8192, duration_sec=600.0)

    def account_status(self) -> AccountHealth:
        return AccountHealth(self.name, "ok")


def _fake_download(url: str, dest: str) -> int:
    Path(dest).write_bytes(b"x" * 8192)
    return 8192


def _fake_transcode(src: str, **kwargs) -> TranscodeResult:
    return TranscodeResult(final_path=src, file_size=8192, duration_sec=600.0, transcoded=False)


def test_prd_default_rate_limits():
    xima_large = default_rate_limit("xima", total_episodes=500, profile="conservative")
    assert xima_large.sleep_sec == 8.0
    assert xima_large.batch_size == 30
    assert xima_large.batch_pause_sec == 150.0
    assert xima_large.max_per_run == 100

    xima_small_std = default_rate_limit("xima", total_episodes=50, profile="standard")
    assert xima_small_std.sleep_sec == 1.5
    assert xima_small_std.batch_pause_sec == 60.0
    assert xima_small_std.max_per_run == 200

    xima_small_cons = default_rate_limit("xima", total_episodes=50, profile="conservative")
    assert xima_small_cons.sleep_sec > xima_small_std.sleep_sec
    assert xima_small_cons.max_per_run < xima_small_std.max_per_run

    qq = default_rate_limit("qqvip", total_episodes=2000)
    assert qq.sleep_sec == 4.0
    assert qq.batch_pause_sec == 120.0
    assert qq.daily_limit == 1500
    assert qq.max_per_run == 750

    kw_cons = default_rate_limit("kw", total_episodes=100, profile="conservative")
    kw_std = default_rate_limit("kw", total_episodes=100, profile="standard")
    assert kw_cons.sleep_sec == 2.0
    assert kw_std.sleep_sec == 1.0
    assert kw_std.batch_pause_sec == 45.0
    assert kw_cons.sleep_sec > kw_std.sleep_sec


def test_xima_risk_cooldown_and_no_attempt_burn(tmp_env):
    _, db, pg, _ = tmp_env
    sleeps: List[float] = []
    runner = TaskRunner(
        db=db,
        path_guard=pg,
        download_fn=_fake_download,
        transcode_fn=_fake_transcode,
        sleep_fn=lambda s: sleeps.append(s),
    )
    out_dir = pg.staging_root / "风控测试"
    task = db.create_task(
        task_type="download",
        source="xima",
        album_id="999",
        title="风控测试",
        narrator="",
        output_dir=str(out_dir),
        profile="conservative",
        params={"sleep_sec": 1.0, "batch_size": 30, "batch_pause_sec": 60.0, "max_per_run": 100, "max_rounds": 6, "max_attempts": 8},
    )
    res = runner.run(task["id"], DummyAdapter("xima", 5, fail_mode="risk"))
    assert res["status"] == "paused"
    assert res["pause_reason"] == "risk_cooldown"
    # Cooldown schedule must include 120, 240, 480, 900
    assert 120 in sleeps and 240 in sleeps and 480 in sleeps and 900 in sleeps
    # Attempts MUST NOT be burned during risk cooldown
    assert all(ep["attempts"] == 0 for ep in res["episodes"])


def test_login_expired_aborts_immediately_without_burning_attempts(tmp_env):
    _, db, pg, _ = tmp_env
    runner = TaskRunner(
        db=db,
        path_guard=pg,
        download_fn=_fake_download,
        transcode_fn=_fake_transcode,
        sleep_fn=lambda s: None,
    )
    task = db.create_task(
        task_type="download",
        source="qqvip",
        album_id="1",
        title="过期测试",
        narrator="",
        output_dir=str(pg.staging_root / "过期测试"),
        profile="conservative",
        params={"sleep_sec": 0.0, "batch_size": 30, "batch_pause_sec": 0.0, "max_per_run": 100},
    )
    res = runner.run(task["id"], DummyAdapter("qqvip", 5, fail_mode="expired"))
    assert res["status"] == "paused"
    assert res["pause_reason"] == "auth_expired"
    assert all(ep["attempts"] == 0 for ep in res["episodes"])
    assert db.get_all_account_health()["qqvip"]["status"] == "expired"


def test_qqvip_daily_quota_pauses_and_resumes_next_day(tmp_env):
    cfg, db, pg, _ = tmp_env
    fake_now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=SH_TZ)
    # Pre-seed quota usage at 1298 / 1300
    db.increment_quota("qqvip", download_delta=1298, usage_date="2026-12-22")

    runner = TaskRunner(
        db=db,
        path_guard=pg,
        download_fn=_fake_download,
        transcode_fn=_fake_transcode,
        sleep_fn=lambda s: None,
        now_dt_fn=lambda: fake_now,
    )
    task = db.create_task(
        task_type="download",
        source="qqvip",
        album_id="2",
        title="配额测试",
        narrator="",
        output_dir=str(pg.staging_root / "配额测试"),
        profile="conservative",
        params={"sleep_sec": 0.0, "batch_size": 30, "batch_pause_sec": 0.0, "max_per_run": 1300, "daily_limit": 1300},
    )
    adapter = DummyAdapter("qqvip", 5)
    res = runner.run(task["id"], adapter)
    assert res["status"] == "paused"
    assert res["pause_reason"] == "daily_quota"
    assert res["done_episodes"] == 2
    assert res["next_resume_at"] == "2026-12-23 00:05:00"

    # Simulate next day scheduler sweep
    sched = TaskScheduler(config=cfg, db=db, adapters={"qqvip": adapter}, runner=runner)
    not_yet = sched.resume_due_quota_tasks(now_dt=datetime(2026, 12, 22, 23, 59, 0, tzinfo=SH_TZ))
    assert not_yet == []
    due = sched.resume_due_quota_tasks(now_dt=datetime(2026, 12, 23, 0, 6, 0, tzinfo=SH_TZ))
    assert due == [task["id"]]
    sched.shutdown()
