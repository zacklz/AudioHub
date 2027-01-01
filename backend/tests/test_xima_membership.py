from unittest.mock import Mock

import pytest

from app.adapters.base import TrackPermissionDenied
from app.adapters.xima import XimalayaAdapter


@pytest.mark.parametrize("profile,expected", [
    ({"isVip": False, "vipLevel": 0}, False),
    ({"isVip": False, "vipType": 1}, False),
    ({"isVip": True}, True),
    ({"nickname": "demo", "uid": 42}, None),
    ({"isVip": "0", "isSvip": "0"}, False),
])
def test_free_trailer_does_not_override_profile(tmp_env, monkeypatch, profile, expected):
    cfg, db, *_ = tmp_env
    adapter = XimalayaAdapter(cfg)
    monkeypatch.setattr(adapter, "_get_cookie", lambda: "test-only")
    monkeypatch.setattr("app.adapters.xima.legacy.http_get_json", lambda *a, **kw: {"ret": 200, "data": profile})
    monkeypatch.setattr(adapter, "_fetch_base_info", lambda _: {
        "ret": 0, "trackInfo": {"isFree": True, "isPaid": True, "isAuthorized": True, "playUrlList": [{}]}
    })
    monkeypatch.setattr(adapter, "track_url", Mock(side_effect=AssertionError("No playback during health checks")))
    h = adapter.account_status()
    assert h.status == "ok" and h.extra["is_vip"] is expected
    assert h.extra["membership_source"] == "profile"
    adapter.track_url.assert_not_called()
    db.set_account_health("xima", h.status, h.message, extra=h.extra)
    assert db.get_all_account_health()["xima"]["extra"]["is_vip"] is expected


def test_old_inferred_membership_is_unverified_only_for_xima(tmp_env):
    _, db, *_ = tmp_env
    for source in ("xima", "qqvip"):
        db.set_account_health(source, "ok", extra={"is_vip": True, "vip_type": "VIP"})
    data = db.get_all_account_health()
    assert data["xima"]["extra"]["is_vip"] is None
    assert data["qqvip"]["extra"]["is_vip"] is True


@pytest.mark.parametrize("urls", [[], [{"type": "preview", "url": "unused"}]])
def test_paid_denial_even_with_preview_url(tmp_env, monkeypatch, urls):
    adapter = XimalayaAdapter(tmp_env[0])
    monkeypatch.setattr(adapter, "_fetch_base_info", lambda *a, **kw: {
        "ret": 0, "trackInfo": {"isPaid": True, "isAuthorized": False, "playUrlList": urls}
    })
    with pytest.raises(TrackPermissionDenied):
        adapter.track_url("123")
