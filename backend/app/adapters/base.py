from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple

from app.adapters.legacy_audioget import audioget as legacy_audioget

LoginExpired = legacy_audioget.LoginExpired


class TrackPermissionDenied(RuntimeError):
    """The platform explicitly denied this chapter for the current account."""


class RiskSignalError(RuntimeError):
    """Raised when upstream returns a rate-limit / risk-control signal."""


@dataclass
class AlbumSummary:
    id: str
    source: str
    title: str
    narrator: str = ""
    episode_count: Optional[int] = None
    publish_date: str = ""
    play_count: Optional[int] = None
    score: Optional[float] = None
    comment_count: Optional[int] = None
    cover_url: str = ""
    intro: str = ""
    raw_extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TrackInfo:
    id: str
    index: int
    title: str
    is_paid: bool = False
    duration_sec: Optional[float] = None
    size_bytes: int = 0
    action_alert: Optional[int] = None
    action_msgid: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TrackDownloadInfo:
    url: str
    media_type: str
    size: int = 0
    bit: str = ""
    duration_sec: Optional[float] = None


@dataclass
class ProbeResult:
    source: str
    album_id: str
    sample_count: int
    ok_count: int
    rate: float
    verdict: str
    ximalaya_exclusive_suspected: bool = False
    suspected_preview: bool = False
    details: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class AccountHealth:
    source: str
    status: str  # ok | expired | unconfigured | risk_limited | anonymous_ok
    message: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class SourceAdapter(ABC):
    name: str
    display_name: str
    capabilities: Dict[str, bool] = {
        "supports_music": False,
        "supports_qr_login": False,
        "supports_probe": True,
        "requires_auth_for_download": False,
    }

    @abstractmethod
    def search(self, keyword: str, page: int = 1) -> List[AlbumSummary]:
        raise NotImplementedError

    @abstractmethod
    def episodes(self, album_id: str) -> Tuple[str, List[TrackInfo]]:
        """Return (album_title, track_list)."""
        raise NotImplementedError

    @abstractmethod
    def probe(self, album_id: str, sample_n: int = 20) -> ProbeResult:
        raise NotImplementedError

    def plan(self, track_ids: List[str]) -> None:
        """Optional hook called before each download round for batch prefetching."""
        return None

    @abstractmethod
    def track_url(self, track_id: str, force_refresh: bool = False) -> TrackDownloadInfo:
        raise NotImplementedError

    def verify_file(self, path: str, info: TrackDownloadInfo) -> None:
        return None

    def album_detail(self, album_id: str) -> Dict[str, Any]:
        """Optional metadata & synopsis lookup (best-effort)."""
        return {"album_id": str(album_id)}

    @abstractmethod
    def account_status(self) -> AccountHealth:
        raise NotImplementedError
