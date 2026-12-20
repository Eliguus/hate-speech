"""Turn TikTok's nested JSON into flat rows.

Moderation-related fields are undocumented TikTok internals. They are kept as
observed (``status``, ``fold_status``, ``update_reason`` ...) and one derived flag,
``hidden``, is added; see METHODS.md for how they are operationalized.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _bool(value) -> int | None:
    return None if value is None else int(bool(value))


def _time(ts) -> str | None:
    ts = _int(ts)
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if ts else None


def video_row(item: dict) -> dict:
    """Fixed attributes of a video (what it is)."""
    author = item.get("author") or {}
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
        "author_verified": _bool(author.get("verified")),
        "duration_sec": _int((item.get("video") or {}).get("duration")),
        "music_title": music.get("title"),
        "music_author": music.get("authorName"),
    }


def video_state(item: dict) -> dict:
    """Changing state of a video (counts, moderation flags) at one observation."""
    stats = {**(item.get("stats") or {}), **(item.get("statsV2") or {})}  # V2 = exact counts
    followers = {**(item.get("authorStats") or {}), **(item.get("authorStatsV2") or {})}
    return {
        "is_reviewing": _bool(item.get("isReviewing")),
        "private": _bool(item.get("privateItem") or item.get("secret")),
        "comment_status": _int(item.get("itemCommentStatus")),
        "views": _int(stats.get("playCount")),
        "likes": _int(stats.get("diggCount")),
        "comments": _int(stats.get("commentCount")),
        "shares": _int(stats.get("shareCount")),
        "saves": _int(stats.get("collectCount")),
        "author_followers": _int(followers.get("followerCount")),
    }


def comment_row(comment: dict) -> dict:
    """Fixed attributes of a comment."""
    user = comment.get("user") or {}
    parent = str(comment.get("reply_id") or "0")
    return {
        "comment_id": str(comment["cid"]),
        "video_id": str(comment.get("aweme_id")),
        "parent_comment_id": None if parent == "0" else parent,  # None = top-level
        "text": comment.get("text") or "",
        "language": comment.get("comment_language"),
        "created": _time(comment.get("create_time")),
        "author_id": user.get("uid"),
        "author_username": user.get("unique_id"),
        "author_nickname": user.get("nickname"),
    }


def is_hidden(status, fold_status) -> int:
    """TikTok folded/hid the comment: status 11 or fold_status 1 (observed convention)."""
    return int(_int(status) == 11 or _int(fold_status) == 1)


def comment_state(comment: dict) -> dict:
    """Moderation state and counts of a comment at one observation."""
    labels = [label.get("text") for label in comment.get("label_list") or [] if label.get("text")]
    return {
        "status": _int(comment.get("status")),
        "fold_status": _int(comment.get("fold_status")),
        "update_reason": comment.get("update_reason"),
        "no_show": _bool(comment.get("no_show")),
        "user_buried": _bool(comment.get("user_buried")),
        "hidden": is_hidden(comment.get("status"), comment.get("fold_status")),
        "labels": json.dumps(labels, ensure_ascii=False) if labels else None,
        "likes": _int(comment.get("digg_count")),
        "replies": _int(comment.get("reply_comment_total")),
    }
