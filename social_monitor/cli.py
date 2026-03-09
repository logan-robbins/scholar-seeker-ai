"""CLI entry point for the social monitoring service.

Usage:
    # Start continuous monitoring
    python -m social_monitor monitor

    # Run a single check
    python -m social_monitor check

    # Login to Twitter/X (saves session for headless use)
    python -m social_monitor login

    # Manage profiles
    python -m social_monitor profiles list
    python -m social_monitor profiles add @username
    python -m social_monitor profiles remove @username
    python -m social_monitor profiles import watchlist.json

    # Show config
    python -m social_monitor config show
    python -m social_monitor config set poll_interval_seconds 60

    # Show alert history
    python -m social_monitor history
"""

import argparse
import asyncio
import json
import logging
import sys

from .config import MonitorConfig, ensure_cache_dir
from .orchestrator import MonitorOrchestrator
from .profile_manager import ProfileManager
from .alerter import Alerter
from .feed_watcher import TwitterFeedWatcher
from .models import Profile


def setup_logging(verbose: bool = False):
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="social_monitor",
        description="Monitor high-value social media accounts for new posts.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose logging")

    sub = parser.add_subparsers(dest="command", help="Command to run")

    # monitor - continuous monitoring
    mon = sub.add_parser("monitor", help="Start continuous monitoring loop")
    mon.add_argument("--headless", action="store_true", default=True,
                     help="Run browser in headless mode (default)")
    mon.add_argument("--visible", action="store_true",
                     help="Run browser in visible mode")
    mon.add_argument("--interval", type=int, default=None,
                     help="Override poll interval (seconds)")
    mon.add_argument("--webhook", type=str, default=None,
                     help="Slack/Discord webhook URL for alerts")
    mon.add_argument("--no-desktop", action="store_true",
                     help="Disable desktop notifications")
    mon.add_argument("--sound", action="store_true",
                     help="Enable sound alerts")
    mon.add_argument("--max-age", type=int, default=None,
                     help="Max post age in minutes (default: 30)")
    mon.add_argument("--computer-use", action="store_true",
                     help="Use Claude vision (computer use) instead of DOM scraping. "
                          "Works on any platform including LinkedIn.")
    mon.add_argument("--platforms", type=str, default=None,
                     help="Comma-separated platforms to monitor (e.g., 'twitter,linkedin')")

    # check - single run
    sub.add_parser("check", help="Run a single check cycle and exit")

    # login - interactive browser login
    login_parser = sub.add_parser("login", help="Open browser to login (saves session for headless use)")
    login_parser.add_argument("--platform", default="twitter",
                              choices=["twitter", "linkedin"],
                              help="Platform to log into (default: twitter)")

    # profiles - manage watchlist
    profiles_parser = sub.add_parser("profiles", help="Manage profile watchlist")
    profiles_sub = profiles_parser.add_subparsers(dest="profiles_command")

    profiles_sub.add_parser("list", help="List all watched profiles")
    profiles_sub.add_parser("seed", help="Add default AI/ML seed profiles")

    add_p = profiles_sub.add_parser("add", help="Add a profile to watch")
    add_p.add_argument("handle", help="Profile handle (e.g., @karpathy)")
    add_p.add_argument("--platform", default="twitter", help="Platform (default: twitter)")
    add_p.add_argument("--name", default="", help="Display name")
    add_p.add_argument("--followers", type=int, default=0, help="Follower count")

    rm_p = profiles_sub.add_parser("remove", help="Remove a profile")
    rm_p.add_argument("handle", help="Profile handle to remove")
    rm_p.add_argument("--platform", default="twitter")

    imp_p = profiles_sub.add_parser("import", help="Import profiles from JSON file")
    imp_p.add_argument("file", help="Path to JSON file with profile data")

    # config
    config_parser = sub.add_parser("config", help="View or update configuration")
    config_sub = config_parser.add_subparsers(dest="config_command")
    config_sub.add_parser("show", help="Show current configuration")
    set_p = config_sub.add_parser("set", help="Set a config value")
    set_p.add_argument("key", help="Config key")
    set_p.add_argument("value", help="Config value")

    # history
    sub.add_parser("history", help="Show recent alert history")

    return parser


