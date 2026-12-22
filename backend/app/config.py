from __future__ import annotations

import copy
import json
import os
import secrets
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from app.security import chmod_600, hash_password, redact_dict

DEFAULT_SETTINGS: Dict[str, Any] = {
    "auto_finalize": False,
    "auto_clean_names": True,
    "write_book_metadata": True,
    "embed_audio_metadata": True,
    "naming_template": "{index:04d} - {title}",
    "folder_template": "{title} - {narrator}",
    "global_max_concurrency": 2,
    "allow_same_source_concurrency": False,
    "min_duration_sec": 180,
    "transcode_max_kbps": 320,
    "qq_daily_limit": 1300,
    "trial_sample_count": 3,
    "trial_min_duration_sec": 180,
    "default_risk_profile": "conservative",
    "risk_overrides": {},
    "sqmusic_fallback": {
        "enabled": False,
        "base": "",
        "user": "",
    },
    "notifications": {
        "wecom_app": {
            "enabled": False,
            "corpid": "",
            "agentid": "",
            "touser": "@all",
            "proxy_url": "https://qyapi.weixin.qq.com",
            "msg_type": "text",
        },
        "wecom_bot": {
            "enabled": False,
        },
        "generic_webhook": {
            "enabled": False,
            "url": "",
        },
    },
    "abs": {
        "enabled": False,
        "url": "",
    },
    "pt": {
        "enabled": False,
        "mp_base": "",
        "qb_base": "",
    },
    "disk_low_space_gb": 50,
}

DEFAULT_SECRETS: Dict[str, Any] = {
    "auth": {
        "username": "admin",
        "password_hash": "",
        "session_secret": "",
        "api_key": "",
        "initialized_by_user": False,
    },
    "ximalaya": {
        "cookie": "",
    },
    "qqvip": {
        "musicid": "",
        "musickey": "",
        "refresh_key": "",
        "loginType": "",
        "updated_at": "",
    },
    "sqmusic_fallback": {
        "password": "",
    },
    "notifications": {
        "wecom_app": {
            "corpsecret": "",
        },
        "wecom_bot": {
            "webhook_url": "",
        },
        "generic_webhook": {
            "secret": "",
        },
    },
    "abs": {
        "token": "",
    },
    "pt": {
        "mp_token": "",
        "qb_user": "",
        "qb_password": "",
    },
}


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _atomic_write_json(path: Path, data: Dict[str, Any], mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, mode)
    os.replace(tmp, path)
    os.chmod(path, mode)


class AppConfig:
    """Thread-safe manager for settings.json and secrets.json (0600 permissions)."""

    def __init__(
        self,
        config_dir: Optional[Union[str, Path]] = None,
        data_dir: Optional[Union[str, Path]] = None,
        media_root: Optional[Union[str, Path]] = None,
    ) -> None:
        self.config_dir = Path(config_dir or os.environ.get("AUDIOHUB_CONFIG_DIR", "./config")).resolve()
        self.data_dir = Path(data_dir or os.environ.get("AUDIOHUB_DATA_DIR", "./data")).resolve()
        self.media_root = Path(media_root or os.environ.get("AUDIOHUB_MEDIA_ROOT", "./media_dev")).resolve()
        self.settings_path = self.config_dir / "settings.json"
        self.secrets_path = self.config_dir / "secrets.json"
        self.db_path = self.data_dir / "audiohub.db"
        self.trials_dir = self.data_dir / "trials"
        self._lock = threading.RLock()
        self._settings: Dict[str, Any] = copy.deepcopy(DEFAULT_SETTINGS)
        self._secrets: Dict[str, Any] = copy.deepcopy(DEFAULT_SECRETS)

    def ensure_dirs(self) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.config_dir, 0o700)
        except OSError:
            pass
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.trials_dir.mkdir(parents=True, exist_ok=True)

    def load(self) -> None:
        with self._lock:
            self.ensure_dirs()
            if self.settings_path.exists():
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                self._settings = _deep_merge(DEFAULT_SETTINGS, raw)
            else:
                self._settings = copy.deepcopy(DEFAULT_SETTINGS)
                _atomic_write_json(self.settings_path, self._settings, 0o600)

            if self.secrets_path.exists():
                with open(self.secrets_path, "r", encoding="utf-8") as f:
                    raw_sec = json.load(f)
                self._secrets = _deep_merge(DEFAULT_SECRETS, raw_sec)
                chmod_600(str(self.secrets_path))
            else:
                self._secrets = copy.deepcopy(DEFAULT_SECRETS)

            self._bootstrap_auth()

    def _bootstrap_auth(self) -> None:
        changed = False
        auth = self._secrets.setdefault("auth", {})
        if not auth.get("username"):
            auth["username"] = "admin"
            changed = True
        if not auth.get("session_secret"):
            auth["session_secret"] = secrets.token_hex(32)
            changed = True
        if not auth.get("api_key"):
            env_key = os.environ.get("AUDIOHUB_API_KEY", "").strip()
            auth["api_key"] = env_key or secrets.token_hex(24)
            changed = True
        if not auth.get("password_hash"):
            env_pw = os.environ.get("AUDIOHUB_ADMIN_PASSWORD", "").strip()
            if env_pw:
                auth["password_hash"] = hash_password(env_pw)
                auth["initialized_by_user"] = True
                changed = True
        elif "initialized_by_user" not in auth:
            auth["initialized_by_user"] = True
            changed = True
        if changed or not self.secrets_path.exists():
            _atomic_write_json(self.secrets_path, self._secrets, 0o600)

    def needs_auth_setup(self) -> bool:
        with self._lock:
            auth = self._secrets.get("auth") or {}
            return not bool(auth.get("password_hash"))

    def get_settings(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._settings)

    def get_secrets(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._secrets)

    def update_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            # Clamp global concurrency <= 3 (PRD §15)
            merged = _deep_merge(self._settings, patch)
            conc = int(merged.get("global_max_concurrency") or 2)
            merged["global_max_concurrency"] = max(1, min(3, conc))
            merged["allow_same_source_concurrency"] = bool(merged.get("allow_same_source_concurrency", False))
            merged["auto_clean_names"] = bool(merged.get("auto_clean_names", True))
            merged["write_book_metadata"] = bool(merged.get("write_book_metadata", True))
            merged["embed_audio_metadata"] = bool(merged.get("embed_audio_metadata", True))
            self._settings = merged
            _atomic_write_json(self.settings_path, self._settings, 0o600)
            return copy.deepcopy(self._settings)

    def update_secrets(self, patch: Dict[str, Any]) -> None:
        with self._lock:
            self._secrets = _deep_merge(self._secrets, patch)
            _atomic_write_json(self.secrets_path, self._secrets, 0o600)

    def set_secret_value(self, section: str, key: str, value: Any) -> None:
        with self._lock:
            self._secrets.setdefault(section, {})[key] = value
            _atomic_write_json(self.secrets_path, self._secrets, 0o600)

    def get_redacted_view(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "settings": redact_dict(self._settings),
                "secrets": redact_dict(self._secrets),
            }

    def collect_secret_values(self) -> List[str]:
        """Collect non-empty secret strings for log redaction."""
        vals: List[str] = []

        def _walk(obj: Any) -> None:
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if k == "password_hash":
                        continue
                    _walk(v)
            elif isinstance(obj, str) and len(obj) >= 6:
                vals.append(obj)

        with self._lock:
            _walk(self._secrets)
        return vals

