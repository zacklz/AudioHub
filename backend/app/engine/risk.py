from __future__ import annotations

import random
from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional

# Strictly solidified PRD §5.3 defaults (DO NOT speed up without explicit user approval)
RISK_SIGNAL_KEYWORDS = ("1001", "3005", "系统繁忙", "频繁", "风控", "freq", "risk")
COOLDOWN_SCHEDULE_SEC: List[int] = [120, 240, 480, 900]


@dataclass
class RateLimitParams:
    sleep_sec: float
    batch_size: int
    batch_pause_sec: float
    max_per_run: int
    max_rounds: int = 6
    max_attempts: int = 8
    jitter_ratio: float = 0.6
    daily_limit: Optional[int] = None
    max_per_run_pause_min: int = 10
    min_duration_sec: int = 180
    transcode_kbps: int = 320
    cdn_workers: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def default_rate_limit(
    source: str,
    total_episodes: int = 0,
    profile: str = "conservative",
    overrides: Optional[Dict[str, Any]] = None,
    qq_daily_limit: int = 1300,
) -> RateLimitParams:
    """Resolve PRD §5.3 default rate-limit parameters with distinct conservative, standard, and fast tiers."""
    if profile == "fast":
        if source == "xima":
            p = RateLimitParams(
                sleep_sec=0.6,
                batch_size=60,
                batch_pause_sec=12.0,
                max_per_run=500,
                max_per_run_pause_min=2,
                cdn_workers=3,
            )
        elif source == "qqvip":
            p = RateLimitParams(
                sleep_sec=0.2,
                batch_size=100,
                batch_pause_sec=5.0,
                max_per_run=min(1300, int(qq_daily_limit)),
                daily_limit=int(qq_daily_limit),
                max_per_run_pause_min=2,
                cdn_workers=4,
            )
        elif source == "kw":
            p = RateLimitParams(
                sleep_sec=0.2,
                batch_size=100,
                batch_pause_sec=5.0,
                max_per_run=1000,
                max_per_run_pause_min=2,
                cdn_workers=4,
            )
        else:
            p = RateLimitParams(
                sleep_sec=0.3,
                batch_size=60,
                batch_pause_sec=5.0,
                max_per_run=500,
                max_per_run_pause_min=2,
                cdn_workers=3,
            )
    elif source == "xima":
        if total_episodes > 200:
            if profile == "standard":
                p = RateLimitParams(
                    sleep_sec=5.0,
                    batch_size=30,
                    batch_pause_sec=110.0,
                    max_per_run=150,
                    max_per_run_pause_min=10,
                )
            else:
                # PRD §5.3 conservative default for large Ximalaya batches (>200)
                p = RateLimitParams(
                    sleep_sec=8.0,
                    batch_size=30,
                    batch_pause_sec=150.0,
                    max_per_run=100,
                    max_per_run_pause_min=15,
                )
        else:
            if profile == "standard":
                p = RateLimitParams(
                    sleep_sec=1.5,
                    batch_size=30,
                    batch_pause_sec=60.0,
                    max_per_run=200,
                    max_per_run_pause_min=5,
                )
            else:
                p = RateLimitParams(
                    sleep_sec=4.0,
                    batch_size=30,
                    batch_pause_sec=90.0,
                    max_per_run=100,
                    max_per_run_pause_min=10,
                )
    elif source == "qqvip":
        if profile == "standard":
            p = RateLimitParams(
                sleep_sec=0.8,
                batch_size=40,
                batch_pause_sec=15.0,
                max_per_run=min(1300, int(qq_daily_limit)),
                daily_limit=int(qq_daily_limit),
                max_per_run_pause_min=3,
                cdn_workers=3,
            )
        else:
            p = RateLimitParams(
                sleep_sec=4.0,
                batch_size=30,
                batch_pause_sec=120.0,
                max_per_run=min(650, int(qq_daily_limit)),
                daily_limit=int(qq_daily_limit),
                max_per_run_pause_min=10,
            )
    elif source == "kw":
        if profile == "standard":
            p = RateLimitParams(
                sleep_sec=1.0,
                batch_size=30,
                batch_pause_sec=45.0,
                max_per_run=400,
                max_per_run_pause_min=5,
            )
        else:
            p = RateLimitParams(
                sleep_sec=2.0,
                batch_size=30,
                batch_pause_sec=60.0,
                max_per_run=200,
                max_per_run_pause_min=5,
            )
    else:
        p = RateLimitParams(
            sleep_sec=2.0,
            batch_size=30,
            batch_pause_sec=60.0,
            max_per_run=200,
            max_per_run_pause_min=5,
        )

    if profile == "custom" and overrides:
        for k in (
            "sleep_sec",
            "batch_size",
            "batch_pause_sec",
            "max_per_run",
            "max_per_run_pause_min",
            "max_rounds",
            "max_attempts",
            "daily_limit",
            "min_duration_sec",
            "transcode_kbps",
            "cdn_workers",
        ):
            if k in overrides and overrides[k] is not None:
                setattr(p, k, overrides[k])
    elif overrides:
        for k in ("min_duration_sec", "transcode_kbps", "max_rounds", "max_attempts"):
            if k in overrides and overrides[k] is not None:
                setattr(p, k, overrides[k])
    p.cdn_workers = max(1, min(6, int(getattr(p, "cdn_workers", 1) or 1)))
    return p


def is_risk_signal(message: str) -> bool:
    low = (message or "").lower()
    return any(sig in low for sig in RISK_SIGNAL_KEYWORDS)


def jittered_sleep(base_sec: float, jitter_ratio: float = 0.6, rng: Optional[random.Random] = None) -> float:
    r = rng or random
    low = max(0.0, 1.0 - jitter_ratio * 0.5)
    high = 1.0 + jitter_ratio
    return max(0.0, base_sec * r.uniform(low, high))


class RiskController:
    """Tracks consecutive risk signals and returns exponential cooldown seconds (120→240→480→900s).

    Once capped at 900s and still failing, signals should_pause=True so tasks never infinite-loop.
    """

    def __init__(self, schedule: Optional[List[int]] = None) -> None:
        self.schedule = list(schedule or COOLDOWN_SCHEDULE_SEC)
        self.streak = 0
        self.in_cooldown_probe = False

    def record_success(self) -> None:
        self.streak = 0
        self.in_cooldown_probe = False

    def record_risk_signal(self) -> Dict[str, Any]:
        """Return {'cooldown_sec': int, 'should_pause': bool, 'streak': int}."""
        self.streak += 1
        self.in_cooldown_probe = True
        if self.streak > len(self.schedule):
            return {
                "cooldown_sec": self.schedule[-1],
                "should_pause": True,
                "streak": self.streak,
            }
        return {
            "cooldown_sec": self.schedule[self.streak - 1],
            "should_pause": False,
            "streak": self.streak,
        }


def is_power_of_two_stub(size: int) -> bool:
    """Detect common CDN truncated stub sizes (e.g. 4096, 2097152, 5242880)."""
    if size <= 0:
        return False
    if size in (4096, 2097152, 5242880):
        return True
    return size >= 1024 and (size & (size - 1)) == 0
