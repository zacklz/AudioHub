from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.security import redact_dict

SH_TZ = timezone(timedelta(hours=8))


def now_iso() -> str:
    return datetime.now(SH_TZ).strftime("%Y-%m-%d %H:%M:%S")


def today_sh() -> str:
    return datetime.now(SH_TZ).strftime("%Y-%m-%d")


class Database:
    """Thread-safe SQLite WAL repository."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        schema_path = Path(__file__).parent / "schema.sql"
        sql = schema_path.read_text(encoding="utf-8")
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.executescript(sql)
            self._migrate_books_columns()
            self._migrate_account_health_columns()
            self._conn.commit()

    def _migrate_books_columns(self) -> None:
        existing = {r["name"] for r in self._conn.execute("PRAGMA table_info(books)").fetchall()}
        migrations = [
            ("last_checked_at", "TEXT"),
            ("last_ep_count", "INTEGER NOT NULL DEFAULT 0"),
            ("last_new_count", "INTEGER NOT NULL DEFAULT 0"),
            ("last_check_error", "TEXT"),
            ("abs_item_id", "TEXT NOT NULL DEFAULT ''"),
        ]
        for col, col_def in migrations:
            if col not in existing:
                self._conn.execute(f"ALTER TABLE books ADD COLUMN {col} {col_def}")

    def _migrate_account_health_columns(self) -> None:
        existing = {r["name"] for r in self._conn.execute("PRAGMA table_info(account_health)").fetchall()}
        if "extra_json" not in existing:
            self._conn.execute("ALTER TABLE account_health ADD COLUMN extra_json TEXT NOT NULL DEFAULT '{}'")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------------------------- books ----------------------------

    def upsert_book(
        self,
        *,
        title: str,
        narrator: str = "",
        source: str,
        album_id: str = "",
        library_dir: str = "",
        manifest_linked: bool = False,
        skip_indices: Optional[List[int]] = None,
        naming_template: str = "{index:04d} - {title}",
        is_subscribed: bool = False,
        book_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        bid = book_id or str(uuid.uuid4())
        ts = now_iso()
        skip_json = json.dumps(sorted(set(skip_indices or [])), ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO books (
                    id, title, narrator, source, album_id, library_dir,
                    manifest_linked, skip_indices_json, naming_template,
                    is_subscribed, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title=excluded.title,
                    narrator=excluded.narrator,
                    source=excluded.source,
                    album_id=excluded.album_id,
                    library_dir=excluded.library_dir,
                    manifest_linked=excluded.manifest_linked,
                    skip_indices_json=excluded.skip_indices_json,
                    naming_template=excluded.naming_template,
                    is_subscribed=excluded.is_subscribed,
                    updated_at=excluded.updated_at
                """,
                (
                    bid,
                    title,
                    narrator,
                    source,
                    str(album_id),
                    library_dir,
                    1 if manifest_linked else 0,
                    skip_json,
                    naming_template,
                    1 if is_subscribed else 0,
                    ts,
                    ts,
                ),
            )
            self._conn.commit()
            return self.get_book(bid)  # type: ignore

    def get_book(self, book_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            return self._book_row(row) if row else None

    def list_books(self, subscribed_only: bool = False) -> List[Dict[str, Any]]:
        with self._lock:
            if subscribed_only:
                rows = self._conn.execute(
                    "SELECT * FROM books WHERE is_subscribed = 1 ORDER BY updated_at DESC"
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM books ORDER BY updated_at DESC").fetchall()
            return [self._book_row(r) for r in rows]

    def get_book_by_dir(self, library_dir: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM books WHERE library_dir = ? LIMIT 1", (library_dir,)
            ).fetchone()
            return self._book_row(row) if row else None

    def get_book_by_source_album(self, source: str, album_id: str) -> Optional[Dict[str, Any]]:
        if not source or not album_id:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM books WHERE source = ? AND album_id = ? LIMIT 1",
                (source, str(album_id)),
            ).fetchone()
            return self._book_row(row) if row else None

    def update_book(self, book_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        allowed = {
            "title",
            "narrator",
            "source",
            "album_id",
            "library_dir",
            "manifest_linked",
            "skip_indices",
            "naming_template",
            "is_subscribed",
            "last_checked_at",
            "last_ep_count",
            "last_new_count",
            "last_check_error",
            "abs_item_id",
        }
        sets: List[str] = []
        vals: List[Any] = []
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "skip_indices":
                sets.append("skip_indices_json = ?")
                vals.append(json.dumps(sorted(set(int(i) for i in (v or []))), ensure_ascii=False))
            elif k in ("manifest_linked", "is_subscribed"):
                sets.append(f"{k} = ?")
                vals.append(1 if v else 0)
            else:
                sets.append(f"{k} = ?")
                vals.append(v)
        if not sets:
            return self.get_book(book_id)
        sets.append("updated_at = ?")
        vals.append(now_iso())
        vals.append(book_id)
        with self._lock:
            self._conn.execute(f"UPDATE books SET {', '.join(sets)} WHERE id = ?", vals)
            self._conn.commit()
            return self.get_book(book_id)

    def delete_book(self, book_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM books WHERE id = ?", (book_id,))
            self._conn.commit()
            return cur.rowcount > 0

    @staticmethod
    def _book_row(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["manifest_linked"] = bool(d["manifest_linked"])
        d["is_subscribed"] = bool(d["is_subscribed"])
        try:
            d["skip_indices"] = json.loads(d.pop("skip_indices_json") or "[]")
        except ValueError:
            d["skip_indices"] = []
        return d

    # ---------------------------- tasks ----------------------------

    def create_task(
        self,
        *,
        task_type: str,
        source: str,
        album_id: str,
        title: str,
        narrator: str,
        output_dir: str,
        profile: str,
        params: Dict[str, Any],
        book_id: Optional[str] = None,
        task_id: Optional[str] = None,
        status: str = "created",
    ) -> Dict[str, Any]:
        tid = task_id or str(uuid.uuid4())
        ts = now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO tasks (
                    id, task_type, source, album_id, book_id, title, narrator,
                    output_dir, status, pause_reason, next_resume_at, profile,
                    params_json, total_episodes, done_episodes, failed_episodes,
                    current_episode_index, last_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, 0, 0, 0, NULL, NULL, ?, ?)
                """,
                (
                    tid,
                    task_type,
                    source,
                    str(album_id),
                    book_id,
                    title,
                    narrator,
                    output_dir,
                    status,
                    profile,
                    json.dumps(params, ensure_ascii=False),
                    ts,
                    ts,
                ),
            )
            self._conn.commit()
            return self.get_task(tid)  # type: ignore

    def get_task(self, task_id: str, include_episodes: bool = False) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return None
            out = self._task_row(row)
            if include_episodes:
                out["episodes"] = self.get_task_episodes(task_id)
            return out

    def list_tasks(
        self,
        status: Optional[str] = None,
        task_type: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        args: List[Any] = []
        if status:
            clauses.append("status = ?")
            args.append(status)
        if task_type:
            clauses.append("task_type = ?")
            args.append(task_type)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        args.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM tasks {where} ORDER BY created_at DESC LIMIT ?", args
            ).fetchall()
            return [self._task_row(r) for r in rows]

    def book_busy(self, book_id: str, directory: str) -> bool:
        with self._lock:
            return self._conn.execute(
                """SELECT 1 FROM tasks WHERE (book_id=? OR output_dir=?)
                   AND status IN ('created','running','reconciling','probing','paused') LIMIT 1""",
                (book_id, directory),
            ).fetchone() is not None

    def list_recoverable_tasks(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM tasks
                WHERE status IN ('running', 'reconciling')
                   OR (status = 'created' AND task_type != 'trial')
                   OR (status = 'paused' AND pause_reason = 'shutdown')
                ORDER BY
                    CASE status WHEN 'running' THEN 1 WHEN 'reconciling' THEN 2 WHEN 'paused' THEN 3 ELSE 4 END,
                    created_at ASC
                """
            ).fetchall()
            return [self._task_row(r) for r in rows]

    def list_due_auto_resume_tasks(self, now_str: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM tasks
                WHERE status = 'paused'
                  AND pause_reason IN ('daily_quota', 'max_per_run')
                  AND next_resume_at IS NOT NULL
                  AND next_resume_at <= ?
                ORDER BY created_at ASC
                """,
                (now_str,),
            ).fetchall()
            return [self._task_row(r) for r in rows]

    def list_due_quota_paused_tasks(self, now_str: str) -> List[Dict[str, Any]]:
        return self.list_due_auto_resume_tasks(now_str)

    def update_task(self, task_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        if not fields:
            return self.get_task(task_id)
        allowed = {
            "title",
            "narrator",
            "output_dir",
            "status",
            "pause_reason",
            "next_resume_at",
            "profile",
            "total_episodes",
            "done_episodes",
            "failed_episodes",
            "current_episode_index",
            "last_error",
            "book_id",
        }
        sets: List[str] = []
        args: List[Any] = []
        for k, v in fields.items():
            if k == "params":
                sets.append("params_json = ?")
                args.append(json.dumps(v, ensure_ascii=False))
            elif k in allowed:
                sets.append(f"{k} = ?")
                args.append(v)
        sets.append("updated_at = ?")
        args.append(now_iso())
        args.append(task_id)
        with self._lock:
            self._conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?", args)
            self._conn.commit()
            return self.get_task(task_id)

    def delete_task(self, task_id: str) -> bool:
        with self._lock:
            self._conn.execute("UPDATE events SET task_id = NULL WHERE task_id = ?", (task_id,))
            self._conn.execute("DELETE FROM task_logs WHERE task_id = ?", (task_id,))
            self._conn.execute("DELETE FROM task_episodes WHERE task_id = ?", (task_id,))
            cur = self._conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def count_active_tasks(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(1) AS c FROM tasks WHERE status IN ('created', 'probing', 'running', 'reconciling')"
            ).fetchone()
            return int(row["c"]) if row else 0

    @staticmethod
    def _task_row(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["params"] = json.loads(d.pop("params_json") or "{}")
        except ValueError:
            d["params"] = {}
        return d

    # ---------------------------- task_episodes ----------------------------

    def upsert_task_episodes(self, task_id: str, episodes: List[Dict[str, Any]]) -> None:
        ts = now_iso()
        rows = [
            (
                task_id,
                int(e["index"]),
                str(e["id"]),
                str(e.get("title") or ""),
                1 if e.get("is_paid") else 0,
                1 if e.get("skipped") else 0,
                1 if e.get("done") else 0,
                e.get("file"),
                int(e.get("size") or 0),
                e.get("duration"),
                int(e.get("attempts") or 0),
                1 if e.get("short_warn") else 0,
                e.get("last_error"),
                ts,
            )
            for e in episodes
        ]
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO task_episodes (
                    task_id, ep_index, track_id, title, is_paid, skipped, done,
                    file_name, file_size, duration_sec, attempts, short_warn, last_error, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id, ep_index) DO UPDATE SET
                    track_id=excluded.track_id,
                    title=excluded.title,
                    is_paid=excluded.is_paid,
                    skipped=excluded.skipped,
                    done=excluded.done,
                    file_name=excluded.file_name,
                    file_size=excluded.file_size,
                    duration_sec=excluded.duration_sec,
                    attempts=excluded.attempts,
                    short_warn=excluded.short_warn,
                    last_error=excluded.last_error,
                    updated_at=excluded.updated_at
                """,
                rows,
            )
            self._conn.commit()

    def update_task_episode(self, task_id: str, ep_index: int, **fields: Any) -> None:
        allowed = {
            "skipped",
            "done",
            "file_name",
            "file_size",
            "duration_sec",
            "attempts",
            "short_warn",
            "last_error",
        }
        sets: List[str] = []
        args: List[Any] = []
        for k, v in fields.items():
            if k in allowed:
                if k in ("skipped", "done", "short_warn"):
                    v = 1 if v else 0
                sets.append(f"{k} = ?")
                args.append(v)
        if not sets:
            return
        sets.append("updated_at = ?")
        args.append(now_iso())
        args.extend([task_id, ep_index])
        with self._lock:
            self._conn.execute(
                f"UPDATE task_episodes SET {', '.join(sets)} WHERE task_id = ? AND ep_index = ?",
                args,
            )
            self._conn.commit()

    def reset_episode_attempts(self, task_id: str, ep_indices: Optional[List[int]] = None) -> int:
        ts = now_iso()
        with self._lock:
            if ep_indices:
                placeholders = ",".join("?" for _ in ep_indices)
                cur = self._conn.execute(
                    f"""
                    UPDATE task_episodes
                    SET done = 0, attempts = 0, file_name = NULL, file_size = 0,
                        duration_sec = NULL, short_warn = 0, last_error = NULL, updated_at = ?
                    WHERE task_id = ? AND skipped = 0 AND ep_index IN ({placeholders})
                    """,
                    [ts, task_id] + [int(i) for i in ep_indices],
                )
            else:
                cur = self._conn.execute(
                    """
                    UPDATE task_episodes
                    SET attempts = 0, last_error = NULL, updated_at = ?
                    WHERE task_id = ? AND skipped = 0 AND done = 0
                    """,
                    (ts, task_id),
                )
            self._conn.commit()
            return cur.rowcount

    def get_task_episodes(self, task_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM task_episodes WHERE task_id = ? ORDER BY ep_index ASC",
                (task_id,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["is_paid"] = bool(d["is_paid"])
                d["skipped"] = bool(d["skipped"])
                d["done"] = bool(d["done"])
                d["short_warn"] = bool(d["short_warn"])
                out.append(d)
            return out

    # ---------------------------- quota_usage ----------------------------

    def get_quota_usage(self, source: str, usage_date: Optional[str] = None) -> Dict[str, Any]:
        ud = usage_date or today_sh()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM quota_usage WHERE source = ? AND usage_date = ?",
                (source, ud),
            ).fetchone()
            if not row:
                return {"source": source, "usage_date": ud, "fetch_count": 0, "download_count": 0}
            return dict(row)

    def increment_quota(
        self,
        source: str,
        *,
        fetch_delta: int = 0,
        download_delta: int = 0,
        usage_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        ud = usage_date or today_sh()
        ts = now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO quota_usage (source, usage_date, fetch_count, download_count, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source, usage_date) DO UPDATE SET
                    fetch_count = fetch_count + excluded.fetch_count,
                    download_count = download_count + excluded.download_count,
                    updated_at = excluded.updated_at
                """,
                (source, ud, int(fetch_delta), int(download_delta), ts),
            )
            self._conn.commit()
            return self.get_quota_usage(source, ud)

    # ---------------------------- account_health ----------------------------

    def set_account_health(
        self,
        source: str,
        status: str,
        message: str = "",
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        ts = now_iso()
        safe_extra = redact_dict(extra or {}) if isinstance(extra, dict) else {}
        extra_json = json.dumps(safe_extra, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO account_health (source, status, message, extra_json, checked_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(source) DO UPDATE SET
                    status=excluded.status,
                    message=excluded.message,
                    extra_json=excluded.extra_json,
                    checked_at=excluded.checked_at,
                    updated_at=excluded.updated_at
                """,
                (source, status, message, extra_json, ts, ts),
            )
            self._conn.commit()
            return {
                "source": source,
                "status": status,
                "message": message,
                "extra": safe_extra,
                "checked_at": ts,
                "updated_at": ts,
            }

    def get_all_account_health(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM account_health").fetchall()
            out: Dict[str, Dict[str, Any]] = {}
            for r in rows:
                d = dict(r)
                raw_extra = d.pop("extra_json", "{}")
                try:
                    parsed = json.loads(raw_extra or "{}")
                    d["extra"] = parsed if isinstance(parsed, dict) else {}
                except ValueError:
                    d["extra"] = {}
                # Older builds inferred VIP status from a free trailer. Ignore that cached badge.
                extra = d["extra"]
                if r["source"] == "xima" and extra.get("is_vip") and not extra.get("membership_source"):
                    extra.update(is_vip=None, vip_type="会员状态待检测", vip_expire_at="")
                out[r["source"]] = d
            return out

    # ---------------------------- events ----------------------------

    def add_event(
        self,
        event_type: str,
        payload: Dict[str, Any],
        *,
        task_id: Optional[str] = None,
        severity: str = "info",
        notify_status: str = "pending",
        notify_error: Optional[str] = None,
    ) -> int:
        ts = now_iso()
        safe_payload = redact_dict(payload)
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO events (event_type, task_id, severity, payload_json, notify_status, notify_error, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_type,
                    task_id,
                    severity,
                    json.dumps(safe_payload, ensure_ascii=False),
                    notify_status,
                    notify_error,
                    ts,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def update_event_notify(self, event_id: int, status: str, error: Optional[str] = None) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE events SET notify_status = ?, notify_error = ? WHERE id = ?",
                (status, error, event_id),
            )
            self._conn.commit()

    def list_events(self, limit: int = 100, event_type: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            if event_type:
                rows = self._conn.execute(
                    "SELECT * FROM events WHERE event_type = ? ORDER BY id DESC LIMIT ?",
                    (event_type, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM events ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                try:
                    d["payload"] = json.loads(d.pop("payload_json") or "{}")
                except ValueError:
                    d["payload"] = {}
                out.append(d)
            return out

    # ---------------------------- task_logs ----------------------------

    def add_task_log(self, task_id: str, message: str, level: str = "INFO") -> None:
        ts = now_iso()
        with self._lock:
            self._conn.execute(
                "INSERT INTO task_logs (task_id, level, message, created_at) VALUES (?, ?, ?, ?)",
                (task_id, level.upper(), message, ts),
            )
            self._conn.commit()

    def list_task_logs(self, task_id: str, limit: int = 200) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM task_logs WHERE task_id = ? ORDER BY id DESC LIMIT ?",
                (task_id, limit),
            ).fetchall()
            return [dict(r) for r in reversed(rows)]
