"""Computer Use monitor - uses Claude's computer use API to monitor feeds.

Instead of brittle DOM selectors, this module:
  1. Launches a real Chrome browser via Playwright
  2. Takes screenshots of profile pages
  3. Sends screenshots to Claude with computer_use tools
  4. Claude visually reads the feed and extracts post data
  5. Claude can also perform actions (scroll, click) to navigate

This approach works for ANY platform (Twitter, LinkedIn, Threads, Bluesky)
because it sees what a human sees — no selectors to break, no anti-bot
detection triggered by DOM scraping patterns.

Architecture:
  ┌──────────┐     screenshot     ┌──────────────┐
  │ Playwright├──────────────────>│  Claude API   │
  │ (Chrome)  │<──────────────────┤  computer_use │
  │           │   mouse/keyboard  │              │
  └──────────┘                    └──────┬───────┘
                                         │
                                    structured
                                    post data
                                         │
                                         v
                                  ┌──────────────┐
                                  │  Alert System │
                                  └──────────────┘
"""

import asyncio
import base64
import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from playwright.async_api import async_playwright, Browser, BrowserContext, Page

from .config import MonitorConfig, AUTH_STATE_PATH, CACHE_DIR
from .feed_watcher import SeenPostsTracker
from .models import Post, Profile

logger = logging.getLogger(__name__)

# System prompt for Claude's computer use agent
FEED_EXTRACTION_PROMPT = """\
You are monitoring a social media profile page. Your job is to identify and extract
the most recent ORIGINAL posts (not replies, not reposts/retweets) from this user's feed.

For each post you find, extract:
- post_id: A unique identifier (the status/post ID from the URL, or generate from content hash)
- content: The full text of the post
- url: Direct link to the post
- timestamp: When it was posted (ISO format if possible, or relative like "2h ago")
- reply_count: Number of replies/comments shown
- repost_count: Number of reposts/retweets/shares shown
- like_count: Number of likes shown
- is_reply: true if this is a reply to someone else
- is_repost: true if this is a repost/retweet/share of someone else's content

Return your findings as a JSON array. Only include posts that are clearly visible on the
current screen. Focus on the MOST RECENT posts (top of the feed).

If the page shows a login wall, CAPTCHA, or error, describe what you see instead of
returning posts. Return: {"error": "description of what's blocking"}
"""

LINKEDIN_URL_PREFIX = "https://www.linkedin.com/in/"
TWITTER_URL_PREFIX = "https://x.com/"


