#!/usr/bin/env python3
"""TikTok scraper (no API keys). Results go to output/:

    output/videos.csv, output/comments.csv     flat columns, one row per video / comment
    output/videos.json, output/comments.json   the same plus TikTok's full original data
    output/jobs.json                           what's done (re-runs skip finished jobs)

Examples:
    python scrape.py hashtag news --max 50 --comments 100
    python scrape.py user nasa --max 30
    python scrape.py video https://www.tiktok.com/@user/video/123 --comments 500 --replies
    python scrape.py login                  # once; keyword search needs a login
    python scrape.py search "some topic" --max 100 --comments 50
    python scrape.py run jobs.toml          # several jobs from a file
"""

from __future__ import annotations

import argparse
import logging
import sys
import tomllib
from pathlib import Path

from tiktok_pipeline import pipeline
from tiktok_pipeline.browser import TikTokBrowser
from tiktok_pipeline.storage import Store

OUTPUT = Path("output")
SESSION = Path("tiktok_session.json")  # written by `login`


def scrape(args, jobs: list[dict]) -> None:
    store = Store(OUTPUT)
    session = SESSION if SESSION.exists() else None
    try:
        with TikTokBrowser(headless=not args.visible, session_file=session,
                           cookies_file=args.cookies, delay=tuple(args.delay)) as browser:
            pipeline.run(jobs, store, browser, force=args.force)
    finally:  # also on Ctrl+C or a crash: keep everything collected so far
        store.flush()
        for path in store.write_csv(hash_authors=args.hash_authors):
            print(f"wrote {path}")
        print(f"wrote {OUTPUT / 'videos.json'}, {OUTPUT / 'comments.json'}")


def login(args) -> None:
    print("Log into TikTok in the browser window; it closes once you're logged in.")
    with TikTokBrowser(headless=False, delay=(0, 0)) as browser:
        browser.page.goto("https://www.tiktok.com/login")
        while not browser.is_logged_in():
            browser.page.wait_for_timeout(2000)  # closing the window aborts
        browser.page.wait_for_timeout(3000)
        browser.context.storage_state(path=str(SESSION))
    print(f"Saved login to {SESSION}; later runs use it automatically.")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # emoji on Windows consoles
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--comments", type=int, default=0, help="comments per video")
    common.add_argument("--replies", action="store_true", help="also get reply threads")
    common.add_argument("--visible", action="store_true", help="show the browser (captchas)")
    common.add_argument("--cookies", help="Netscape cookies.txt with a TikTok login")
    common.add_argument("--delay", nargs=2, type=float, default=[3, 6], metavar=("MIN", "MAX"),
                        help="seconds between page loads (default 3 6)")
    common.add_argument("--force", action="store_true", help="redo already finished jobs")
    common.add_argument("--hash-authors", action="store_true",
                        help="pseudonymize author IDs/names in the CSVs")

    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for kind in ("search", "hashtag", "user"):
        p = sub.add_parser(kind, parents=[common])
        p.add_argument("targets", nargs="+")
        p.add_argument("--max", type=int, default=100, help="videos per target")
    p = sub.add_parser("video", parents=[common])
    p.add_argument("targets", nargs="+", help="video URLs or IDs")
    p = sub.add_parser("run", parents=[common])
    p.add_argument("jobs_file")
    sub.add_parser("login")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    if args.command == "login":
        return login(args)
    if args.command == "run":
        jobs = tomllib.loads(Path(args.jobs_file).read_text(encoding="utf-8"))["job"]
    elif args.command == "video":
        jobs = [{"type": "video", "target": args.targets}]
    else:
        targets = [" ".join(args.targets)] if args.command == "search" else args.targets
        jobs = [{"type": args.command, "target": t, "max_videos": args.max} for t in targets]
    for job in jobs:  # command-line comment options apply unless the job sets its own
        job.setdefault("comments", args.comments)
        job.setdefault("replies", args.replies)
    scrape(args, jobs)


if __name__ == "__main__":
    main()
