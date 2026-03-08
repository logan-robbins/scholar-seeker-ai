"""Feed watcher - monitors profiles for new posts using browser automation.

Uses Playwright to load profile pages and extract recent posts.
Supports multiple strategies:
  1. Direct profile page scraping (Twitter/X)
  2. RSS feed polling (Nitter, blogs)
  3. API-based polling (when credentials are available)

The browser approach is the most universal - it works without API keys
and sees exactly what a user would see.
"""

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional, Dict, Set

from playwright.async_api import async_playwright, Browser, BrowserContext, Page

from .config import MonitorConfig, SEEN_POSTS_PATH, AUTH_STATE_PATH, CACHE_DIR
from .models import Post, Profile

logger = logging.getLogger(__name__)


class SeenPostsTracker:
    """Tracks which posts we've already seen to avoid duplicate alerts."""

    def __init__(self, path: Optional[Path] = None):
        self.path = path or SEEN_POSTS_PATH
        self.seen: Dict[str, str] = {}  # post_id -> timestamp first seen
        self._load()

    def _load(self):
        if self.path.exists():
            self.seen = json.loads(self.path.read_text())

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.seen, indent=2))

    def is_seen(self, post_id: str) -> bool:
        return post_id in self.seen

    def mark_seen(self, post_id: str):
        self.seen[post_id] = datetime.utcnow().isoformat()

    def prune(self, max_age_hours: int = 48):
        """Remove entries older than max_age_hours to prevent unbounded growth."""
        cutoff = datetime.utcnow() - timedelta(hours=max_age_hours)
        pruned = {
            k: v
            for k, v in self.seen.items()
            if datetime.fromisoformat(v) > cutoff
        }
        removed = len(self.seen) - len(pruned)
        self.seen = pruned
        if removed:
            logger.debug(f"Pruned {removed} old entries from seen posts tracker")