class ComputerUseMonitor:
    """Monitors social feeds using Claude's computer use capability.

    Uses a real browser + Claude vision to read feeds, making it:
    - Platform agnostic (works on any site with a visual feed)
    - Resilient to DOM changes (reads pixels, not selectors)
    - Hard to detect as automation (real Chrome, no scraping patterns)
    """

    def __init__(self, config: MonitorConfig):
        self.config = config
        self.seen_tracker = SeenPostsTracker()
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._playwright = None
        self._anthropic_client = None

    def _get_anthropic_client(self):
        """Lazy-load the Anthropic client."""
        if self._anthropic_client is None:
            import anthropic
            self._anthropic_client = anthropic.Anthropic()
        return self._anthropic_client

    async def start(self):
        """Launch browser for computer use monitoring."""
        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(
            headless=self.config.headless,
        )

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
        logger.info("Computer Use monitor browser started")

    async def stop(self):
        """Shut down browser."""
        if self._context:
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
        logger.info("Computer Use monitor browser stopped")

    async def _take_screenshot(self, page: Page) -> str:
        """Take a screenshot and return as base64."""
        screenshot_bytes = await page.screenshot(full_page=False)
        return base64.standard_b64encode(screenshot_bytes).decode("utf-8")

    async def _ask_claude_about_feed(
        self, screenshot_b64: str, profile: Profile
    ) -> List[dict]:
        """Send a screenshot to Claude and ask it to extract posts.

        Uses the standard vision API (not full computer_use tool loop)
        for simple feed reading. Falls back to structured extraction.
        """
        client = self._get_anthropic_client()

        platform_context = {
            "twitter": "This is a Twitter/X profile page.",
            "linkedin": "This is a LinkedIn profile page. Posts may be in the 'Activity' or 'Posts' section.",
        }.get(profile.platform, f"This is a {profile.platform} profile page.")

        prompt = (
            f"{platform_context}\n"
            f"Profile: {profile.display_name} ({profile.handle})\n\n"
            f"{FEED_EXTRACTION_PROMPT}\n\n"
            "Respond with ONLY valid JSON — either an array of post objects or "
            '{"error": "description"}.'
        )

        try:
            response = client.messages.create(
                model="claude-sonnet-4-20250514",
                max_tokens=4096,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": "image/png",
                                    "data": screenshot_b64,
                                },
                            },
                            {
                                "type": "text",
                                "text": prompt,
                            },
                        ],
                    }
                ],
            )

            # Parse Claude's response
            response_text = response.content[0].text.strip()
            # Extract JSON from response (handle markdown code blocks)
            json_match = re.search(r'```(?:json)?\s*([\s\S]*?)```', response_text)
            if json_match:
                response_text = json_match.group(1).strip()

            parsed = json.loads(response_text)

            if isinstance(parsed, dict) and "error" in parsed:
                logger.warning(
                    f"Claude reported issue on {profile.handle}: {parsed['error']}"
                )
                return []

            if isinstance(parsed, list):
                return parsed

            logger.warning(f"Unexpected response format from Claude: {type(parsed)}")
            return []

        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse Claude's response as JSON: {e}")
            logger.debug(f"Raw response: {response_text[:500]}")
            return []
        except Exception as e:
            logger.error(f"Claude API call failed: {e}")
            return []

    async def _navigate_to_posts_section(self, page: Page, profile: Profile):
        """For LinkedIn, navigate to the posts/activity section.

        Uses Claude computer_use to handle the navigation since LinkedIn's
        layout changes frequently.
        """
        if profile.platform != "linkedin":
            return

        client = self._get_anthropic_client()
        screenshot_b64 = await self._take_screenshot(page)

        # Ask Claude to find and describe how to get to the posts section
        try:
            response = client.messages.create(
                model="claude-sonnet-4-20250514",
                max_tokens=1024,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": "image/png",
                                    "data": screenshot_b64,
                                },
                            },
                            {
                                "type": "text",
                                "text": (
                                    "I'm on a LinkedIn profile page. I need to see their recent posts. "
                                    "Look at the page and tell me:\n"
                                    "1. Can I already see posts/activity on this page?\n"
                                    "2. If not, what should I click to see their posts?\n\n"
                                    "Respond with JSON: "
                                    '{"posts_visible": true/false, "click_target": "description of what to click" or null, '
                                    '"click_coordinates": [x, y] or null}'
                                ),
                            },
                        ],
                    }
                ],
            )

            response_text = response.content[0].text.strip()
            json_match = re.search(r'```(?:json)?\s*([\s\S]*?)```', response_text)
            if json_match:
                response_text = json_match.group(1).strip()

            nav_info = json.loads(response_text)

            if not nav_info.get("posts_visible") and nav_info.get("click_coordinates"):
                x, y = nav_info["click_coordinates"]
                logger.info(
                    f"Clicking to navigate to posts section: "
                    f"{nav_info.get('click_target')} at ({x}, {y})"
                )
                await page.mouse.click(x, y)
                await page.wait_for_timeout(3000)

        except Exception as e:
            logger.warning(f"LinkedIn navigation assistance failed: {e}")
            # Fallback: try clicking common LinkedIn activity tab patterns
            try:
                activity_link = await page.query_selector(
                    'a[href*="/recent-activity/"], '
                    'button:has-text("Posts"), '
                    'a:has-text("Show all posts")'
                )
                if activity_link:
                    await activity_link.click()
                    await page.wait_for_timeout(3000)
            except Exception:
                pass

    async def check_profile(self, profile: Profile) -> List[Post]:
        """Check a single profile for new posts using computer use."""
        if not self._context:
            raise RuntimeError("Browser not started. Call start() first.")

        new_posts = []
        page = await self._context.new_page()

        try:
            url = self._get_profile_url(profile)
            logger.info(f"[CU] Checking {profile.handle} at {url}")

            await page.goto(url, wait_until="domcontentloaded",
                            timeout=self.config.browser_timeout_ms)
            await page.wait_for_timeout(3000)

            # For LinkedIn, navigate to posts section
            await self._navigate_to_posts_section(page, profile)

            # Take screenshot and send to Claude for analysis
            screenshot_b64 = await self._take_screenshot(page)
            raw_posts = await self._ask_claude_about_feed(screenshot_b64, profile)

            # Convert raw dicts to Post objects and filter
            for raw in raw_posts:
                post = self._raw_to_post(raw, profile)
                if not post:
                    continue

                if self.seen_tracker.is_seen(post.post_id):
                    continue

                # Skip old posts
                try:
                    post_time = datetime.fromisoformat(
                        post.timestamp.replace("Z", "+00:00")
                    )
                    age = datetime.utcnow() - post_time.replace(tzinfo=None)
                    if age.total_seconds() > self.config.max_post_age_minutes * 60:
                        self.seen_tracker.mark_seen(post.post_id)
                        continue
                except (ValueError, AttributeError):
                    pass  # Can't parse timestamp, don't filter by age

                new_posts.append(post)
                self.seen_tracker.mark_seen(post.post_id)

            if new_posts:
                logger.info(f"[CU] Found {len(new_posts)} new posts from {profile.handle}")

            # Optionally scroll down and check for more posts
            if self.config.computer_use_scroll_pages > 1 and not new_posts:
                for scroll_i in range(self.config.computer_use_scroll_pages - 1):
                    await page.mouse.wheel(0, 800)
                    await page.wait_for_timeout(2000)
                    screenshot_b64 = await self._take_screenshot(page)
                    more_raw = await self._ask_claude_about_feed(screenshot_b64, profile)
                    for raw in more_raw:
                        post = self._raw_to_post(raw, profile)
                        if post and not self.seen_tracker.is_seen(post.post_id):
                            new_posts.append(post)
                            self.seen_tracker.mark_seen(post.post_id)

        except Exception as e:
            logger.error(f"[CU] Error checking {profile.handle}: {e}")
        finally:
            await page.close()

        return new_posts

    def _get_profile_url(self, profile: Profile) -> str:
        """Get the correct URL for a profile page."""
        if profile.profile_url:
            return profile.profile_url

        handle_clean = profile.handle.lstrip("@")
        if profile.platform == "twitter":
            return f"https://x.com/{handle_clean}"
        elif profile.platform == "linkedin":
            return f"https://www.linkedin.com/in/{handle_clean}/"
        else:
            return f"https://{profile.platform}.com/{handle_clean}"

    def _raw_to_post(self, raw: dict, profile: Profile) -> Optional[Post]:
        """Convert a raw dict from Claude's response to a Post object."""
        try:
            content = raw.get("content", "").strip()
            if not content:
                return None

            post_id = raw.get("post_id", "")
            if not post_id:
                post_id = f"{profile.platform}:{profile.handle}:{hash(content) & 0xFFFFFFFF}"

            url = raw.get("url", "")
            timestamp = raw.get("timestamp", datetime.utcnow().isoformat())

            # Parse relative timestamps like "2h ago", "3m ago"
            if isinstance(timestamp, str) and "ago" in timestamp.lower():
                timestamp = self._parse_relative_time(timestamp)

            return Post(
                post_id=str(post_id),
                author_handle=profile.handle,
                author_display_name=profile.display_name or profile.handle,
                platform=profile.platform,
                content=content,
                url=url,
                timestamp=str(timestamp),
                follower_count=profile.follower_count,
                reply_count=int(raw.get("reply_count", 0)),
                repost_count=int(raw.get("repost_count", 0)),
                like_count=int(raw.get("like_count", 0)),
                is_reply=bool(raw.get("is_reply", False)),
                is_repost=bool(raw.get("is_repost", False)),
            )
        except Exception as e:
            logger.warning(f"Failed to parse post from Claude response: {e}")
            return None

    def _parse_relative_time(self, relative: str) -> str:
        """Convert '2h ago', '3m ago', '1d ago' to ISO timestamp."""
        now = datetime.utcnow()
        relative = relative.lower().strip()

        match = re.search(r"(\d+)\s*([smhd])", relative)
        if match:
            amount = int(match.group(1))
            unit = match.group(2)
            from datetime import timedelta
            deltas = {"s": timedelta(seconds=amount), "m": timedelta(minutes=amount),
                      "h": timedelta(hours=amount), "d": timedelta(days=amount)}
            return (now - deltas.get(unit, timedelta())).isoformat()

        return now.isoformat()

    async def check_profiles_batch(self, profiles: List[Profile]) -> List[Post]:
        """Check multiple profiles with rate limiting."""
        all_new_posts = []

        for profile in profiles:
            new_posts = await self.check_profile(profile)
            all_new_posts.extend(new_posts)
            await asyncio.sleep(self.config.min_delay_between_requests)

        all_new_posts.sort(key=lambda p: p.priority_score, reverse=True)
        self.seen_tracker.save()
        return all_new_posts

    async def login_interactive(self, platform: str = "twitter"):
        """Open a visible browser for manual login. Saves state for headless reuse."""
        pw = await async_playwright().start()
        browser = await pw.chromium.launch(headless=False)
        context = await browser.new_context(viewport={"width": 1280, "height": 900})
        page = await context.new_page()

        login_urls = {
            "twitter": "https://x.com/login",
            "linkedin": "https://www.linkedin.com/login",
        }
        url = login_urls.get(platform, f"https://{platform}.com/login")
        await page.goto(url)

        print("\n" + "=" * 60)
        print(f"  MANUAL LOGIN — {platform.upper()}")
        print("=" * 60)
        print(f"  Browser opened to {url}")
        print("  Log in with your account.")
        print("  Once you see your feed/home page,")
        print("  press Enter here to save the session.")
        print("=" * 60 + "\n")

        input("Press Enter after logging in...")

        AUTH_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        await context.storage_state(path=str(AUTH_STATE_PATH))
        print(f"  Session saved to {AUTH_STATE_PATH}")

        await context.close()
        await browser.close()
        await pw.stop()
