from __future__ import annotations

import logging
import os
import re
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.adapters.base import LoginExpired, RiskSignalError, SourceAdapter, TrackDownloadInfo, TrackInfo, TrackPermissionDenied
from app.adapters.legacy_audioget import audioget as legacy
from app.config import AppConfig
from app.db.repo import Database
from app.engine.abs_chapters import append_abs_chapters, find_abs_item
from app.engine.library import finalize_book_dir
from app.engine.book_repair import install_repair, prepare_repair
from app.engine.manifest import (
    apply_skip_rules,
    count_completed,
    init_manifest,
    load_manifest,
    merge_new_episodes,
    reconcile_disk,
    save_manifest,
)
from app.engine.metadata import embed_audio_metadata, fetch_and_write_book_metadata
from app.engine.naming import clean_book_title, clean_episode_title, render_episode_base
from app.engine.path_guard import PathGuard
from app.engine.risk import (
    RateLimitParams,
    RiskController,
    is_power_of_two_stub,
    is_risk_signal,
    jittered_sleep,
)
from app.engine.transcode import process_audio_file, sniff_ext
from app.notifications.dispatcher import NotificationDispatcher

SH_TZ = timezone(timedelta(hours=8))
logger = logging.getLogger("audiohub.runner")


def next_day_resume_iso(now_dt: Optional[datetime] = None) -> str:
    dt = now_dt or datetime.now(SH_TZ)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=SH_TZ)
    nxt = (dt + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    return nxt.strftime("%Y-%m-%d %H:%M:%S")


def default_download_fn(url: str, dest: str, timeout: int = 60) -> int:
    return legacy.download_to_file(url, dest, timeout=timeout)


def _params_from_task(params_dict: Dict[str, Any]) -> RateLimitParams:
    return RateLimitParams(
        sleep_sec=float(params_dict.get("sleep_sec", 4.0)),
        batch_size=int(params_dict.get("batch_size", 30)),
        batch_pause_sec=float(params_dict.get("batch_pause_sec", 120.0)),
        max_per_run=int(params_dict.get("max_per_run", 200)),
        max_rounds=int(params_dict.get("max_rounds", 6)),
        max_attempts=int(params_dict.get("max_attempts", 8)),
        jitter_ratio=float(params_dict.get("jitter_ratio", 0.6)),
        daily_limit=params_dict.get("daily_limit"),
        max_per_run_pause_min=int(params_dict.get("max_per_run_pause_min", 10)),
        min_duration_sec=int(params_dict.get("min_duration_sec", 180)),
        transcode_kbps=int(params_dict.get("transcode_kbps", 320)),
        cdn_workers=max(1, min(6, int(params_dict.get("cdn_workers", 1) or 1))),
    )


def _count_real_failures(manifest: Dict[str, Any]) -> int:
    """Count ONLY episodes that attempted and failed (never unattempted pending episodes!)."""
    return sum(
        1
        for x in (manifest.get("episodes") or [])
        if not x.get("done") and int(x.get("attempts") or 0) > 0
    )


_EP_CH_RE = re.compile(r"(?:第\s*0*(\d+)\s*[集章节回话]|^\s*0*(\d{1,5})\b|\bEP\s*0*(\d+))", re.IGNORECASE)


def _extract_ep_num(title: str) -> Optional[int]:
    m = _EP_CH_RE.search(title or "")
    if not m:
        return None
    for g in m.groups():
        if g:
            try:
                return int(g)
            except ValueError:
                return None
    return None


def _norm_ep_title(title: str) -> str:
    return re.sub(r"[\W_]+", "", str(title or "").lower())


def _build_fallback_index(tracks: List[TrackInfo]) -> Dict[str, Any]:
    by_index: Dict[int, TrackInfo] = {}
    by_num: Dict[int, TrackInfo] = {}
    by_title: Dict[str, TrackInfo] = {}
    for tr in tracks:
        by_index[int(tr.index)] = tr
        num = _extract_ep_num(tr.title)
        if num is not None and num not in by_num:
            by_num[num] = tr
        nt = _norm_ep_title(tr.title)
        if nt and nt not in by_title:
            by_title[nt] = tr
    return {"by_index": by_index, "by_num": by_num, "by_title": by_title}


def _match_fallback_track(index_data: Dict[str, Any], ep_idx: int, ep_title: str) -> Optional[TrackInfo]:
    num = _extract_ep_num(ep_title)
    if num is not None and num in index_data["by_num"]:
        return index_data["by_num"][num]
    if ep_idx in index_data["by_index"]:
        return index_data["by_index"][ep_idx]
    nt = _norm_ep_title(ep_title)
    if nt and nt in index_data["by_title"]:
        return index_data["by_title"][nt]
    return None


class TaskRunner:
    """Executes a single download or incremental task with full risk-control, reconciliation, and quota enforcement."""

    def __init__(
        self,
        *,
        db: Database,
        path_guard: PathGuard,
        config: Optional[AppConfig] = None,
        notifier: Optional[NotificationDispatcher] = None,
        adapters: Optional[Dict[str, SourceAdapter]] = None,
        download_fn: Callable[[str, str], int] = default_download_fn,
        transcode_fn: Callable[..., Any] = process_audio_file,
        sleep_fn: Callable[[float], None] = time.sleep,
        now_dt_fn: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.db = db
        self.path_guard = path_guard
        self.config = config
        self.notifier = notifier
        self.adapters: Dict[str, SourceAdapter] = adapters or {}
        self.download_fn = download_fn
        self.transcode_fn = transcode_fn
        self.sleep_fn = sleep_fn
        self.now_dt_fn = now_dt_fn or (lambda: datetime.now(SH_TZ))
        self._speed_lock = threading.Lock()
        self._speed_stats: Dict[str, Dict[str, Any]] = {}
        self._risk_lock = threading.Lock()
        self._source_risk_ctrls: Dict[str, RiskController] = {}

    def _get_risk_controller(self, source: str) -> RiskController:
        with self._risk_lock:
            ctrl = self._source_risk_ctrls.get(source)
            if ctrl is None:
                ctrl = RiskController()
                self._source_risk_ctrls[source] = ctrl
            return ctrl

    def get_speed_snapshot(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._speed_lock:
            st = self._speed_stats.get(task_id)
            return dict(st) if st else None

    def _set_speed_stat(self, task_id: str, **fields: Any) -> None:
        with self._speed_lock:
            cur = self._speed_stats.setdefault(task_id, {"bytes_per_sec": 0, "ep_per_min": 0.0, "phase": "running"})
            cur.update(fields)

    def _emit(
        self,
        event_type: str,
        payload: Dict[str, Any],
        task_id: str,
        severity: str = "info",
    ) -> None:
        if self.notifier:
            self.notifier.emit_event(event_type, payload, task_id=task_id, severity=severity)
        else:
            self.db.add_event(event_type, payload, task_id=task_id, severity=severity, notify_status="skipped")

    def _log(self, task_id: str, msg: str, level: str = "INFO") -> None:
        self.db.add_task_log(task_id, msg, level=level)
        lvl = getattr(logging, str(level or "INFO").upper(), logging.INFO)
        logger.log(lvl, "[task:%s] %s", task_id[:8], msg)

    def _sleep_interruptible(self, seconds: float, stop_event: Optional[threading.Event]) -> bool:
        """Sleep for `seconds`, returning True if interrupted by stop_event."""
        if seconds <= 0:
            return bool(stop_event and stop_event.is_set())
        if stop_event is None:
            self.sleep_fn(seconds)
            return False
        # When using real time.sleep, wait on stop_event; for injected fake sleep_fn call directly.
        if self.sleep_fn is time.sleep:
            return stop_event.wait(timeout=seconds)
        if stop_event.is_set():
            return True
        self.sleep_fn(seconds)
        return stop_event.is_set()

    def _current_usage_date(self) -> str:
        return self.now_dt_fn().strftime("%Y-%m-%d")

    def _daily_quota_reached(self, source: str, daily_limit: Optional[int]) -> bool:
        if not daily_limit or daily_limit <= 0:
            return False
        usage = self.db.get_quota_usage(source, self._current_usage_date())
        return int(usage.get("download_count") or 0) >= int(daily_limit)

    def run(
        self,
        task_id: str,
        adapter: SourceAdapter,
        *,
        stop_event: Optional[threading.Event] = None,
        pause_reason_getter: Optional[Callable[[], str]] = None,
    ) -> Dict[str, Any]:
        task = self.db.get_task(task_id)
        if not task:
            raise ValueError(f"任务不存在: {task_id}")
        source = task["source"]
        album_id = task["album_id"]
        params_dict = task.get("params") or {}
        params = _params_from_task(params_dict)
        skip_indices = [int(i) for i in (params_dict.get("skip") or [])]
        settings = self.config.get_settings() if self.config else {}
        naming_template = str(settings.get("naming_template") or "{index:04d} - {title}")
        auto_clean = bool(settings.get("auto_clean_names", True))
        write_book_meta = bool(settings.get("write_book_metadata", True))
        embed_audio_meta = bool(settings.get("embed_audio_metadata", True))
        auto_finalize = bool(settings.get("auto_finalize", False))
        clean_book = (
            clean_book_title(task.get("title") or "") if auto_clean else str(task.get("title") or "")
        ) or str(task.get("title") or album_id)
        narrator_str = str(task.get("narrator") or "")

        # Incremental subscription tasks append in-place inside library_root; download tasks write staging_root
        write_zone = "any_writable" if task.get("task_type") == "incremental" else "staging"
        out_dir = self.path_guard.assert_writable(task["output_dir"], zone=write_zone)
        repair = task.get("task_type") == "repair"
        if repair:
            subset = prepare_repair(task, self.db, self.path_guard, adapter)
            write_book_meta = False
            naming_template = "{index:04d} - {title}"
            auto_clean = False
        else:
            out_dir.mkdir(parents=True, exist_ok=True)

        book_meta: Dict[str, Any] = {}
        if write_book_meta:
            try:
                book_meta = fetch_and_write_book_metadata(
                    adapter=adapter,
                    source=source,
                    album_id=album_id,
                    output_dir=out_dir,
                    book_title=clean_book,
                    narrator=narrator_str,
                    raw_title=str(params_dict.get("raw_title") or task.get("title") or ""),
                    overwrite=False,
                )
            except Exception as ex:
                logger.debug("write book metadata ignored error: %s", ex)
        cover_file = book_meta.get("cover_path") or (
            str(out_dir / "cover.jpg") if (out_dir / "cover.jpg").is_file() else ""
        )
        pub_year = str(book_meta.get("pub_year") or "")

        self.db.update_task(task_id, status="running", pause_reason=None, next_resume_at=None, last_error=None)
        self._log(task_id, f"任务启动：source={source} album={album_id} profile={task.get('profile')}")

        # Load or fetch episodes & initialize/merge manifest
        def checkpoint():
            # Repair files are installed individually. The subset must never be saved over the full book.
            if not repair:
                save_manifest(out_dir, manifest)

        manifest = subset if repair else load_manifest(out_dir)
        if manifest is None:
            album_title, ep_objs = adapter.episodes(album_id)
            if not ep_objs:
                self.db.update_task(task_id, status="failed", last_error="未取到任何剧集")
                self._emit(
                    "task.failed",
                    {"task_id": task_id, "title": task.get("title"), "reason": "未取到任何剧集"},
                    task_id=task_id,
                    severity="error",
                )
                return self.db.get_task(task_id, include_episodes=True)  # type: ignore
            if not task.get("title") and album_title:
                self.db.update_task(task_id, title=album_title)
            ep_dicts = [e.to_dict() for e in ep_objs]
            manifest = init_manifest(
                source=source,
                album_id=album_id,
                title=task.get("title") or album_title or album_id,
                episodes=ep_dicts,
                skip_indices=skip_indices,
            )
            checkpoint()
        elif not repair:
            if skip_indices:
                apply_skip_rules(manifest, skip_indices)
            if task.get("task_type") == "incremental":
                _, ep_objs = adapter.episodes(album_id)
                manifest, added = merge_new_episodes(manifest, [e.to_dict() for e in ep_objs])
                if added:
                    self._log(task_id, f"增量合并新集：+{len(added)} 集")
            checkpoint()

        self.db.upsert_task_episodes(task_id, manifest["episodes"])
        self.db.update_task(task_id, total_episodes=len(manifest["episodes"]))

        # Wire quota fetch counter if adapter supports it (multi-task safe)
        add_fetch_cb = getattr(adapter, "add_fetch_callback", None)
        remove_fetch_cb = getattr(adapter, "remove_fetch_callback", None)
        set_fetch_cb = getattr(adapter, "set_fetch_callback", None)
        fetch_cb_id: Optional[int] = None
        cb_fn = lambda n: self.db.increment_quota(
            source, fetch_delta=n, usage_date=self._current_usage_date()
        )
        if callable(add_fetch_cb) and callable(remove_fetch_cb):
            fetch_cb_id = add_fetch_cb(cb_fn)
        elif callable(set_fetch_cb):
            set_fetch_cb(cb_fn)

        risk_ctrl = self._get_risk_controller(source)
        done_this_run = 0
        run_started_mono = time.monotonic()
        consecutive_ep_fails: Dict[str, int] = {}
        ffmpeg_warned = False
        fallback_specs: List[Dict[str, Any]] = [
            fs for fs in (params_dict.get("fallback_sources") or [])
            if isinstance(fs, dict) and fs.get("source") and fs.get("album_id")
        ]
        fallback_indices: Dict[str, Optional[Dict[str, Any]]] = {}
        fallback_disabled: set = set()
        self._set_speed_stat(task_id, bytes_per_sec=0, ep_per_min=0.0, phase="starting")

        try:
            for rnd in range(1, params.max_rounds + 1):
                if stop_event and stop_event.is_set():
                    return self._handle_stop(task_id, pause_reason_getter)

                self.db.update_task(task_id, status="reconciling")
                fixed = reconcile_disk(out_dir, manifest)
                if fixed:
                    self._log(task_id, f"[对账] 发现 {fixed} 集缺失或损坏，重置为待下")
                    checkpoint()
                self.db.update_task(task_id, status="running")

                todo = [
                    e
                    for e in manifest["episodes"]
                    if not e.get("done") and int(e.get("attempts") or 0) < params.max_attempts
                ]
                if not todo:
                    break

                # Check daily quota before round starts
                if self._daily_quota_reached(source, params.daily_limit):
                    return self._pause_daily_quota(task_id, task, manifest, params.daily_limit or 0)

                ensure_catalog_fn = getattr(adapter, "ensure_catalog", None)
                if callable(ensure_catalog_fn):
                    ensure_catalog_fn(album_id, [str(e["id"]) for e in todo])

                plan_free_fn = getattr(adapter, "plan_free", None)
                if callable(plan_free_fn):
                    free_ids = [str(e["id"]) for e in todo if not e.get("is_paid")]
                    if free_ids:
                        plan_free_fn(free_ids)

                plan_fn = getattr(adapter, "plan", None)
                if callable(plan_fn):
                    plan_fn([str(e["id"]) for e in todo])

                def _reload_live_params() -> RateLimitParams:
                    latest = self.db.get_task(task_id)
                    if latest and isinstance(latest.get("params"), dict):
                        return _params_from_task(latest["params"])
                    return params

                def _download_and_tag_ep(
                    ep: Dict[str, Any],
                    use_adapter: SourceAdapter,
                    info: TrackDownloadInfo,
                    kbps_limit: int,
                ) -> Tuple[Any, int, float]:
                    if not repair:
                        return _download_to(out_dir, ep, use_adapter, info, kbps_limit)
                    with tempfile.TemporaryDirectory(dir=out_dir, prefix=".repair-") as tmp:
                        tr, got, bps = _download_to(Path(tmp), ep, use_adapter, info, kbps_limit)
                        install_repair(out_dir, task, ep, tr)
                        return tr, got, bps

                def _download_to(target, ep, use_adapter, info, kbps_limit):
                    ep_idx_local = int(ep["index"])
                    ext = legacy.EXT_BY_TYPE.get(info.media_type, "." + (info.media_type or "bin"))
                    raw_ep_title = str(ep.get("title") or "")
                    ep_display_title = (
                        clean_episode_title(raw_ep_title, book_title=clean_book, index=ep_idx_local)
                        if auto_clean
                        else raw_ep_title
                    )
                    base_name = render_episode_base(
                        naming_template,
                        index=ep_idx_local,
                        title=ep_display_title,
                        album=clean_book,
                        narrator=narrator_str,
                        auto_clean=False,
                    )
                    dest = str(target / (base_name + ext))
                    if repair and Path(dest).parent != target:
                        raise ValueError("补集文件名无效")

                    dl_t0 = time.monotonic()
                    got = self.download_fn(info.url, dest)
                    dl_dt = max(0.05, time.monotonic() - dl_t0)
                    inst_bps = float(got) / dl_dt
                    if got < 1024:
                        if os.path.exists(dest):
                            os.remove(dest)
                        raise RuntimeError(f"文件过小({got}B)")
                    if info.size and abs(got - info.size) > info.size * 0.02:
                        if os.path.exists(dest):
                            os.remove(dest)
                        stub_hint = "（CDN 残段/2的幂）" if is_power_of_two_stub(got) else ""
                        raise RuntimeError(f"大小校验失败 got={got} expect={info.size}{stub_hint}")
                    try:
                        use_adapter.verify_file(dest, info)
                    except Exception:
                        if os.path.exists(dest):
                            os.remove(dest)
                        raise

                    tr = self.transcode_fn(
                        dest,
                        source_bit_hint=info.bit,
                        max_kbps=kbps_limit,
                        enable_transcode=True,
                    )
                    if (
                        embed_audio_meta
                        and not getattr(tr, "ffmpeg_missing", False)
                        and sniff_ext(tr.final_path) is not None
                    ):
                        total_ep_cnt = int(manifest.get("total") or 0)
                        track_tag = f"{ep_idx_local}/{total_ep_cnt}" if total_ep_cnt > 0 else str(ep_idx_local)
                        tagged = embed_audio_metadata(
                            tr.final_path,
                            title=ep_display_title or base_name,
                            album=clean_book,
                            artist=narrator_str,
                            album_artist=narrator_str,
                            track=track_tag,
                            date=pub_year,
                            cover_path=cover_file or None,
                        )
                        if tagged and os.path.exists(tr.final_path):
                            tr.file_size = os.path.getsize(tr.final_path)
                    return tr, got, inst_bps

                self._log(task_id, f"=== 第 {rnd}/{params.max_rounds} 轮：待下载 {len(todo)} 集 ===")
                ok_in_round = 0
                ok_since_pause = 0
                fail_in_round = 0
                risk_in_round = 0

                def _mark_episode_done(
                    ep: Dict[str, Any],
                    tr: Any,
                    info: TrackDownloadInfo,
                    used_src: str,
                    inst_bps: float = 0.0,
                    extra_note: str = "",
                ) -> None:
                    nonlocal ffmpeg_warned, ok_in_round, ok_since_pause, done_this_run
                    e_id = str(ep["id"])
                    e_idx = int(ep["index"])
                    if tr.ffmpeg_missing and not ffmpeg_warned:
                        ffmpeg_warned = True
                        self._log(task_id, tr.warning, level="WARNING")
                        self._emit(
                            "system.warning",
                            {"task_id": task_id, "warning": tr.warning},
                            task_id=task_id,
                            severity="warning",
                        )
                    dur = tr.duration_sec if tr.duration_sec is not None else info.duration_sec
                    short_warn = bool(params.min_duration_sec and dur is not None and dur < params.min_duration_sec)
                    ep.update(
                        done=True,
                        file=os.path.basename(tr.final_path),
                        size=tr.file_size,
                        duration=dur,
                        attempts=int(ep.get("attempts") or 0) + 1,
                    )
                    consecutive_ep_fails.pop(e_id, None)
                    risk_ctrl.record_success()
                    ok_in_round += 1
                    ok_since_pause += 1
                    done_this_run += 1
                    prev_snap = self.get_speed_snapshot(task_id) or {}
                    prev_bps = float(prev_snap.get("bytes_per_sec") or 0)
                    ema_bps = inst_bps if prev_bps <= 0 else (0.5 * inst_bps + 0.5 * prev_bps)
                    elapsed_min = max(0.05, (time.monotonic() - run_started_mono) / 60.0)
                    self._set_speed_stat(
                        task_id,
                        bytes_per_sec=int(ema_bps),
                        ep_per_min=round(done_this_run / elapsed_min, 1),
                        phase="waiting",
                    )
                    self.db.increment_quota(used_src, download_delta=1, usage_date=self._current_usage_date())
                    self.db.update_task_episode(
                        task_id,
                        e_idx,
                        done=True,
                        file_name=ep["file"],
                        file_size=ep["size"],
                        duration_sec=dur,
                        attempts=ep["attempts"],
                        short_warn=short_warn,
                        last_error=None,
                    )
                    warn_txt = f" ⚠ 短集 {dur:.0f}s" if short_warn else ""
                    self._log(
                        task_id,
                        f"✓ #{e_idx:04d} {ep.get('title', '')[:24]} ({tr.file_size // 1024}KB){extra_note}{warn_txt}",
                    )

                def _pause_for_login_expired(ex: LoginExpired) -> Dict[str, Any]:
                    checkpoint()
                    done_cnt, total_cnt = count_completed(manifest)
                    self.db.set_account_health(source, "expired", str(ex))
                    self.db.update_task(
                        task_id,
                        status="paused",
                        pause_reason="auth_expired",
                        done_episodes=done_cnt,
                        total_episodes=total_cnt,
                        last_error=str(ex),
                    )
                    self._log(task_id, f"登录态失效，已立即中止（不消耗重试次数）：{ex}", level="ERROR")
                    self._emit(
                        "account.expired",
                        {
                            "source": source,
                            "task_id": task_id,
                            "title": clean_book,
                            "done": done_cnt,
                            "total": total_cnt,
                            "reason": "auth_expired",
                            "message": str(ex),
                        },
                        task_id=task_id,
                        severity="error",
                    )
                    return self.db.get_task(task_id, include_episodes=True)  # type: ignore

                def _try_fallback(ep: Dict[str, Any]) -> bool:
                    if not (fallback_specs and self.adapters):
                        return False
                    e_idx = int(ep["index"])
                    for fs in fallback_specs:
                        bk_src = str(fs["source"])
                        bk_alb = str(fs["album_id"])
                        bk_key = f"{bk_src}:{bk_alb}"
                        if bk_key in fallback_disabled:
                            continue
                        bk_adapter = self.adapters.get(bk_src)
                        if not bk_adapter:
                            fallback_disabled.add(bk_key)
                            continue
                        if bk_src == "qqvip" and self._daily_quota_reached(bk_src, params.daily_limit or 1500):
                            continue
                        if bk_key not in fallback_indices:
                            try:
                                _, bk_eps = bk_adapter.episodes(bk_alb)
                                fallback_indices[bk_key] = _build_fallback_index(bk_eps) if bk_eps else None
                            except Exception as bk_ep_ex:
                                self._log(task_id, f"备用源 {bk_src} 读取曲目失败，本轮跳过：{bk_ep_ex}", level="WARNING")
                                fallback_indices[bk_key] = None
                        idx_data = fallback_indices.get(bk_key)
                        if not idx_data:
                            fallback_disabled.add(bk_key)
                            continue
                        bk_track = _match_fallback_track(idx_data, e_idx, str(ep.get("title") or ""))
                        if not bk_track:
                            continue
                        try:
                            bk_info = bk_adapter.track_url(str(bk_track.id), force_refresh=False)
                            self._set_speed_stat(task_id, phase="downloading")
                            bk_tr, _, bk_bps = _download_and_tag_ep(ep, bk_adapter, bk_info, params.transcode_kbps)
                            _mark_episode_done(ep, bk_tr, bk_info, bk_src, inst_bps=bk_bps, extra_note=f" [备用源:{bk_src}]")
                            return True
                        except LoginExpired:
                            fallback_disabled.add(bk_key)
                            self._log(task_id, f"备用源 {bk_src} 登录态失效，跳过该备用源", level="WARNING")
                        except Exception as bk_dl_ex:
                            self._log(
                                task_id,
                                f"备用源 {bk_src} 补下 #{e_idx:04d} 未成功：{bk_dl_ex}",
                                level="WARNING",
                            )
                    return False

                def _handle_ep_exception(ep: Dict[str, Any], ex: Exception, try_fb: bool = True) -> Tuple[bool, Optional[Dict[str, Any]]]:
                    """Handle non-LoginExpired episode failure. Returns (was_risk_signal, early_stop_task)."""
                    nonlocal fail_in_round, risk_in_round
                    if isinstance(ex, TrackPermissionDenied):
                        checkpoint()
                        done, total = count_completed(manifest)
                        msg = f"目录编号 {ep['index']} · {ex}"
                        self.db.update_task_episode(task_id, int(ep["index"]), last_error=msg)
                        self.db.update_task(task_id, status="paused", pause_reason="chapter_permission",
                                            done_episodes=done, total_episodes=total, last_error=msg,
                                            next_resume_at=None)
                        self._log(task_id, msg, level="WARNING")
                        self._emit("task.paused", {
                            "task_id": task_id, "title": clean_book, "source": source,
                            "done": done, "total": total, "reason": "chapter_permission", "message": msg,
                        }, task_id=task_id, severity="warning")
                        return True, self.db.get_task(task_id, include_episodes=True)
                    if try_fb and _try_fallback(ep):
                        return False, None
                    e_id = str(ep["id"])
                    e_idx = int(ep["index"])
                    msg = str(ex)
                    fail_in_round += 1
                    if isinstance(ex, RiskSignalError) or is_risk_signal(msg):
                        risk_in_round += 1
                        decision = risk_ctrl.record_risk_signal()
                        cd = decision["cooldown_sec"]
                        self._log(
                            task_id,
                            f"⚠ 风控信号（连续 {decision['streak']} 次，不耗重试次数）：{msg}",
                            level="WARNING",
                        )
                        if decision["should_pause"]:
                            checkpoint()
                            done_cnt, total_cnt = count_completed(manifest)
                            self.db.set_account_health(source, "risk_limited", msg)
                            self.db.update_task(
                                task_id,
                                status="paused",
                                pause_reason="risk_cooldown",
                                done_episodes=done_cnt,
                                total_episodes=total_cnt,
                                last_error=f"风控冷却封顶（{cd}s）仍失败，已自动暂停：{msg}",
                            )
                            self._emit(
                                "task.paused",
                                {
                                    "task_id": task_id,
                                    "title": clean_book,
                                    "source": source,
                                    "done": done_cnt,
                                    "total": total_cnt,
                                    "reason": "risk_cooldown",
                                    "message": msg,
                                },
                                task_id=task_id,
                                severity="warning",
                            )
                            return True, self.db.get_task(task_id, include_episodes=True)  # type: ignore
                        self._log(task_id, f"冷却 {cd}s 后单集试探…", level="WARNING")
                        if self._sleep_interruptible(cd, stop_event):
                            checkpoint()
                            return True, self._handle_stop(task_id, pause_reason_getter)
                        return True, None

                    risk_ctrl.record_success()
                    ep["attempts"] = int(ep.get("attempts") or 0) + 1
                    consecutive_ep_fails[e_id] = consecutive_ep_fails.get(e_id, 0) + 1
                    self.db.update_task_episode(
                        task_id,
                        e_idx,
                        attempts=ep["attempts"],
                        last_error=msg,
                    )
                    self._log(
                        task_id,
                        f"✗ #{e_idx:04d} 第{ep['attempts']}次失败: {msg}",
                        level="WARNING",
                    )
                    return False, None

                pos = 0
                while pos < len(todo):
                    params = _reload_live_params()
                    if stop_event and stop_event.is_set():
                        checkpoint()
                        self.db.upsert_task_episodes(task_id, manifest["episodes"])
                        return self._handle_stop(task_id, pause_reason_getter)

                    if params.max_per_run and done_this_run >= params.max_per_run:
                        checkpoint()
                        self.db.upsert_task_episodes(task_id, manifest["episodes"])
                        if params.daily_limit and self._daily_quota_reached(source, params.daily_limit):
                            return self._pause_daily_quota(task_id, task, manifest, params.daily_limit)
                        pause_min = max(1, int(params.max_per_run_pause_min or 10))
                        dt_now = self.now_dt_fn()
                        if dt_now.tzinfo is None:
                            dt_now = dt_now.replace(tzinfo=SH_TZ)
                        resume_at = (dt_now + timedelta(minutes=pause_min)).strftime("%Y-%m-%d %H:%M:%S")
                        done_cnt, total_cnt = count_completed(manifest)
                        failed_cnt = _count_real_failures(manifest)
                        self._log(
                            task_id,
                            f"已达单轮上限 {params.max_per_run} 集，已自动暂停，将于 {resume_at} 自动继续下载",
                        )
                        self.db.update_task(
                            task_id,
                            status="paused",
                            pause_reason="max_per_run",
                            next_resume_at=resume_at,
                            done_episodes=done_cnt,
                            total_episodes=total_cnt,
                            failed_episodes=failed_cnt,
                        )
                        self._emit(
                            "task.paused",
                            {
                                "task_id": task_id,
                                "title": task.get("title"),
                                "source": source,
                                "reason": "max_per_run",
                                "done": done_cnt,
                                "total": total_cnt,
                                "next_resume_at": resume_at,
                            },
                            task_id=task_id,
                            severity="info",
                        )
                        return self.db.get_task(task_id, include_episodes=True)  # type: ignore

                    if self._daily_quota_reached(source, params.daily_limit):
                        checkpoint()
                        self.db.upsert_task_episodes(task_id, manifest["episodes"])
                        return self._pause_daily_quota(task_id, task, manifest, params.daily_limit or 0)

                    # Batch pause
                    if params.batch_size > 0 and ok_since_pause >= params.batch_size:
                        ok_since_pause = 0
                        pause_s = jittered_sleep(params.batch_pause_sec, jitter_ratio=0.4)
                        self._log(task_id, f"已连续完成 {ok_in_round} 集，批间歇 {pause_s:.0f}s")
                        if self._sleep_interruptible(pause_s, stop_event):
                            checkpoint()
                            self.db.upsert_task_episodes(task_id, manifest["episodes"])
                            return self._handle_stop(task_id, pause_reason_getter)

                    workers = 1 if repair or risk_ctrl.in_cooldown_probe else max(1, min(6, int(params.cdn_workers or 1)))
                    chunk_size = 1 if workers <= 1 else min(workers, len(todo) - pos)
                    if workers > 1 and params.max_per_run:
                        chunk_size = min(chunk_size, max(1, params.max_per_run - done_this_run))
                    if workers > 1 and params.batch_size > 0:
                        chunk_size = min(chunk_size, max(1, params.batch_size - ok_since_pause))

                    if chunk_size <= 1:
                        e = todo[pos]
                        pos += 1
                        ep_id = str(e["id"])
                        ep_idx = int(e["index"])
                        self.db.update_task(task_id, current_episode_index=ep_idx)
                        force_refresh = consecutive_ep_fails.get(ep_id, 0) >= 3
                        try:
                            info = adapter.track_url(ep_id, force_refresh=force_refresh)
                            self._set_speed_stat(task_id, phase="downloading")
                            tr, _, inst_bps = _download_and_tag_ep(e, adapter, info, params.transcode_kbps)
                            _mark_episode_done(e, tr, info, source, inst_bps=inst_bps)
                        except LoginExpired as ex:
                            return _pause_for_login_expired(ex)
                        except Exception as ex:
                            _, early_ret = _handle_ep_exception(e, ex, try_fb=True)
                            if early_ret is not None:
                                return early_ret

                        checkpoint()
                        done_cnt, total_cnt = count_completed(manifest)
                        failed_cnt = _count_real_failures(manifest)
                        self.db.update_task(
                            task_id,
                            done_episodes=done_cnt,
                            total_episodes=total_cnt,
                            failed_episodes=failed_cnt,
                        )

                        sl = jittered_sleep(params.sleep_sec, jitter_ratio=params.jitter_ratio)
                        if self._sleep_interruptible(sl, stop_event):
                            checkpoint()
                            return self._handle_stop(task_id, pause_reason_getter)
                        continue

                    # Two-phase concurrent execution: serial URL resolve -> parallel CDN download+transcode+tag
                    chunk = todo[pos : pos + chunk_size]
                    pos += len(chunk)
                    prepared: List[Tuple[Dict[str, Any], TrackDownloadInfo]] = []
                    for ci, e in enumerate(chunk):
                        if stop_event and stop_event.is_set():
                            break
                        ep_id = str(e["id"])
                        ep_idx = int(e["index"])
                        self.db.update_task(task_id, current_episode_index=ep_idx)
                        force_refresh = consecutive_ep_fails.get(ep_id, 0) >= 3
                        try:
                            info = adapter.track_url(ep_id, force_refresh=force_refresh)
                            prepared.append((e, info))
                        except LoginExpired as ex:
                            return _pause_for_login_expired(ex)
                        except Exception as ex:
                            was_risk, early_ret = _handle_ep_exception(e, ex, try_fb=True)
                            if early_ret is not None:
                                return early_ret
                            if was_risk:
                                break
                        if ci < len(chunk) - 1 and params.sleep_sec > 0:
                            sl = jittered_sleep(params.sleep_sec, jitter_ratio=params.jitter_ratio)
                            if self._sleep_interruptible(sl, stop_event):
                                break

                    if prepared:
                        self._set_speed_stat(task_id, phase="downloading")
                        batch_t0 = time.monotonic()
                        kbps_snap = params.transcode_kbps
                        with ThreadPoolExecutor(max_workers=workers) as pool:
                            futs = [
                                (e, info, pool.submit(_download_and_tag_ep, e, adapter, info, kbps_snap))
                                for e, info in prepared
                            ]
                            batch_results: List[Tuple[Dict[str, Any], TrackDownloadInfo, Optional[Tuple[Any, int, float]], Optional[Exception]]] = []
                            total_got_bytes = 0
                            for e, info, fut in futs:
                                try:
                                    res_tr, got_b, ep_bps = fut.result()
                                    total_got_bytes += got_b
                                    batch_results.append((e, info, (res_tr, got_b, ep_bps), None))
                                except Exception as ex:
                                    batch_results.append((e, info, None, ex))

                        batch_dt = max(0.05, time.monotonic() - batch_t0)
                        agg_bps = (float(total_got_bytes) / batch_dt) if total_got_bytes > 0 else 0.0
                        for e, info, res_tuple, err in batch_results:
                            if err is not None:
                                _, early_ret = _handle_ep_exception(e, err, try_fb=True)
                                if early_ret is not None:
                                    return early_ret
                            elif res_tuple is not None:
                                res_tr, _, ep_bps = res_tuple
                                _mark_episode_done(e, res_tr, info, source, inst_bps=max(ep_bps, agg_bps))

                    checkpoint()
                    done_cnt, total_cnt = count_completed(manifest)
                    failed_cnt = _count_real_failures(manifest)
                    self.db.update_task(
                        task_id,
                        done_episodes=done_cnt,
                        total_episodes=total_cnt,
                        failed_episodes=failed_cnt,
                    )
                    if stop_event and stop_event.is_set():
                        return self._handle_stop(task_id, pause_reason_getter)
                    sl = jittered_sleep(params.sleep_sec, jitter_ratio=params.jitter_ratio)
                    if self._sleep_interruptible(sl, stop_event):
                        checkpoint()
                        return self._handle_stop(task_id, pause_reason_getter)

                remaining = [
                    e
                    for e in manifest["episodes"]
                    if not e.get("done") and int(e.get("attempts") or 0) < params.max_attempts
                ]
                self._log(
                    task_id,
                    f"--- 第 {rnd} 轮结束：成功 {ok_in_round} 失败 {fail_in_round} 风控 {risk_in_round}，仍缺 {len(remaining)} 集 ---",
                )
                if remaining and rnd < params.max_rounds:
                    wait = max(min(10 * rnd, 60), 120) if risk_in_round else min(10 * rnd, 60)
                    if self._sleep_interruptible(wait, stop_event):
                        checkpoint()
                        return self._handle_stop(task_id, pause_reason_getter)

            # Final disk reconciliation
            reconcile_disk(out_dir, manifest)
            checkpoint()
            done_cnt, total_cnt = count_completed(manifest)
            missing = [e for e in manifest["episodes"] if not e.get("done")]
            final_status = "done" if not missing else ("partial" if done_cnt > 0 else "failed")
            final_output_dir = str(out_dir)
            if final_status == "done" and task.get("task_type") == "download":
                try:
                    moved_dst = finalize_book_dir(self.path_guard, out_dir)
                    final_output_dir = str(moved_dst)
                    existing_bk = self.db.get_book_by_dir(final_output_dir) or self.db.get_book_by_source_album(
                        source, album_id
                    )
                    want_sub = bool((task.get("params") or {}).get("auto_subscribe")) or (
                        bool(existing_bk.get("is_subscribed")) if existing_bk else False
                    )
                    bk = self.db.upsert_book(
                        book_id=existing_bk["id"] if existing_bk else None,
                        title=task.get("title") or manifest.get("title") or out_dir.name,
                        narrator=task.get("narrator") or (existing_bk.get("narrator") if existing_bk else "") or "",
                        source=source,
                        album_id=album_id,
                        library_dir=final_output_dir,
                        manifest_linked=True,
                        skip_indices=skip_indices,
                        naming_template=naming_template,
                        is_subscribed=want_sub,
                    )
                    if bk:
                        self.db.update_book(bk["id"], last_ep_count=max(done_cnt, total_cnt))
                        self.db.update_task(task_id, book_id=bk["id"])
                    self._log(task_id, f"已入库登记至：{final_output_dir}")
                except Exception as fin_ex:
                    self._log(task_id, f"书库登记未完成（文件仍保留在目录中）：{fin_ex}", level="WARNING")
            if final_status == "done" and task.get("task_type") == "incremental" and task.get("book_id"):
                try:
                    self.db.update_book(str(task["book_id"]), last_ep_count=total_cnt)
                    abs_cfg = (self.config.get_settings().get("abs") or {}) if self.config else {}
                    abs_sec = (self.config.get_secrets().get("abs") or {}) if self.config else {}
                    if done_this_run > 0 and abs_cfg.get("enabled") and abs_cfg.get("url") and abs_sec.get("token"):
                        bk = self.db.get_book(str(task["book_id"]))
                        item_id = str((bk or {}).get("abs_item_id") or "").strip()
                        if not item_id:
                            item_id = find_abs_item(
                                str(abs_cfg["url"]),
                                str(abs_sec["token"]),
                                title=clean_book,
                                library_dir=final_output_dir,
                            ) or ""
                            if item_id and bk:
                                self.db.update_book(bk["id"], abs_item_id=item_id)
                        if item_id and self.config:
                            abs_res = append_abs_chapters(
                                str(abs_cfg["url"]),
                                str(abs_sec["token"]),
                                item_id,
                                backup_dir=self.config.data_dir / "abs_backups",
                            )
                            self._log(task_id, f"ABS 章节同步：{abs_res.get('message')}")
                except Exception as abs_ex:
                    self._log(task_id, f"ABS 章节自动追加失败（不影响音频文件）：{abs_ex}", level="WARNING")
            self.db.update_task(
                task_id,
                status=final_status,
                output_dir=final_output_dir,
                done_episodes=done_cnt,
                total_episodes=total_cnt,
                failed_episodes=len(missing),
                current_episode_index=None,
            )
            event_map = {"done": "task.completed", "partial": "task.partial", "failed": "task.failed"}
            self._emit(
                event_map[final_status],
                {
                    "task_id": task_id,
                    "title": task.get("title") or manifest.get("title"),
                    "source": source,
                    "done": done_cnt,
                    "total": total_cnt,
                    "missing_count": len(missing),
                    "missing_sample": [{"index": m["index"], "title": m["title"]} for m in missing[:10]],
                },
                task_id=task_id,
                severity="info" if final_status == "done" else "warning",
            )
            self._log(task_id, f"===== 任务结束：{final_status}（{done_cnt}/{total_cnt}）=====")
            return self.db.get_task(task_id, include_episodes=True)  # type: ignore
        finally:
            with self._speed_lock:
                self._speed_stats.pop(task_id, None)
            if fetch_cb_id is not None and callable(remove_fetch_cb):
                remove_fetch_cb(fetch_cb_id)
            elif callable(set_fetch_cb):
                set_fetch_cb(None)

    def _pause_daily_quota(
        self,
        task_id: str,
        task: Dict[str, Any],
        manifest: Dict[str, Any],
        daily_limit: int,
    ) -> Dict[str, Any]:
        resume_at = next_day_resume_iso(self.now_dt_fn())
        done_cnt, total_cnt = count_completed(manifest)
        self.db.update_task(
            task_id,
            status="paused",
            pause_reason="daily_quota",
            next_resume_at=resume_at,
            done_episodes=done_cnt,
            total_episodes=total_cnt,
            failed_episodes=_count_real_failures(manifest),
        )
        msg = f"已达到每日配额上限 {daily_limit} 集，已自动暂停，将于 {resume_at} 自动继续下载"
        self._log(task_id, msg)
        self._emit(
            "task.paused",
            {
                "task_id": task_id,
                "title": task.get("title"),
                "source": task["source"],
                "reason": "daily_quota",
                "done": done_cnt,
                "total": total_cnt,
                "next_resume_at": resume_at,
            },
            task_id=task_id,
            severity="info",
        )
        return self.db.get_task(task_id, include_episodes=True)  # type: ignore

    def _handle_stop(
        self,
        task_id: str,
        pause_reason_getter: Optional[Callable[[], str]],
    ) -> Dict[str, Any]:
        reason = pause_reason_getter() if pause_reason_getter else "user"
        if reason == "cancel":
            self.db.update_task(task_id, status="cancelled", pause_reason=None)
            self._log(task_id, "任务已取消")
        elif reason == "shutdown":
            self.db.update_task(task_id, status="paused", pause_reason="shutdown")
            self._log(task_id, "容器停机暂停（重启后将自动恢复下载）")
        else:
            self.db.update_task(task_id, status="paused", pause_reason="user")
            self._log(task_id, "任务已暂停")
        return self.db.get_task(task_id, include_episodes=True)  # type: ignore
