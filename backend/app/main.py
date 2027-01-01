from __future__ import annotations

import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from app import APP_VERSION
from app.adapters.base import SourceAdapter
from app.adapters.kw import KuwoAdapter
from app.adapters.qqvip import QqvipAdapter
from app.adapters.xima import XimalayaAdapter
from app.api import agent, auth, dashboard, events, scraper, search, settings, sources, staging, subscriptions, system, tasks
from app.config import AppConfig
from app.db.repo import Database
from app.engine.audio_check import AudioCheck
from app.engine.path_guard import PathGuard
from app.engine.runner import TaskRunner
from app.engine.scheduler import TaskScheduler
from app.engine.transcode import detect_ffmpeg, process_audio_file
from app.notifications.dispatcher import NotificationDispatcher
from app.security import RedactingLogFilter


class _HealthAccessFilter(logging.Filter):
    """Drop noisy periodic /api/health polling lines from uvicorn access logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        return '"GET /api/health ' not in msg


def install_log_redactor(secret_provider) -> RedactingLogFilter:
    """Configure container stdout logger and attach RedactingLogFilter to all loggers & handlers."""
    flt = RedactingLogFilter(secret_provider)

    # Ensure audiohub business logger writes formatted records to container stdout
    ah_logger = logging.getLogger("audiohub")
    ah_logger.setLevel(logging.INFO)
    ah_logger.propagate = False
    if not any(isinstance(h, logging.StreamHandler) for h in ah_logger.handlers):
        sh = logging.StreamHandler(sys.stdout)
        sh.setLevel(logging.INFO)
        sh.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        ah_logger.addHandler(sh)

    logger_names = ("", "app", "audiohub", "uvicorn", "uvicorn.error", "uvicorn.access", "httpx", "apscheduler")
    for name in logger_names:
        lg = logging.getLogger(name)
        lg.filters = [f for f in lg.filters if not isinstance(f, RedactingLogFilter)]
        lg.addFilter(flt)
        for h in lg.handlers:
            h.filters = [f for f in h.filters if not isinstance(f, RedactingLogFilter)]
            h.addFilter(flt)

    uv_acc = logging.getLogger("uvicorn.access")
    uv_acc.filters = [f for f in uv_acc.filters if not isinstance(f, _HealthAccessFilter)]
    uv_acc.addFilter(_HealthAccessFilter())
    return flt


class AppContainer:
    """Wires config, database, PathGuard, adapters, runner, scheduler, and notifier."""

    def __init__(
        self,
        *,
        config: AppConfig,
        adapters: Optional[Dict[str, SourceAdapter]] = None,
        download_fn: Optional[Callable[[str, str], int]] = None,
        transcode_fn: Optional[Callable[..., Any]] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
        enable_cron: bool = True,
    ) -> None:
        self.config = config
        self.config.load()
        self.db = Database(self.config.db_path)
        self.path_guard = PathGuard(self.config.media_root)
        self.path_guard.ensure_runtime_dirs()
        self.notifier = NotificationDispatcher(self.config, self.db)
        self.adapters: Dict[str, SourceAdapter] = adapters or {
            "xima": XimalayaAdapter(self.config),
            "qqvip": QqvipAdapter(self.config),
            "kw": KuwoAdapter(self.config),
        }
        runner_kwargs: Dict[str, Any] = {
            "db": self.db,
            "path_guard": self.path_guard,
            "notifier": self.notifier,
            "config": self.config,
            "adapters": self.adapters,
        }
        if download_fn is not None:
            runner_kwargs["download_fn"] = download_fn
        if transcode_fn is not None:
            runner_kwargs["transcode_fn"] = transcode_fn
        else:
            runner_kwargs["transcode_fn"] = process_audio_file
        if sleep_fn is not None:
            runner_kwargs["sleep_fn"] = sleep_fn
        self.runner = TaskRunner(**runner_kwargs)
        self.scheduler = TaskScheduler(
            config=self.config,
            db=self.db,
            adapters=self.adapters,
            runner=self.runner,
        )
        self.audio_check = AudioCheck(self.config.data_dir)
        self.enable_cron = enable_cron

        # Install log redacting filter on loggers and handlers
        install_log_redactor(self.config.collect_secret_values)


def create_app(container: Optional[AppContainer] = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if container is None:
            c = AppContainer(config=AppConfig())
        else:
            c = container
        app.state.container = c
        install_log_redactor(c.config.collect_secret_values)
        c.scheduler.start(enable_cron=c.enable_cron)
        logging.getLogger("audiohub").info(
            "AudioHub v%s ready (sources=%s, ffmpeg=%s)",
            APP_VERSION,
            ",".join(c.adapters.keys()),
            bool(detect_ffmpeg()),
        )
        try:
            yield
        finally:
            c.audio_check.close()
            c.scheduler.shutdown()
            c.db.close()

    app = FastAPI(
        title="Audio Hub 有声书下载中心 API",
        version=APP_VERSION,
        description="API-first 常驻有声书下载与续更服务（M1 引擎内核）",
        lifespan=lifespan,
    )

    app.include_router(auth.router)
    app.include_router(agent.router)
    app.include_router(dashboard.router)
    app.include_router(sources.router)
    app.include_router(search.router)
    app.include_router(tasks.router)
    app.include_router(staging.router)
    app.include_router(staging.downloads_router)
    app.include_router(subscriptions.books_router)
    app.include_router(subscriptions.subs_router)
    app.include_router(scraper.router)
    app.include_router(events.router)
    app.include_router(settings.router)
    app.include_router(system.router)

    @app.get("/api/health", tags=["system"])
    def health() -> Dict[str, Any]:
        c = app.state.container
        return {
            "status": "ok",
            "version": APP_VERSION,
            "active_tasks": c.db.count_active_tasks(),
            "ffmpeg_available": bool(detect_ffmpeg()),
            "sources": list(c.adapters.keys()),
        }

    # Resolve built frontend dist (container /app/static or local frontend/dist)
    candidates = [
        Path("/app/static"),
        Path(__file__).resolve().parents[2] / "frontend" / "dist",
    ]
    static_dir: Optional[Path] = next(
        (p for p in candidates if p.is_dir() and (p / "index.html").is_file()),
        None,
    )
    if static_dir is not None:
        assets_dir = static_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")
        index_html = static_dir / "index.html"

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa_fallback(full_path: str):
            if full_path.startswith("api/") or full_path in ("docs", "redoc", "openapi.json"):
                raise HTTPException(status_code=404, detail="Not Found")
            target = (static_dir / full_path).resolve()
            if full_path and target.is_file() and str(target).startswith(str(static_dir.resolve())):
                return FileResponse(str(target))
            return FileResponse(str(index_html))
    else:
        @app.get("/", response_class=HTMLResponse, include_in_schema=False)
        def index_placeholder() -> str:
            return (
                "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
                "<title>Audio Hub</title></head><body style='font-family:sans-serif;padding:2rem'>"
                "<h1>Audio Hub 有声书下载中心（M1 引擎内核）</h1>"
                "<p>REST API 已就绪，请访问 <a href='/docs'>/docs</a> 查看 OpenAPI 文档。</p>"
                "</body></html>"
            )

    return app


app = create_app()
