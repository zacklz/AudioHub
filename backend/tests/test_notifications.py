from __future__ import annotations

import json
from typing import List

import httpx

from app.notifications.dispatcher import NotificationDispatcher
from app.security import mask_secret


def test_wecom_app_token_cache_and_retry_on_42001(tmp_env):
    cfg, db, _, _ = tmp_env
    cfg.update_settings(
        {
            "notifications": {
                "wecom_app": {
                    "enabled": True,
                    "corpid": "ww_test_corp",
                    "agentid": "1000006",
                    "touser": "@all",
                    "proxy_url": "https://wecom.example",
                    "msg_type": "text",
                }
            }
        }
    )
    cfg.update_secrets({"notifications": {"wecom_app": {"corpsecret": "super_secret_corp_key_999"}}})

    calls: List[str] = []
    send_count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/cgi-bin/gettoken":
            tok = f"tok_{len([c for c in calls if 'gettoken' in c])}"
            return httpx.Response(200, json={"errcode": 0, "access_token": tok, "expires_in": 7200})
        if request.url.path == "/cgi-bin/message/send":
            send_count["n"] += 1
            if send_count["n"] == 1:
                return httpx.Response(200, json={"errcode": 42001, "errmsg": "access_token expired"})
            return httpx.Response(200, json={"errcode": 0, "errmsg": "ok"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as client:
        disp = NotificationDispatcher(cfg, db, http_client=client, sleep_fn=lambda s: None)
        res = disp.emit_event(
            "task.completed",
            {"title": "灵境行者", "source": "qqvip", "done": 10, "total": 10, "token": "1234567890abcdef"},
        )
        assert res["notify_status"] == "sent"
        assert send_count["n"] == 2
        assert calls.count("GET /cgi-bin/gettoken") == 2

        # Next call reuses cached token without hitting gettoken
        res2 = disp.emit_event("task.completed", {"title": "青山", "source": "qqvip", "done": 5, "total": 5})
        assert res2["notify_status"] == "sent"
        assert calls.count("GET /cgi-bin/gettoken") == 2

    # Ensure stored event payload is redacted
    ev = db.list_events(limit=5)[-1]
    assert "1234567890abcdef" not in json.dumps(ev)
    assert ev["payload"]["token"] == mask_secret("1234567890abcdef")


def test_wecom_app_reports_failure_on_nonzero_errcode(tmp_env):
    cfg, db, _, _ = tmp_env
    cfg.update_settings(
        {
            "notifications": {
                "wecom_app": {
                    "enabled": True,
                    "corpid": "ww_test",
                    "agentid": "1",
                    "proxy_url": "https://wecom.example",
                }
            }
        }
    )
    cfg.update_secrets({"notifications": {"wecom_app": {"corpsecret": "sec_123456789"}}})

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cgi-bin/gettoken":
            return httpx.Response(200, json={"errcode": 0, "access_token": "tok_ok", "expires_in": 7200})
        return httpx.Response(200, json={"errcode": 60020, "errmsg": "not allow to access from your ip"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        disp = NotificationDispatcher(cfg, db, http_client=client, sleep_fn=lambda s: None)
        res = disp.emit_event("task.failed", {"title": "测试", "message": "失败"})
        assert res["notify_status"] == "failed"
        assert "60020" in (res["notify_error"] or "")
