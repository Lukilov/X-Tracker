#!/usr/bin/env python3
"""Best-effort scraper for public X profile posts.

Usage:
  python scripts/x_scrape_profile.py --profile-url https://x.com/<handle> --output data/posts.json

Notes:
- This is not guaranteed to capture full history.
- Respect platform terms and local law.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Dict, List, Optional, Set
from urllib.parse import urlparse

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

STATUS_RE = re.compile(r"/status/(\d+)")


@dataclass
class PostRecord:
    status_id: str
    post_url: str
    username: str
    text: str
    created_at: Optional[str]
    scraped_at_utc: str


def now_utc_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_profile_url(profile_url: str) -> str:
    raw = profile_url.strip()
    if not raw:
        raise ValueError("Empty profile URL")
    if not raw.startswith("http://") and not raw.startswith("https://"):
        raw = "https://x.com/" + raw.lstrip("@")
    parsed = urlparse(raw)
    if not parsed.netloc:
        raise ValueError("Invalid profile URL")
    normalized = f"https://{parsed.netloc}{parsed.path.rstrip('/')}"
    username = extract_username(normalized).lower()
    if username in {"username", "user", "handle"}:
        raise ValueError("Replace placeholder in --profile-url with a real X username")
    return normalized


def extract_username(profile_url: str) -> str:
    parsed = urlparse(profile_url)
    parts = [p for p in parsed.path.split("/") if p]
    if not parts:
        raise ValueError("Cannot extract username from URL")
    return parts[0]


def ensure_db(db_path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS posts (
            status_id TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            post_url TEXT NOT NULL,
            text TEXT,
            created_at TEXT,
            scraped_at_utc TEXT NOT NULL,
            raw_json TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def upsert_posts(conn: sqlite3.Connection, posts: List[PostRecord]) -> None:
    rows = [
        (
            p.status_id,
            p.username,
            p.post_url,
            p.text,
            p.created_at,
            p.scraped_at_utc,
            json.dumps(asdict(p), ensure_ascii=False),
        )
        for p in posts
    ]
    conn.executemany(
        """
        INSERT INTO posts (status_id, username, post_url, text, created_at, scraped_at_utc, raw_json)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(status_id) DO UPDATE SET
          username=excluded.username,
          post_url=excluded.post_url,
          text=excluded.text,
          created_at=excluded.created_at,
          scraped_at_utc=excluded.scraped_at_utc,
          raw_json=excluded.raw_json
        """,
        rows,
    )
    conn.commit()


def scrape_profile(
    profile_url: str,
    max_scrolls: int,
    stop_after_no_new: int,
    scroll_wait_ms: int,
    headless: bool,
    user_data_dir: Optional[str],
    login_wait_timeout_sec: int,
    browser_channel: str,
) -> List[PostRecord]:
    username = extract_username(profile_url)
    seen_ids: Set[str] = set()
    posts: List[PostRecord] = []

    def try_click_show_more(page) -> None:
        candidates = [
            "text=Show more posts",
            "text=Show additional posts",
            "text=Show probable spam",
            "text=Retry",
        ]
        for selector in candidates:
            btn = page.locator(selector).first
            try:
                if btn.count() > 0 and btn.is_visible():
                    btn.click(timeout=1200)
                    page.wait_for_timeout(700)
            except Exception:
                continue

    def has_signup_wall(page) -> bool:
        wall_patterns = [
            "Sign up to see more",
            "Sign in to continue",
            "Create account",
            "Log in",
        ]
        for pattern in wall_patterns:
            if page.get_by_text(pattern).count() > 0:
                return True
        return False

    def wait_for_login_if_needed(page, timeout_sec: int) -> bool:
        if timeout_sec <= 0:
            return not has_signup_wall(page)
        if not has_signup_wall(page):
            return True
        print(
            f"[auth] login/signup wall detected. Please log in in the opened browser window. Waiting up to {timeout_sec}s...",
            file=sys.stderr,
        )
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            if not has_signup_wall(page):
                page.wait_for_timeout(1200)
                print("[auth] wall removed, continuing scrape", file=sys.stderr)
                return True
            page.wait_for_timeout(1500)
        return False

    with sync_playwright() as p:
        launch_channel = None if browser_channel == "chromium" else browser_channel
        if user_data_dir:
            os.makedirs(user_data_dir, exist_ok=True)
            context = p.chromium.launch_persistent_context(
                user_data_dir=user_data_dir,
                headless=headless,
                channel=launch_channel,
                viewport={"width": 1400, "height": 1800},
            )
            page = context.new_page()
            browser = None
        else:
            browser = p.chromium.launch(headless=headless, channel=launch_channel)
            context = browser.new_context(viewport={"width": 1400, "height": 1800})
            page = context.new_page()

        try:
            page.goto(profile_url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(2500)
            if headless:
                # In headless mode we cannot do interactive login.
                if has_signup_wall(page):
                    print("[stop] login/signup wall detected on page (headless mode)", file=sys.stderr)
                    return posts
            else:
                if not wait_for_login_if_needed(page, login_wait_timeout_sec):
                    print("[stop] login/signup wall detected on page", file=sys.stderr)
                    return posts

            stagnant_rounds = 0
            for i in range(max_scrolls):
                try_click_show_more(page)
                article_count = page.locator("article[data-testid='tweet']").count()
                before_count = len(posts)

                for idx in range(article_count):
                    article = page.locator("article[data-testid='tweet']").nth(idx)
                    link = article.locator("a[href*='/status/']").first
                    href = link.get_attribute("href")
                    if not href:
                        continue

                    m = STATUS_RE.search(href)
                    if not m:
                        continue
                    status_id = m.group(1)
                    if status_id in seen_ids:
                        continue

                    seen_ids.add(status_id)
                    if href.startswith("http"):
                        post_url = href
                    else:
                        post_url = "https://x.com" + href

                    text_locator = article.locator("div[data-testid='tweetText']")
                    text = text_locator.first.inner_text().strip() if text_locator.count() > 0 else ""

                    time_locator = article.locator("time")
                    created_at = time_locator.first.get_attribute("datetime") if time_locator.count() > 0 else None

                    posts.append(
                        PostRecord(
                            status_id=status_id,
                            post_url=post_url,
                            username=username,
                            text=text,
                            created_at=created_at,
                            scraped_at_utc=now_utc_iso(),
                        )
                    )

                new_count = len(posts) - before_count
                if new_count == 0:
                    stagnant_rounds += 1
                else:
                    stagnant_rounds = 0

                print(f"[progress] scroll {i + 1}/{max_scrolls}, total_posts={len(posts)}, new={new_count}", file=sys.stderr)

                if has_signup_wall(page):
                    if headless or not wait_for_login_if_needed(page, login_wait_timeout_sec):
                        print("[stop] login/signup wall detected on page", file=sys.stderr)
                        break

                if stagnant_rounds >= stop_after_no_new:
                    print("[stop] no new posts detected for multiple rounds", file=sys.stderr)
                    break

                page.keyboard.press("End")
                page.wait_for_timeout(350)
                page.mouse.wheel(0, 12000)
                page.wait_for_timeout(350)
                page.keyboard.press("PageDown")
                page.wait_for_timeout(scroll_wait_ms)

            return posts
        except PlaywrightTimeoutError as e:
            raise RuntimeError(f"Timeout while loading profile page: {e}")
        finally:
            context.close()
            if browser:
                browser.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Best-effort scrape of public X profile posts.")
    parser.add_argument("--profile-url", required=True, help="Profile URL (example: https://x.com/nasa)")
    parser.add_argument("--output", default="data/x_scraped_posts.json", help="Output JSON path")
    parser.add_argument("--db", default="", help="Optional SQLite DB path")
    parser.add_argument("--max-scrolls", type=int, default=300, help="Maximum scroll rounds")
    parser.add_argument("--stop-after-no-new", type=int, default=8, help="Stop after N rounds without new posts")
    parser.add_argument("--scroll-wait-ms", type=int, default=1200, help="Wait after each scroll in milliseconds")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--headed", dest="headed", action="store_true", help="Run browser in headed mode (default)")
    mode_group.add_argument("--headless", dest="headed", action="store_false", help="Run browser in headless mode")
    parser.set_defaults(headed=True)
    parser.add_argument(
        "--user-data-dir",
        default="",
        help="Optional Chrome user data dir (useful for persistent login/session)",
    )
    parser.add_argument(
        "--login-wait-timeout-sec",
        type=int,
        default=180,
        help="In headed mode, wait this many seconds for manual login when wall is detected (default 180)",
    )
    parser.add_argument(
        "--browser-channel",
        choices=["chromium", "chrome"],
        default="chromium",
        help="Browser channel to use (default chromium). Try 'chrome' if login is blocked.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        profile_url = normalize_profile_url(args.profile_url)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 1

    posts = scrape_profile(
        profile_url=profile_url,
        max_scrolls=max(1, args.max_scrolls),
        stop_after_no_new=max(1, args.stop_after_no_new),
        scroll_wait_ms=max(200, args.scroll_wait_ms),
        headless=not args.headed,
        user_data_dir=args.user_data_dir or None,
        login_wait_timeout_sec=max(0, args.login_wait_timeout_sec),
        browser_channel=args.browser_channel,
    )

    output_dir = os.path.dirname(os.path.abspath(args.output))
    os.makedirs(output_dir, exist_ok=True)

    username = extract_username(profile_url)
    payload: Dict[str, object] = {
        "source": "best-effort scraping (Playwright)",
        "profile_url": profile_url,
        "username": username,
        "scraped_at_utc": now_utc_iso(),
        "total_posts": len(posts),
        "posts": [asdict(p) for p in posts],
    }

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    if args.db:
        conn = ensure_db(args.db)
        try:
            upsert_posts(conn, posts)
        finally:
            conn.close()

    print(f"Saved {len(posts)} posts to {args.output}")
    if len(posts) == 0:
        print(
            "No posts found. Try a real profile URL and/or run with --headed --user-data-dir .pw-user.",
            file=sys.stderr,
        )
    if args.db:
        print(f"Upserted {len(posts)} posts into SQLite DB: {args.db}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
