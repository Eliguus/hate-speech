"""What to collect: feeds (search / hashtag / profile), single videos, comments, accounts."""

from __future__ import annotations

import logging
import random
import re
import time
from dataclasses import dataclass, field
from urllib.parse import quote, urlencode

from .browser import Capture, TikTokBrowser

log = logging.getLogger(__name__)

# page URL, the API endpoint whose responses carry its videos, extra endpoints to keep
FEEDS = {
    "search": ("https://www.tiktok.com/search/video?{}", "/api/search/item/full/", ()),
    "hashtag": ("https://www.tiktok.com/tag/{}", "/api/challenge/item_list/",
                ("/api/challenge/detail/",)),
    "user": ("https://www.tiktok.com/@{}", "/api/post/item_list/", ()),
}


def video_id(value: str) -> str:
    """Video ID from a URL or a bare ID."""
    match = re.search(r"(\d{15,25})", value)
    if not match:
        raise ValueError(f"Not a TikTok video URL or ID: {value!r}")
    return match.group(1)


def normalize_target(kind: str, target: str) -> str:
    target = str(target).strip()
    if kind == "hashtag":
        return target.lstrip("#").strip().lower()
    if kind == "user":
        return target.lstrip("@").strip().lower()
    return " ".join(target.lstrip("#@").split()).lower()  # as searched; case-insensitive


def _videos_in(payload: dict) -> list[dict]:
    if payload.get("itemList") or payload.get("item_list"):
        return payload.get("itemList") or payload.get("item_list")
    # search responses wrap videos as {"type": 1, "item": {...}}
    return [d["item"] for d in payload.get("data") or [] if isinstance(d, dict) and d.get("item")]


def feed(browser: TikTokBrowser, kind: str, target: str, max_items: int) -> Capture:
    """Videos (and page metadata) from a search, hashtag or profile page."""
    page, endpoint, side = FEEDS[kind]
    target = target.strip().lstrip("#@")
    url = page.format(urlencode({"q": target}) if kind == "search" else quote(target))
    if kind == "search" and not browser.is_logged_in():
        log.warning("Search only returns results when logged in: run `scrape.py login` "
                    "or pass --cookies cookies.txt")
    return browser.scroll_capture(url, endpoint, _videos_in, max_items, side_endpoints=side)


@dataclass
class VideoPage:
    item: dict | None           # TikTok's video object, if available
    status_code: int | None     # None = page gave no answer (NOT evidence of removal)
    status_msg: str = ""
    detail: dict = field(default_factory=dict)


def video_page(browser: TikTokBrowser, url: str) -> VideoPage:
    """Open one video page and report whether TikTok serves the video."""
    browser.goto(url)
    data = browser.page_data()
    if not data:
        return VideoPage(None, None, "no page data")
    detail = data.get("__DEFAULT_SCOPE__", {}).get("webapp.video-detail")
    if detail is None:
        return VideoPage(None, None, "no video-detail in page data")
    item = (detail.get("itemInfo") or {}).get("itemStruct") or None
    code = detail.get("statusCode")
    code = int(code) if code is not None else (0 if item else None)
    slim = {k: v for k, v in detail.items() if k != "itemInfo"}
    return VideoPage(item, code, detail.get("statusMsg") or "", slim)


def user_status(browser: TikTokBrowser, username: str) -> tuple[int | None, str]:
    """Status TikTok gives an account page. NB: nonexistent accounts also say 'user banned'."""
    browser.goto(f"https://www.tiktok.com/@{quote(username)}")
    detail = (browser.page_data() or {}).get("__DEFAULT_SCOPE__", {}).get("webapp.user-detail")
    if not detail:
        return None, "no page data"
    return detail.get("statusCode"), detail.get("statusMsg") or ""


@dataclass
class Listing:
    """One comment list (a video's top-level comments, or one reply thread)."""
    parent: str | None
    comments: list[dict]
    complete: bool              # True = paged to the end without errors
    total_reported: int | None = None


def listing(browser: TikTokBrowser, path: str, limit: int, parent: str | None = None) -> Listing:
    """Follow TikTok's cursor through a comment list, up to ``limit`` comments."""
    cursor, found, total = 0, {}, None

    def result(complete: bool) -> Listing:
        return Listing(parent, list(found.values()), complete, total)

    while True:
        data = browser.fetch_json(f"{path}&count=50&cursor={cursor}")
        if not data or data.get("status_code", 0) != 0:
            return result(False)  # error: can't tell what is missing
        total = data.get("total", total)
        for comment in data.get("comments") or []:
            found.setdefault(comment["cid"], comment)  # pages can overlap
            if len(found) >= limit:
                return result(not data.get("has_more") and comment is data["comments"][-1])
        if not data.get("has_more"):
            return result(True)
        if data.get("cursor") == cursor:
            return result(False)
        cursor = data["cursor"]
        time.sleep(random.uniform(1.0, 2.5))


def comments(browser: TikTokBrowser, vid: str, limit: int, *, replies: bool = False,
             replies_limit: int = 200) -> list[Listing]:
    """Top-level comments of a video, plus the reply thread of each if ``replies``.

    TikTok embeds the first reply or two in each top-level comment; those are
    returned too (in a listing marked incomplete) even without ``replies``.
    """
    top = listing(browser, f"/api/comment/list/?aid=1988&aweme_id={vid}", limit)
    out = [top]
    for c in top.comments:
        embedded = c.get("reply_comment") or []
        total = int(c.get("reply_comment_total") or 0)
        if replies and total > len(embedded):
            path = f"/api/comment/list/reply/?aid=1988&item_id={vid}&comment_id={c['cid']}"
            out.append(listing(browser, path, replies_limit, parent=c["cid"]))
        elif embedded:
            out.append(Listing(c["cid"], embedded, total <= len(embedded), total))
    return out
