"""Profile manager for discovering and maintaining high-value accounts to watch."""

import json
import logging
from pathlib import Path
from typing import List, Optional, Dict

from .config import PROFILES_PATH, CACHE_DIR, MonitorConfig
from .models import Profile

logger = logging.getLogger(__name__)

# Curated seed list of high-value AI/ML accounts on LinkedIn
SEED_PROFILES_LINKEDIN = [
    Profile(
        handle="karpathy",
        platform="linkedin",
        display_name="Andrej Karpathy",
        follower_count=900_000,
        tier=1,
        tags=["ai", "ml", "openai-alum", "tesla-alum"],
        profile_url="https://www.linkedin.com/in/andrej-karpathy-9a650716/",
    ),
    Profile(
        handle="andrewyng",
        platform="linkedin",
        display_name="Andrew Ng",
        follower_count=3_500_000,
        tier=1,
        tags=["ai", "ml", "coursera", "professor"],
        profile_url="https://www.linkedin.com/in/andrewyng/",
    ),
    Profile(
        handle="drjimfan",
        platform="linkedin",
        display_name="Jim Fan",
        follower_count=200_000,
        tier=1,
        tags=["ai", "nvidia", "researcher"],
        profile_url="https://www.linkedin.com/in/drjimfan/",
    ),
    Profile(
        handle="chiphuyen",
        platform="linkedin",
        display_name="Chip Huyen",
        follower_count=300_000,
        tier=1,
        tags=["ai", "ml", "mlops", "author"],
        profile_url="https://www.linkedin.com/in/chiphuyen/",
    ),
    Profile(
        handle="sarahguo",
        platform="linkedin",
        display_name="Sarah Guo",
        follower_count=150_000,
        tier=1,
        tags=["ai", "vc", "investor"],
        profile_url="https://www.linkedin.com/in/sarah-guo/",
    ),
]

# Curated seed list of high-value AI/ML accounts on Twitter/X
# These are well-known figures whose posts get massive engagement
SEED_PROFILES_TWITTER = [
    Profile(
        handle="@karpathy",
        platform="twitter",
        display_name="Andrej Karpathy",
        follower_count=1_000_000,
        tier=1,
        tags=["ai", "ml", "openai-alum", "tesla-alum"],
        profile_url="https://x.com/karpathy",
    ),
    Profile(
        handle="@ylecun",
        platform="twitter",
        display_name="Yann LeCun",
        follower_count=800_000,
        tier=1,
        tags=["ai", "ml", "meta", "professor"],
        profile_url="https://x.com/ylecun",
    ),
    Profile(
        handle="@AndrewYNg",
        platform="twitter",
        display_name="Andrew Ng",
        follower_count=900_000,
        tier=1,
        tags=["ai", "ml", "coursera", "professor"],
        profile_url="https://x.com/AndrewYNg",
    ),
    Profile(
        handle="@sama",
        platform="twitter",
        display_name="Sam Altman",
        follower_count=3_000_000,
        tier=1,
        tags=["ai", "openai", "ceo"],
        profile_url="https://x.com/sama",
    ),
    Profile(
        handle="@elaboratequit",
        platform="twitter",
        display_name="Jim Fan",
        follower_count=500_000,
        tier=1,
        tags=["ai", "nvidia", "researcher"],
        profile_url="https://x.com/eladoratequit",
    ),
    Profile(
        handle="@swabornydev",
        platform="twitter",
        display_name="Swyx",
        follower_count=150_000,
        tier=1,
        tags=["ai-engineer", "community", "founder"],
        profile_url="https://x.com/swyx",
    ),
    Profile(
        handle="@EMostaque",
        platform="twitter",
        display_name="Emad Mostaque",
        follower_count=300_000,
        tier=1,
        tags=["ai", "stability-ai", "founder"],
        profile_url="https://x.com/EMostaque",
    ),
    Profile(
        handle="@ClementDelworker",
        platform="twitter",
        display_name="Clem Delangue",
        follower_count=200_000,
        tier=1,
        tags=["ai", "huggingface", "ceo"],
        profile_url="https://x.com/ClementDelworker",
    ),
    Profile(
        handle="@hardmaru",
        platform="twitter",
        display_name="David Ha",
        follower_count=200_000,
        tier=1,
        tags=["ai", "ml", "researcher"],
        profile_url="https://x.com/hardmaru",
    ),
    Profile(
        handle="@bindureddy",
        platform="twitter",
        display_name="Bindu Reddy",
        follower_count=100_000,
        tier=1,
        tags=["ai", "founder", "ceo"],
        profile_url="https://x.com/bindureddy",
    ),
]


