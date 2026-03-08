"""Alert system - sends notifications through multiple channels.

Supported channels:
  - Desktop notifications (via notify-send on Linux, osascript on macOS)
  - Webhook (Slack/Discord incoming webhooks)
  - Terminal output (always on, with color formatting)
  - Log file (optional, for audit trail)
  - Sound alert (optional system bell)
"""

import json
import logging
import os
import platform
import subprocess
from datetime import datetime
from pathlib import Path
from typing import List, Optional

import requests

from .config import MonitorConfig, CACHE_DIR
from .models import Alert, Post

logger = logging.getLogger(__name__)

ALERT_HISTORY_PATH = CACHE_DIR / "alert_history.json"

# Terminal colors
BOLD = "\033[1m"
RED = "\033[91m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
BLUE = "\033[94m"
MAGENTA = "\033[95m"
CYAN = "\033[96m"
RESET = "\033[0m"
DIM = "\033[2m"


class Alerter:
    """Multi-channel alert dispatcher."""

    def __init__(self, config: MonitorConfig):
        self.config = config
        self.alert_history: List[dict] = []
        self._load_history()

    def _load_history(self):
        if ALERT_HISTORY_PATH.exists():
            try:
                self.alert_history = json.loads(ALERT_HISTORY_PATH.read_text())
            except json.JSONDecodeError:
                self.alert_history = []

    def _save_history(self):
        ALERT_HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
        # Keep only last 500 alerts
        self.alert_history = self.alert_history[-500:]
        ALERT_HISTORY_PATH.write_text(json.dumps(self.alert_history, indent=2))

    def send_alert(self, post: Post):
        """Send an alert for a new post through all configured channels."""
        alert = Alert(post=post, priority_score=post.priority_score)

        # Always print to terminal
        self._alert_terminal(alert)

        # Desktop notification
        if self.config.alert_desktop:
            self._alert_desktop(alert)

        # Sound
        if self.config.alert_sound:
            self._alert_sound()

        # Webhook (Slack/Discord)
        if self.config.alert_webhook_url:
            self._alert_webhook(alert)

        # Log file
        if self.config.alert_log_file:
            self._alert_logfile(alert)

        # Save to history
        self.alert_history.append({
            "post_id": post.post_id,
            "author": post.author_handle,
            "url": post.url,
            "priority": alert.priority_score,
            "time": alert.alert_time,
            "content_preview": post.content[:100],
        })
        self._save_history()

    def send_alerts_batch(self, posts: List[Post]):
        """Send alerts for multiple posts, highest priority first."""
        sorted_posts = sorted(posts, key=lambda p: p.priority_score, reverse=True)
        for post in sorted_posts:
            self.send_alert(post)

    def _alert_terminal(self, alert: Alert):
        """Rich terminal output with priority coloring."""
        post = alert.post
        priority = alert.priority_score

        # Color based on priority
        if priority > 500:
            color = RED
            label = "URGENT"
        elif priority > 100:
            color = YELLOW
            label = "HIGH"
        elif priority > 50:
            color = CYAN
            label = "MEDIUM"
        else:
            color = DIM
            label = "LOW"

        separator = f"{color}{'━' * 70}{RESET}"
        content_preview = post.content[:200] + ("..." if len(post.content) > 200 else "")

        print(f"\n{separator}")
        print(f"  {color}{BOLD}[{label}]{RESET} New post from "
              f"{BOLD}{post.author_display_name}{RESET} {DIM}{post.author_handle}{RESET}")
        print(f"  {DIM}Followers:{RESET} {post.follower_count:,}  "
              f"{DIM}Replies:{RESET} {post.reply_count}  "
              f"{DIM}Priority:{RESET} {priority:.0f}")
        print(f"  {DIM}Time:{RESET} {post.timestamp}")
        print()
        print(f"  {content_preview}")
        print()
        print(f"  {BLUE}{BOLD}{post.url}{RESET}")
        print(separator)

    def _alert_desktop(self, alert: Alert):
        """Send OS-level desktop notification."""
        post = alert.post
        title = f"New post: {post.author_display_name}"
        body = post.content[:150]

        system = platform.system()
        try:
            if system == "Linux":
                subprocess.run(
                    ["notify-send", "--urgency=critical", title, body],
                    timeout=5,
                    capture_output=True,
                )
            elif system == "Darwin":
                script = (
                    f'display notification "{body}" '
                    f'with title "{title}" sound name "default"'
                )
                subprocess.run(
                    ["osascript", "-e", script],
                    timeout=5,
                    capture_output=True,
                )
            else:
                logger.debug(f"Desktop notifications not supported on {system}")
        except FileNotFoundError:
            logger.debug("Desktop notification command not found")
        except Exception as e:
            logger.debug(f"Desktop notification failed: {e}")

    def _alert_sound(self):
        """Play a system bell/sound."""
        print("\a", end="", flush=True)

    def _alert_webhook(self, alert: Alert):
        """Send alert to a Slack/Discord webhook."""
        url = self.config.alert_webhook_url
        if not url:
            return

        payload = alert.format_webhook()

        try:
            # Detect Discord vs Slack webhook format
            if "discord" in url:
                # Discord uses "content" instead of "text"
                payload = {"content": payload["text"]}

            resp = requests.post(url, json=payload, timeout=10)
            if resp.status_code not in (200, 204):
                logger.warning(f"Webhook returned {resp.status_code}: {resp.text[:200]}")
        except requests.RequestException as e:
            logger.warning(f"Webhook request failed: {e}")

    def _alert_logfile(self, alert: Alert):
        """Append alert to a log file."""
        log_path = Path(self.config.alert_log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a") as f:
            f.write(
                f"[{alert.alert_time}] "
                f"[priority={alert.priority_score:.0f}] "
                f"{alert.post.author_handle}: {alert.post.content[:100]} "
                f"- {alert.post.url}\n"
            )

    def print_summary(self):
        """Print a summary of recent alerts."""
        if not self.alert_history:
            print(f"\n{DIM}No alerts sent yet.{RESET}")
            return

        recent = self.alert_history[-20:]
        print(f"\n{BOLD}Recent Alerts ({len(recent)} of {len(self.alert_history)} total):{RESET}")
        for entry in reversed(recent):
            print(
                f"  {DIM}{entry['time'][:19]}{RESET} "
                f"{entry['author']}: "
                f"{entry.get('content_preview', '')[:60]}..."
            )
