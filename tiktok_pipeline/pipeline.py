"""Collection and re-check runs. Work is tracked per wave: re-running a wave resumes it.

A job is a dict (one ``[[job]]`` in a study file, or one row of the terms CSV):
    type       "search", "hashtag", "user" or "video"
    target     keyword / hashtag / username / list of video URLs or IDs
    term_key   link to the terms table (set automatically)
    max_videos videos to collect (default 100; ignored for "video")
    comments   top-level comments per video (default 0 = none)
    replies    also collect reply threads (default false)

Recheck (see METHODS.md) re-opens every known video and re-lists its comments.
Absence is only recorded when it is certain:
    video      available=0 only when TikTok answers with a non-zero status code
    comment    present=0 only when the list it belonged to was paged to the end
Everything else (page failed, captcha, list cut off) is left unobserved.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from . import collectors
from .browser import CaptchaError, TikTokBrowser
from .db import Database

log = logging.getLogger(__name__)
DETAIL = "/api/challenge/detail/"


class Stop(Exception):
    """End the run early (captcha); finished work is kept."""


def _first_line(exc: Exception) -> str:
    return (str(exc).splitlines() or [repr(exc)])[0][:300]


# ====================================================================== collect
def collect(jobs: list[dict], db: Database, browser: TikTokBrowser, *, force: bool = False,
            screenshots: str = "empty", shots_dir: Path = Path("output/screenshots")) -> None:
    try:
        for n, job in enumerate(jobs, 1):
            log.info("=== Job %d/%d: %s %s", n, len(jobs), job["type"], job["target"])
            if job["type"] == "video":
                ids = _video_job(job, db, browser, force)
            else:
                ids = _feed_job(job, db, browser, force, screenshots, shots_dir)
            if job.get("comments"):
                for i, vid in enumerate(ids, 1):
                    _comment_job(vid, job, db, browser, force, f"{i}/{len(ids)}")
    except (CaptchaError, Stop) as exc:
        log.error("%s", exc)
        raise Stop(str(exc)) from exc
    finally:
        db.commit()
        log.info("Collected so far: %s", db.summary())


def _feed_job(job: dict, db: Database, browser: TikTokBrowser, force: bool,
              screenshots: str, shots_dir: Path) -> list[str]:
    kind, target = job["type"], str(job["target"])
    key = job.get("term_key") or f"{kind}:{collectors.normalize_target(kind, target)}"
    if db.is_done(key) and not force:
        log.info("Already collected %s in wave %s (use --force to redo)", key, db.wave)
        row = db.q("SELECT query_id FROM queries WHERE wave = ? AND term_key = ? "
                   "ORDER BY query_id DESC LIMIT 1", (db.wave, key))
        return [r["video_id"] for r in db.q(
            "SELECT video_id FROM query_results WHERE query_id = ? ORDER BY rank",
            (row[0]["query_id"],))] if row else []
    max_videos = int(job.get("max_videos", 100))
    try:
        cap = collectors.feed(browser, kind, target, max_videos)
    except CaptchaError:
        raise
    except Exception as exc:
        log.exception("%s failed", key)
        db.finish(key, 0, _first_line(exc))
        return []

    detail = cap.side.get(DETAIL) or {}
    info = detail.get("challengeInfo") or {}
    tag_stats = info.get("statsV2") or info.get("stats") or {}
    first = cap.metas[0] if cap.metas else {}
    fatal: list[str] = []
    for meta in [detail, *cap.metas]:
        fatal += [str(i) for i in (meta.get("extra") or {}).get("fatal_item_ids") or []]
    status = detail.get("statusCode") if kind == "hashtag" and detail else \
        first.get("statusCode", first.get("status_code"))

    shot = None
    if screenshots == "all" or (screenshots == "empty" and not cap.items):
        safe = "".join(ch if ch.isalnum() else "_" for ch in key)[:80]
        shot = browser.screenshot(shots_dir / f"{db.wave}_{safe}.png")

    ids = [db.save_video(item, source=kind) for item in cap.items]
    db.save_query({
        "term_key": key, "type": kind, "target": target, "logged_in": int(browser.is_logged_in()),
        "status_code": status, "status_msg": detail.get("statusMsg") or first.get("status_msg"),
        "n_results": len(ids), "max_requested": max_videos, "has_more": int(cap.has_more),
        "tag_video_count": _int(tag_stats.get("videoCount")),
        "tag_view_count": _int(tag_stats.get("viewCount")),
        "fatal_item_ids": json.dumps(sorted(set(fatal))) if fatal else None,
        "notice_text": cap.notice, "screenshot": shot,
        "meta_json": json.dumps({"responses": cap.metas[:3], "detail": detail,
                                 "empty_responses": cap.empty_responses}, ensure_ascii=False),
    }, ids)
    # zero videos is a valid finding (e.g. a blocked term) only if TikTok actually answered
    answered = bool(cap.metas or detail)
    db.finish(key, len(ids), None if ids or answered else "no response from TikTok")
    log.info("%s: %d videos%s", key, len(ids), "" if ids else f" | page says: {cap.notice[:120]}")
    return ids


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _video_job(job: dict, db: Database, browser: TikTokBrowser, force: bool) -> list[str]:
    targets = [job["target"]] if isinstance(job["target"], str) else job["target"]
    ids = []
    for url in targets:
        vid = collectors.video_id(str(url))
        ids.append(vid)
        key = f"video:{vid}"
        if db.is_done(key) and not force:
            continue
        url = url if str(url).startswith("http") else db.video_url(vid)
        try:
            page = collectors.video_page(browser, url)
        except CaptchaError:
            raise
        except Exception as exc:
            log.warning("Video %s failed: %s", vid, _first_line(exc))
            db.finish(key, 0, _first_line(exc))
            continue
        if page.item:
            db.save_video(page.item, source="video")
            db.finish(key, 1)
        elif page.status_code:
            db.save_video_unavailable(vid, page.status_code, page.status_msg, page.detail)
            db.finish(key, 0)
            log.info("Video %s unavailable: %s %s", vid, page.status_code, page.status_msg)
        else:
            db.finish(key, 0, page.status_msg or "no answer")
    return ids


def _comment_job(vid: str, job: dict, db: Database, browser: TikTokBrowser, force: bool,
                 progress: str) -> None:
    key = f"comments:{vid}"
    if (db.is_done(key) and not force) or db.reported_comment_count(vid) == 0:
        return
    try:
        listings = collectors.comments(browser, vid, int(job["comments"]),
                                       replies=bool(job.get("replies")),
                                       replies_limit=int(job.get("replies_limit", 200)))
    except CaptchaError:
        raise
    except Exception as exc:
        log.warning("Comments of %s failed: %s", vid, _first_line(exc))
        db.finish(key, 0, _first_line(exc))
        return
    n = 0
    for lst in listings:
        db.save_comments(lst.comments)
        db.save_listing(vid, lst.parent, len(lst.comments), lst.complete, lst.total_reported)
        n += len(lst.comments)
    db.finish(key, n)
    log.info("Comments %s: video %s -> %d", progress, vid, n)


# ====================================================================== recheck
def recheck(db: Database, browser: TikTokBrowser, *, of_wave: str | None = None,
            comments: bool = True, comment_limit: int = 3000, authors: bool = True,
            force: bool = False) -> None:
    """Observe every known video (and its known comments) again."""
    rows = db.q("SELECT video_id, author_username FROM videos "
                "WHERE ? IS NULL OR first_seen_wave = ? ORDER BY first_seen_at",
                (of_wave, of_wave))
    log.info("Re-checking %d videos%s", len(rows), f" first seen in {of_wave}" if of_wave else "")
    try:
        for i, row in enumerate(rows, 1):
            vid = row["video_id"]
            key = f"recheck:{vid}"
            if db.is_done(key) and not force:
                continue
            try:
                _recheck_video(vid, row["author_username"], db, browser, comments,
                               comment_limit, authors, f"{i}/{len(rows)}")
            except CaptchaError:
                raise
            except Exception as exc:
                log.warning("Recheck of %s failed: %s", vid, _first_line(exc))
                db.finish(key, 0, _first_line(exc))
    except CaptchaError as exc:
        log.error("%s", exc)
        raise Stop(str(exc)) from exc
    finally:
        db.commit()
        log.info("Recheck so far: %s", db.summary())


def _recheck_video(vid, author, db: Database, browser, comments, comment_limit, authors,
                   progress) -> None:
    key = f"recheck:{vid}"
    page = collectors.video_page(browser, db.video_url(vid))
    if page.status_code is None:
        db.finish(key, 0, f"no answer ({page.status_msg})")  # unknown, retried next run
        return
    if not page.item:
        db.save_video_unavailable(vid, page.status_code, page.status_msg, page.detail)
        log.info("%s video %s GONE: %s %s", progress, vid, page.status_code, page.status_msg)
        if authors and author:
            db.save_author(author, *collectors.user_status(browser, author))
        db.finish(key, 0)
        return
    db.save_video(page.item, source="recheck")
    n = _recheck_comments(vid, db, browser, comment_limit) if comments else 0
    db.finish(key, 1 + n)
    log.info("%s video %s available; %d comments re-observed", progress, vid, n)


def _recheck_comments(vid: str, db: Database, browser: TikTokBrowser, limit: int) -> int:
    known_top = db.known_comments(vid, None)
    parents = {r["parent_comment_id"] for r in db.q(
        "SELECT DISTINCT parent_comment_id FROM comments WHERE video_id = ? "
        "AND parent_comment_id IS NOT NULL", (vid,))}
    if not known_top and not parents:
        return 0
    top = collectors.listing(browser, f"/api/comment/list/?aid=1988&aweme_id={vid}", limit)
    n = _record_listing(vid, top, known_top, db)
    seen_top = {c["cid"] for c in top.comments}
    for parent in sorted(parents):
        if parent not in seen_top:
            continue  # parent gone or not reached: its replies stay unobserved
        path = f"/api/comment/list/reply/?aid=1988&item_id={vid}&comment_id={parent}"
        thread = collectors.listing(browser, path, limit, parent=parent)
        n += _record_listing(vid, thread, db.known_comments(vid, parent), db)
    return n


def _record_listing(vid: str, lst: collectors.Listing, known: set[str], db: Database) -> int:
    seen = {c["cid"] for c in lst.comments}
    # only the cohort is re-observed: comments posted since then are not added
    db.save_comments([c for c in lst.comments if c["cid"] in known])
    db.save_listing(vid, lst.parent, len(lst.comments), lst.complete, lst.total_reported)
    if lst.complete:
        for cid in known - seen:
            db.save_comment_absent(cid, vid)
    elif known - seen:
        log.info("  list %s not complete (%d seen): %d known comments left unobserved",
                 lst.parent or "top", len(seen), len(known - seen))
    return len(seen & known)