class ProfileManager:
    """Manages the watchlist of high-value profiles to monitor."""

    def __init__(self, config: MonitorConfig, profiles_path: Optional[Path] = None):
        self.config = config
        self.profiles_path = profiles_path or PROFILES_PATH
        self.profiles: Dict[str, Profile] = {}
        self._load()

    def _load(self):
        if self.profiles_path.exists():
            data = json.loads(self.profiles_path.read_text())
            for entry in data:
                p = Profile.from_dict(entry)
                key = f"{p.platform}:{p.handle}"
                self.profiles[key] = p
            logger.info(f"Loaded {len(self.profiles)} profiles from {self.profiles_path}")
        else:
            logger.info("No existing profiles found, will initialize with seeds")

    def save(self):
        self.profiles_path.parent.mkdir(parents=True, exist_ok=True)
        data = [p.to_dict() for p in self.profiles.values()]
        self.profiles_path.write_text(json.dumps(data, indent=2))
        logger.info(f"Saved {len(self.profiles)} profiles to {self.profiles_path}")

    def seed_defaults(self, platforms: Optional[List[str]] = None):
        """Add default seed profiles if watchlist is empty."""
        if self.profiles:
            logger.info(f"Watchlist already has {len(self.profiles)} profiles, skipping seed")
            return

        platforms = platforms or self.config.platforms
        added = 0

        if "twitter" in platforms:
            for p in SEED_PROFILES_TWITTER:
                if self.add_profile(p):
                    added += 1

        if "linkedin" in platforms:
            for p in SEED_PROFILES_LINKEDIN:
                if self.add_profile(p):
                    added += 1

        self.save()
        logger.info(f"Seeded {added} default profiles for platforms: {platforms}")

    def add_profile(self, profile: Profile) -> bool:
        """Add a profile to the watchlist. Returns True if newly added."""
        key = f"{profile.platform}:{profile.handle}"
        if key in self.profiles:
            logger.debug(f"Profile {key} already in watchlist")
            return False
        profile.tier = self._compute_tier(profile)
        self.profiles[key] = profile
        return True

    def remove_profile(self, handle: str, platform: str = "twitter") -> bool:
        key = f"{platform}:{handle}"
        if key in self.profiles:
            del self.profiles[key]
            self.save()
            return True
        return False

    def _compute_tier(self, profile: Profile) -> int:
        if profile.follower_count >= self.config.tier1_min_followers:
            return 1
        elif profile.follower_count >= self.config.tier2_min_followers:
            return 2
        return 3

    def update_follower_count(self, handle: str, platform: str, count: int):
        key = f"{platform}:{handle}"
        if key in self.profiles:
            self.profiles[key].follower_count = count
            self.profiles[key].tier = self._compute_tier(self.profiles[key])

    def get_profiles_by_tier(self, tier: int) -> List[Profile]:
        return [p for p in self.profiles.values() if p.tier == tier and p.enabled]

    def get_enabled_profiles(self) -> List[Profile]:
        return [p for p in self.profiles.values() if p.enabled]

    def get_profiles_for_platform(self, platform: str) -> List[Profile]:
        return [p for p in self.profiles.values() if p.platform == platform and p.enabled]

    def mark_checked(self, handle: str, platform: str, last_post_id: Optional[str] = None):
        from datetime import datetime

        key = f"{platform}:{handle}"
        if key in self.profiles:
            self.profiles[key].last_checked = datetime.utcnow().isoformat()
            if last_post_id:
                self.profiles[key].last_post_id = last_post_id

    def add_from_handle_list(self, handles: List[str], platform: str = "twitter"):
        """Bulk add profiles from a list of handles."""
        added = 0
        for handle in handles:
            if not handle.startswith("@"):
                handle = f"@{handle}"
            p = Profile(
                handle=handle,
                platform=platform,
                profile_url=f"https://x.com/{handle.lstrip('@')}",
            )
            if self.add_profile(p):
                added += 1
        if added:
            self.save()
        logger.info(f"Added {added} new profiles from handle list")

    def import_from_json(self, path: str):
        """Import profiles from a JSON file."""
        data = json.loads(Path(path).read_text())
        added = 0
        for entry in data:
            p = Profile.from_dict(entry)
            if self.add_profile(p):
                added += 1
        if added:
            self.save()
        logger.info(f"Imported {added} new profiles from {path}")

    def export_summary(self) -> str:
        lines = []
        for tier in [1, 2, 3]:
            profiles = self.get_profiles_by_tier(tier)
            if profiles:
                lines.append(f"\n--- Tier {tier} ({len(profiles)} profiles) ---")
                for p in sorted(profiles, key=lambda x: x.follower_count, reverse=True):
                    status = "ON" if p.enabled else "OFF"
                    lines.append(
                        f"  [{status}] {p.handle} ({p.display_name}) "
                        f"- {p.follower_count:,} followers"
                    )
        return "\n".join(lines)
