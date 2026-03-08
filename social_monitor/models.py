"""Data models for profiles, posts, and alerts."""

from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Optional, List
import json


@dataclass
class Profile:
    handle: str  # e.g. "@karpathy"
    platform: str  # "twitter", "linkedin"
    display_name: str = ""
    follower_count: int = 0
    tier: int = 3  # 1=top, 2=mid, 3=lower
    tags: List[str] = field(default_factory=list)  # e.g. ["ai", "ml", "founder"]
    last_checked: Optional[str] = None
    last_post_id: Optional[str] = None
    enabled: bool = True
    profile_url: str = ""
    notes: str = ""

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Profile":
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class Post:
    post_id: str
    author_handle: str
    author_display_name: str
    platform: str
    content: str
    url: str
    timestamp: str  # ISO format
    follower_count: int = 0
    engagement_score: float = 0.0  # likes + retweets + replies weighted
    reply_count: int = 0
    repost_count: int = 0
    like_count: int = 0
    is_reply: bool = False
    is_repost: bool = False
    media_urls: List[str] = field(default_factory=list)

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Post":
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})

    @property
    def priority_score(self) -> float:
        """Higher score = more valuable to comment on early."""
        base = self.follower_count / 1000.0
        # Boost for original content (not replies/reposts)
        if self.is_reply or self.is_repost:
            base *= 0.1
        # Boost for low existing engagement (we can be early)
        if self.reply_count == 0:
            base *= 2.0
        elif self.reply_count < 5:
            base *= 1.5
        return base


@dataclass
class Alert:
    post: Post
    priority_score: float
    alert_time: str = ""
    acknowledged: bool = False

    def __post_init__(self):
        if not self.alert_time:
            self.alert_time = datetime.utcnow().isoformat()

    def format_desktop(self) -> str:
        content_preview = self.post.content[:120] + ("..." if len(self.post.content) > 120 else "")
        return (
            f"NEW POST from {self.post.author_display_name} ({self.post.author_handle})\n"
            f"Followers: {self.post.follower_count:,}\n"
            f"Replies so far: {self.post.reply_count}\n"
            f"\n{content_preview}\n"
            f"\n{self.post.url}"
        )

    def format_webhook(self) -> dict:
        content_preview = self.post.content[:280]
        return {
            "text": (
                f"*New post from {self.post.author_display_name}* "
                f"({self.post.author_handle}) "
                f"| {self.post.follower_count:,} followers "
                f"| {self.post.reply_count} replies\n"
                f">{content_preview}\n"
                f"<{self.post.url}|Open post>"
            ),
        }
