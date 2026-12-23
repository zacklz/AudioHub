from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import uuid
from http.cookiejar import CookieJar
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

QQ_API = "https://u.y.qq.com/cgi-bin/musicu.fcg"
QQ_SIP = "https://isure.stream.qqmusic.qq.com/"
QQ_HEADERS = {
    "Content-Type": "application/json",
    "Referer": "https://y.qq.com",
    "User-Agent": "QQ%E9%9F%B3%E4%B9%90/73222 CFNetwork/1406.0.3 Darwin/22.4.0",
}
WX_APPID = "wx48db31d50e334801"
QR_TTL_SECONDS = 300


def _pt_hash33(t: str) -> int:
    e = 0
    for ch in t:
        e += (e << 5) + ord(ch)
    return 2147483647 & e


class QqvipAdapter(SourceAdapter):
    name = "qqvip"
    display_name = "QQ音乐"
    LINK_BATCH = 40
    LINK_TTL = 1800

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
        musicu_fn: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    ) -> None:
        self.config = config
        self._clock = clock
        self._musicu_fn = musicu_fn
        self._catalog: Dict[str, Dict[str, Any]] = {}
        self._pending: List[str] = []
        self._links: Dict[str, Dict[str, Any]] = {}
        self._guid = uuid.uuid4().hex
        self._qr_lock = threading.Lock()
        self._qr_sessions: Dict[str, Dict[str, Any]] = {}
        self._on_fetch_callback: Optional[Callable[[int], None]] = None

    def set_fetch_callback(self, cb: Optional[Callable[[int], None]]) -> None:
        self._on_fetch_callback = cb

    def _musicu(self, body: Dict[str, Any]) -> Dict[str, Any]:
        if self._musicu_fn is not None:
            return self._musicu_fn(body)
        return json.loads(
            legacy.http_post(QQ_API, json.dumps(body).encode("utf-8"), QQ_HEADERS, 25).decode("utf-8", "ignore")
        )

    def _read_sqmusic_fallback_cred(self) -> Optional[Dict[str, str]]:
        """Optional fallback: read plug.qqvip.cookie from SqMusic ONLY when explicitly enabled."""
        settings = self.config.get_settings()
        fb = settings.get("sqmusic_fallback") or {}
        if not fb.get("enabled") or not fb.get("base"):
            return None
        pw = ((self.config.get_secrets().get("sqmusic_fallback") or {}).get("password") or "")
        base = str(fb["base"]).rstrip("/")
        user = str(fb.get("user") or "")
        login_body = json.dumps({"username": user, "password": pw, "device": "web"}).encode("utf-8")
        req = urllib.request.Request(
            base + "/api/config/login",
            data=login_body,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10, context=legacy.CTX) as r:
            token = json.loads(r.read().decode("utf-8", "ignore"))["data"]["tokenValue"]
        req2 = urllib.request.Request(
            base + "/api/config/getConfigList",
            headers={"sqmusic": token},
        )
        with urllib.request.urlopen(req2, timeout=15, context=legacy.CTX) as r:
            items = json.loads(r.read().decode("utf-8", "ignore")).get("data") or []
        raw = next((i.get("configValue") for i in items if i.get("configKey") == "plug.qqvip.cookie"), "") or ""
        try:
            ck = json.loads(raw) if raw else {}
        except ValueError:
            ck = {}
        cred = {k: str(ck.get(k) or "") for k in ("musicid", "musickey", "loginType")}
        if cred["musicid"] and cred["musickey"]:
            cred["refresh_key"] = str(ck.get("refresh_key") or "")
            return cred
        return None

    def _cred(self) -> Dict[str, str]:
        sec = (self.config.get_secrets().get("qqvip") or {})
        cred = {
            "musicid": str(sec.get("musicid") or ""),
            "musickey": str(sec.get("musickey") or ""),
            "refresh_key": str(sec.get("refresh_key") or ""),
            "loginType": str(sec.get("loginType") or "1"),
        }
        if cred["musicid"] and cred["musickey"]:
            return cred
        # Optional SqMusic compatibility (disabled by default)
        try:
            fb_cred = self._read_sqmusic_fallback_cred()
            if fb_cred:
                return fb_cred
        except Exception:
            pass
        raise LoginExpired("QQ音乐尚未登录：请在账号页扫码登录 QQ音乐（或按需开启可选的 SqMusic 凭据读取）")

    # ---------------------------- Search (Direct, No Login Required) ----------------------------

    def search(self, keyword: str, page: int = 1) -> List[AlbumSummary]:
        body = {
            "comm": {"ct": "19", "cv": "1859", "uin": "0"},
            "req": {
                "module": "music.search.SearchCgiService",
                "method": "DoSearchForQQMusicDesktop",
                "param": {
                    "query": keyword,
                    "page_num": int(page),
                    "num_per_page": 20,
                    "search_type": 2,
                    "grp": 1,
                },
            },
        }
        d = self._musicu(body)
        albums = ((((d.get("req") or {}).get("data") or {}).get("body") or {}).get("album") or {}).get("list") or []
        out: List[AlbumSummary] = []
        for a in albums:
            mid = str(a.get("albumMID") or "")
            cover = str(a.get("albumPic") or "")
            if not cover and mid:
                cover = f"https://y.qq.com/music/photo_new/T002R800x800M000{mid}.jpg"
            cnt = a.get("song_count")
            out.append(
                AlbumSummary(
                    id=mid,
                    source=self.name,
                    title=str(a.get("albumName") or ""),
                    narrator=str(a.get("singerName") or ""),
                    episode_count=int(cnt) if cnt not in (None, "") else None,
                    publish_date=str(a.get("publicTime") or ""),
                    play_count=None,  # QQ Music public search does not expose album play count
                    score=None,
                    comment_count=None,
                    cover_url=cover,
                )
            )
        return out

    # ---------------------------- Episodes (Public, 1000/page) ----------------------------

    def episodes(self, album_id: str) -> Tuple[str, List[TrackInfo]]:
        songs: List[Dict[str, Any]] = []
        begin = 0
        total = 0
        pages = 0
        while pages < 60:
            r = self._musicu(
                {
                    "AlbumSongList": {
                        "module": "music.musichallAlbum.AlbumSongList",
                        "method": "GetAlbumSongList",
                        "param": {"albumMid": album_id, "begin": begin, "num": 1000, "order": 2},
                    },
                    "comm": {
                        "g_tk": 0,
                        "uin": "",
                        "format": "json",
                        "ct": 6,
                        "cv": 80600,
                        "platform": "wk_v17",
                        "uid": "",
                    },
                }
            )
            data = (r.get("AlbumSongList") or {}).get("data") or {}
            lst = data.get("songList") or []
            total = int(data.get("totalNum") or total)
            songs.extend(s.get("songInfo") or {} for s in lst)
            begin += len(lst)
            pages += 1
            if not lst or (total and begin >= total):
                break
            time.sleep(0.5)

        self._catalog = {str(s["mid"]): s for s in songs if s.get("mid")}
        album_names = {(s.get("album") or {}).get("name") for s in songs}
        album_title = next((n for n in album_names if n), "")
        out: List[TrackInfo] = []
        for s in sorted(songs, key=lambda x: int(x.get("index_album") or 0)):
            f = s.get("file") or {}
            act = s.get("action") or {}
            size = int(f.get("size_320mp3") or f.get("size_128mp3") or 0)
            interval = s.get("interval")
            out.append(
                TrackInfo(
                    id=str(s.get("mid") or ""),
                    index=int(s.get("index_album") or (len(out) + 1)),
                    title=str(s.get("name") or s.get("title") or f"第{len(out) + 1}集"),
                    is_paid=(s.get("pay") or {}).get("pay_play") == 1,
                    duration_sec=float(interval) if interval not in (None, "") else None,
                    size_bytes=size,
                    action_alert=act.get("alert"),
                    action_msgid=act.get("msgid"),
                )
            )
        return album_title, out

    # ---------------------------- Batch Link Cache (Bug-fixed plan() with injectable clock) ----------------------------

    def ensure_catalog(self, album_id: str, track_ids: Optional[List[str]] = None) -> None:
        """Warm in-memory _catalog on resume/restart when manifest was loaded from disk."""
        need = (
            any(str(tid) not in self._catalog for tid in track_ids)
            if track_ids
            else not self._catalog
        )
        if need:
            self.episodes(album_id)

    def plan(self, track_ids: List[str]) -> None:
        """Retain ONLY tracks that are pending in this round AND have not expired."""
        self._pending = [str(i) for i in track_ids]
        keep = set(self._pending)
        now = self._clock()
        self._links = {
            k: v
            for k, v in self._links.items()
            if k in keep and "url" in v and (now - v["t"] <= self.LINK_TTL)
        }

    def _fetch_links(self, ids: List[str]) -> Dict[str, Dict[str, Any]]:
        if not ids:
            return {}
        cred = self._cred()
        files: List[str] = []
        for mid in ids:
            f = (self._catalog.get(mid) or {}).get("file") or {}
            prefix = "M800" if f.get("size_320mp3") else "M500"
            files.append(f"{prefix}{mid}{mid}.mp3")
        r = self._musicu(
            {
                "comm": {
                    "cv": 13020508,
                    "v": 13020508,
                    "ct": "24",
                    "tmeAppID": "qqmusic",
                    "format": "json",
                    "inCharset": "utf-8",
                    "outCharset": "utf-8",
                    "uid": "3931641530",
                    "qq": cred["musicid"],
                    "authst": cred["musickey"],
                    "tmeLoginType": cred["loginType"],
                },
                "music.vkey.GetVkey.UrlGetVkey": {
                    "module": "music.vkey.GetVkey",
                    "method": "UrlGetVkey",
                    "param": {
                        "filename": files,
                        "guid": self._guid,
                        "songmid": ids,
                        "songtype": [0] * len(ids),
                        "uin": cred["musicid"],
                        "loginflag": 1,
                        "platform": "20",
                    },
                },
            }
        )
        if self._on_fetch_callback:
            try:
                self._on_fetch_callback(len(ids))
            except Exception:
                pass
        mod = r.get("music.vkey.GetVkey.UrlGetVkey") or {}
        code = mod.get("code")
        if code != 0:
            msg = str(mod.get("msg") or "")
            if code in (1000, -1000) or any(k in msg.lower() for k in ("登录", "login", "auth")):
                raise LoginExpired(
                    f"QQ音乐登录态失效或被拒(code={code} {msg})：请重新扫码登录 qqvip（或检查可选 SqMusic）"
                )
            if any(k in msg.lower() for k in ("频繁", "freq", "risk", "限制")):
                raise RiskSignalError(f"QQ 取链疑似风控 code={code} {msg}")
            raise RuntimeError(f"QQ 取链失败 code={code} {msg}")

        data = mod.get("data") or {}
        sip = (data.get("sip") or [QQ_SIP])[0]
        now = self._clock()
        out: Dict[str, Dict[str, Any]] = {}
        for mi in data.get("midurlinfo") or []:
            mid = str(mi.get("songmid") or "")
            purl = mi.get("purl") or ""
            if purl:
                out[mid] = {"url": sip + purl, "t": now}
            else:
                out[mid] = {
                    "error": f"QQ 未给直链 result={mi.get('result')}（104003=库里无该格式或无权限）"
                }
        for mid in ids:
            out.setdefault(mid, {"error": "QQ 响应里没有这首的直链记录"})
        return out

    def track_url(self, track_id: str, force_refresh: bool = False) -> TrackDownloadInfo:
        track_id = str(track_id)
        if track_id not in self._catalog:
            raise RuntimeError(f"曲库里没有这首(id={track_id})，请刷新曲目表")
        if force_refresh:
            self._links.pop(track_id, None)
            self._links.update(self._fetch_links([track_id]))
        else:
            cached = self._links.get(track_id)
            if cached and "url" in cached and (self._clock() - cached["t"] > self.LINK_TTL):
                self._links.pop(track_id, None)
                cached = None
            if cached is None:
                pool = self._pending if track_id in self._pending else [track_id]
                batch = [i for i in pool if i not in self._links][: self.LINK_BATCH]
                self._links.update(self._fetch_links(batch))
                if track_id not in self._links:
                    self._links.update(self._fetch_links([track_id]))

        res = self._links[track_id]
        if "error" in res:
            raise RuntimeError(res["error"])
        f = (self._catalog.get(track_id) or {}).get("file") or {}
        interval = (self._catalog.get(track_id) or {}).get("interval")
        size = int(f.get("size_320mp3") or f.get("size_128mp3") or 0)
        return TrackDownloadInfo(
            url=res["url"],
            media_type="mp3",
            size=size,
            bit="320" if f.get("size_320mp3") else "128",
            duration_sec=float(interval) if interval not in (None, "") else None,
        )

    def verify_file(self, path: str, info: TrackDownloadInfo) -> None:
        if info.size and os.path.getsize(path) != info.size:
            raise RuntimeError(f"字节数与曲库不符 got={os.path.getsize(path)} expect={info.size}")

    def album_detail(self, album_id: str) -> Dict[str, Any]:
        r = self._musicu(
            {
                "detail": {
                    "module": "music.musichallAlbum.AlbumInfoServer",
                    "method": "GetAlbumDetail",
                    "param": {"albumMid": album_id},
                },
                "comm": {"ct": 24, "cv": 0},
            }
        )
        data = (r.get("detail") or {}).get("data") or {}
        basic = data.get("basicInfo") or {}
        singers = (data.get("singer") or {}).get("singerList") or []
        narrator = ", ".join(str(s.get("name") or "") for s in singers if s.get("name"))
        cover = f"https://y.qq.com/music/photo_new/T002R800x800M000{album_id}.jpg" if album_id else ""
        tags = [str(basic.get(k) or "") for k in ("genre", "albumType", "language") if basic.get(k)]
        return {
            "source": self.name,
            "album_id": str(album_id),
            "title": str(basic.get("albumName") or ""),
            "narrator": narrator,
            "cover_url": cover,
            "intro": str(basic.get("desc") or "").strip(),
            "publish_date": str(basic.get("publishDate") or "")[:10],
            "tags": tags,
        }

    # ---------------------------- Availability Probe (PRD §5.4) ----------------------------

    def probe(self, album_id: str, sample_n: int = 20) -> ProbeResult:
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
        # Check Ximalaya-exclusive signature: ONLY msgid == 34 indicates Ximalaya-exclusive blocking
        # (alert == 50 alone is normal VIP-required flag on QQ Music!)
        xm_flagged = sum(1 for e in eps if e.action_msgid == 34)
        xm_suspected = xm_flagged >= max(1, int(len(eps) * 0.3))

        n = min(max(1, sample_n), len(eps))
        if n == len(eps):
            sampled = eps
        else:
            step = (len(eps) - 1) / float(n - 1) if n > 1 else 0.0
            idxs = sorted({min(len(eps) - 1, round(i * step)) for i in range(n)})
            sampled = [eps[i] for i in idxs]

        sample_ids = [e.id for e in sampled]
        try:
            link_map = self._fetch_links(sample_ids)
        except LoginExpired as ex:
            return ProbeResult(
                source=self.name,
                album_id=album_id,
                sample_count=len(sample_ids),
                ok_count=0,
                rate=0.0,
                ximalaya_exclusive_suspected=xm_suspected,
                verdict=f"未登录或登录态失效，无法完成探针：{ex}",
            )
        ok = 0
        details: List[Dict[str, Any]] = []
        for e in sampled:
            res = link_map.get(e.id) or {}
            is_ok = "url" in res
            if is_ok:
                ok += 1
            details.append(
                {
                    "index": e.index,
                    "id": e.id,
                    "title": e.title,
                    "ok": is_ok,
                    "alert": e.action_alert,
                    "msgid": e.action_msgid,
                    "error": res.get("error"),
                }
            )
        rate = ok / len(sampled) if sampled else 0.0
        if rate >= 0.8:
            xm_suspected = False
        if xm_suspected and rate < 0.5:
            verdict = "疑似喜马拉雅上架到 QQ 的独占版本（msgid=34），预计不可取，建议换演播版本"
        elif rate >= 0.9:
            verdict = f"可取 {ok}/{len(sampled)}，适合下载"
        elif rate > 0:
            verdict = f"部分可取 {ok}/{len(sampled)}，建议核查缺集原因或换版本"
        else:
            verdict = f"不可取 0/{len(sampled)}，建议换演播版本"
        return ProbeResult(
            source=self.name,
            album_id=album_id,
            sample_count=len(sampled),
            ok_count=ok,
            rate=round(rate, 4),
            ximalaya_exclusive_suspected=xm_suspected,
            verdict=verdict,
            details=details,
        )

    # ---------------------------- Account Status & Credential Refresh ----------------------------

    def account_status(self) -> AccountHealth:
        try:
            cred = self._cred()
        except LoginExpired as ex:
            return AccountHealth(source=self.name, status="unconfigured", message=str(ex))
        try:
            r = self._musicu(
                {
                    "comm": {
                        "cv": 13020508,
                        "v": 13020508,
                        "ct": "11",
                        "tmeAppID": "qqmusic",
                        "format": "json",
                        "inCharset": "utf-8",
                        "outCharset": "utf-8",
                        "qq": cred["musicid"],
                        "authst": cred["musickey"],
                        "tmeLoginType": cred["loginType"],
                    },
                    "req": {
                        "module": "music.UserInfo.userInfoServer",
                        "method": "GetLoginUserInfo",
                        "param": {},
                    },
                }
            )
            req_res = r.get("req") or {}
            code = req_res.get("code")
            if code == 0:
                return AccountHealth(source=self.name, status="ok", message="QQ音乐登录态有效")
            return AccountHealth(
                source=self.name,
                status="expired",
                message=f"QQ音乐登录态失效(code={code})",
            )
        except Exception as ex:
            return AccountHealth(source=self.name, status="expired", message=f"校验失败：{ex}")

    def refresh_credential(self) -> Tuple[bool, str]:
        """Refresh musickey via music.login.LoginServer.Login using stored refresh_key."""
        sec = self.config.get_secrets().get("qqvip") or {}
        musicid = str(sec.get("musicid") or "")
        musickey = str(sec.get("musickey") or "")
        refresh_key = str(sec.get("refresh_key") or "")
        login_type = str(sec.get("loginType") or "1")
        if not (musicid and musickey and refresh_key):
            return False, "缺少本地 refresh_key，跳过自动刷新（若使用扫码登录会自动保存）"
        r = self._musicu(
            {
                "comm": {
                    "fPersonality": "0",
                    "tmeLoginType": login_type,
                    "qq": musicid,
                    "authst": musickey,
                    "ct": "11",
                    "cv": "12080008",
                    "v": "12080008",
                    "tmeAppID": "qqmusic",
                },
                "req1": {
                    "module": "music.login.LoginServer",
                    "method": "Login",
                    "param": {
                        "str_musicid": musicid,
                        "musickey": musickey,
                        "refresh_key": refresh_key,
                    },
                },
            }
        )
        req1 = r.get("req1") or {}
        data = req1.get("data") or {}
        new_key = str(data.get("musickey") or "")
        if req1.get("code") == 0 and new_key:
            self.config.update_secrets(
                {
                    "qqvip": {
                        "musicid": str(data.get("str_musicid") or musicid),
                        "musickey": new_key,
                        "refresh_key": str(data.get("refresh_key") or refresh_key),
                        "loginType": str(data.get("loginType") or login_type),
                        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    }
                }
            )
            return True, "QQ音乐凭据已刷新"
        return False, f"刷新失败 code={req1.get('code')} msg={req1.get('msg') or ''}"

    # ---------------------------- Built-in QR Login (QQ / WeChat) ----------------------------

    def create_qr(self, login_type: str = "qq") -> Dict[str, Any]:
        qr_id = uuid.uuid4().hex
        now = self._clock()
        if login_type == "wx":
            return self._create_wx_qr(qr_id, now)
        return self._create_qq_qr(qr_id, now)

    def _create_qq_qr(self, qr_id: str, now: float) -> Dict[str, Any]:
        jar = CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        t = str(self._clock())
        url = (
            "https://ssl.ptlogin2.qq.com/ptqrshow?"
            "appid=716027609&e=2&l=M&s=3&d=72&v=4&t=" + t + "&daid=383&pt_3rd_aid=100497308"
        )
        req = urllib.request.Request(url, headers={"Referer": "https://xui.ptlogin2.qq.com/"})
        with opener.open(req, timeout=15) as resp:
            png = resp.read()
        qrsig = ""
        for ck in jar:
            if ck.name == "qrsig":
                qrsig = ck.value
                break
        if not qrsig:
            raise RuntimeError("未能从 QQ 登录页取得 qrsig")
        with self._qr_lock:
            self._qr_sessions[qr_id] = {
                "type": "qq",
                "qrsig": qrsig,
                "jar": jar,
                "created_at": now,
                "status": "waiting",
            }
        return {
            "qr_id": qr_id,
            "login_type": "qq",
            "image_data_url": f"data:image/png;base64,{base64.b64encode(png).decode('ascii')}",
            "expires_in": QR_TTL_SECONDS,
            "status": "waiting",
        }

    def _create_wx_qr(self, qr_id: str, now: float) -> Dict[str, Any]:
        redirect = urllib.parse.quote(
            "https://y.qq.com/portal/wx_redirect.html?login_type=2&surl=https://y.qq.com/",
            safe="",
        )
        url = (
            f"https://open.weixin.qq.com/connect/qrconnect?appid={WX_APPID}"
            f"&redirect_uri={redirect}&response_type=code&scope=snsapi_login"
            f"&state=STATE&href=https://y.qq.com/mediastyle/music_v17/src/css/popup_wechat.css#wechat_redirect"
        )
        req = urllib.request.Request(url, headers={"User-Agent": legacy.UA_XIMA})
        with urllib.request.urlopen(req, timeout=15, context=legacy.CTX) as resp:
            html = resp.read().decode("utf-8", "ignore")
        m = re.search(r"/connect/qrcode/([A-Za-z0-9_-]+)", html)
        if not m:
            raise RuntimeError("未能获取微信扫码登录 uuid")
        wx_uuid = m.group(1)
        png = legacy.http_get(
            f"https://open.weixin.qq.com/connect/qrcode/{wx_uuid}",
            {"User-Agent": legacy.UA_XIMA},
        )
        with self._qr_lock:
            self._qr_sessions[qr_id] = {
                "type": "wx",
                "wx_uuid": wx_uuid,
                "created_at": now,
                "status": "waiting",
            }
        return {
            "qr_id": qr_id,
            "login_type": "wx",
            "image_data_url": f"data:image/png;base64,{base64.b64encode(png).decode('ascii')}",
            "expires_in": QR_TTL_SECONDS,
            "status": "waiting",
        }

    def poll_qr(self, qr_id: str) -> Dict[str, Any]:
        with self._qr_lock:
            sess = self._qr_sessions.get(qr_id)
        if not sess:
            return {"qr_id": qr_id, "status": "expired", "message": "二维码不存在或已过期"}
        if self._clock() - sess["created_at"] > QR_TTL_SECONDS:
            return {"qr_id": qr_id, "status": "expired", "message": "二维码已过期"}
        if sess.get("status") == "confirmed":
            return {"qr_id": qr_id, "status": "confirmed", "message": "已登录成功"}
        if sess["type"] == "wx":
            return self._poll_wx_qr(qr_id, sess)
        return self._poll_qq_qr(qr_id, sess)

    def _poll_qq_qr(self, qr_id: str, sess: Dict[str, Any]) -> Dict[str, Any]:
        jar = sess["jar"]
        qrsig = sess["qrsig"]
        ptqrtoken = _pt_hash33(qrsig)
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        params = urllib.parse.urlencode(
            {
                "u1": "https://graph.qq.com/oauth2.0/login_jump",
                "ptqrtoken": ptqrtoken,
                "ptredirect": "0",
                "h": "1",
                "t": "1",
                "g": "1",
                "from_ui": "1",
                "ptlang": "2052",
                "action": f"0-0-{int(self._clock() * 1000)}",
                "js_ver": "20102616",
                "js_type": "1",
                "pt_uistyle": "40",
                "aid": "716027609",
                "daid": "383",
                "pt_3rd_aid": "100497308",
            }
        )
        req = urllib.request.Request(
            f"https://ssl.ptlogin2.qq.com/ptqrlogin?{params}",
            headers={"Referer": "https://xui.ptlogin2.qq.com/"},
        )
        with opener.open(req, timeout=15) as resp:
            text = resp.read().decode("utf-8", "ignore")
        if "'66'" in text:
            return {"qr_id": qr_id, "status": "waiting", "message": "等待 QQ 扫码"}
        if "'67'" in text:
            return {"qr_id": qr_id, "status": "scanning", "message": "已扫码，请在手机上确认"}
        if "'65'" in text:
            return {"qr_id": qr_id, "status": "expired", "message": "二维码已失效"}
        if "'0'" in text:
            m = re.search(r"&ptsigx=(.+?)&s_url", text)
            if not m:
                m_url = re.search(r"'(https://[^']+)'", text)
                if not m_url:
                    return {"qr_id": qr_id, "status": "error", "message": "未能解析 QQ 回调链接"}
                check_url = m_url.group(1)
            else:
                ptsigx = m.group(1)
                m_url = re.search(r"'(https://[^']+)'", text)
                check_url = m_url.group(1) if m_url else f"https://ssl.ptlogin2.graph.qq.com/check_sig?ptsigx={ptsigx}"
            # Complete OAuth code exchange
            code = self._exchange_qq_oauth_code(opener, jar, check_url)
            if not code:
                return {"qr_id": qr_id, "status": "error", "message": "QQ OAuth code 获取失败"}
            r = self._musicu(
                {
                    "comm": {"g_tk": 5381, "platform": "yqq", "ct": 24, "cv": 0},
                    "req": {
                        "module": "QQConnectLogin.LoginServer",
                        "method": "QQLogin",
                        "param": {"code": code},
                    },
                }
            )
            return self._save_login_response(qr_id, (r.get("req") or {}).get("data") or {}, "2")
        return {"qr_id": qr_id, "status": "waiting", "message": "等待扫码"}

    def _exchange_qq_oauth_code(self, opener: Any, jar: CookieJar, check_url: str) -> str:
        opener.open(urllib.request.Request(check_url, headers={"Referer": "https://xui.ptlogin2.qq.com/"}), timeout=15).read()
        p_skey = next((c.value for c in jar if c.name == "p_skey"), "")
        g_tk = _pt_hash33(p_skey) if p_skey else 5381
        form = urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": "100497308",
                "redirect_uri": "https://y.qq.com/portal/wx_redirect.html?login_type=1&surl=https://y.qq.com",
                "scope": "get_user_info",
                "state": "state",
                "switch": "",
                "from_ptlogin": "1",
                "src": "1",
                "update_auth": "1",
                "openapi": "1010_1030",
                "g_tk": str(g_tk),
                "auth_time": str(int(self._clock() * 1000)),
                "ui": str(uuid.uuid4()),
            }
        ).encode("utf-8")

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        no_redir = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), _NoRedirect())
        req = urllib.request.Request(
            "https://graph.qq.com/oauth2.0/authorize",
            data=form,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": "https://graph.qq.com/",
            },
        )
        location = ""
        try:
            with no_redir.open(req, timeout=15) as resp:
                location = resp.headers.get("Location") or ""
        except urllib.error.HTTPError as e:
            location = e.headers.get("Location") or ""
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(location).query)
        return (qs.get("code") or [""])[0]

    def _poll_wx_qr(self, qr_id: str, sess: Dict[str, Any]) -> Dict[str, Any]:
        wx_uuid = sess["wx_uuid"]
        url = (
            f"https://lp.open.weixin.qq.com/connect/l/qrconnect?uuid={wx_uuid}"
            f"&_={int(self._clock() * 1000)}"
        )
        req = urllib.request.Request(url, headers={"User-Agent": legacy.UA_XIMA})
        with urllib.request.urlopen(req, timeout=20, context=legacy.CTX) as resp:
            text = resp.read().decode("utf-8", "ignore")
        m_err = re.search(r"wx_errcode=(\d+)", text)
        errcode = int(m_err.group(1)) if m_err else 0
        if errcode == 408:
            return {"qr_id": qr_id, "status": "waiting", "message": "等待微信扫码"}
        if errcode == 404:
            return {"qr_id": qr_id, "status": "scanning", "message": "已扫码，请在微信上确认"}
        if errcode in (402, 403):
            return {"qr_id": qr_id, "status": "expired", "message": "二维码已失效或已取消"}
        if errcode == 405:
            m_code = re.search(r"wx_code='([^']+)'", text)
            if not m_code:
                return {"qr_id": qr_id, "status": "error", "message": "未获取到 wx_code"}
            wx_code = m_code.group(1)
            r = self._musicu(
                {
                    "comm": {
                        "tmeLoginType": "1",
                        "tmeAppID": "qqmusic",
                        "g_tk": 5381,
                        "platform": "yqq",
                        "ct": 24,
                        "cv": 0,
                    },
                    "req": {
                        "module": "music.login.LoginServer",
                        "method": "Login",
                        "param": {"strAppid": WX_APPID, "code": wx_code},
                    },
                }
            )
            return self._save_login_response(qr_id, (r.get("req") or {}).get("data") or {}, "1")
        return {"qr_id": qr_id, "status": "waiting", "message": f"状态 wx_errcode={errcode}"}

    def _save_login_response(self, qr_id: str, data: Dict[str, Any], default_login_type: str) -> Dict[str, Any]:
        musicid = str(data.get("str_musicid") or data.get("musicid") or "")
        musickey = str(data.get("musickey") or "")
        refresh_key = str(data.get("refresh_key") or "")
        login_type = str(data.get("loginType") or default_login_type)
        if not (musicid and musickey):
            return {"qr_id": qr_id, "status": "error", "message": "登录响应缺少 musicid/musickey"}
        self.config.update_secrets(
            {
                "qqvip": {
                    "musicid": musicid,
                    "musickey": musickey,
                    "refresh_key": refresh_key,
                    "loginType": login_type,
                    "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                }
            }
        )
        with self._qr_lock:
            self._qr_sessions[qr_id]["status"] = "confirmed"
        health = self.account_status()
        return {
            "qr_id": qr_id,
            "status": "confirmed",
            "message": "QQ音乐扫码登录成功，凭据已加密保存（0600）",
            "health": health.to_dict(),
        }
