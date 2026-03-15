#!/usr/bin/env python3
"""Run x_scrape_profile.py in multiple sequential passes and merge by SQLite.

Useful when scraping is flaky and each pass may discover a few additional posts.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List


def now_utc_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def count_posts(db_path: str) -> int:
    if not os.path.exists(db_path):
        return 0
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute("SELECT COUNT(*) FROM posts").fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


def dump_db_to_json(db_path: str, output_path: str, profile_url: str) -> int:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT status_id, post_url, username, text, created_at, scraped_at_utc
            FROM posts
            ORDER BY
              CASE WHEN created_at IS NULL OR created_at = '' THEN 1 ELSE 0 END ASC,
              created_at DESC,
              status_id DESC
            """
        ).fetchall()
    finally:
        conn.close()

    posts: List[Dict[str, Any]] = [dict(r) for r in rows]
    username = ""
    if posts:
        username = str(posts[0].get("username", ""))

    payload: Dict[str, Any] = {
        "source": "best-effort scraping (Playwright, multi-pass)",
        "profile_url": profile_url,
        "username": username,
        "scraped_at_utc": now_utc_iso(),
        "total_posts": len(posts),
        "posts": posts,
    }

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    return len(posts)


def build_pass_cmd(args: argparse.Namespace, script_path: Path, output_tmp: str) -> List[str]:
    cmd: List[str] = [
        sys.executable,
        str(script_path),
        "--profile-url",
        args.profile_url,
        "--output",
        output_tmp,
        "--db",
        args.db,
        "--max-scrolls",
        str(args.max_scrolls),
        "--stop-after-no-new",
        str(args.stop_after_no_new),
        "--scroll-wait-ms",
        str(args.scroll_wait_ms),
        "--login-wait-timeout-sec",
        str(args.login_wait_timeout_sec),
        "--browser-channel",
        args.browser_channel,
    ]

    if not args.headed:
        cmd.append("--headless")
    if args.user_data_dir:
        cmd.extend(["--user-data-dir", args.user_data_dir])
    return cmd


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run multiple sequential X profile scraping passes.")
    parser.add_argument("--profile-url", required=True, help="Profile URL (example: https://x.com/lukamesec)")
    parser.add_argument("--output", default="data/x_scraped_posts.json", help="Final merged JSON output")
    parser.add_argument("--db", required=True, help="SQLite DB path (used for dedup across passes)")
    parser.add_argument("--passes", type=int, default=6, help="Maximum number of sequential passes")
    parser.add_argument(
        "--stop-after-stale-passes",
        type=int,
        default=2,
        help="Stop early after N passes with zero new posts",
    )
    parser.add_argument("--sleep-between-sec", type=int, default=5, help="Sleep between passes")
    parser.add_argument("--max-scrolls", type=int, default=2000, help="Forwarded to x_scrape_profile.py")
    parser.add_argument("--stop-after-no-new", type=int, default=30, help="Forwarded to x_scrape_profile.py")
    parser.add_argument("--scroll-wait-ms", type=int, default=2500, help="Forwarded to x_scrape_profile.py")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--headed", dest="headed", action="store_true", help="Forwarded to x_scrape_profile.py (default)")
    mode_group.add_argument("--headless", dest="headed", action="store_false", help="Forwarded to x_scrape_profile.py")
    parser.set_defaults(headed=True)
    parser.add_argument("--user-data-dir", default=".pw-user", help="Forwarded to x_scrape_profile.py")
    parser.add_argument(
        "--login-wait-timeout-sec",
        type=int,
        default=600,
        help="Forwarded to x_scrape_profile.py",
    )
    parser.add_argument(
        "--browser-channel",
        choices=["chromium", "chrome"],
        default="chromium",
        help="Forwarded to x_scrape_profile.py",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.passes < 1:
        print("--passes must be >= 1", file=sys.stderr)
        return 1

    script_path = Path(__file__).with_name("x_scrape_profile.py")
    if not script_path.exists():
        print(f"Missing scraper script: {script_path}", file=sys.stderr)
        return 1

    stale_passes = 0
    tmp_output = str(Path(args.output).with_suffix(".pass.json"))

    for i in range(1, args.passes + 1):
        before = count_posts(args.db)
        cmd = build_pass_cmd(args, script_path, tmp_output)
        print(f"[batch] pass {i}/{args.passes}, before={before}", file=sys.stderr)
        res = subprocess.run(cmd, check=False)
        if res.returncode != 0:
            print(f"[batch] pass {i} failed with code {res.returncode}", file=sys.stderr)
            return res.returncode

        after = count_posts(args.db)
        gained = after - before
        print(f"[batch] pass {i} done, after={after}, gained={gained}", file=sys.stderr)

        if gained <= 0:
            stale_passes += 1
        else:
            stale_passes = 0

        if stale_passes >= args.stop_after_stale_passes:
            print("[batch] stopping early: stale passes threshold reached", file=sys.stderr)
            break

        if i < args.passes and args.sleep_between_sec > 0:
            time.sleep(args.sleep_between_sec)

    total = dump_db_to_json(args.db, args.output, args.profile_url)
    print(f"Saved merged {total} unique posts to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
