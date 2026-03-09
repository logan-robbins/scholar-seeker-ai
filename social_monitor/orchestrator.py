"""Orchestrator - main loop that coordinates monitoring, checking, and alerting.

Implements a tiered polling strategy:
  - Tier 1 accounts (100K+ followers): checked every 60s
  - Tier 2 accounts (10K+ followers): checked every 180s
  - Tier 3 accounts (< 10K followers): checked every 300s

Each cycle:
  1. Determine which profiles are due for a check
  2. Load their profile pages via the browser
  3. Extract new posts
  4. Send alerts for any new posts, ranked by priority
  5. Update last-checked timestamps
  6. Sleep until next cycle
"""

import asyncio
import logging
import signal
from datetime import datetime, timedelta
from typing import List, Optional

from .config import MonitorConfig, ensure_cache_dir
from .models import Post, Profile
from .profile_manager import ProfileManager
from .feed_watcher import TwitterFeedWatcher
from .alerter import Alerter

logger = logging.getLogger(__name__)


def _create_feed_watcher(config: MonitorConfig):
    """Factory: choose between DOM-scraping and Computer Use monitors."""
    if config.use_computer_use:
        from .computer_use_monitor import ComputerUseMonitor
        return ComputerUseMonitor(config)
    return TwitterFeedWatcher(config)


class MonitorOrchestrator:
    """Main orchestrator for the social monitoring service."""

    def __init__(self, config: Optional[MonitorConfig] = None):
        self.config = config or MonitorConfig()
        ensure_cache_dir()

        self.profile_manager = ProfileManager(self.config)
        self.feed_watcher = _create_feed_watcher(self.config)
        self.alerter = Alerter(self.config)

        self._running = False
        self._cycle_count = 0
        self._total_alerts_sent = 0

    async def setup(self):
        """Initialize components."""
        # Seed default profiles if empty
        self.profile_manager.seed_defaults()

        # Start browser
        await self.feed_watcher.start()

        logger.info("Monitor orchestrator initialized")
        self._print_startup_banner()

    def _print_startup_banner(self):
        profiles = self.profile_manager.get_enabled_profiles()
        tier1 = [p for p in profiles if p.tier == 1]
        tier2 = [p for p in profiles if p.tier == 2]
        tier3 = [p for p in profiles if p.tier == 3]

        print("\n" + "=" * 60)
        print("  SOCIAL MONITOR - Active")
        print("=" * 60)
        print(f"  Watching: {len(profiles)} profiles")
        print(f"    Tier 1 (every {self.config.tier1_interval_seconds}s): {len(tier1)} profiles")
        print(f"    Tier 2 (every {self.config.tier2_interval_seconds}s): {len(tier2)} profiles")
        print(f"    Tier 3 (every {self.config.tier3_interval_seconds}s): {len(tier3)} profiles")
        print(f"  Max post age: {self.config.max_post_age_minutes} minutes")
        print(f"  Desktop alerts: {'ON' if self.config.alert_desktop else 'OFF'}")
        print(f"  Webhook: {'configured' if self.config.alert_webhook_url else 'not set'}")
        print(f"  Headless browser: {'yes' if self.config.headless else 'no (visible)'}")
        print("=" * 60)
        print("  Press Ctrl+C to stop\n")

    def _get_profiles_due_for_check(self) -> List[Profile]:
        """Determine which profiles are due for a check based on their tier."""
        now = datetime.utcnow()
        due = []

        for profile in self.profile_manager.get_enabled_profiles():
            # Determine interval based on tier
            if profile.tier == 1:
                interval = self.config.tier1_interval_seconds
            elif profile.tier == 2:
                interval = self.config.tier2_interval_seconds
            else:
                interval = self.config.tier3_interval_seconds

            # Check if enough time has elapsed since last check
            if profile.last_checked:
                try:
                    last = datetime.fromisoformat(profile.last_checked)
                    if (now - last).total_seconds() < interval:
                        continue
                except ValueError:
                    pass

            due.append(profile)

        return due

    async def run_cycle(self) -> List[Post]:
        """Run a single monitoring cycle. Returns new posts found."""
        self._cycle_count += 1
        logger.info(f"Starting cycle #{self._cycle_count}")

        # Get profiles that are due for checking
        due_profiles = self._get_profiles_due_for_check()

        if not due_profiles:
            logger.debug("No profiles due for checking this cycle")
            return []

        logger.info(f"Checking {len(due_profiles)} profiles this cycle")

        # Check feeds
        new_posts = await self.feed_watcher.check_profiles_batch(due_profiles)

        # Update last-checked timestamps
        for profile in due_profiles:
            latest_post_id = None
            profile_posts = [p for p in new_posts if p.author_handle == profile.handle]
            if profile_posts:
                latest_post_id = profile_posts[0].post_id
            self.profile_manager.mark_checked(
                profile.handle, profile.platform, latest_post_id
            )

        # Save profile state
        self.profile_manager.save()

        # Send alerts
        if new_posts:
            self.alerter.send_alerts_batch(new_posts)
            self._total_alerts_sent += len(new_posts)

        # Periodic cleanup
        if self._cycle_count % 50 == 0:
            self.feed_watcher.seen_tracker.prune()
            self.feed_watcher.seen_tracker.save()

        return new_posts

    async def run_forever(self):
        """Main loop - continuously monitor and alert."""
        self._running = True

        # Handle graceful shutdown
        loop = asyncio.get_event_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._handle_shutdown)
            except NotImplementedError:
                # Windows doesn't support add_signal_handler
                pass

        try:
            await self.setup()

            while self._running:
                try:
                    await self.run_cycle()
                except Exception as e:
                    logger.error(f"Cycle error: {e}", exc_info=True)

                # Sleep until next cycle
                if self._running:
                    await asyncio.sleep(self.config.poll_interval_seconds)

        except KeyboardInterrupt:
            logger.info("Received interrupt, shutting down...")
        finally:
            await self.shutdown()

    async def run_once(self):
        """Run a single check cycle (useful for testing/cron)."""
        await self.setup()
        try:
            new_posts = await self.run_cycle()
            return new_posts
        finally:
            await self.shutdown()

    async def shutdown(self):
        """Clean up resources."""
        self._running = False
        print(f"\nShutting down... (sent {self._total_alerts_sent} alerts "
              f"across {self._cycle_count} cycles)")

        await self.feed_watcher.stop()
        self.profile_manager.save()
        self.feed_watcher.seen_tracker.save()

        logger.info("Monitor orchestrator shut down")

    def _handle_shutdown(self):
        """Signal handler for graceful shutdown."""
        self._running = False
