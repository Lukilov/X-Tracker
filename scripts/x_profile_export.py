#!/usr/bin/env python3
"""Export public posts from an X profile to JSON using the X API v2.

Usage:
  python scripts/x_profile_export.py --username <handle> --output data.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests
from dotenv import load_dotenv

API_BASE = "https://api.x.com/2"
TWEET_FIELDS = ",".join(
    [
        "id",
        "text",
        "created_at",
        "lang",
        "author_id",
        "conversation_id",
        "public_metrics",
        "possibly_sensitive",
        "source",
        "referenced_tweets",
        "entities",
        "in_reply_to_user_id",
    ]
)


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _request(
    session: requests.Session,
    method: str,
    url: str,
    params: Optional[Dict[str, Any]] = None,
    retries: int = 4,
) -> Dict[str, Any]:
    backoff_seconds = 2

    for attempt in range(1, retries + 1):
        response = session.request(method, url, params=params, timeout=30)

        if response.status_code == 429:
            reset_ts = response.headers.get("x-rate-limit-reset")
            if reset_ts and reset_ts.isdigit():
                sleep_for = max(1, int(reset_ts) - int(time.time()) + 1)
            else:
                sleep_for = backoff_seconds
                backoff_seconds *= 2
            print(f"[rate-limit] sleeping {sleep_for}s before retry...", file=sys.stderr)
            time.sleep(sleep_for)
            continue

        if response.status_code >= 500:
            if attempt == retries:
                response.raise_for_status()
            print(f"[server-error {response.status_code}] retrying...", file=sys.stderr)
            time.sleep(backoff_seconds)
            backoff_seconds *= 2
            continue

        if response.status_code >= 400:
            # Return readable API error details.
            try:
                payload = response.json()
            except Exception:
                payload = {"raw": response.text}
            raise RuntimeError(f"API request failed ({response.status_code}): {json.dumps(payload, ensure_ascii=False)}")

        return response.json()

    raise RuntimeError("Request failed after retries")


def get_user_id(session: requests.Session, username: str) -> str:
    url = f"{API_BASE}/users/by/username/{username}"
    payload = _request(session, "GET", url, params={"user.fields": "id,name,username,created_at,public_metrics,verified"})
    user = payload.get("data")
    if not user or "id" not in user:
        raise RuntimeError(f"User @{username} not found or not accessible")
    return user["id"]


def fetch_posts(
    session: requests.Session,
    user_id: str,
    include_replies: bool,
    include_retweets: bool,
    max_results_per_page: int = 100,
) -> List[Dict[str, Any]]:
    url = f"{API_BASE}/users/{user_id}/tweets"
    params: Dict[str, Any] = {
        "max_results": max(5, min(max_results_per_page, 100)),
        "tweet.fields": TWEET_FIELDS,
        "exclude": [],
    }

    if not include_replies:
        params["exclude"].append("replies")
    if not include_retweets:
        params["exclude"].append("retweets")
    if not params["exclude"]:
        params.pop("exclude")
    else:
        params["exclude"] = ",".join(params["exclude"])

    collected: List[Dict[str, Any]] = []
    next_token: Optional[str] = None

    while True:
        if next_token:
            params["pagination_token"] = next_token
        elif "pagination_token" in params:
            del params["pagination_token"]

        payload = _request(session, "GET", url, params=params)
        page_data = payload.get("data", [])
        collected.extend(page_data)

        meta = payload.get("meta", {})
        next_token = meta.get("next_token")

        print(f"[progress] fetched {len(collected)} posts", file=sys.stderr)

        if not next_token:
            break

    return collected


def fetch_comments_for_post(
    session: requests.Session,
    post_id: str,
    page_size: int = 100,
    max_comments: int = 500,
) -> List[Dict[str, Any]]:
    url = f"{API_BASE}/tweets/search/recent"
    params: Dict[str, Any] = {
        "query": f"conversation_id:{post_id} is:reply",
        "max_results": max(10, min(page_size, 100)),
        "tweet.fields": TWEET_FIELDS,
    }

    comments: List[Dict[str, Any]] = []
    next_token: Optional[str] = None

    while True:
        if next_token:
            params["next_token"] = next_token
        elif "next_token" in params:
            del params["next_token"]

        payload = _request(session, "GET", url, params=params)
        page_data = payload.get("data", [])
        comments.extend(page_data)

        if len(comments) >= max_comments:
            comments = comments[:max_comments]
            break

        meta = payload.get("meta", {})
        next_token = meta.get("next_token")
        if not next_token:
            break

    return comments


def fetch_comments_for_posts(
    session: requests.Session,
    posts: List[Dict[str, Any]],
    page_size: int = 100,
    max_comments_per_post: int = 500,
) -> Dict[str, List[Dict[str, Any]]]:
    comments_by_post_id: Dict[str, List[Dict[str, Any]]] = {}

    for idx, post in enumerate(posts, start=1):
        post_id = post.get("id")
        if not post_id:
            continue

        comments = fetch_comments_for_post(
            session=session,
            post_id=post_id,
            page_size=page_size,
            max_comments=max_comments_per_post,
        )
        comments_by_post_id[post_id] = comments
        print(f"[progress] fetched comments for {idx}/{len(posts)} posts", file=sys.stderr)

    return comments_by_post_id


def build_export(
    username: str,
    posts: List[Dict[str, Any]],
    comments_by_post_id: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    # Keep both rich records and plain text list for fast qualitative analysis.
    statements = [p.get("text", "") for p in posts if p.get("text")]
    comments_by_post_id = comments_by_post_id or {}
    comments_flat = []
    for post_comments in comments_by_post_id.values():
        comments_flat.extend(post_comments)
    comment_statements = [c.get("text", "") for c in comments_flat if c.get("text")]

    return {
        "source": "X API v2",
        "username": luka_mesec99754,
        "exported_at_utc": _now_utc_iso(),
        "total_posts": len(posts),
        "statements": statements,
        "total_comments": len(comments_flat),
        "comment_statements": comment_statements,
        "comments_by_post_id": comments_by_post_id,
        "posts": posts,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export public posts from an X profile to JSON.")
    parser.add_argument("--username", required=True, help="Profile handle without @ (example: nasa)")
    parser.add_argument("--output", default="x_posts.json", help="Output JSON file path")
    parser.add_argument("--include-replies", action="store_true", help="Include replies in export")
    parser.add_argument("--include-retweets", action="store_true", help="Include reposts/retweets in export")
    parser.add_argument(
        "--include-comments",
        action="store_true",
        help="Include comments (replies to each exported post) using search endpoint",
    )
    parser.add_argument(
        "--max-comments-per-post",
        type=int,
        default=500,
        help="Max comments to fetch per post when --include-comments is set (default 500)",
    )
    parser.add_argument(
        "--comments-page-size",
        type=int,
        default=100,
        help="Comments per page for search endpoint (10-100, default 100)",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=100,
        help="Posts per page (5-100, default 100)",
    )
    return parser.parse_args()


def main() -> int:
    load_dotenv()
    args = parse_args()

    bearer = os.getenv("X_BEARER_TOKEN", "").strip()
    if not bearer:
        print("Missing X_BEARER_TOKEN in environment. Copy .env.example -> .env and set your token.", file=sys.stderr)
        return 1

    username = args.username.strip().lstrip("@")
    if not username:
        print("Invalid username", file=sys.stderr)
        return 1

    session = requests.Session()
    session.headers.update({"Authorization": f"Bearer {bearer}"})

    user_id = get_user_id(session, username)
    posts = fetch_posts(
        session,
        user_id,
        include_replies=args.include_replies,
        include_retweets=args.include_retweets,
        max_results_per_page=args.page_size,
    )

    comments_by_post_id: Dict[str, List[Dict[str, Any]]] = {}
    if args.include_comments:
        comments_by_post_id = fetch_comments_for_posts(
            session=session,
            posts=posts,
            page_size=args.comments_page_size,
            max_comments_per_post=max(1, args.max_comments_per_post),
        )

    data = build_export(username=username, posts=posts, comments_by_post_id=comments_by_post_id)

    output_dir = os.path.dirname(os.path.abspath(args.output))
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    print(f"Saved {len(posts)} posts and {data.get('total_comments', 0)} comments to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