class TwitterFeedWatcher:
    """Watches Twitter/X profiles for new posts using Playwright browser automation.

    Strategy: Load each profile's page, extract the most recent posts,
    compare against seen posts, and return new ones.
    """

    def __init__(self, config: MonitorConfig):
        self.config = config
        self.seen_tracker = SeenPostsTracker()
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._playwright = None

    async def start(self):
        """Launch the browser instance."""
        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(
            headless=self.config.headless,
        )
        # Try to reuse saved auth state if available
        storage_state = str(AUTH_STATE_PATH) if AUTH_STATE_PATH.exists() else None
        self._context = await self._browser.new_context(
            storage_state=storage_state,
            viewport={"width": 1280, "height": 900},
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
        )
        logger.info("Browser started for feed watching")

    async def stop(self):
        """Shut down browser."""
        if self._context:
            # Save auth state for reuse
            try:
                AUTH_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
                await self._context.storage_state(path=str(AUTH_STATE_PATH))
            except Exception as e:
                logger.warning(f"Could not save browser state: {e}")
            await self._context.close()
        if self._browser:
            await self._browser.close()
        if self._playwright:
            await self._playwright.stop()
        logger.info("Browser stopped")

    async def check_profile(self, profile: Profile) -> List[Post]:
        """Check a single profile for new posts. Returns list of unseen posts."""
        if not self._context:
            raise RuntimeError("Browser not started. Call start() first.")

        new_posts = []
        page = await self._context.new_page()

        try:
            url = profile.profile_url or f"https://x.com/{profile.handle.lstrip('@')}"
            logger.info(f"Checking profile: {profile.handle} at {url}")

            await page.goto(url, wait_until="domcontentloaded",
                            timeout=self.config.browser_timeout_ms)

            # Wait for tweets to load
            await page.wait_for_timeout(3000)

            # Extract posts from the timeline
            posts = await self._extract_posts_from_timeline(page, profile)

            for post in posts:
                if not self.seen_tracker.is_seen(post.post_id):
                    # Check age filter
                    try:
                        post_time = datetime.fromisoformat(post.timestamp.replace("Z", "+00:00"))
                        age = datetime.utcnow() - post_time.replace(tzinfo=None)
                        if age.total_seconds() > self.config.max_post_age_minutes * 60:
                            logger.debug(
                                f"Skipping old post {post.post_id} "
                                f"(age: {age.total_seconds()/60:.0f}m)"
                            )
                            self.seen_tracker.mark_seen(post.post_id)
                            continue
                    except (ValueError, AttributeError):
                        pass  # If we can't parse timestamp, don't filter

                    new_posts.append(post)
                    self.seen_tracker.mark_seen(post.post_id)

            if new_posts:
                logger.info(f"Found {len(new_posts)} new posts from {profile.handle}")
            else:
                logger.debug(f"No new posts from {profile.handle}")

        except Exception as e:
            logger.error(f"Error checking {profile.handle}: {e}")
        finally:
            await page.close()

        return new_posts

    async def _extract_posts_from_timeline(
        self, page: Page, profile: Profile
    ) -> List[Post]:
        """Extract posts from a Twitter/X profile timeline page.

        Uses multiple selector strategies to handle Twitter's evolving DOM.
        """
        posts = []

        # Strategy 1: Try article-based selectors (Twitter/X current layout)
        try:
            articles = await page.query_selector_all('article[data-testid="tweet"]')
            if not articles:
                # Fallback: broader article selector
                articles = await page.query_selector_all("article")

            for i, article in enumerate(articles[:10]):  # Check top 10 posts
                try:
                    post = await self._parse_tweet_article(article, profile)
                    if post:
                        posts.append(post)
                except Exception as e:
                    logger.debug(f"Failed to parse article {i}: {e}")
                    continue

        except Exception as e:
            logger.warning(f"Article extraction failed: {e}")

        # Strategy 2: If no articles found, try extracting from page content
        if not posts:
            try:
                posts = await self._extract_posts_from_page_content(page, profile)
            except Exception as e:
                logger.warning(f"Content extraction fallback failed: {e}")

        return posts

    async def _parse_tweet_article(
        self, article, profile: Profile
    ) -> Optional[Post]:
        """Parse a single tweet article element into a Post."""
        # Get tweet text
        text_el = await article.query_selector('[data-testid="tweetText"]')
        if not text_el:
            text_el = await article.query_selector('[lang]')
        content = await text_el.inner_text() if text_el else ""

        if not content.strip():
            return None

        # Get tweet link (contains the post ID)
        time_el = await article.query_selector("time")
        post_url = ""
        timestamp = ""
        post_id = ""

        if time_el:
            timestamp = await time_el.get_attribute("datetime") or ""
            # The parent <a> of <time> usually has the tweet URL
            parent_link = await time_el.evaluate(
                "el => el.closest('a')?.href || ''"
            )
            if parent_link:
                post_url = parent_link
                # Extract post ID from URL like /username/status/1234567890
                match = re.search(r"/status/(\d+)", post_url)
                if match:
                    post_id = match.group(1)

        if not post_id:
            # Generate a deterministic ID from content
            post_id = f"{profile.handle}:{hash(content) & 0xFFFFFFFF}"

        # Check if it's a reply or repost
        is_reply = False
        is_repost = False

        social_context = await article.query_selector('[data-testid="socialContext"]')
        if social_context:
            context_text = await social_context.inner_text()
            if "reposted" in context_text.lower() or "retweeted" in context_text.lower():
                is_repost = True

        reply_indicator = await article.query_selector('[data-testid="reply"]')
        if reply_indicator:
            # Check if the tweet starts with "Replying to"
            replying_el = await article.query_selector('div[dir] >> text="Replying to"')
            if replying_el:
                is_reply = True

        # Get engagement metrics
        reply_count = await self._get_metric(article, 'reply')
        repost_count = await self._get_metric(article, 'retweet')
        like_count = await self._get_metric(article, 'like')

        return Post(
            post_id=post_id,
            author_handle=profile.handle,
            author_display_name=profile.display_name or profile.handle,
            platform=profile.platform,
            content=content,
            url=post_url,
            timestamp=timestamp,
            follower_count=profile.follower_count,
            reply_count=reply_count,
            repost_count=repost_count,
            like_count=like_count,
            is_reply=is_reply,
            is_repost=is_repost,
        )

    async def _get_metric(self, article, metric_name: str) -> int:
        """Extract an engagement metric from a tweet article."""
        try:
            el = await article.query_selector(f'[data-testid="{metric_name}"]')
            if el:
                text = await el.inner_text()
                text = text.strip().replace(",", "")
                if not text:
                    return 0
                # Handle abbreviated counts like "1.2K", "3.4M"
                if text.upper().endswith("K"):
                    return int(float(text[:-1]) * 1000)
                elif text.upper().endswith("M"):
                    return int(float(text[:-1]) * 1_000_000)
                return int(text) if text.isdigit() else 0
        except Exception:
            pass
        return 0

    async def _extract_posts_from_page_content(
        self, page: Page, profile: Profile
    ) -> List[Post]:
        """Fallback: extract posts from raw page text content.

        This is less structured but works when DOM selectors change.
        """
        posts = []

        # Get all text content and look for tweet-like patterns
        content = await page.content()

        # Look for status URLs in the page
        status_urls = re.findall(
            rf'/{re.escape(profile.handle.lstrip("@"))}/status/(\d+)',
            content
        )
        seen_ids: Set[str] = set()

        for status_id in status_urls[:10]:
            if status_id in seen_ids:
                continue
            seen_ids.add(status_id)

            handle_clean = profile.handle.lstrip("@")
            posts.append(Post(
                post_id=status_id,
                author_handle=profile.handle,
                author_display_name=profile.display_name or profile.handle,
                platform=profile.platform,
                content="[Content extraction requires DOM selectors - check URL]",
                url=f"https://x.com/{handle_clean}/status/{status_id}",
                timestamp=datetime.utcnow().isoformat(),
                follower_count=profile.follower_count,
            ))

        return posts

    async def check_profiles_batch(self, profiles: List[Profile]) -> List[Post]:
        """Check multiple profiles with rate limiting between requests."""
        all_new_posts = []

        for profile in profiles:
            new_posts = await self.check_profile(profile)
            all_new_posts.extend(new_posts)

            # Rate limit between profile checks
            await asyncio.sleep(self.config.min_delay_between_requests)

        # Sort by priority (highest value posts first)
        all_new_posts.sort(key=lambda p: p.priority_score, reverse=True)

        # Save seen tracker state
        self.seen_tracker.save()

        return all_new_posts

    async def save_auth_state(self):
        """Manually save browser authentication state."""
        if self._context:
            AUTH_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            await self._context.storage_state(path=str(AUTH_STATE_PATH))
            logger.info(f"Auth state saved to {AUTH_STATE_PATH}")

    async def login_interactive(self):
        """Open a visible browser for the user to log in manually.

        After login, the auth state is saved for future headless use.
        """
        pw = await async_playwright().start()
        browser = await pw.chromium.launch(headless=False)
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900},
        )
        page = await context.new_page()
        await page.goto("https://x.com/login")

        print("\n" + "=" * 60)
        print("MANUAL LOGIN REQUIRED")
        print("=" * 60)
        print("A browser window has opened to x.com/login")
        print("Please log in with your account.")
        print("Once logged in and you see your timeline,")
        print("press Enter here to save the session...")
        print("=" * 60 + "\n")

        input("Press Enter after logging in...")

        AUTH_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        await context.storage_state(path=str(AUTH_STATE_PATH))
        print(f"Auth state saved to {AUTH_STATE_PATH}")

        await context.close()
        await browser.close()
        await pw.stop()
