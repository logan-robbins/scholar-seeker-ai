"""Configuration for social monitoring service."""

import json
import os
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import List, Optional


CACHE_DIR = Path.home() / ".social_monitor"
PROFILES_PATH = CACHE_DIR / "profiles.json"
SEEN_POSTS_PATH = CACHE_DIR / "seen_posts.json"
AUTH_STATE_PATH = CACHE_DIR / "browser_state.json"
DEFAULT_CONFIG_PATH = CACHE_DIR / "config.json"


@dataclass
class MonitorConfig:
    # Polling intervals (seconds)
    poll_interval_seconds: int = 120  # default 2 minutes between poll cycles
    tier1_interval_seconds: int = 60  # top-tier accounts checked more often
    tier2_interval_seconds: int = 180  # mid-tier accounts
    tier3_interval_seconds: int = 300  # lower-priority accounts

    # Tier thresholds (follower counts)
    tier1_min_followers: int = 100_000
    tier2_min_followers: int = 10_000

    # Alert settings
    alert_desktop: bool = True
    alert_sound: bool = False
    alert_webhook_url: Optional[str] = None  # Slack/Discord incoming webhook
    alert_log_file: Optional[str] = None

    # Browser settings
    headless: bool = True
    browser_timeout_ms: int = 30_000

    # Platform settings
    platforms: List[str] = field(default_factory=lambda: ["twitter"])

    # Rate limiting
    min_delay_between_requests: float = 3.0  # seconds between page loads
    max_concurrent_checks: int = 1

    # Discovery
    seed_lists_urls: List[str] = field(default_factory=list)

    # Post age filter - ignore posts older than this many minutes
    max_post_age_minutes: int = 30

    # Computer Use settings (Claude vision-based monitoring)
    use_computer_use: bool = False  # when True, uses Claude vision instead of DOM scraping
    computer_use_scroll_pages: int = 1  # how many screenfuls to check per profile

    def save(self, path: Optional[Path] = None):
        path = path or DEFAULT_CONFIG_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2))

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "MonitorConfig":
        path = path or DEFAULT_CONFIG_PATH
        if path.exists():
            data = json.loads(path.read_text())
            return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        return cls()


def ensure_cache_dir():
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
