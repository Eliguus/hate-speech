"""What to collect: videos from search / hashtag / profile pages, single videos, comments."""

from __future__ import annotations

import logging
import random
import re
import time
from typing import Iterator
from urllib.parse import quote, urlencode

from .browser import TikTokBrowser

log = logging.getLogger(__name__)

# page URL and the API endpoint whose responses carry its videos
FEEDS = {
    "search": ("https://www.tiktok.com/search/video?{}", "/api/search/item/full/"),
    "hashtag": ("https://www.tiktok.com/tag/{}", "/api/challenge/item_list/"),
    "user": ("https://www.tiktok.com/@{}", "/api/post/item_list/"),
}


def video_id(value: str) -> str:
    """Video ID from a URL or a bare ID."""
    match = re.search(r"(\d{15,25})", value)
    if not match:
        raise ValueError(f"Not a TikTok video URL or ID: {value!r}")
    return match.group(1)


def _videos_in(payload: dict) -> list[dict]:
    return payload.get("itemList") or payload.get("item_list") or []


def feed_videos(browser: TikTokBrowser, kind: str, target: str, max_items: int) -> list[dict]:
    """Videos from a search, hashtag or profile page."""
    page, endpoint = FEEDS[kind]
    target = target.lstrip("#@")
    url = page.format(urlencode({"q": target}) if kind == "search" else quote(target))
    if kind == "search" and not browser.is_logged_in():
        log.warning("Search only returns results when logged in: run `scrape.py login` "
                    "or pass --cookies cookies.txt")
    return browser.scroll_capture(url, endpoint, _videos_in, max_items)


def video_details(browser: TikTokBrowser, url: str) -> dict | None:
    """Full metadata of one video, from its page URL (``https://www.tiktok.com/@user/video/ID``)."""
    vid = video_id(url)
    browser.goto(url)
    detail = ((browser.page_data() or {}).get("__DEFAULT_SCOPE__", {})
              .get("webapp.video-detail", {}))
    item = (detail.get("itemInfo") or {}).get("itemStruct")
    if not item:
        log.warning("Video %s unavailable (removed or private?)", vid)
    return item


def _pages(browser: TikTokBrowser, path: str, limit: int) -> Iterator[dict]:
    """Follow TikTok's cursor through a comment listing."""
    cursor, count = 0, 0
    while count < limit:
        data = browser.fetch_json(f"{path}&count=50&cursor={cursor}")
        if not data or data.get("status_code", 0) != 0:
            return
        for comment in data.get("comments") or []:
            yield comment
            count += 1
            if count >= limit:
                return
        if not data.get("has_more") or data.get("cursor") == cursor:
            return
        cursor = data["cursor"]
        time.sleep(random.uniform(1.0, 2.5))


def comments(browser: TikTokBrowser, vid: str, limit: int, *, replies: bool = False,
             replies_limit: int = 50) -> list[dict]:
    """Top-level comments of a video, plus their reply threads if ``replies``."""
    top = list(_pages(browser, f"/api/comment/list/?aid=1988&aweme_id={vid}", limit))
    found = {c["cid"]: c for c in top}
    for c in top:
        for reply in c.get("reply_comment") or []:  # TikTok embeds the first reply
            found.setdefault(reply["cid"], reply)
        if replies and int(c.get("reply_comment_total") or 0) > len(c.get("reply_comment") or []):
            path = f"/api/comment/list/reply/?aid=1988&item_id={vid}&comment_id={c['cid']}"
            for reply in _pages(browser, path, replies_limit):
                found.setdefault(reply["cid"], reply)
    return list(found.values())
