from __future__ import annotations

import math
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from app.adapters.legacy_audioget import audioget as legacy
from app.api.deps import get_container, require_auth
from app.engine.manifest import load_manifest

router = APIRouter(prefix="/api", tags=["search"], dependencies=[Depends(require_auth)])

_DISCOVER_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_DISCOVER_TTL = 600.0
_DETAIL_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_DETAIL_TTL = 600.0
_DISCOVER_CATEGORIES = [
    {"code": "", "name": "全部有声书"},
    {"code": "reci233", "name": "玄幻幻想"},
    {"code": "reci235", "name": "都市"},
    {"code": "reci231", "name": "言情"},
    {"code": "reci232", "name": "悬疑"},
    {"code": "reci1697", "name": "科幻"},
    {"code": "reci234", "name": "历史"},
    {"code": "wenxue", "name": "文学"},
    {"code": "reci238", "name": "武侠"},
]

_EP_NUMBER_RE = re.compile(r"(第\s*\d+\s*[集章节回话]|^\s*\d{1,5}\b|\bEP\s*\d+)", re.IGNORECASE)
_HINT_SKIP_WORDS = ("片花", "预告", "主题曲", "新书", "广告", "福利说明", "推荐")


def _mark_skip_hints(episodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Advisory skip candidates ONLY (PRD §5.4: NEVER auto-delete by keyword!)."""
    total = len(episodes)
    for i, ep in enumerate(episodes):
        title = str(ep.get("title") or "")
        dur = ep.get("duration_sec")
        is_edge = i < 3 or (total > 3 and i >= total - 3)
        short = dur is not None and dur < 180
        no_num = not bool(_EP_NUMBER_RE.search(title))
        has_hint = any(w in title for w in _HINT_SKIP_WORDS)
        ep["is_edge"] = is_edge
        ep["skip_candidate"] = bool((is_edge and (short or has_hint)) or (short and no_num))
        if ep["skip_candidate"]:
            reasons = []
            if is_edge:
                reasons.append("首尾")
            if short:
                reasons.append(f"短时{int(dur)}s")
            if no_num:
                reasons.append("无集号格式")
            if has_hint:
                reasons.append("含片花/预告提示词")
            ep["skip_reason_hint"] = "、".join(reasons)
        else:
            ep["skip_reason_hint"] = ""
    return episodes


_AUDIOBOOK_META_RE = re.compile(r"(说书|演播|有声|多播|多人|剧社|工作室|评书|完结)")


_SRC_FOLDER_SUFFIX_RE = re.compile(r"\[(?:xima|qqvip|kw)-[^\]]+\]$")


def _clean_title_core(text: str) -> str:
    head = re.split(r"[丨|｜(\[【]", str(text or ""))[0]
    return re.sub(r"[\s·•\-_:：《》]+", "", head).lower()


def _extract_folder_parts(folder_name: str) -> Tuple[str, str]:
    base = _SRC_FOLDER_SUFFIX_RE.sub("", str(folder_name or "").strip()).strip()
    if " - " in base:
        t_part, n_part = base.split(" - ", 1)
    else:
        t_part, n_part = base, ""
    return _clean_title_core(t_part), n_part.strip().lower()


def _narrator_compatible(a: str, b: str) -> bool:
    na = re.sub(r"(讲故事|演播|有声剧|工作室|广播剧)", "", str(a or "")).strip().lower()
    nb = re.sub(r"(讲故事|演播|有声剧|工作室|广播剧)", "", str(b or "")).strip().lower()
    if not na or not nb:
        return True
    return na in nb or nb in na


def _scan_zone_index(root: Path) -> Tuple[Set[Tuple[str, str]], List[Tuple[str, str, str]]]:
    keys: Set[Tuple[str, str]] = set()
    entries: List[Tuple[str, str, str]] = []
    if not root.is_dir():
        return keys, entries
    try:
        for entry in root.iterdir():
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            f_core, f_narr = _extract_folder_parts(entry.name)
            m = load_manifest(entry)
            if m:
                src_m = str(m.get("source") or "")
                aid_m = str(m.get("album_id") or "")
                if src_m and aid_m:
                    keys.add((src_m, aid_m))
                m_core = _clean_title_core(str(m.get("title") or ""))
                m_narr = str(m.get("narrator") or "").strip().lower() or f_narr
                if m_core:
                    entries.append((m_core, m_narr, entry.name.strip().lower()))
            if f_core:
                entries.append((f_core, f_narr, entry.name.strip().lower()))
    except OSError:
        pass
    return keys, entries


def _match_zone(
    src: str,
    aid: str,
    title_low: str,
    title_core: str,
    narrator_low: str,
    keys: Set[Tuple[str, str]],
    entries: List[Tuple[str, str, str]],
) -> Optional[str]:
    """Return 'exact', 'same_narrator', 'title_only', or None."""
    if (src, aid) in keys:
        return "exact"
    for f_core, f_narr, f_raw in entries:
        if len(title_core) >= 2 and title_core == f_core:
            return "same_narrator" if _narrator_compatible(narrator_low, f_narr) else "title_only"
        if len(title_low) >= 4 and title_low == f_raw:
            return "same_narrator"
    return None


def _annotate_local_status(container: Any, items: List[Dict[str, Any]]) -> None:
    lib_keys, lib_entries = _scan_zone_index(container.path_guard.library_root)
    separate_staging = container.path_guard.staging_root != container.path_guard.library_root
    stg_keys, stg_entries = (
        _scan_zone_index(container.path_guard.staging_root) if separate_staging else (set(), [])
    )

    dl_keys: Set[Tuple[str, str]] = set()
    dl_entries: List[Tuple[str, str, str]] = []
    for t in container.db.list_tasks(limit=200):
        if t.get("task_type") == "trial":
            continue
        if t.get("status") not in ("created", "running", "reconciling", "paused"):
            continue
        tsrc = str(t.get("source") or "")
        taid = str(t.get("album_id") or "")
        if tsrc and taid:
            dl_keys.add((tsrc, taid))
        tcore = _clean_title_core(str(t.get("title") or ""))
        tnarr = str(t.get("narrator") or "").strip().lower()
        if tcore:
            dl_entries.append((tcore, tnarr, str(t.get("title") or "").strip().lower()))

    for d in items:
        src = str(d.get("source") or "")
        aid = str(d.get("id") or "")
        t_raw = str(d.get("title") or "").strip().lower()
        t_core = _clean_title_core(t_raw)
        narr = str(d.get("narrator") or "").strip().lower()

        m_dl = _match_zone(src, aid, t_raw, t_core, narr, dl_keys, dl_entries)
        if m_dl:
            d["in_library"] = False
            d["local_status"] = "downloading"
            d["local_label"] = "下载中" if m_dl != "title_only" else "同名在途"
            continue

        m_lib = _match_zone(src, aid, t_raw, t_core, narr, lib_keys, lib_entries)
        if m_lib:
            d["in_library"] = True
            d["local_status"] = "library"
            d["local_label"] = "已在库" if m_lib != "title_only" else "同名在库"
            continue

        d["in_library"] = False
        if separate_staging:
            m_stg = _match_zone(src, aid, t_raw, t_core, narr, stg_keys, stg_entries)
            if m_stg:
                d["local_status"] = "staging"
                d["local_label"] = "已下载" if m_stg != "title_only" else "同名已下"
                continue

        d["local_status"] = None
        d["local_label"] = ""


def _compute_smart_score(item: Dict[str, Any], query: str) -> float:
    q_raw = str(query or "").strip().lower()
    q_core = _clean_title_core(query)
    title = str(item.get("title") or "")
    t_low = title.lower()
    t_core = _clean_title_core(title)
    narrator = str(item.get("narrator") or "").lower()

    score = 0.0
    if q_core and t_core == q_core:
        score += 1000.0
    elif q_raw and t_low.startswith(q_raw):
        score += 750.0
    elif q_raw and q_raw in t_low:
        score += 600.0
    elif q_core and (q_core in t_core or (t_core and t_core in q_core)):
        score += 450.0

    if q_raw and q_raw in narrator:
        score += 350.0

    ep = item.get("episode_count")
    if ep is not None:
        ep_n = int(ep)
        if ep_n >= 100:
            score += 220.0
        elif ep_n >= 20:
            score += 140.0
        elif ep_n >= 5:
            score += 60.0
        elif ep_n <= 3:
            score -= 150.0
    else:
        meta_txt = f"{title} {item.get('narrator') or ''}"
        score += 100.0 if _AUDIOBOOK_META_RE.search(meta_txt) else 20.0

    play = item.get("play_count")
    if play is not None and int(play) > 0:
        score += min(300.0, math.log10(max(1, int(play))) * 35.0)
    elif ep is not None and int(ep) >= 10:
        # QQ Music public search omits play_count: give a fair neutral popularity baseline
        score += 140.0

    rating = item.get("score")
    if rating:
        score += float(rating) * 10.0

    return round(score, 2)


def _sort_search_results(results: List[Dict[str, Any]], sort: str) -> List[Dict[str, Any]]:
    if sort == "play_count":
        return sorted(
            results,
            key=lambda d: (
                1 if d.get("play_count") is not None else 0,
                int(d.get("play_count") or 0),
                int(d.get("episode_count") or 0),
                float(d.get("smart_score") or 0.0),
            ),
            reverse=True,
        )
    if sort == "episode_count":
        return sorted(
            results,
            key=lambda d: (
                1 if d.get("episode_count") is not None else 0,
                int(d.get("episode_count") or 0),
                int(d.get("play_count") or 0),
                float(d.get("smart_score") or 0.0),
            ),
            reverse=True,
        )
    if sort == "score":
        return sorted(
            results,
            key=lambda d: (
                1 if d.get("score") else 0,
                float(d.get("score") or 0.0),
                int(d.get("play_count") or 0),
                float(d.get("smart_score") or 0.0),
            ),
            reverse=True,
        )
    if sort == "publish_date":
        return sorted(
            results,
            key=lambda d: (str(d.get("publish_date") or ""), float(d.get("smart_score") or 0.0)),
            reverse=True,
        )
    return sorted(
        results,
        key=lambda d: (
            float(d.get("smart_score") or 0.0),
            int(d.get("play_count") or 0),
            int(d.get("episode_count") or 0),
        ),
        reverse=True,
    )


@router.get("/search")
def search(
    request: Request,
    q: str = Query(..., min_length=1),
    src: str = Query(default="all", pattern="^(all|xima|kw|qqvip)$"),
    page: int = Query(default=1, ge=1),
    sort: str = Query(default="smart", pattern="^(smart|play_count|episode_count|score|publish_date)$"),
) -> Dict[str, Any]:
    container = get_container(request)
    target_sources = list(container.adapters.keys()) if src == "all" else [src]
    results: List[Dict[str, Any]] = []
    errors: Dict[str, str] = {}

    for sname in target_sources:
        adapter = container.adapters.get(sname)
        if not adapter:
            continue
        try:
            items = adapter.search(q, page=page)
            for it in items:
                d = it.to_dict()
                if it.source == "qqvip" and d.get("play_count") is None:
                    d["play_count_label"] = "无数据"
                d["smart_score"] = _compute_smart_score(d, q)
                results.append(d)
        except Exception as ex:
            errors[sname] = str(ex)

    _annotate_local_status(container, results)
    results = _sort_search_results(results, sort)
    return {"query": q, "src": src, "page": page, "sort": sort, "results": results, "errors": errors}


_QQ_CHILD_FILTER_RE = re.compile(r"(儿歌|宝宝巴士|睡前故事|晚安妈妈|晚安爸爸|早教|幼儿园|启蒙|贝乐虎|布鲁伊|猫和老鼠|亲子|童话|儿童)")


@router.get("/discover")
def discover_audiobooks(
    request: Request,
    source: str = Query(default="xima", pattern="^(xima|qqvip)$"),
    tab: str = Query(default="hot", pattern="^(hot|classic|latest|all|novel)$"),
    subcategory: str = Query(default=""),
    page: int = Query(default=1, ge=1, le=20),
) -> Dict[str, Any]:
    """Anonymous hot/classic audiobook recommendations & rankings with cover and metadata."""
    container = get_container(request)
    now = time.time()

    if source == "qqvip":
        cache_key = "qqvip:top75"
        cached = _DISCOVER_CACHE.get(cache_key)
        if cached and (now - cached[0] < _DISCOVER_TTL):
            all_items = cached[1]["items"]
        else:
            qq = container.adapters.get("qqvip")
            musicu_fn = getattr(qq, "_musicu", None) if qq else None
            if not callable(musicu_fn):
                raise HTTPException(status_code=503, detail="QQ音乐适配器不可用")
            try:
                r = musicu_fn(
                    {
                        "comm": {"ct": 24, "cv": 0},
                        "req": {
                            "module": "musicToplist.ToplistInfoServer",
                            "method": "GetDetail",
                            "param": {"topId": 75, "offset": 0, "num": 100},
                        },
                    }
                )
                d = (r.get("req") or {}).get("data", {}).get("data") or {}
                songs = d.get("song") or []
            except Exception as ex:
                raise HTTPException(status_code=502, detail=f"获取 QQ音乐有声榜失败：{ex}")

            all_items = []
            for s in songs:
                amid = str(s.get("albumMid") or "")
                if not amid:
                    continue
                cover = str(s.get("cover") or f"https://y.qq.com/music/photo_new/T002R300x300M000{amid}.jpg")
                all_items.append(
                    {
                        "id": amid,
                        "source": "qqvip",
                        "rank": s.get("rank"),
                        "title": str(s.get("title") or ""),
                        "narrator": str(s.get("singerName") or ""),
                        "episode_count": None,
                        "play_count": None,
                        "cover_url": cover,
                        "is_paid": False,
                        "is_finished": False,
                    }
                )
            if all_items:
                _DISCOVER_CACHE[cache_key] = (now, {"items": all_items})

        filtered = (
            [it for it in all_items if not _QQ_CHILD_FILTER_RE.search(f"{it['title']} {it['narrator']}")]
            if tab == "novel"
            else list(all_items)
        )
        per_page = 24
        start = (page - 1) * per_page
        raw_payload = {
            "source": "qqvip",
            "tab": tab,
            "subcategory": "",
            "page": page,
            "total": len(filtered),
            "categories": [],
            "items": filtered[start : start + per_page],
        }
    else:
        sort_map = {"hot": 2, "classic": 3, "latest": 1}
        sort_val = sort_map.get(tab, 2)
        cache_key = f"xima:{tab}:{subcategory}:{page}"
        cached = _DISCOVER_CACHE.get(cache_key)
        if cached and (now - cached[0] < _DISCOVER_TTL):
            raw_payload = cached[1]
        else:
            url = (
                "https://www.ximalaya.com/revision/category/queryCategoryPageAlbums"
                f"?category=youshengshu&subcategory={subcategory}&meta=&sort={sort_val}&page={page}&perPage=24"
            )
            try:
                body = legacy.http_get_json(
                    url,
                    {"User-Agent": legacy.UA_XIMA, "Referer": "https://www.ximalaya.com/youshengshu/"},
                    timeout=12,
                )
                if body.get("ret") not in (None, 200) and not (body.get("data") or {}).get("albums"):
                    raise RuntimeError(f"ret={body.get('ret')} {body.get('msg') or ''}")
                data = body.get("data") or {}
                albums_raw = data.get("albums") or []
            except Exception as ex:
                raise HTTPException(status_code=502, detail=f"获取榜单失败：{ex}")

            items: List[Dict[str, Any]] = []
            for a in albums_raw:
                cover = str(a.get("coverPath") or "")
                if cover.startswith("//"):
                    cover = "https:" + cover
                is_fin = a.get("isFinished")
                items.append(
                    {
                        "id": str(a.get("albumId") or ""),
                        "source": "xima",
                        "title": str(a.get("title") or ""),
                        "narrator": str(a.get("anchorName") or ""),
                        "episode_count": int(a.get("trackCount") or 0) or None,
                        "play_count": int(a.get("playCount") or 0) or None,
                        "cover_url": cover,
                        "is_paid": bool(a.get("isPaid")),
                        "is_finished": is_fin == 2,
                        "link": f"https://www.ximalaya.com{a.get('link') or ''}",
                    }
                )
            raw_payload = {
                "source": "xima",
                "tab": tab,
                "subcategory": subcategory,
                "page": page,
                "total": int(data.get("total") or len(items)),
                "categories": _DISCOVER_CATEGORIES,
                "items": items,
            }
            if items:
                _DISCOVER_CACHE[cache_key] = (now, raw_payload)

    enriched = [dict(it) for it in raw_payload["items"]]
    _annotate_local_status(container, enriched)
    return {**raw_payload, "items": enriched}


@router.get("/albums/{src}/{album_id}/detail")
def album_detail(src: str, album_id: str, request: Request) -> Dict[str, Any]:
    """Fetch album synopsis and metadata cleanly for UI detail drawer/modal."""
    container = get_container(request)
    adapter = container.adapters.get(src)
    if not adapter:
        raise HTTPException(status_code=404, detail=f"未知源：{src}")
    key = f"{src}:{album_id}"
    now = time.time()
    cached = _DETAIL_CACHE.get(key)
    if cached and (now - cached[0] < _DETAIL_TTL):
        return cached[1]
    detail_fn = getattr(adapter, "album_detail", None)
    if not callable(detail_fn):
        return {"source": src, "album_id": album_id, "intro": ""}
    try:
        info = detail_fn(album_id) or {}
    except Exception as ex:
        raise HTTPException(status_code=502, detail=f"获取简介失败：{ex}")
    payload: Dict[str, Any] = {
        "source": src,
        "album_id": str(album_id),
        "title": str(info.get("title") or ""),
        "narrator": str(info.get("narrator") or ""),
        "cover_url": str(info.get("cover_url") or ""),
        "intro": str(info.get("intro") or ""),
        "publish_date": str(info.get("publish_date") or ""),
        "episode_count": info.get("episode_count"),
        "play_count": info.get("play_count"),
        "is_finished": info.get("is_finished"),
        "produce_team": str(info.get("produce_team") or ""),
        "tags": info.get("tags") or [],
    }
    _DETAIL_CACHE[key] = (now, payload)
    return payload


@router.get("/albums/{src}/{album_id}/episodes")
def album_episodes(src: str, album_id: str, request: Request) -> Dict[str, Any]:
    container = get_container(request)
    adapter = container.adapters.get(src)
    if not adapter:
        raise HTTPException(status_code=404, detail=f"未知源：{src}")
    try:
        title, eps = adapter.episodes(album_id)
    except Exception as ex:
        raise HTTPException(status_code=502, detail=f"获取剧集失败：{ex}")
    ep_dicts = _mark_skip_hints([e.to_dict() for e in eps])
    return {
        "source": src,
        "album_id": album_id,
        "title": title,
        "total": len(ep_dicts),
        "episodes": ep_dicts,
    }


class ProbeRequest(BaseModel):
    sample_n: int = 20


@router.post("/albums/{src}/{album_id}/probe")
def probe_album(
    src: str,
    album_id: str,
    request: Request,
    body: ProbeRequest = ProbeRequest(),
) -> Dict[str, Any]:
    container = get_container(request)
    adapter = container.adapters.get(src)
    if not adapter:
        raise HTTPException(status_code=404, detail=f"未知源：{src}")
    try:
        res = adapter.probe(album_id, sample_n=max(1, min(50, body.sample_n)))
    except Exception as ex:
        raise HTTPException(status_code=502, detail=f"探针执行失败：{ex}")
    return res.to_dict()
