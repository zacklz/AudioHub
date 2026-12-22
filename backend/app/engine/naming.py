from __future__ import annotations

import re
from typing import Any, Optional

from app.adapters.legacy_audioget import audioget as legacy

_TITLE_SPLIT_RE = re.compile(r"[丨|｜【\[]")
_PROMO_BRACKET_INNER_RE = re.compile(
    r"(订阅|转发|好评|点赞|喜欢|推荐|加更|播完|上线|上架|热播|热推|追过|养肥|好书|爆更|福利|感谢|评论|"
    r"打call|微信|公众号|加群|在路上|小时后|迟到的|求月票|求分享|V[:：]|免费|全集|完结|有声|《[^》]+》)",
    re.IGNORECASE,
)
_LEADING_BRACKET_RE = re.compile(r"^\s*([(\[（【]([^)\]）】]+)[)\]）】])\s*")
_TRAILING_BRACKET_RE = re.compile(r"\s*([(\[（【]([^)\]）】]+)[)\]）】])\s*$")
_REDUNDANT_NUM_PREFIX_RE = re.compile(r"^(?:片花\s*[+＋]\s*)?0*\d{1,5}\s*[-_.：:]+\s*(?=[^\s])")
_SPACE_NUM_PREFIX_RE = re.compile(r"^(?:片花\s*[+＋]\s*)?0*\d{1,5}\s+(?=[\u4e00-\u9fffA-Za-z])")
_AUTHOR_HINT_RE = re.compile(r"(?:作者|原著)\s*[:：]\s*([^\s，,。；;、|/｜丨\n]{1,24})")


def sanitize_filename_part(val: Any, fallback: str = "") -> str:
    s = str(val or "").strip()
    if not s:
        return fallback
    return legacy.safe_name(s)


def clean_book_title(title: Any) -> str:
    """Extract clean core book title by stripping platform promo suffixes and wrapping 《》."""
    raw = str(title or "").strip()
    if not raw:
        return ""
    head = _TITLE_SPLIT_RE.split(raw)[0].strip()
    while True:
        m = _TRAILING_BRACKET_RE.search(head)
        if m and _PROMO_BRACKET_INNER_RE.search(m.group(2)):
            head = head[: m.start()].strip()
        else:
            break
    if head.startswith("《") and head.endswith("》") and len(head) > 2:
        head = head[1:-1].strip()
    return head or raw


def extract_author_hint(raw_title: str = "", intro: str = "") -> str:
    """Conservatively extract author only when explicitly labeled (作者：/原著：)."""
    for text in (raw_title, intro):
        m = _AUTHOR_HINT_RE.search(str(text or ""))
        if m:
            cand = m.group(1).strip("《》()（）【】[] ")
            if cand:
                return cand
    return ""


def clean_episode_title(
    ep_title: Any,
    *,
    book_title: str = "",
    index: Optional[int] = None,
) -> str:
    """Clean promo bracket tails, repeated book-title prefixes, and duplicate leading episode numbers."""
    raw = str(ep_title or "").strip()
    if not raw:
        return f"第{index}集" if index is not None else ""

    s = raw
    # 1. Strip promo/ad bracket blocks at head or tail (preserving normal subtitle brackets like （上）/（番外）)
    while True:
        m_lead = _LEADING_BRACKET_RE.match(s)
        if m_lead and _PROMO_BRACKET_INNER_RE.search(m_lead.group(2)):
            s = s[m_lead.end() :].strip()
            continue
        m_tail = _TRAILING_BRACKET_RE.search(s)
        if m_tail and _PROMO_BRACKET_INNER_RE.search(m_tail.group(2)):
            s = s[: m_tail.start()].strip()
            continue
        break

    # 2. Strip repeated book title prefix (e.g., '《书名》...', '书名 ...')
    core = clean_book_title(book_title)
    candidates = []
    if core:
        candidates.append(core)
    raw_book = str(book_title or "").strip()
    if raw_book and raw_book != core:
        candidates.append(raw_book)
    for b in candidates:
        pat = re.compile(rf"^\s*《?\s*{re.escape(b)}\s*》?\s*[-_:：·|｜丨\s]*", re.IGNORECASE)
        stripped = pat.sub("", s, count=1).strip()
        if stripped:
            s = stripped
            break

    # 3. Strip duplicate numeric prefix (e.g., '002-鬼医凤九' -> '鬼医凤九', keeping '第1集 初来乍到' / '七宗罪1')
    m_num = _REDUNDANT_NUM_PREFIX_RE.match(s)
    if m_num:
        rest = s[m_num.end() :].strip()
        if rest and not rest[0] in "集章节回话部卷":
            s = rest
    else:
        m_sp = _SPACE_NUM_PREFIX_RE.match(s)
        if m_sp:
            rest = s[m_sp.end() :].strip()
            if rest:
                s = rest

    if not s:
        return raw
    return s


def render_folder_name(
    template: str,
    *,
    title: str,
    narrator: str = "",
    source: str = "",
    album_id: str = "",
    auto_clean: bool = False,
) -> str:
    """Render folder name from settings.folder_template (default '{title} - {narrator}')."""
    display_title = clean_book_title(title) if auto_clean else str(title or "")
    safe_title = sanitize_filename_part(display_title or album_id, "untitled")
    safe_narrator = sanitize_filename_part(narrator, "")
    tmpl = (template or "{title} - {narrator}").strip()
    if not safe_narrator and "{narrator}" in tmpl:
        return f"{safe_title}[{source}-{album_id}]" if source and album_id else safe_title
    try:
        rendered = tmpl.format(
            title=safe_title,
            narrator=safe_narrator,
            source=sanitize_filename_part(source, ""),
            album_id=sanitize_filename_part(album_id, ""),
        )
    except Exception:
        rendered = f"{safe_title} - {safe_narrator}" if safe_narrator else safe_title
    rendered = re.sub(r"^\s*[-_]+\s*|\s*[-_]+\s*$", "", rendered).strip()
    return sanitize_filename_part(rendered, safe_title)


def render_episode_base(
    template: str,
    *,
    index: int,
    title: str = "",
    album: str = "",
    narrator: str = "",
    auto_clean: bool = False,
) -> str:
    """Render episode filename base (without extension) from settings.naming_template."""
    cleaned_ep = clean_episode_title(title, book_title=album, index=index) if auto_clean else str(title or "")
    cleaned_album = clean_book_title(album) if auto_clean else str(album or "")
    safe_title = sanitize_filename_part(cleaned_ep, "")
    safe_album = sanitize_filename_part(cleaned_album, "")
    safe_narrator = sanitize_filename_part(narrator, "")
    tmpl = (template or "{index:04d} - {title}").strip()
    if not safe_title and "{title}" in tmpl:
        # Remove empty separator right before {title}
        tmpl = re.sub(r"[-_\s]*\{title\}", "", tmpl).strip() or "{index:04d}"
    try:
        rendered = tmpl.format(
            index=int(index),
            title=safe_title,
            album=safe_album,
            narrator=safe_narrator,
        )
    except Exception:
        rendered = f"{int(index):04d} - {safe_title}" if safe_title else f"{int(index):04d}"
    rendered = re.sub(r"^\s*[-_]+\s*|\s*[-_]+\s*$", "", rendered).strip()
    return sanitize_filename_part(rendered, f"{int(index):04d}")
