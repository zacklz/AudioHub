from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from app.config import AppConfig
from app.db.repo import Database
from app.engine.naming import clean_book_title
from app.security import redact_dict

logger = logging.getLogger("audiohub.events")

_SOURCE_LABELS = {
    "xima": "喜马拉雅",
    "qqvip": "QQ音乐",
    "kw": "酷我音乐",
}

_REASON_LABELS = {
    "max_per_run": "阶段自动休息（本轮已下满上限，保护账号防风控）",
    "daily_quota": "今日下载配额已满（保护账号，次日自动继续）",
    "risk_cooldown": "触发平台限流风控，已暂停冷却",
    "chapter_permission": "当前账号未获章节播放授权，请核对后手动继续",
    "auth_expired": "账号登录态失效，请重新扫码或更新凭据",
    "user": "手动暂停",
    "shutdown": "服务重启暂停（重启后自动恢复）",
}


def _humanize_message(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if "ret=1001" in s or "系统繁忙" in s:
        return "提示：平台返回限流繁忙信号，建议稍后再试或恢复逐本顺序下载。"
    if "403" in s or "429" in s or "限流" in s or "风控" in s:
        return f"提示：平台限制访问（{s[:80]}）"
    return s


def _format_event_text(event_type: str, payload: Dict[str, Any]) -> Tuple[str, str]:
    """Return (title, body_text) suitable for WeCom text or single news card (no multi-card)."""
    titles = {
        "task.completed": "下载任务完成",
        "task.partial": "下载任务部分完成",
        "task.failed": "下载任务失败",
        "task.paused": "下载任务已暂停",
        "account.expired": "账号登录态失效",
        "account.unhealthy": "账号状态异常",
        "account.recovered": "账号状态已恢复",
        "subscription.new_episodes": "连载发现新集",
        "pt.completed": "PT 下载完成",
        "disk.low_space": "磁盘空间不足",
        "system.warning": "系统告警",
        "system.test": "Audio Hub 测试通知",
    }
    title = titles.get(event_type, f"Audio Hub 事件：{event_type}")
    lines = [f"【Audio Hub】{title}"]
    if payload.get("title"):
        short_book = clean_book_title(str(payload["title"]))
        lines.append(f"书目：《{short_book}》")
    if payload.get("source"):
        src_code = str(payload["source"])
        lines.append(f"平台：{_SOURCE_LABELS.get(src_code, src_code)}")
    if "done" in payload and "total" in payload:
        lines.append(f"进度：{payload['done']} / {payload['total']} 集")
    if payload.get("reason"):
        rc = str(payload["reason"])
        lines.append(f"原因：{_REASON_LABELS.get(rc, rc)}")
    if payload.get("next_resume_at"):
        lines.append(f"下次继续：{payload['next_resume_at']}（自动继续，无需操作）")
    if payload.get("message"):
        hm = _humanize_message(str(payload["message"]))
        if hm:
            lines.append(hm)
    if payload.get("warning"):
        lines.append(str(payload["warning"]))
    if payload.get("missing_count"):
        lines.append(f"仍缺：{payload['missing_count']} 集")
    return title, "\n".join(lines)


class NotificationDispatcher:
    """Self-contained notification dispatcher: WeCom App (MP-style) + WeCom Bot + Generic Webhook."""

    def __init__(
        self,
        config: AppConfig,
        db: Database,
        clock: Callable[[], float] = time.time,
        sleep_fn: Callable[[float], None] = time.sleep,
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        self.config = config
        self.db = db
        self._clock = clock
        self._sleep = sleep_fn
        self._http_client = http_client
        self._wecom_token: str = ""
        self._wecom_token_exp: float = 0.0

    def _client(self) -> httpx.Client:
        return self._http_client or httpx.Client(timeout=15.0)

    def _close_if_temp(self, client: httpx.Client) -> None:
        if self._http_client is None:
            client.close()

    def _get_wecom_access_token(
        self,
        client: httpx.Client,
        proxy_url: str,
        corpid: str,
        corpsecret: str,
        force_refresh: bool = False,
    ) -> str:
        now = self._clock()
        if not force_refresh and self._wecom_token and now < self._wecom_token_exp:
            return self._wecom_token
        url = f"{proxy_url.rstrip('/')}/cgi-bin/gettoken"
        resp = client.get(url, params={"corpid": corpid, "corpsecret": corpsecret})
        resp.raise_for_status()
        data = resp.json()
        if data.get("errcode", 0) != 0 or not data.get("access_token"):
            raise RuntimeError(f"企微获取 token 失败 errcode={data.get('errcode')} errmsg={data.get('errmsg')}")
        self._wecom_token = str(data["access_token"])
        expires_in = int(data.get("expires_in") or 7200)
        self._wecom_token_exp = now + max(60, expires_in - 300)
        return self._wecom_token

    def send_wecom_app(
        self,
        title: str,
        text: str,
        *,
        cover_url: str = "",
        detail_url: str = "",
    ) -> Tuple[bool, str]:
        cfg = (self.config.get_settings().get("notifications") or {}).get("wecom_app") or {}
        sec = (self.config.get_secrets().get("notifications") or {}).get("wecom_app") or {}
        corpid = str(cfg.get("corpid") or "").strip()
        agentid = str(cfg.get("agentid") or "").strip()
        corpsecret = str(sec.get("corpsecret") or "").strip()
        touser = str(cfg.get("touser") or "@all").strip()
        proxy_url = str(cfg.get("proxy_url") or "https://qyapi.weixin.qq.com").strip().rstrip("/")
        msg_type = str(cfg.get("msg_type") or "text").strip()
        if not (corpid and agentid and corpsecret):
            return False, "企微自建应用配置不完整（缺少 corpid/agentid/corpsecret）"

        client = self._client()
        try:
            for token_attempt in range(2):
                token = self._get_wecom_access_token(
                    client, proxy_url, corpid, corpsecret, force_refresh=(token_attempt > 0)
                )
                body: Dict[str, Any] = {"touser": touser, "agentid": int(agentid)}
                if msg_type == "news" and cover_url:
                    # Single article card only (never multi-card, per WeChat client compatibility)
                    body["msgtype"] = "news"
                    body["news"] = {
                        "articles": [
                            {
                                "title": title,
                                "description": text,
                                "url": detail_url or proxy_url,
                                "picurl": cover_url,
                            }
                        ]
                    }
                else:
                    body["msgtype"] = "text"
                    body["text"] = {"content": text}

                send_url = f"{proxy_url}/cgi-bin/message/send"
                resp = client.post(send_url, params={"access_token": token}, json=body)
                resp.raise_for_status()
                res = resp.json()
                errcode = res.get("errcode", -1)
                if errcode == 0:
                    return True, "ok"
                if errcode in (40014, 42001) and token_attempt == 0:
                    # Token expired/invalid on server side: clear cache and retry once
                    self._wecom_token = ""
                    self._wecom_token_exp = 0.0
                    continue
                return False, f"企微发送被拒 errcode={errcode} errmsg={res.get('errmsg')}"
            return False, "企微发送失败（token 重试耗尽）"
        except Exception as ex:
            return False, f"企微发送异常：{ex}"
        finally:
            self._close_if_temp(client)

    def send_wecom_bot(self, text: str) -> Tuple[bool, str]:
        sec = (self.config.get_secrets().get("notifications") or {}).get("wecom_bot") or {}
        url = str(sec.get("webhook_url") or "").strip()
        if not url:
            return False, "企微群机器人 webhook_url 未配置"
        client = self._client()
        try:
            resp = client.post(url, json={"msgtype": "text", "text": {"content": text}})
            resp.raise_for_status()
            res = resp.json()
            if res.get("errcode", -1) == 0:
                return True, "ok"
            return False, f"企微群机器人拒收 errcode={res.get('errcode')} errmsg={res.get('errmsg')}"
        except Exception as ex:
            return False, f"企微群机器人异常：{ex}"
        finally:
            self._close_if_temp(client)

    def send_generic_webhook(self, event_type: str, payload: Dict[str, Any]) -> Tuple[bool, str]:
        cfg = (self.config.get_settings().get("notifications") or {}).get("generic_webhook") or {}
        sec = (self.config.get_secrets().get("notifications") or {}).get("generic_webhook") or {}
        url = str(cfg.get("url") or "").strip()
        secret = str(sec.get("secret") or "").strip()
        if not url:
            return False, "通用 Webhook URL 未配置"
        envelope = {
            "event": event_type,
            "timestamp": int(self._clock()),
            "data": redact_dict(payload),
        }
        raw = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if secret:
            sig = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
            headers["X-AudioHub-Signature"] = f"sha256={sig}"
        client = self._client()
        try:
            resp = client.post(url, content=raw, headers=headers)
            if not (200 <= resp.status_code < 300):
                return False, f"Webhook HTTP {resp.status_code}"
            try:
                body = resp.json()
                if isinstance(body, dict) and body.get("ok") is False:
                    return False, f"Webhook 返回 ok=false: {body}"
            except ValueError:
                pass
            return True, "ok"
        except Exception as ex:
            return False, f"Webhook 异常：{ex}"
        finally:
            self._close_if_temp(client)

    def dispatch_channels(
        self,
        event_type: str,
        payload: Dict[str, Any],
        *,
        max_retries: int = 3,
    ) -> Tuple[str, Optional[str]]:
        safe_payload = redact_dict(payload)
        ncfg = self.config.get_settings().get("notifications") or {}
        channels: List[Tuple[str, Callable[[], Tuple[bool, str]]]] = []
        title, text = _format_event_text(event_type, safe_payload)

        if (ncfg.get("wecom_app") or {}).get("enabled"):
            channels.append(
                (
                    "wecom_app",
                    lambda: self.send_wecom_app(
                        title,
                        text,
                        cover_url=str(safe_payload.get("cover_url") or ""),
                    ),
                )
            )
        if (ncfg.get("wecom_bot") or {}).get("enabled"):
            channels.append(("wecom_bot", lambda: self.send_wecom_bot(text)))
        if (ncfg.get("generic_webhook") or {}).get("enabled"):
            channels.append(("generic_webhook", lambda: self.send_generic_webhook(event_type, safe_payload)))

        if not channels:
            return "skipped", None

        errors: List[str] = []
        any_ok = False
        for name, fn in channels:
            ok = False
            last_err = ""
            for attempt in range(max_retries):
                ok, last_err = fn()
                if ok:
                    any_ok = True
                    break
                if attempt + 1 < max_retries:
                    self._sleep(float(2 ** attempt))
            if not ok:
                errors.append(f"{name}: {last_err}")

        if any_ok and not errors:
            return "sent", None
        if any_ok and errors:
            return "sent", "; ".join(errors)
        return "failed", "; ".join(errors)

    def emit_event(
        self,
        event_type: str,
        payload: Dict[str, Any],
        *,
        task_id: Optional[str] = None,
        severity: str = "info",
    ) -> Dict[str, Any]:
        safe_payload = redact_dict(payload)
        eid = self.db.add_event(
            event_type,
            safe_payload,
            task_id=task_id,
            severity=severity,
            notify_status="pending",
        )
        status, err = self.dispatch_channels(event_type, safe_payload)
        self.db.update_event_notify(eid, status, err)
        if err:
            logger.warning("[event:%s] severity=%s notify=%s err=%s", event_type, severity, status, err)
        else:
            logger.info("[event:%s] severity=%s notify=%s", event_type, severity, status)
        return {"event_id": eid, "notify_status": status, "notify_error": err}
