from __future__ import annotations

import logging
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional

from apscheduler.schedulers.background import BackgroundScheduler

from app.adapters.base import SourceAdapter
from app.config import AppConfig
from app.db.repo import Database
from app.engine.runner import TaskRunner
from app.engine.subscriptions import check_all_subscriptions

logger = logging.getLogger("audiohub.scheduler")
SH_TZ = timezone(timedelta(hours=8))


class TaskScheduler:
    """Per-account serial queues with global max concurrency (default 2, hard cap 3)."""

    def __init__(
        self,
        *,
        config: AppConfig,
        db: Database,
        adapters: Dict[str, SourceAdapter],
        runner: TaskRunner,
    ) -> None:
        self.config = config
        self.db = db
        self.adapters = adapters
        self.runner = runner

        self._lock = threading.RLock()
        self._active_sources: Dict[str, str] = {}
        self._stop_events: Dict[str, threading.Event] = {}
        self._stop_reasons: Dict[str, str] = {}
        self._active_threads: Dict[str, threading.Thread] = {}
        self._pending_queue: List[str] = []
        self._bg_scheduler = BackgroundScheduler(timezone=SH_TZ)
        self._started = False
        self._last_disk_alert_ts: float = 0.0
        self._last_health_alert_ts: Dict[str, float] = {}

    def _global_limit(self) -> int:
        val = int(self.config.get_settings().get("global_max_concurrency") or 2)
        return max(1, min(3, val))

    def start(self, enable_cron: bool = True) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
        self.cleanup_stale_trials(max_age_sec=3600)
        if enable_cron:
            self._bg_scheduler.add_job(
                self.resume_due_paused_tasks,
                "interval",
                minutes=1,
                id="auto_resume_paused",
                replace_existing=True,
            )
            self._bg_scheduler.add_job(
                self._refresh_qq_token,
                "interval",
                hours=12,
                id="qq_token_refresh",
                replace_existing=True,
            )
            self._bg_scheduler.add_job(
                self.cleanup_stale_trials,
                "interval",
                hours=1,
                id="cleanup_stale_trials",
                replace_existing=True,
            )
            self._bg_scheduler.add_job(
                self.check_disk_space,
                "interval",
                minutes=15,
                id="check_disk_space",
                replace_existing=True,
            )
            self._schedule_subscriptions_job()
            self._schedule_health_check_job()
            self._bg_scheduler.start()
        self.recover_running_tasks()

    def _schedule_health_check_job(self) -> None:
        raw_h = self.config.get_settings().get("account_health_check_hours")
        hours = 6 if raw_h is None else max(0, min(168, int(raw_h)))
        if hours <= 0:
            if self._bg_scheduler.get_job("account_health_check"):
                self._bg_scheduler.remove_job("account_health_check")
            return
        self._bg_scheduler.add_job(
            self.check_accounts_health,
            "interval",
            hours=hours,
            id="account_health_check",
            replace_existing=True,
        )

    def reschedule_health_check(self) -> None:
        with self._lock:
            if self._bg_scheduler.running:
                self._schedule_health_check_job()

    def check_accounts_health(
        self,
        *,
        force_notify: bool = False,
        now_ts: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Run periodic health checks across all sources and emit push alerts on unhealthy status."""
        now = time.time() if now_ts is None else float(now_ts)
        prev_map = self.db.get_all_account_health()
        results: List[Dict[str, Any]] = []
        alerts_sent = 0
        healthy_statuses = {"ok", "anonymous_ok"}
        unhealthy_statuses = {"expired", "risk_limited", "error"}

        for name, adapter in self.adapters.items():
            prev_status = str((prev_map.get(name) or {}).get("status") or "unknown")
            extra: Dict[str, Any] = {}
            try:
                h = adapter.account_status()
                new_status = str(h.status or "unknown")
                msg = str(h.message or "")
                extra = h.extra if isinstance(h.extra, dict) else {}
            except Exception as ex:
                new_status = "error"
                msg = f"健康检测异常：{ex}"

            self.db.set_account_health(name, new_status, msg, extra=extra)
            notified = False

            if new_status in unhealthy_statuses:
                last_alert = self._last_health_alert_ts.get(name, 0.0)
                transitioned = prev_status not in unhealthy_statuses
                cooldown_elapsed = (now - last_alert) >= 12 * 3600
                if force_notify or transitioned or cooldown_elapsed:
                    self._last_health_alert_ts[name] = now
                    ev_type = "account.expired" if new_status == "expired" else "account.unhealthy"
                    sev = "error" if new_status == "expired" else "warning"
                    if self.runner.notifier:
                        self.runner.notifier.emit_event(
                            ev_type,
                            {"source": name, "status": new_status, "message": msg},
                            severity=sev,
                        )
                    else:
                        self.db.add_event(
                            ev_type,
                            {"source": name, "status": new_status, "message": msg},
                            severity=sev,
                            notify_status="skipped",
                        )
                    notified = True
                    alerts_sent += 1
            elif new_status in healthy_statuses and prev_status in unhealthy_statuses:
                self._last_health_alert_ts.pop(name, None)
                if self.runner.notifier:
                    self.runner.notifier.emit_event(
                        "account.recovered",
                        {"source": name, "status": new_status, "message": msg or "账号状态已恢复正常"},
                        severity="info",
                    )
                else:
                    self.db.add_event(
                        "account.recovered",
                        {"source": name, "status": new_status, "message": msg or "账号状态已恢复正常"},
                        severity="info",
                        notify_status="skipped",
                    )
                notified = True

            results.append(
                {
                    "source": name,
                    "prev_status": prev_status,
                    "status": new_status,
                    "message": msg,
                    "extra": extra,
                    "notified": notified,
                }
            )
        return {"checked": len(results), "alerts_sent": alerts_sent, "results": results}

    def _schedule_subscriptions_job(self) -> None:
        raw_hr = int(self.config.get_settings().get("subscription_check_hour") or 10)
        hour = max(10, min(23, raw_hr))
        self._bg_scheduler.add_job(
            self.run_subscription_checks,
            "cron",
            hour=hour,
            minute=15,
            id="daily_subscription_check",
            replace_existing=True,
        )

    def reschedule_subscriptions(self) -> None:
        with self._lock:
            if self._bg_scheduler.running:
                self._schedule_subscriptions_job()

    def run_subscription_checks(self) -> List[Dict[str, Any]]:
        try:
            return check_all_subscriptions(
                db=self.db,
                config=self.config,
                path_guard=self.runner.path_guard,
                adapters=self.adapters,
                scheduler=self,
                notifier=self.runner.notifier,
            )
        except Exception as ex:
            logger.warning("Daily subscription check error: %s", ex)
            return []

    def is_running(self, task_id: str) -> bool:
        with self._lock:
            t = self._active_threads.get(task_id)
            return bool(t and t.is_alive())

    def shutdown(self, wait_timeout: float = 5.0) -> None:
        with self._lock:
            threads = list(self._active_threads.values())
            for tid, ev in list(self._stop_events.items()):
                self._stop_reasons[tid] = "shutdown"
                ev.set()
            if self._bg_scheduler.running:
                self._bg_scheduler.shutdown(wait=False)
            self._started = False
        for t in threads:
            if t.is_alive():
                t.join(timeout=wait_timeout)

    def enqueue(self, task_id: str) -> None:
        with self._lock:
            if task_id in self._active_threads:
                return
            if task_id not in self._pending_queue:
                self._pending_queue.append(task_id)
        self._dispatch()

    def pause(self, task_id: str) -> bool:
        with self._lock:
            if task_id in self._pending_queue:
                self._pending_queue.remove(task_id)
                self.db.update_task(task_id, status="paused", pause_reason="user")
                return True
            ev = self._stop_events.get(task_id)
            if ev:
                self._stop_reasons[task_id] = "pause"
                ev.set()
                return True
        task = self.db.get_task(task_id)
        if task and task["status"] in ("created", "running", "reconciling", "probing"):
            self.db.update_task(task_id, status="paused", pause_reason="user")
            return True
        return False

    def cancel(self, task_id: str) -> bool:
        with self._lock:
            if task_id in self._pending_queue:
                self._pending_queue.remove(task_id)
                self.db.update_task(task_id, status="cancelled", pause_reason=None)
                return True
            ev = self._stop_events.get(task_id)
            if ev:
                self._stop_reasons[task_id] = "cancel"
                ev.set()
                return True
        task = self.db.get_task(task_id)
        if task and task["status"] not in ("done", "cancelled"):
            self.db.update_task(task_id, status="cancelled", pause_reason=None)
            return True
        return False

    def delete(self, task_id: str) -> bool:
        t: Optional[threading.Thread] = None
        with self._lock:
            if task_id in self._pending_queue:
                self._pending_queue.remove(task_id)
            ev = self._stop_events.get(task_id)
            if ev:
                self._stop_reasons[task_id] = "cancel"
                ev.set()
            t = self._active_threads.get(task_id)
        if t and t.is_alive():
            t.join(timeout=2.5)
        return self.db.delete_task(task_id)

    def recover_running_tasks(self) -> List[str]:
        """Auto-resume tasks left in running/reconciling after container restart."""
        tasks = self.db.list_recoverable_tasks()
        ids = [t["id"] for t in tasks]
        for tid in ids:
            self.enqueue(tid)
        return ids

    def resume_due_paused_tasks(self, now_dt: Optional[datetime] = None) -> List[str]:
        """Resume tasks paused by daily_quota or max_per_run whose next_resume_at has passed."""
        dt = now_dt or datetime.now(SH_TZ)
        now_str = dt.strftime("%Y-%m-%d %H:%M:%S")
        due = self.db.list_due_auto_resume_tasks(now_str)
        resumed: List[str] = []
        for t in due:
            tid = t["id"]
            self.db.update_task(tid, status="created", pause_reason=None, next_resume_at=None)
            self.enqueue(tid)
            resumed.append(tid)
        return resumed

    def resume_due_quota_tasks(self, now_dt: Optional[datetime] = None) -> List[str]:
        return self.resume_due_paused_tasks(now_dt=now_dt)

    def cleanup_stale_trials(self, max_age_sec: int = 3600) -> int:
        trials_dir = self.config.trials_dir
        if not trials_dir.is_dir():
            return 0
        now = time.time()
        removed = 0
        for entry in trials_dir.iterdir():
            try:
                if now - entry.stat().st_mtime >= max_age_sec:
                    if entry.is_dir():
                        shutil.rmtree(entry, ignore_errors=True)
                    else:
                        entry.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                pass
        return removed

    def check_disk_space(self) -> Optional[float]:
        threshold_gb = float(self.config.get_settings().get("disk_low_space_gb") or 50)
        target = self.runner.path_guard.staging_root
        if not target.exists():
            target = self.runner.path_guard.media_root
        if not target.exists():
            return None
        free_gb = round(shutil.disk_usage(str(target)).free / (1024 ** 3), 2)
        now = time.time()
        if free_gb < threshold_gb and (now - self._last_disk_alert_ts >= 12 * 3600):
            self._last_disk_alert_ts = now
            msg = f"磁盘可用空间不足：{free_gb} GB（低于告警阈值 {threshold_gb:.0f} GB）"
            if self.runner.notifier:
                self.runner.notifier.emit_event(
                    "disk.low_space",
                    {"free_gb": free_gb, "threshold_gb": threshold_gb, "message": msg},
                    severity="warning",
                )
        return free_gb

    def _refresh_qq_token(self) -> None:
        qq = self.adapters.get("qqvip")
        refresh_fn: Optional[Callable] = getattr(qq, "refresh_credential", None)
        if callable(refresh_fn):
            try:
                ok, msg = refresh_fn()
                logger.info("QQ token refresh: ok=%s msg=%s", ok, msg)
            except Exception as ex:
                logger.warning("QQ token refresh error: %s", ex)

    def trigger_dispatch(self) -> None:
        for t in self.db.list_recoverable_tasks():
            if t.get("status") == "created":
                tid = t["id"]
                with self._lock:
                    if tid not in self._active_threads and tid not in self._pending_queue:
                        self._pending_queue.append(tid)
        self._dispatch()

    def _dispatch(self) -> None:
        with self._lock:
            settings = self.config.get_settings()
            limit = self._global_limit()
            allow_same_source = bool(settings.get("allow_same_source_concurrency", False))
            remaining: List[str] = []
            for tid in self._pending_queue:
                if len(self._active_threads) >= limit:
                    remaining.append(tid)
                    continue
                task = self.db.get_task(tid)
                if not task or task["status"] in ("done", "cancelled"):
                    continue
                src = task["source"]
                # Even when account concurrency is enabled, never run two writers in a book.
                if task.get("output_dir") and any(
                    (self.db.get_task(active) or {}).get("output_dir") == task["output_dir"]
                    for active in self._active_threads
                ):
                    remaining.append(tid)
                    continue
                if not allow_same_source and src in self._active_sources.values():
                    # Account-level serial queue: keep queued to lower risk-control chance
                    remaining.append(tid)
                    continue
                ev = threading.Event()
                self._stop_events[tid] = ev
                self._stop_reasons[tid] = "pause"
                self._active_sources[tid] = src
                t = threading.Thread(
                    target=self._worker,
                    args=(tid, src, ev),
                    name=f"audiohub-worker-{src}-{tid[:8]}",
                    daemon=True,
                )
                self._active_threads[tid] = t
                t.start()
            self._pending_queue = remaining

    def _worker(
        self,
        task_id: str,
        source: str,
        stop_event: threading.Event,
    ) -> None:
        try:
            adapter = self.adapters.get(source)
            if not adapter:
                self.db.update_task(task_id, status="failed", last_error=f"未知源：{source}")
                return
            self.runner.run(
                task_id,
                adapter,
                stop_event=stop_event,
                pause_reason_getter=lambda: self._stop_reasons.get(task_id, "pause"),
            )
        except Exception as ex:
            logger.exception("Task %s crashed: %s", task_id, ex)
            self.db.update_task(task_id, status="failed", last_error=str(ex))
        finally:
            with self._lock:
                self._active_threads.pop(task_id, None)
                self._active_sources.pop(task_id, None)
                self._stop_events.pop(task_id, None)
                self._stop_reasons.pop(task_id, None)
            self._dispatch()
