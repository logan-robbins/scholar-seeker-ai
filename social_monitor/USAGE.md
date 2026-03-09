# Social Monitor - Usage Guide

A real-time monitoring service that watches high-value social media accounts and alerts you when they post, so you can be among the first to engage.

## Architecture

```
┌─────────────────────────────────────────────────────┐
│                   Orchestrator                       │
│  (tiered polling loop - 60s/180s/300s per tier)     │
├──────────┬──────────────────┬───────────────────────┤
│ Profile  │   Feed Watcher   │      Alerter          │
│ Manager  │  ┌────────────┐  │  (Desktop, Webhook,   │
│          │  │ DOM Scraper│  │   Terminal, Sound,    │
│          │  │ (Twitter)  │  │   Log file)           │
│          │  ├────────────┤  │                       │
│          │  │Claude Comp.│  │                       │
│          │  │Use (any    │  │                       │
│          │  │platform)   │  │                       │
│          │  └────────────┘  │                       │
├──────────┴──────────────────┴───────────────────────┤
│              Seen Posts Tracker                       │
│         (deduplication + age filtering)              │
└─────────────────────────────────────────────────────┘
```

### Two Monitoring Modes

| Mode | Platforms | How it works | Cost |
|------|-----------|-------------|------|
| **DOM Scraping** (default) | Twitter/X | Playwright reads page DOM with CSS selectors | Free |
| **Computer Use** | Any (Twitter, LinkedIn, Threads...) | Playwright screenshots → Claude vision extracts posts | API tokens |

## Quick Start

### 1. Install dependencies

```bash
# Base install (DOM scraping mode, Twitter/X only)
uv sync
playwright install chromium

# With Computer Use support (any platform including LinkedIn)
uv sync --extra computer-use
playwright install chromium
export ANTHROPIC_API_KEY="sk-ant-..."
```

### 2. Login (one-time per platform)

```bash
# Login to Twitter/X
python -m social_monitor login

# Login to LinkedIn (for computer use mode)
python -m social_monitor login --platform linkedin
```

This opens a browser. Log in manually, then press Enter to save the session. All future checks run headlessly using this saved session.

### 3. Start monitoring

```bash
# DOM scraping mode — Twitter/X only (default)
python -m social_monitor monitor

# Computer Use mode — any platform, uses Claude vision
python -m social_monitor monitor --computer-use

# Monitor both Twitter and LinkedIn
python -m social_monitor monitor --computer-use --platforms twitter,linkedin

# Single check (good for cron jobs)
python -m social_monitor check

# With Slack/Discord webhook alerts
python -m social_monitor monitor --webhook "https://hooks.slack.com/services/..."

# Visible browser (for debugging)
python -m social_monitor monitor --visible

# Custom poll interval
python -m social_monitor monitor --interval 30
```

## Managing Your Watchlist

```bash
# List all watched profiles
python -m social_monitor profiles list

# Seed with default AI/ML influencer profiles
python -m social_monitor profiles seed

# Add a profile
python -m social_monitor profiles add @elonmusk --followers 180000000

# Remove a profile
python -m social_monitor profiles remove @someone

# Import from JSON file
python -m social_monitor profiles import my_watchlist.json
```

### Import JSON format

```json
[
  {
    "handle": "@username",
    "platform": "twitter",
    "display_name": "Full Name",
    "follower_count": 500000,
    "tags": ["ai", "founder"]
  }
]
```

## Configuration

```bash
# View current config
python -m social_monitor config show

# Set values
python -m social_monitor config set poll_interval_seconds 60
python -m social_monitor config set tier1_interval_seconds 30
python -m social_monitor config set max_post_age_minutes 15
python -m social_monitor config set alert_sound true
```

### Key config options

