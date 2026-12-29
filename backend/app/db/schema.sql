PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS books (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    narrator TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,
    album_id TEXT NOT NULL DEFAULT '',
    library_dir TEXT NOT NULL DEFAULT '',
    manifest_linked INTEGER NOT NULL DEFAULT 0,
    skip_indices_json TEXT NOT NULL DEFAULT '[]',
    naming_template TEXT NOT NULL DEFAULT '{index:04d} - {title}',
    is_subscribed INTEGER NOT NULL DEFAULT 0,
    last_checked_at TEXT,
    last_ep_count INTEGER NOT NULL DEFAULT 0,
    last_new_count INTEGER NOT NULL DEFAULT 0,
    last_check_error TEXT,
    abs_item_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    task_type TEXT NOT NULL,
    source TEXT NOT NULL,
    album_id TEXT NOT NULL,
    book_id TEXT,
    title TEXT NOT NULL DEFAULT '',
    narrator TEXT NOT NULL DEFAULT '',
    output_dir TEXT NOT NULL,
    status TEXT NOT NULL,
    pause_reason TEXT,
    next_resume_at TEXT,
    profile TEXT NOT NULL DEFAULT 'conservative',
    params_json TEXT NOT NULL DEFAULT '{}',
    total_episodes INTEGER NOT NULL DEFAULT 0,
    done_episodes INTEGER NOT NULL DEFAULT 0,
    failed_episodes INTEGER NOT NULL DEFAULT 0,
    current_episode_index INTEGER,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(book_id) REFERENCES books(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_source_status ON tasks(source, status);

CREATE TABLE IF NOT EXISTS task_episodes (
    task_id TEXT NOT NULL,
    ep_index INTEGER NOT NULL,
    track_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    is_paid INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0,
    file_name TEXT,
    file_size INTEGER NOT NULL DEFAULT 0,
    duration_sec REAL,
    attempts INTEGER NOT NULL DEFAULT 0,
    short_warn INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (task_id, ep_index),
    FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS quota_usage (
    source TEXT NOT NULL,
    usage_date TEXT NOT NULL,
    fetch_count INTEGER NOT NULL DEFAULT 0,
    download_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (source, usage_date)
);

CREATE TABLE IF NOT EXISTS account_health (
    source TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    extra_json TEXT NOT NULL DEFAULT '{}',
    checked_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    task_id TEXT,
    severity TEXT NOT NULL DEFAULT 'info',
    payload_json TEXT NOT NULL DEFAULT '{}',
    notify_status TEXT NOT NULL DEFAULT 'pending',
    notify_error TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at DESC);

CREATE TABLE IF NOT EXISTS task_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    level TEXT NOT NULL DEFAULT 'INFO',
    message TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_task_logs_task ON task_logs(task_id, id DESC);
