from __future__ import annotations

import base64
import html
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.adapters.base import (
    AccountHealth,
    AlbumSummary,
    LoginExpired,
    ProbeResult,
    RiskSignalError,
    SourceAdapter,
    TrackDownloadInfo,
    TrackInfo,
)
from app.adapters.legacy_audioget import audioget as legacy
from app.config import AppConfig

# Verified VIP test track from audioget.py (凡人修仙传 VIP track)
XIMA_VIP_TEST_TRACK_ID = "891798236"
QR_TTL_SECONDS = 300
UA_XIMA_MOBILE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)


class XimalayaAdapter(SourceAdapter):
    name = "xima"
    display_name = "喜马拉雅"
    capabilities = {
        "supports_music": False,
        "supports_qr_login": True,
        "supports_probe": True,
        "requires_auth_for_download": True,
    }

    def __init__(
        self,
        config: AppConfig,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self._clock = clock
        with open(legacy.DEVICE_INFO_PATH, "r", encoding="utf-8") as f:
            self.device_info = json.load(f)
        self._qr_lock = threading.Lock()
        self._qr_sessions: Dict[str, Dict[str, Any]] = {}
        self._free_lock = threading.Lock()
        self._free_cache: Dict[str, Tuple[float, TrackDownloadInfo]] = {}
        self._last_user_extra: Dict[str, Any] = {}

    def _get_cookie(self) -> str:
        return str((self.config.get_secrets().get("ximalaya") or {}).get("cookie") or "").strip()

    @staticmethod
    def _anon_headers(referer: str = "https://www.ximalaya.com/") -> Dict[str, str]:
        """Strict anonymous headers: NEVER attach 1&_token for search/metadata/episodes (PRD §5.3)."""
        return {
            "User-Agent": legacy.UA_XIMA,
            "Accept": "application/json, text/plain, */*",
            "Referer": referer,
        }

    def _auth_headers(self, referer: str = "https://www.ximalaya.com/") -> Dict[str, str]:
        h = self._anon_headers(referer)
        cookie = self._get_cookie()
        if cookie:
            token = cookie if cookie.startswith("1&_token=") else f"1&_token={cookie}"
            h["Cookie"] = token
        return h

    def search(self, keyword: str, page: int = 1) -> List[AlbumSummary]:
        try:
            url = (
                "https://www.ximalaya.com/revision/search?core=album&kw="
                + urllib.parse.quote(keyword)
                + f"&page={int(page)}&spellchecker=true&rows=20"
                "&condition=relation&device=web"
            )
            body = legacy.http_get_json(url, self._anon_headers())
            docs = (((body.get("data") or {}).get("result") or {}).get("response") or {}).get("docs") or []
            out: List[AlbumSummary] = []
            for d in docs[:20]:
                cover = str(d.get("cover_path") or "")
                if cover.startswith("//"):
                    cover = "https:" + cover
                created = d.get("created_at")
                pub = ""
                if created:
                    try:
                        # created_at may be ms timestamp or ISO string
                        if isinstance(created, (int, float)) and created > 10_000_000_000:
                            pub = time.strftime("%Y-%m-%d", time.localtime(created / 1000))
                        elif isinstance(created, (int, float)):
                            pub = time.strftime("%Y-%m-%d", time.localtime(created))
                        else:
                            pub = str(created)[:10]
                    except Exception:
                        pub = ""
                score_raw = d.get("score")
                score = float(score_raw) if score_raw not in (None, "", 0, "0") else None
                play_raw = d.get("play")
                play_count = int(play_raw) if play_raw not in (None, "") else None
                cmt_raw = d.get("count_comment")
                comment_count = int(cmt_raw) if cmt_raw not in (None, "") else None
                tracks_raw = d.get("tracks")
                ep_count = int(tracks_raw) if tracks_raw not in (None, "") else None
                out.append(
                    AlbumSummary(
                        id=str(d.get("id") or ""),
                        source=self.name,
                        title=str(d.get("title") or ""),
                        narrator=str(d.get("nickname") or ""),
                        episode_count=ep_count,
                        publish_date=pub,
                        play_count=play_count,
                        score=score,
                        comment_count=comment_count,
                        cover_url=cover,
                        intro=str(d.get("intro") or "")[:160],
                        raw_extra={"via": "direct"},
                    )
                )
            return out
        except Exception:
            # Fallback to relay (still anonymous)
            relay_url = (
                f"{legacy.RELAY_XIMA}?action=search&key=x&machine_id=x&name="
                + urllib.parse.quote(keyword)
                + f"&page={int(page)}"
            )
            body = legacy.http_get_json(relay_url, {"User-Agent": legacy.UA_XIMA})
            out = []
            for d in (body.get("data") or [])[:20]:
                out.append(
                    AlbumSummary(
                        id=str(d.get("albumId") or ""),
                        source=self.name,
                        title=str(d.get("title") or ""),
                        narrator=str(d.get("Nickname") or ""),
                        intro=str(d.get("intro") or "")[:160],
                        raw_extra={"via": "relay"},
                    )
                )
            return out

    @staticmethod
    def _clean_html_intro(raw_html: str) -> str:
        if not raw_html:
            return ""
        text = re.sub(r"<\s*br\s*/?>", "\n", raw_html, flags=re.IGNORECASE)
        text = re.sub(r"</\s*(p|div|li|h[1-6])\s*>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"<[^>]+>", "", text)
        text = html.unescape(text)
        lines = [ln.strip() for ln in text.splitlines()]
        # Collapse consecutive empty lines
        out_lines: List[str] = []
        for ln in lines:
            if not ln:
                if out_lines and out_lines[-1] != "":
                    out_lines.append("")
            else:
                out_lines.append(ln)
        return "\n".join(out_lines).strip()

    def album_detail_anonymous(self, album_id: str) -> Dict[str, Any]:
        """Fetch album metadata anonymously (mainInfo.richIntro, cover, createDate, isFinished)."""
        url = f"https://www.ximalaya.com/revision/album?albumId={album_id}"
        body = legacy.http_get_json(url, self._anon_headers(f"https://www.ximalaya.com/album/{album_id}"))
        data = body.get("data") or {}
        main = data.get("mainInfo") or {}
        tracks_info = data.get("tracksInfo") or {}
        cover = str(main.get("cover") or "")
        if cover.startswith("//"):
            cover = "https:" + cover
        rich_raw = str(main.get("richIntro") or main.get("detailRichIntro") or "")
        short_raw = str(main.get("shortIntro") or "")
        intro_text = self._clean_html_intro(rich_raw) or self._clean_html_intro(short_raw)
        is_fin = main.get("isFinished")
        tags = [str(t.get("name") or "") for t in (main.get("crumbs", {}).get("categoryTitle") and [] or []) if t]
        cat_title = str((main.get("crumbs") or {}).get("categoryTitle") or "")
        if cat_title:
            tags.append(cat_title)
        return {
            "source": self.name,
            "album_id": str(album_id),
            "title": str(main.get("albumTitle") or main.get("albumName") or ""),
            "narrator": str(main.get("anchorName") or main.get("produceTeam") or ""),
            "cover_url": cover,
            "intro": intro_text,
            "rich_intro": rich_raw,
            "publish_date": str(main.get("createDate") or "")[:10],
            "create_date": str(main.get("createDate") or ""),
            "is_finished": is_fin == 2,
            "episode_count": int(tracks_info.get("trackTotalCount") or main.get("trackCount") or 0) or None,
            "play_count": int(main.get("playCount") or 0) or None,
            "subscribe_count": main.get("subscribeCount"),
            "produce_team": main.get("produceTeam") or "",
            "tags": tags,
        }

    def album_detail(self, album_id: str) -> Dict[str, Any]:
        return self.album_detail_anonymous(album_id)

    def episodes(self, album_id: str) -> Tuple[str, List[TrackInfo]]:
        """Fetch full episode list ANONYMOUSLY (does not consume member rate-limit quota)."""
        out: List[TrackInfo] = []
        page = 1
        referer = f"https://www.ximalaya.com/album/{album_id}"
        while True:
            body = legacy.http_get_json(
                f"https://www.ximalaya.com/revision/album/getTracksList?"
                f"albumId={album_id}&pageNum={page}&pageSize=30",
                self._anon_headers(referer),
            )
            if body.get("ret") != 200:
                raise RuntimeError(f"getTracksList ret={body.get('ret')} {body.get('msg')}")
            data = body.get("data") or {}
            tracks = data.get("tracks") or []
            if not tracks:
                break
            for t in tracks:
                dur = t.get("duration")
                out.append(
                    TrackInfo(
                        id=str(t.get("trackId") or t.get("id")),
                        index=int(t.get("index") or (len(out) + 1)),
                        title=str(t.get("title") or ""),
                        is_paid=bool(t.get("isPaid")),
                        duration_sec=float(dur) if dur not in (None, "") else None,
                    )
                )
            total = int(data.get("trackTotalCount") or 0)
            if (total and len(out) >= total) or len(tracks) < 30:
                break
            page += 1
            time.sleep(0.25)

        album_title = ""
        try:
            detail = self.album_detail_anonymous(album_id)
            album_title = detail.get("title") or ""
        except Exception:
            album_title = ""
        return album_title, out

    @staticmethod
    def _format_ts_date(raw: Any) -> str:
        if raw in (None, "", 0, "0"):
            return ""
        if isinstance(raw, (int, float)):
            ts = float(raw)
        else:
            text = str(raw).strip()
            if not text:
                return ""
            if re.match(r"^\d{4}-\d{2}-\d{2}", text):
                return text[:10]
            try:
                ts = float(text)
            except ValueError:
                return ""
        if ts <= 0:
            return ""
        if ts > 1e11:
            ts = ts / 1000.0
        try:
            sh_tz = timezone(timedelta(hours=8))
            return datetime.fromtimestamp(ts, tz=sh_tz).strftime("%Y-%m-%d")
        except (OSError, OverflowError, ValueError):
            return ""

    @classmethod
    def _parse_user_vip_info(cls, data: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(data, dict):
            return {}
        nickname = str(data.get("nickname") or data.get("nickName") or "").strip()
        uid = str(data.get("uid") or "").strip()
        raw_svip = bool(data.get("isSvip") or data.get("isMasterVip") or data.get("svip"))
        raw_vip = data.get("isVip")
        if raw_vip is None and "isPaidVip" in data:
            raw_vip = data.get("isPaidVip")
        raw_type = data.get("vipType") or data.get("vipTypeName") or data.get("vipName") or ""
        raw_level = data.get("vipLevel") or data.get("level")
        vip_level = int(raw_level) if str(raw_level or "").isdigit() and int(raw_level) > 0 else None
        expire_raw = (
            data.get("svipExpireTime")
            or data.get("vipExpireTime")
            or data.get("vipEndTime")
            or data.get("expireTime")
        )
        vip_expire_at = cls._format_ts_date(expire_raw)

        is_vip: Optional[bool] = None
        vip_type = ""
        type_str = str(raw_type).strip()
        type_low = type_str.lower()

        if raw_svip or type_low in ("svip", "2") or "svip" in type_low or "大师" in type_str:
            is_vip = True
            vip_type = type_str if (type_str and not type_str.isdigit() and len(type_str) > 1) else "喜马 SVIP"
        elif raw_vip is True or raw_vip == 1 or (isinstance(raw_type, int) and raw_type > 0):
            is_vip = True
            vip_type = type_str if (type_str and not type_str.isdigit() and len(type_str) > 1) else "喜马 VIP"
        elif raw_vip is False or raw_vip == 0 or nickname or uid:
            is_vip = False
            vip_type = "普通用户"

        return {
            "nickname": nickname,
            "is_vip": is_vip,
            "vip_type": vip_type,
            "vip_level": vip_level,
            "vip_expire_at": vip_expire_at,
            "vip_tags": [],
        }

    def _is_cookie_alive(self) -> bool:
        """Check via /revision/main/getCurrentUser whether 1&_token is still valid and extract user/VIP info."""
        self._last_user_extra = {}
        if not self._get_cookie():
            return False
        try:
            body = legacy.http_get_json(
                "https://www.ximalaya.com/revision/main/getCurrentUser",
                self._auth_headers(),
                timeout=10,
            )
            if body.get("ret") == 401 or body.get("isNeedLogin") is True:
                return False
            if body.get("ret") in (0, 200):
                extra = self._parse_user_vip_info(body.get("data") or {})
                if extra.get("is_vip") and not extra.get("vip_expire_at"):
                    try:
                        info2 = legacy.http_get_json(
                            "https://www.ximalaya.com/revision/my/getCurrentUserInfo",
                            self._auth_headers(),
                            timeout=8,
                        )
                        if info2.get("ret") in (0, 200) and isinstance(info2.get("data"), dict):
                            extra2 = self._parse_user_vip_info(info2["data"])
                            if extra2.get("vip_expire_at"):
                                extra["vip_expire_at"] = extra2["vip_expire_at"]
                            if extra2.get("vip_type") and extra2.get("vip_type") != "普通用户":
                                extra["vip_type"] = extra2["vip_type"]
                            if extra2.get("vip_level") and not extra.get("vip_level"):
                                extra["vip_level"] = extra2["vip_level"]
                    except Exception:
                        pass
                self._last_user_extra = extra
                return True
            return False
        except Exception:
            # Conservative fallback: treat network error as transient rather than invalidating token
            return True

    def _fetch_base_info(
        self, track_id: str, *, use_auth: bool = True, mobile_ua: bool = False
    ) -> Dict[str, Any]:
        sign = legacy.xm_sign(self.device_info)
        ts = int(self._clock() * 1000)
        url = f"https://www.ximalaya.com/mobile-playpage/track/v3/baseInfo/{ts}"
        referer = f"https://www.ximalaya.com/sound/{track_id}"
        h = self._auth_headers(referer=referer) if use_auth else self._anon_headers(referer=referer)
        if mobile_ua:
            h["User-Agent"] = UA_XIMA_MOBILE
        h.update(
            {
                "Origin": "https://www.ximalaya.com",
                "xm-sign": sign,
                "Sec-Fetch-Dest": "empty",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Site": "same-origin",
            }
        )
        return legacy.http_get_json(
            url + f"?device=www2&trackId={track_id}&trackQualityLevel=1",
            h,
        )

    @staticmethod
    def _parse_revision_play_item(tr: Dict[str, Any]) -> Optional[TrackDownloadInfo]:
        if tr.get("isPaid") or tr.get("albumIsSample") or not tr.get("canPlay"):
            return None
        src = str(tr.get("src") or "").strip()
        if not src:
            return None
        if src.startswith("//"):
            src = "https:" + src
        media_type = "mp3" if ".mp3" in src.lower() else ("aac" if ".aac" in src.lower() else "m4a")
        dur = tr.get("duration")
        return TrackDownloadInfo(
            url=src,
            media_type=media_type,
            size=0,
            duration_sec=float(dur) if dur not in (None, "") else None,
        )

    def plan_free(self, track_ids: List[str]) -> int:
        """Prefetch playable URLs for free Ximalaya tracks in batches of 30 via anonymous revision/play/tracks."""
        now = self._clock()
        seen = set()
        todo: List[str] = []
        with self._free_lock:
            for tid in track_ids:
                sid = str(tid)
                if not sid or sid in seen:
                    continue
                seen.add(sid)
                cached = self._free_cache.get(sid)
                if cached and (now - cached[0]) < 1800:
                    continue
                todo.append(sid)
        loaded = 0
        for i in range(0, len(todo), 30):
            batch = todo[i : i + 30]
            try:
                body = legacy.http_get_json(
                    f"https://www.ximalaya.com/revision/play/tracks?trackIds={','.join(batch)}",
                    self._anon_headers(),
                )
            except Exception:
                continue
            if body.get("ret") not in (0, 200):
                continue
            tracks = (body.get("data") or {}).get("tracksForAudioPlay") or []
            ts = self._clock()
            with self._free_lock:
                for tr in tracks:
                    sid = str(tr.get("trackId") or "")
                    if not sid:
                        continue
                    info = self._parse_revision_play_item(tr)
                    if info is not None:
                        self._free_cache[sid] = (ts, info)
                        loaded += 1
        return loaded

    def _fetch_revision_play_track(self, track_id: str) -> Optional[TrackDownloadInfo]:
        try:
            body = legacy.http_get_json(
                f"https://www.ximalaya.com/revision/play/tracks?trackIds={track_id}",
                self._anon_headers(referer=f"https://www.ximalaya.com/sound/{track_id}"),
            )
        except Exception:
            return None
        if body.get("ret") not in (0, 200):
            return None
        tracks = (body.get("data") or {}).get("tracksForAudioPlay") or []
        if not tracks:
            return None
        tr = tracks[0]
        if str(tr.get("trackId") or "") != str(track_id):
            return None
        return self._parse_revision_play_item(tr)

    def track_url(self, track_id: str, force_refresh: bool = False) -> TrackDownloadInfo:
        tid = str(track_id)
        with self._free_lock:
            if force_refresh:
                self._free_cache.pop(tid, None)
            else:
                cached = self._free_cache.get(tid)
                if cached and (self._clock() - cached[0]) < 1800:
                    return cached[1]
        has_cookie = bool(self._get_cookie())
        body = self._fetch_base_info(track_id, use_auth=has_cookie, mobile_ua=not has_cookie)
        ret = body.get("ret")
        msg = str(body.get("msg") or "")
        if ret not in (0, 200):
            if ret == 1001:
                if not has_cookie or not self._is_cookie_alive():
                    raise LoginExpired("喜马拉雅登录态已过期或未登录（ret=1001）：请重新扫码登录")
                if track_id != XIMA_VIP_TEST_TRACK_ID:
                    anon_body = self._fetch_base_info(track_id, use_auth=False, mobile_ua=True)
                    anon_info = (anon_body.get("data") or {}).get("trackInfo") or anon_body.get("trackInfo") or {}
                    is_paid_unauth = bool(anon_info.get("isPaid")) and not bool(anon_info.get("isAuthorized"))
                    if (
                        anon_body.get("ret") in (0, 200)
                        and not is_paid_unauth
                        and (anon_info.get("playUrlList") or [])
                    ):
                        body = anon_body
                        ret = anon_body.get("ret")
                    else:
                        rev = self._fetch_revision_play_track(track_id)
                        if rev is not None:
                            return rev
                if ret not in (0, 200):
                    raise RiskSignalError(f"baseInfo ret={ret} msg={msg}")
            elif ret == 50 and not has_cookie:
                if track_id != XIMA_VIP_TEST_TRACK_ID:
                    rev = self._fetch_revision_play_track(track_id)
                    if rev is not None:
                        return rev
                raise LoginExpired("喜马拉雅付费曲目需登录后下载（ret=50）：请先扫码登录")
            elif ret in (3005,) or any(k in msg for k in ("系统繁忙", "频繁", "风控")):
                raise RiskSignalError(f"baseInfo ret={ret} msg={msg}")
            else:
                raise RuntimeError(f"baseInfo ret={ret} msg={msg}")
        info = (body.get("data") or {}).get("trackInfo") or body.get("trackInfo") or {}
        urls = []
        for it in info.get("playUrlList") or []:
            enc = it.get("url")
            if not enc:
                continue
            urls.append(
                {
                    "type": str(it.get("type") or ""),
                    "size": int(it.get("fileSize") or 0),
                    "url": legacy.decode_play_url(enc),
                }
            )
        lossy = [u for u in urls if u["type"] != "t3g"] or urls
        lossy.sort(key=lambda u: u["size"], reverse=True)
        if not lossy:
            raise RuntimeError("playUrlList 为空（可能无权限或已下架）")
        best = lossy[0]
        dur = info.get("duration")
        return TrackDownloadInfo(
            url=best["url"],
            media_type=best["type"] or "m4a",
            size=int(best["size"] or 0),
            duration_sec=float(dur) if dur not in (None, "") else None,
        )

    def probe(self, album_id: str, sample_n: int = 3) -> ProbeResult:
        """Probe middle/first/last episode anonymously metadata + auth track_url if logged in."""
        _, eps = self.episodes(album_id)
        if not eps:
            return ProbeResult(
                source=self.name,
                album_id=album_id,
                sample_count=0,
                ok_count=0,
                rate=0.0,
                verdict="专辑无可用曲目",
            )
        if not self._get_cookie():
            return ProbeResult(
                source=self.name,
                album_id=album_id,
                sample_count=0,
                ok_count=0,
                rate=0.0,
                verdict="喜马拉雅未登录，请先扫码后再探针测试付费集",
            )
        mid = eps[len(eps) // 2]
        samples = [mid]
        if sample_n >= 2 and len(eps) > 1:
            samples.insert(0, eps[0])
        if sample_n >= 3 and len(eps) > 2:
            samples.append(eps[-1])
        ok = 0
        details: List[Dict[str, Any]] = []
        for ep in samples[:sample_n]:
            try:
                info = self.track_url(ep.id)
                ok += 1
                details.append({"index": ep.index, "id": ep.id, "ok": True, "size": info.size, "type": info.media_type})
            except Exception as ex:
                details.append({"index": ep.index, "id": ep.id, "ok": False, "error": str(ex)})
        total = len(samples[:sample_n])
        rate = ok / total if total else 0.0
        verdict = "可取" if ok == total else ("部分可取，注意权限或风控" if ok > 0 else "不可取，请检查会员/登录态")
        return ProbeResult(
            source=self.name,
            album_id=album_id,
            sample_count=total,
            ok_count=ok,
            rate=round(rate, 4),
            verdict=verdict,
            details=details,
        )

    def account_status(self) -> AccountHealth:
        cookie = self._get_cookie()
        if not cookie:
            return AccountHealth(
                source=self.name,
                status="unconfigured",
                message="尚未扫码登录喜马拉雅（搜索可用，VIP/付费集下载需扫码）",
            )
        self._last_user_extra = {}
        if not self._is_cookie_alive():
            return AccountHealth(
                source=self.name,
                status="expired",
                message="喜马拉雅登录态已过期或未登录：请重新扫码登录",
            )
        extra = dict(self._last_user_extra)
        try:
            self.track_url(XIMA_VIP_TEST_TRACK_ID)
            if extra.get("is_vip") is not True:
                extra["is_vip"] = True
                if not extra.get("vip_type") or extra.get("vip_type") == "普通用户":
                    extra["vip_type"] = "喜马 VIP"
            return AccountHealth(source=self.name, status="ok", message="登录态有效", extra=extra)
        except LoginExpired as ex:
            return AccountHealth(source=self.name, status="expired", message=str(ex))
        except RiskSignalError as ex:
            return AccountHealth(
                source=self.name,
                status="risk_limited",
                message=f"登录态有效，但接口正处风控冷却中（无需重复扫码，等待冷却恢复即可）：{ex}",
                extra=extra,
            )
        except Exception as ex:
            if extra.get("is_vip") is False:
                return AccountHealth(
                    source=self.name,
                    status="ok",
                    message="登录态有效（当前为普通用户，VIP 集需开通会员）",
                    extra=extra,
                )
            return AccountHealth(source=self.name, status="expired", message=f"校验失败：{ex}", extra=extra)

    # ---------------------------- QR Login ----------------------------

    def create_qr(self) -> Dict[str, Any]:
        login_headers = {"User-Agent": legacy.UA_XIMA, "Referer": "https://www.ximalaya.com/login"}
        gen = legacy.http_get_json("https://www.ximalaya.com/passport/qrcode/gen?level=L", login_headers)
        if gen.get("ret") != 0:
            raise RuntimeError(f"生成喜马拉雅二维码失败: {gen}")
        qr_id = str(gen["qrId"])
        img = str(gen["img"])
        if img.startswith("//"):
            img = "https:" + img
        png = legacy.http_get(img, {"User-Agent": legacy.UA_XIMA})
        b64 = base64.b64encode(png).decode("ascii")
        now = self._clock()
        with self._qr_lock:
            self._qr_sessions[qr_id] = {"created_at": now, "status": "waiting"}
            # prune old
            for k in list(self._qr_sessions.keys()):
                if now - self._qr_sessions[k]["created_at"] > QR_TTL_SECONDS + 60:
                    self._qr_sessions.pop(k, None)
        return {
            "qr_id": qr_id,
            "image_data_url": f"data:image/png;base64,{b64}",
            "expires_in": QR_TTL_SECONDS,
            "status": "waiting",
        }

    def poll_qr(self, qr_id: str) -> Dict[str, Any]:
        with self._qr_lock:
            sess = self._qr_sessions.get(qr_id)
        if not sess:
            return {"qr_id": qr_id, "status": "expired", "message": "二维码不存在或已过期"}
        if self._clock() - sess["created_at"] > QR_TTL_SECONDS:
            return {"qr_id": qr_id, "status": "expired", "message": "二维码已超过 5 分钟有效期"}
        if sess.get("status") == "confirmed":
            return {"qr_id": qr_id, "status": "confirmed", "message": "已登录成功"}

        login_headers = {"User-Agent": legacy.UA_XIMA, "Referer": "https://www.ximalaya.com/login"}
        req = urllib.request.Request(
            f"https://www.ximalaya.com/passport/qrcode/check/{qr_id}",
            headers=login_headers,
        )
        with urllib.request.urlopen(req, timeout=15, context=legacy.CTX) as resp:
            body = json.loads(resp.read().decode("utf-8", "ignore"))
            set_cookies = resp.headers.get_all("Set-Cookie") or []
        st = body.get("status")
        if st == 1:
            return {"qr_id": qr_id, "status": "waiting", "message": "等待扫码确认"}
        token = ""
        for c in set_cookies:
            c_clean = c.strip()
            if c_clean.startswith("1&_token="):
                token = c_clean.split(";", 1)[0].split("=", 1)[1]
                break
        if token:
            self.config.set_secret_value("ximalaya", "cookie", token)
            with self._qr_lock:
                self._qr_sessions[qr_id]["status"] = "confirmed"
            health = self.account_status()
            return {
                "qr_id": qr_id,
                "status": "confirmed",
                "message": "扫码成功，token 已加密保存（0600）",
                "health": health.to_dict(),
            }
        with self._qr_lock:
            if self._qr_sessions.get(qr_id, {}).get("status") == "confirmed":
                return {"qr_id": qr_id, "status": "confirmed", "message": "已登录成功"}
        if st in (3, -1, -2) or body.get("ret") != 0:
            return {
                "qr_id": qr_id,
                "status": "expired",
                "message": str(body.get("msg") or f"二维码终态 status={st}"),
            }
        if st == 32:
            return {"qr_id": qr_id, "status": "scanning", "message": "已扫码，请在手机上点击确认登录"}
        if st == 2:
            return {"qr_id": qr_id, "status": "scanning", "message": "手机已确认，正在完成登录…"}
        return {"qr_id": qr_id, "status": "scanning", "message": f"状态更新 status={st}"}