| Setting | Default | Description |
|---------|---------|-------------|
| `poll_interval_seconds` | 120 | Base sleep between cycles |
| `tier1_interval_seconds` | 60 | Check interval for 100K+ follower accounts |
| `tier2_interval_seconds` | 180 | Check interval for 10K+ follower accounts |
| `tier3_interval_seconds` | 300 | Check interval for smaller accounts |
| `max_post_age_minutes` | 30 | Ignore posts older than this |
| `headless` | true | Run browser without visible window |
| `alert_desktop` | true | OS desktop notifications |
| `alert_sound` | false | System bell on new posts |
| `alert_webhook_url` | null | Slack/Discord webhook URL |
| `use_computer_use` | false | Use Claude vision instead of DOM scraping |
| `computer_use_scroll_pages` | 1 | Screenfuls to check per profile (computer use mode) |

## Computer Use Mode

Computer Use mode sends screenshots of profile pages to Claude's vision API, which visually reads the feed and extracts structured post data. This is fundamentally different from DOM scraping:

```
┌──────────┐     screenshot     ┌──────────────┐
│ Playwright├──────────────────>│  Claude API   │
│ (Chrome)  │                   │  (vision)     │
│           │                   │               │
│ Real      │   structured      │  Reads the    │
│ browser   │<──────────────────┤  screen like  │
│ session   │   post JSON       │  a human      │
└──────────┘                    └──────────────┘
```

**Why this works for LinkedIn:**
- LinkedIn's anti-bot detection targets DOM scraping patterns (MutationObserver hooks, rapid element queries, headless browser fingerprints)
- Computer Use doesn't touch the DOM at all — it reads pixels
- The browser is a real Chrome session with saved cookies from your manual login
- To LinkedIn, it looks like a human scrolling their feed

**Trade-offs:**
- Costs API tokens (~$0.01-0.03 per profile check with Sonnet)
- Slightly slower (1-2s for vision processing per screenshot)
- Handles any UI redesign automatically (no selectors to maintain)

```bash
# Enable computer use mode
python -m social_monitor monitor --computer-use --platforms twitter,linkedin

# Or set it as default in config
python -m social_monitor config set use_computer_use true
```

## Tiered Polling Strategy

Accounts are tiered by follower count for efficient polling:

- **Tier 1** (100K+ followers): Checked most frequently — these are the accounts where being first matters most
- **Tier 2** (10K-100K followers): Checked at moderate intervals
- **Tier 3** (<10K followers): Checked less frequently

## Priority Scoring

Posts are ranked by a priority score that factors in:

- **Follower count** — higher = more valuable
- **Original content** — replies and reposts are deprioritized (0.1x multiplier)
- **Reply count** — 0 replies = 2x boost (you can be first), <5 replies = 1.5x boost

## Alert Channels

### Terminal (always on)
Color-coded output with URGENT/HIGH/MEDIUM/LOW labels, post preview, and direct link.

### Desktop notifications
Uses `notify-send` (Linux) or `osascript` (macOS) for OS-level pop-ups.

### Webhook (Slack/Discord)
Send POST to an incoming webhook URL with formatted post details.

### Sound
System bell character — enable with `--sound` flag.

### Log file
Append-only log for audit trail — set via config: `alert_log_file`.

## Running as a Service

### Using systemd (Linux)

```ini
[Unit]
Description=Social Monitor
After=network.target

[Service]
Type=simple
ExecStart=/usr/bin/python -m social_monitor monitor
WorkingDirectory=/path/to/scholar-seeker-ai
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
```

### Using cron (single checks)

```cron
# Check every 2 minutes
*/2 * * * * cd /path/to/scholar-seeker-ai && python -m social_monitor check >> /tmp/social_monitor.log 2>&1
```

### Using tmux/screen

```bash
tmux new-session -d -s social-monitor 'python -m social_monitor monitor'
```

## Data Storage

All data is stored in `~/.social_monitor/`:

| File | Purpose |
|------|---------|
| `profiles.json` | Watchlist of accounts |
| `seen_posts.json` | Deduplication tracker |
| `browser_state.json` | Saved login session |
| `config.json` | Persisted configuration |
| `alert_history.json` | Recent alert log |