def cmd_monitor(args):
    """Start continuous monitoring."""
    config = MonitorConfig.load()

    if args.visible:
        config.headless = False
    if args.interval:
        config.poll_interval_seconds = args.interval
    if args.webhook:
        config.alert_webhook_url = args.webhook
    if args.no_desktop:
        config.alert_desktop = False
    if args.sound:
        config.alert_sound = True
    if args.max_age:
        config.max_post_age_minutes = args.max_age
    if args.computer_use:
        config.use_computer_use = True
    if args.platforms:
        config.platforms = [p.strip() for p in args.platforms.split(",")]

    orchestrator = MonitorOrchestrator(config)
    asyncio.run(orchestrator.run_forever())


def cmd_check(args):
    """Run a single check."""
    config = MonitorConfig.load()
    orchestrator = MonitorOrchestrator(config)
    new_posts = asyncio.run(orchestrator.run_once())
    print(f"\nFound {len(new_posts)} new posts")


def cmd_login(args):
    """Interactive login."""
    config = MonitorConfig.load()
    platform = getattr(args, "platform", "twitter")
    if config.use_computer_use:
        from .computer_use_monitor import ComputerUseMonitor
        monitor = ComputerUseMonitor(config)
        asyncio.run(monitor.login_interactive(platform))
    else:
        watcher = TwitterFeedWatcher(config)
        asyncio.run(watcher.login_interactive())


def cmd_profiles(args):
    """Manage profiles."""
    config = MonitorConfig.load()
    pm = ProfileManager(config)

    if args.profiles_command == "list" or not args.profiles_command:
        print(pm.export_summary() or "No profiles configured. Run 'profiles seed' to add defaults.")

    elif args.profiles_command == "seed":
        pm.seed_defaults()
        print(pm.export_summary())

    elif args.profiles_command == "add":
        handle = args.handle
        platform = args.platform

        if platform == "twitter":
            if not handle.startswith("@"):
                handle = f"@{handle}"
            profile_url = f"https://x.com/{handle.lstrip('@')}"
        elif platform == "linkedin":
            handle = handle.lstrip("@")
            profile_url = f"https://www.linkedin.com/in/{handle}/"
        else:
            if not handle.startswith("@"):
                handle = f"@{handle}"
            profile_url = ""

        profile = Profile(
            handle=handle,
            platform=platform,
            display_name=args.name,
            follower_count=args.followers,
            profile_url=profile_url,
        )
        if pm.add_profile(profile):
            pm.save()
            print(f"Added {handle} to watchlist")
        else:
            print(f"{handle} is already in the watchlist")

    elif args.profiles_command == "remove":
        handle = args.handle if args.handle.startswith("@") else f"@{args.handle}"
        if pm.remove_profile(handle, args.platform):
            print(f"Removed {handle} from watchlist")
        else:
            print(f"{handle} not found in watchlist")

    elif args.profiles_command == "import":
        pm.import_from_json(args.file)
        print(pm.export_summary())


def cmd_config(args):
    """View/update config."""
    config = MonitorConfig.load()

    if args.config_command == "show" or not args.config_command:
        from dataclasses import asdict
        print(json.dumps(asdict(config), indent=2))

    elif args.config_command == "set":
        from dataclasses import fields
        field_names = {f.name for f in fields(MonitorConfig)}
        if args.key not in field_names:
            print(f"Unknown config key: {args.key}")
            print(f"Valid keys: {', '.join(sorted(field_names))}")
            return

        field_type = {f.name: f.type for f in fields(MonitorConfig)}[args.key]
        # Cast the value to the appropriate type
        if field_type == "int":
            setattr(config, args.key, int(args.value))
        elif field_type == "float":
            setattr(config, args.key, float(args.value))
        elif field_type == "bool":
            setattr(config, args.key, args.value.lower() in ("true", "1", "yes"))
        else:
            setattr(config, args.key, args.value)

        config.save()
        print(f"Set {args.key} = {getattr(config, args.key)}")


def cmd_history(args):
    """Show alert history."""
    config = MonitorConfig.load()
    alerter = Alerter(config)
    alerter.print_summary()


def main():
    parser = build_parser()
    args = parser.parse_args()

    setup_logging(args.verbose)
    ensure_cache_dir()

    if not args.command:
        parser.print_help()
        return

    commands = {
        "monitor": cmd_monitor,
        "check": cmd_check,
        "login": cmd_login,
        "profiles": cmd_profiles,
        "config": cmd_config,
        "history": cmd_history,
    }

    handler = commands.get(args.command)
    if handler:
        handler(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
