"""Run jobs and store results; finished jobs are skipped on the next run.

A job is a dict (one ``[[job]]`` in jobs.toml):
    type       "search", "hashtag", "user" or "video"
    target     keyword / hashtag / username / list of video URLs or IDs
    max_videos videos to collect (default 100; ignored for "video")
    comments   top-level comments per video (default 0 = none)
    replies    also collect reply threads (default false)
"""

from __future__ import annotations

import logging

from . import collectors
from .browser import CaptchaError, TikTokBrowser
from .storage import Store

log = logging.getLogger(__name__)


def run(jobs: list[dict], store: Store, browser: TikTokBrowser, force: bool = False) -> None:
    for n, job in enumerate(jobs, 1):
        log.info("=== Job %d/%d: %s %s", n, len(jobs), job["type"], job["target"])
        try:
            video_ids = _videos(job, store, browser, force)
            if job.get("comments"):
                for i, vid in enumerate(video_ids, 1):
                    _comments(vid, job, store, browser, force, f"{i}/{len(video_ids)}")
        except CaptchaError as exc:
            log.error("%s", exc)
            break
    log.info("Collected so far: %s", store.summary())


def _videos(job: dict, store: Store, browser: TikTokBrowser, force: bool) -> list[str]:
    kind, target = job["type"], job["target"]
    if kind == "video":
        ids = []
        for url in [target] if isinstance(target, str) else target:
            vid = collectors.video_id(url)
            ids.append(vid)
            key = f"video:{vid}"
            if store.is_done(key) and not force:
                continue
            if not url.startswith("http"):  # bare ID: TikTok needs the username in the URL
                url = store.videos.get(vid, {}).get("url", f"https://www.tiktok.com/@/video/{vid}")
            try:
                item = collectors.video_details(browser, url)
            except CaptchaError:
                raise
            except Exception as exc:
                log.warning("Video %s failed: %s", vid, str(exc).splitlines()[0])
                store.finish(key, 0, str(exc).splitlines()[0])
                continue
            if item:
                store.save_videos([item], key)
            store.finish(key, int(bool(item)), None if item else "unavailable")
        return ids

    key = f"{kind}:{str(target).lower().lstrip('#@')}"
    if store.is_done(key) and not force:
        log.info("Already collected %s (use --force to redo)", key)
        return store.videos_of(key)
    try:
        items = collectors.feed_videos(browser, kind, str(target), int(job.get("max_videos", 100)))
    except CaptchaError:
        raise
    except Exception as exc:
        log.exception("%s failed", key)
        store.finish(key, 0, repr(exc))
        return []
    store.save_videos(items, key)
    store.finish(key, len(items), None if items else "no videos loaded")
    log.info("%s: saved %d videos", key, len(items))
    return [str(i["id"]) for i in items]


def _comments(vid: str, job: dict, store: Store, browser: TikTokBrowser, force: bool,
              progress: str) -> None:
    key = f"comments:{vid}"
    if (store.is_done(key) and not force) or store.comment_count(vid) == 0:
        return
    found = collectors.comments(browser, vid, int(job["comments"]),
                                replies=bool(job.get("replies")))
    store.save_comments(found)
    store.finish(key, len(found))
    log.info("Comments %s: video %s -> %d", progress, vid, len(found))
