"""Turn TikTok's nested JSON into flat rows."""

from __future__ import annotations

from datetime import datetime, timezone


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _time(ts) -> str | None:
    ts = _int(ts)
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if ts else None


def video_row(item: dict) -> dict:
    author = item.get("author") or {}
    # statsV2 holds exact counts (as strings); stats may be rounded
    stats = {**(item.get("stats") or {}), **(item.get("statsV2") or {})}
    followers = {**(item.get("authorStats") or {}), **(item.get("authorStatsV2") or {})}
    extras = list(item.get("textExtra") or [])
    for content in item.get("contents") or []:
        extras += content.get("textExtra") or []
    hashtags = dict.fromkeys(e["hashtagName"] for e in extras if e.get("hashtagName"))
    music = item.get("music") or {}
    return {
        "video_id": str(item["id"]),
        "url": f"https://www.tiktok.com/@{author.get('uniqueId', '')}/video/{item['id']}",
        "description": item.get("desc") or "",
        "hashtags": " ".join(hashtags),
        "language": item.get("textLanguage"),
        "created": _time(item.get("createTime")),
        "author_id": author.get("id"),
        "author_username": author.get("uniqueId"),
        "author_nickname": author.get("nickname"),
        "author_verified": int(bool(author.get("verified"))),
        "author_followers": _int(followers.get("followerCount")),
        "views": _int(stats.get("playCount")),
        "likes": _int(stats.get("diggCount")),
        "comments": _int(stats.get("commentCount")),
        "shares": _int(stats.get("shareCount")),
        "saves": _int(stats.get("collectCount")),
        "duration_sec": _int((item.get("video") or {}).get("duration")),
        "music_title": music.get("title"),
        "music_author": music.get("authorName"),
    }


def comment_row(comment: dict) -> dict:
    user = comment.get("user") or {}
    parent = str(comment.get("reply_id") or "0")
    return {
        "comment_id": str(comment["cid"]),
        "video_id": str(comment.get("aweme_id")),
        "parent_comment_id": None if parent == "0" else parent,  # None = top-level
        "text": comment.get("text") or "",
        "language": comment.get("comment_language"),
        "created": _time(comment.get("create_time")),
        "likes": _int(comment.get("digg_count")),
        "replies": _int(comment.get("reply_comment_total")),
        "author_id": user.get("uid"),
        "author_username": user.get("unique_id"),
        "author_nickname": user.get("nickname"),
    }
