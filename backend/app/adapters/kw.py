from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.adapters.base import (
    AccountHealth,
    AlbumSummary,
    ProbeResult,
    SourceAdapter,
    TrackDownloadInfo,
    TrackInfo,
)
from app.adapters.legacy_audioget import audioget as legacy
from app.config import AppConfig


class KuwoAdapter(SourceAdapter):
    name = "kw"
    display_name = "酷我音乐"
    capabilities = {
        "supports_music": False,
        "supports_qr_login": False,
        "supports_probe": True,
        "requires_auth_for_download": False,
    }

    def __init__(
        self,
        config: AppConfig,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self._clock = clock
        self._sq_token: Optional[str] = None

    @staticmethod
    def _headers() -> Dict[str, str]:
        return {"User-Agent": legacy.UA_XIMA, "Accept": "application/json, text/plain, */*"}

    # ---------------------------- Direct Search (No SqMusic Required) ----------------------------

    def search(self, keyword: str, page: int = 1) -> List[AlbumSummary]:
        pn = max(0, int(page) - 1)
        url = (
            "http://search.kuwo.cn/r.s?client=kt&encoding=utf8&rformat=json"
            f"&mobi=1&vipver=1&pn={pn}&rn=20&correct=1"
            f"&all={urllib.parse.quote(keyword)}&ft=album"
        )
        raw = legacy.http_get(url, self._headers(), timeout=15).decode("utf-8", "ignore")
        d = json.loads(raw)
        albums = d.get("albumlist") or []
        out: List[AlbumSummary] = []
        for r in albums:
            play_raw = r.get("playcnt") or r.get("PLAYCNT")
            play_count = None
            if play_raw not in (None, ""):
                try:
                    play_count = int(play_raw)
                except (TypeError, ValueError):
                    play_count = None
            cnt_raw = r.get("songnum")
            ep_count = None
            if cnt_raw not in (None, ""):
                try:
                    ep_count = int(cnt_raw)
                except (TypeError, ValueError):
                    ep_count = None
            pic = str(r.get("pic") or "")
            if pic and not pic.startswith("http"):
                pic = "https://img3.kuwo.cn/star/albumcover/" + pic.lstrip("/")
            out.append(
                AlbumSummary(
                    id=str(r.get("albumid") or ""),
                    source=self.name,
                    title=str(r.get("name") or r.get("albumName") or ""),
                    narrator=str(r.get("artist") or r.get("artistName") or ""),
                    episode_count=ep_count,
                    publish_date=str(r.get("pub") or ""),
                    play_count=play_count,
                    cover_url=pic,
                    intro=str(r.get("info") or "")[:160],
                )
            )
        return out

    # ---------------------------- Direct Episodes (Paginated) ----------------------------

    def episodes(self, album_id: str) -> Tuple[str, List[TrackInfo]]:
        out: List[TrackInfo] = []
        album_title = ""
        pn = 0
        rn = 100
        total_expected = 0
        while pn < 200:
            url = (
                f"https://search.kuwo.cn/r.s?pn={pn}&rn={rn}&albumid={album_id}"
                "&stype=albuminfo&show_copyright_off=1&alflac=1&pcmp4=1"
                "&encoding=utf8&plat=pc&vipver=MUSIC_9.1.1.2_BCS2&devid=38668888&newver=1&pcjson=1"
            )
            raw = legacy.http_get(url, self._headers(), timeout=20).decode("utf-8", "ignore")
            d = json.loads(raw)
            if not album_title:
                album_title = str(d.get("name") or "")
            if not total_expected:
                try:
                    total_expected = int(d.get("songnum") or 0)
                except (TypeError, ValueError):
                    total_expected = 0
            ml = d.get("musiclist") or []
            if not ml:
                break
            for m in ml:
                idx = len(out) + 1
                dur_raw = m.get("duration")
                dur = None
                if dur_raw not in (None, ""):
                    try:
                        dur = float(dur_raw)
                    except (TypeError, ValueError):
                        dur = None
                out.append(
                    TrackInfo(
                        id=str(m.get("id") or ""),
                        index=idx,
                        title=str(m.get("name") or f"第{idx}集"),
                        is_paid=False,
                        duration_sec=dur,
                    )
                )
            if (total_expected and len(out) >= total_expected) or len(ml) < rn:
                break
            pn += 1
            time.sleep(0.2)
        return album_title, out

    def album_detail(self, album_id: str) -> Dict[str, Any]:
        url = (
            f"https://search.kuwo.cn/r.s?pn=0&rn=1&albumid={album_id}"
            "&stype=albuminfo&show_copyright_off=1&alflac=1&pcmp4=1"
            "&encoding=utf8&plat=pc&vipver=MUSIC_9.1.1.2_BCS2&devid=38668888&newver=1&pcjson=1"
        )
        raw = legacy.http_get(url, self._headers(), timeout=15).decode("utf-8", "ignore")
        d = json.loads(raw)
        pic = str(d.get("pic") or "")
        if pic and not pic.startswith("http"):
            pic = "https://img3.kuwo.cn/star/albumcover/" + pic.lstrip("/")
        try:
            ep_cnt = int(d.get("songnum") or 0) or None
        except (TypeError, ValueError):
            ep_cnt = None
        return {
            "source": self.name,
            "album_id": str(album_id),
            "title": str(d.get("name") or ""),
            "narrator": str(d.get("artist") or ""),
            "cover_url": pic,
            "intro": str(d.get("info") or "").strip(),
            "publish_date": str(d.get("pub") or "")[:10],
            "episode_count": ep_cnt,
            "tags": [],
        }

    # ---------------------------- Direct Track URL + Optional SqMusic Fallback ----------------------------

    def _sqmusic_track_url(self, track_id: str) -> TrackDownloadInfo:
        fb = self.config.get_settings().get("sqmusic_fallback") or {}
        if not fb.get("enabled") or not fb.get("base"):
            raise RuntimeError("SqMusic 兜底未开启")
        base = str(fb["base"]).rstrip("/")
        user = str(fb.get("user") or "")
        pw = str((self.config.get_secrets().get("sqmusic_fallback") or {}).get("password") or "")
        if not self._sq_token:
            login_body = json.dumps({"username": user, "password": pw, "device": "web"}).encode("utf-8")
            req = urllib.request.Request(
                base + "/api/config/login",
                data=login_body,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=10, context=legacy.CTX) as r:
                self._sq_token = json.loads(r.read().decode("utf-8", "ignore"))["data"]["tokenValue"]
        payload = json.dumps(
            {
                "plugName": "kw",
                "id": str(track_id),
                "brType": "KW_MP3_320",
                "brTypes": ["KW_MP3_320", "KW_MP3_128"],
            }
        ).encode("utf-8")
        req2 = urllib.request.Request(
            base + "/api/music/getDownloadUrl",
            data=payload,
            headers={"sqmusic": self._sq_token, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req2, timeout=25, context=legacy.CTX) as r:
            d = json.loads(r.read().decode("utf-8", "ignore"))
        if d.get("code") != 200:
            raise RuntimeError(f"SqMusic getDownloadUrl: {d.get('msg')}")
        data = d.get("data")
        u = data.get("url") if isinstance(data, dict) else data
        ul = str(u or "").lower()
        fmt = (
            "flac" if ("format$flac" in ul or ".flac" in ul)
            else "ogg" if ("format$ogg" in ul or ".ogg" in ul)
            else "mp3" if ("format$mp3" in ul or ".mp3" in ul)
            else "bin"
        )
        return TrackDownloadInfo(
            url=str(u),
            media_type=fmt,
            size=0,
            bit=str(data.get("bit") or "") if isinstance(data, dict) else "",
        )

    def track_url(self, track_id: str, force_refresh: bool = False) -> TrackDownloadInfo:
        direct_err: Optional[Exception] = None
        for br in ("320kmp3", "128kmp3"):
            try:
                url = (
                    "https://mobi.kuwo.cn/mobi.s?f=web&user=0"
                    "&source=kwplayer_ar_5.0.0.0_B_jiakong_vh.apk"
                    f"&type=convert_url_with_sign&rid={track_id}&br={br}"
                )
                raw = legacy.http_get(url, self._headers(), timeout=15).decode("utf-8", "ignore")
                d = json.loads(raw)
                data = d.get("data") or {}
                dl_url = str(data.get("url") or "")
                if d.get("code") == 200 and dl_url.startswith("http"):
                    fmt = str(data.get("format") or "mp3").lower()
                    bit = str(data.get("bitrate") or "")
                    dur = data.get("duration")
                    return TrackDownloadInfo(
                        url=dl_url,
                        media_type=fmt,
                        size=0,
                        bit=bit,
                        duration_sec=float(dur) if dur not in (None, "") else None,
                    )
                direct_err = RuntimeError(f"酷我直连未返回有效链接 code={d.get('code')} msg={d.get('msg')}")
            except Exception as ex:
                direct_err = ex

        # Optional SqMusic fallback (disabled by default)
        if (self.config.get_settings().get("sqmusic_fallback") or {}).get("enabled"):
            return self._sqmusic_track_url(track_id)
        raise direct_err or RuntimeError("酷我直链获取失败")

    def probe(self, album_id: str, sample_n: int = 10) -> ProbeResult:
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
        n = min(max(1, sample_n), len(eps))
        step = (len(eps) - 1) / float(n - 1) if n > 1 else 0.0
        idxs = sorted({min(len(eps) - 1, round(i * step)) for i in range(n)})
        sampled = [eps[i] for i in idxs]
        ok = 0
        short_cnt = 0
        details: List[Dict[str, Any]] = []
        for e in sampled:
            try:
                info = self.track_url(e.id)
                dur = info.duration_sec if info.duration_sec is not None else e.duration_sec
                if dur is not None and dur < 180:
                    short_cnt += 1
                ok += 1
                details.append({"index": e.index, "id": e.id, "ok": True, "duration_sec": dur, "bit": info.bit})
            except Exception as ex:
                details.append({"index": e.index, "id": e.id, "ok": False, "error": str(ex)})
        rate = ok / len(sampled) if sampled else 0.0
        suspected_preview = ok > 0 and (short_cnt / ok) >= 0.5
        if suspected_preview:
            verdict = f"疑似试听/切割版（{short_cnt}/{ok} 集时长 <180s），请先试听或换源"
        elif rate >= 0.9:
            verdict = f"可取 {ok}/{len(sampled)}，时长样本正常"
        elif rate > 0:
            verdict = f"部分可取 {ok}/{len(sampled)}"
        else:
            verdict = f"不可取 0/{len(sampled)}"
        return ProbeResult(
            source=self.name,
            album_id=album_id,
            sample_count=len(sampled),
            ok_count=ok,
            rate=round(rate, 4),
            suspected_preview=suspected_preview,
            verdict=verdict,
            details=details,
        )

    def account_status(self) -> AccountHealth:
        return AccountHealth(
            source=self.name,
            status="anonymous_ok",
            message="酷我源直连免登录可用（可选 SqMusic 兜底关闭中）"
            if not (self.config.get_settings().get("sqmusic_fallback") or {}).get("enabled")
            else "酷我源直连优先，已启用 SqMusic 可选兜底",
        )
