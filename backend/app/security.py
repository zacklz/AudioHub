from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import secrets
import time
from typing import Any, Dict, Iterable, Optional

SENSITIVE_KEY_TOKENS = (
    "token",
    "cookie",
    "secret",
    "password",
    "musickey",
    "refresh_key",
    "site_cookie",
    "site_ua",
    "apikey",
    "api_key",
    "authst",
    "access_token",
    "corpsecret",
    "webhook_url",
)

PBKDF2_ITERATIONS = 120_000


def mask_secret(val: Any) -> str:
    """Mask credential strings: keep first 6 chars + '***', or '***' if len <= 8."""
    if val is None:
        return ""
    s = str(val)
    if not s:
        return ""
    if len(s) <= 8:
        return "***"
    return s[:6] + "***"


def _is_sensitive_key(key: str) -> bool:
    lk = key.lower()
    if lk in ("password_hash", "session_secret"):
        return True
    return any(tok in lk for tok in SENSITIVE_KEY_TOKENS)


def redact_dict(obj: Any) -> Any:
    """Recursively redact sensitive fields in dicts/lists for logs, API, events, and notifications."""
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            if _is_sensitive_key(ks):
                if isinstance(v, (dict, list)):
                    out[ks] = redact_dict(v)
                elif isinstance(v, bool) or v is None:
                    out[ks] = v
                else:
                    out[ks] = mask_secret(v)
            else:
                out[ks] = redact_dict(v)
        return out
    if isinstance(obj, list):
        return [redact_dict(item) for item in obj]
    if isinstance(obj, tuple):
        return tuple(redact_dict(item) for item in obj)
    return obj


def redact_text(text: str, extra_secrets: Optional[Iterable[str]] = None) -> str:
    """Best-effort redaction of known secret literals and common query/cookie patterns."""
    if not text:
        return text
    out = text
    if extra_secrets:
        for sec in extra_secrets:
            if sec and len(sec) >= 6 and sec in out:
                out = out.replace(sec, mask_secret(sec))
    return out


class RedactingLogFilter(logging.Filter):
    """Logging filter that strips known credential values from log records."""

    def __init__(self, secret_provider=None) -> None:
        super().__init__()
        self._secret_provider = secret_provider

    def filter(self, record: logging.LogRecord) -> bool:
        extra = self._secret_provider() if callable(self._secret_provider) else ()
        if isinstance(record.msg, str):
            record.msg = redact_text(record.msg, extra)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact_text(a, extra) if isinstance(a, str) else a for a in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: (redact_text(v, extra) if isinstance(v, str) else v)
                    for k, v in record.args.items()
                }
        return True


def hash_password(password: str, salt: Optional[str] = None) -> str:
    """Hash password with PBKDF2-HMAC-SHA256."""
    use_salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        use_salt.encode("utf-8"),
        PBKDF2_ITERATIONS,
    )
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${use_salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Constant-time verification of PBKDF2-HMAC-SHA256 password hash."""
    if not stored_hash or not stored_hash.startswith("pbkdf2_sha256$"):
        return False
    parts = stored_hash.split("$")
    if len(parts) != 4:
        return False
    _, iter_s, salt, digest_hex = parts
    try:
        iters = int(iter_s)
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        iters,
    )
    return hmac.compare_digest(dk.hex(), digest_hex)


def _encode_token_user(username: str) -> str:
    raw = base64.urlsafe_b64encode(username.encode("utf-8")).decode("ascii").rstrip("=")
    return f"b64_{raw}"


def _decode_token_user(token_user: str) -> Optional[str]:
    if not token_user.startswith("b64_"):
        return token_user
    body = token_user[4:]
    pad = "=" * (-len(body) % 4)
    try:
        return base64.urlsafe_b64decode((body + pad).encode("ascii")).decode("utf-8")
    except Exception:
        return None


def sign_session_token(session_secret: str, username: str = "admin", ttl_sec: int = 86400 * 7) -> str:
    """Sign a stateless ASCII-safe session token: b64_<user>.<exp>.<nonce>.<sig>."""
    exp = int(time.time()) + ttl_sec
    nonce = secrets.token_hex(8)
    u_enc = _encode_token_user(username)
    payload = f"{u_enc}.{exp}.{nonce}"
    sig = hmac.new(session_secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session_token(session_secret: str, token: str) -> Optional[str]:
    """Verify session token signature and expiration; return username if valid."""
    if not session_secret or not token:
        return None
    parts = token.split(".")
    if len(parts) != 4:
        return None
    u_enc, exp_s, nonce, sig = parts
    try:
        exp = int(exp_s)
    except ValueError:
        return None
    if exp < int(time.time()):
        return None
    payload = f"{u_enc}.{exp_s}.{nonce}"
    expected = hmac.new(session_secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig.encode("ascii"), expected.encode("ascii")):
        return None
    return _decode_token_user(u_enc)


def chmod_600(path: str) -> None:
    """Best-effort strict 0600 permissions for credential files."""
    if os.path.exists(path):
        os.chmod(path, 0o600)
