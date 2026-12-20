#!/usr/bin/env python3
"""TikTok moderation study pipeline (no API keys). Everything goes into output/study.db.

Collect (a wave = one round of collection; re-running the same wave resumes it):
    python scrape.py login                              # once; keyword search needs it
    python scrape.py collect study.toml --wave w0       # terms.csv + settings
    python scrape.py hashtag news --max 50 --comments 100        # quick, ad hoc
    python scrape.py video https://www.tiktok.com/@user/video/123 --comments 500 --replies

Follow up and analyse:
    python scrape.py recheck --wave w0-d7 --of-wave w0  # what was removed / hidden since?
    python scrape.py export                             # CSVs (pseudonymized) in output/export/
    python scrape.py sample --per-stratum 150           # blinded sample for annotators
    python scrape.py report --labels annotation/labels.csv
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import platform
import secrets
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from tiktok_pipeline import analysis, pipeline, terms
from tiktok_pipeline.db import Database

OUTPUT = Path("output")
SESSION = Path("tiktok_session.json")  # written by `login`
log = logging.getLogger("scrape")


# ====================================================================== provenance
def _git(*args: str) -> str | None:
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, timeout=10,
                              cwd=Path(__file__).parent).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def provenance(config: dict) -> dict:
    blob = json.dumps(config, sort_keys=True, ensure_ascii=False, default=str)
    try:
        pw = version("playwright")
    except PackageNotFoundError:
        pw = None
    return {"config_json": blob, "config_sha256": hashlib.sha256(blob.encode()).hexdigest(),
            "code_commit": _git("rev-parse", "HEAD"),
            "code_dirty": int(bool(_git("status", "--porcelain", "--untracked-files=no"))),
            "python": platform.python_version(), "playwright": pw}


def setup_logging(run_id: str | None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if run_id:
        (OUTPUT / "logs").mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(OUTPUT / "logs" / f"{run_id}.log", encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")


# ====================================================================== browser runs
def browser_run(args, command: str, config: dict, work) -> None:
    """Open the db and browser, record the run, run ``work(db, browser)``."""
    from tiktok_pipeline.browser import TikTokBrowser  # needs playwright

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + secrets.token_hex(3)
    setup_logging(run_id)
    db = Database(OUTPUT / "study.db")
    db.start_run(run_id, args.wave, command, provenance(config))
    status = "failed"
    try:
        with TikTokBrowser(headless=not args.visible,
                           session_file=SESSION if SESSION.exists() else None,
                           cookies_file=args.cookies, delay=tuple(args.delay)) as browser:
            ctx = browser.tiktok_context()
            db.update_run(browser=browser.browser.version, logged_in=int(browser.is_logged_in()),
                          user_agent=browser.page.evaluate("navigator.userAgent"),
                          tiktok_context=json.dumps(ctx))
            log.info("Run %s, wave %s | TikTok sees region=%s language=%s | logged in: %s",
                     run_id, args.wave, ctx.get("region"), ctx.get("language"),
                     browser.is_logged_in())
            work(db, browser)
            status = "done"
    except pipeline.Stop:
        status = "stopped"
    except KeyboardInterrupt:
        status = "interrupted"
        log.warning("Interrupted; finished work is kept. Re-run with --wave %s to resume.",
                    args.wave)
    finally:
        db.update_run(finished_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                      status=status, summary=db.summary())
        log.info("Run %s %s: %s", run_id, status, db.summary())
        db.close()


def load_study(path: Path) -> tuple[dict, list[dict], list[dict]]:
    """study.toml -> (settings, term rows, jobs)."""
    cfg = tomllib.loads(path.read_text(encoding="utf-8"))
    study = cfg.get("study", {})
    defaults = {k: study[k] for k in ("max_videos", "comments", "replies", "replies_limit")
                if k in study}
    term_rows, jobs = [], []
    if study.get("terms"):
        term_file = (path.parent / study["terms"])
        term_rows = terms.load(term_file)
        study["terms_sha256"] = hashlib.sha256(term_file.read_bytes()).hexdigest()
        jobs += terms.jobs_from_terms(term_rows, defaults)
    for job in cfg.get("job", []):
        job = {**defaults, **job}
        if job["type"] != "video":
            key = terms.term_key(job["type"], job["target"])
            job["term_key"] = key
            term_rows.append({"term_key": key, "type": job["type"], "term": job["target"],
                              **{f: job.get(f) for f in terms.FIELDS}})
        jobs.append(job)
    return study, term_rows, jobs


def cmd_collect(args) -> None:
    if args.command == "collect":
        study, term_rows, jobs = load_study(Path(args.study))
    else:  # ad hoc: hashtag / search / user / video
        study, term_rows = {}, []
        if args.command == "video":
            jobs = [{"type": "video", "target": args.targets}]
        else:
            targets = [" ".join(args.targets)] if args.command == "search" else args.targets
            jobs = [{"type": args.command, "target": t, "max_videos": args.max,
                     "term_key": terms.term_key(args.command, t)} for t in targets]
            term_rows = [{"term_key": j["term_key"], "type": j["type"], "term": j["target"],
                          "category": args.category, "target_group": None,
                          "source": "command line", "notes": None} for j in jobs]
    for job in jobs:  # command-line comment options apply unless the study sets them
        if args.comments is not None:
            job.setdefault("comments", args.comments)
        if args.replies:
            job.setdefault("replies", True)
    shots = args.screenshots or study.get("screenshots", "empty")
    config = {"command": args.command, "study": study, "jobs": jobs, "delay": args.delay,
              "screenshots": shots, "force": args.force}

    def work(db: Database, browser) -> None:
        for t in term_rows:
            db.upsert_term(t)
        db.commit()
        pipeline.collect(jobs, db, browser, force=args.force, screenshots=shots,
                         shots_dir=OUTPUT / "screenshots")

    browser_run(args, args.command, config, work)


def cmd_recheck(args) -> None:
    config = {"command": "recheck", "of_wave": args.of_wave, "comments": not args.no_comments,
              "comment_limit": args.comment_limit, "authors": not args.no_authors,
              "delay": args.delay}
    browser_run(args, "recheck", config, lambda db, browser: pipeline.recheck(
        db, browser, of_wave=args.of_wave, comments=not args.no_comments,
        comment_limit=args.comment_limit, authors=not args.no_authors, force=args.force))


def cmd_login(args) -> None:
    from tiktok_pipeline.browser import TikTokBrowser

    print("Log into TikTok in the browser window; it closes once you're logged in.")
    with TikTokBrowser(headless=False, delay=(0, 0)) as browser:
        browser.page.goto("https://www.tiktok.com/login")
        while not browser.is_logged_in():
            browser.page.wait_for_timeout(2000)  # closing the window aborts
        browser.page.wait_for_timeout(3000)
        browser.context.storage_state(path=str(SESSION))
    print(f"Saved login to {SESSION}; later runs use it automatically.")


# ====================================================================== offline commands
def cmd_export(args) -> None:
    db = Database(OUTPUT / "study.db")
    for path in analysis.export(db, Path(args.out), pseudonymize=not args.raw_authors):
        print(f"wrote {path}")
    db.close()


def cmd_sample(args) -> None:
    db = Database(OUTPUT / "study.db")
    out = Path(args.out)
    if (out / "key.csv").exists() and not args.force:
        sys.exit(f"{out / 'key.csv'} exists; a new sample would orphan its labels. "
                 "Use another --out or --force.")
    m = analysis.sample(db, out, args.per_stratum, args.seed, tuple(args.strata))
    print(f"Sampled {m['sampled']} of {m['population']} comments (seed {m['seed']}):")
    for stratum, size in sorted(m["stratum_sizes"].items()):
        print(f"  {stratum}: {size}")
    print(f"Give annotators {out / 'items.csv'} only. Keep {out / 'key.csv'} away from them.")
    db.close()


def cmd_report(args) -> None:
    db = Database(OUTPUT / "study.db")
    key = Path(args.key) if args.labels else None
    path = analysis.report(db, Path(args.out), key, Path(args.labels) if args.labels else None)
    print(f"wrote {path}")
    db.close()


def cmd_import_legacy(args) -> None:
    """Load output/videos.json + comments.json from the earlier JSON version."""
    from tiktok_pipeline.collectors import normalize_target

    folder = Path(args.folder)
    db = Database(OUTPUT / "study.db")
    run_id = "legacy-import-" + secrets.token_hex(3)
    db.start_run(run_id, args.wave, "import-legacy", provenance({"folder": str(folder)}))
    videos = json.loads((folder / "videos.json").read_text(encoding="utf-8"))
    comments = json.loads((folder / "comments.json").read_text(encoding="utf-8"))
    jobs = json.loads((folder / "jobs.json").read_text(encoding="utf-8"))
    raw = {v["video_id"]: v["raw"] for v in videos}
    for v in videos:
        db.save_video(v["raw"], source="legacy")
    for job, info in jobs.items():
        kind, _, target = job.partition(":")
        if kind in ("hashtag", "search", "user") and info.get("video_ids"):
            key = f"{kind}:{normalize_target(kind, target)}"
            db.upsert_term({"term_key": key, "type": kind, "term": target, "category": None,
                            "target_group": None, "source": "legacy import", "notes": None})
            ids = [i for i in info["video_ids"] if i in raw]
            db.save_query({"term_key": key, "type": kind, "target": target,
                           "n_results": len(ids), "notice_text": "imported; page not recorded"},
                          ids)
    db.save_comments([c["raw"] for c in comments])
    db.update_run(status="done", summary=db.summary())
    print(f"Imported {len(videos)} videos and {len(comments)} comments as wave {args.wave}.")
    print("Note: first_seen times are the import time, not the original scrape time.")
    db.close()


# ====================================================================== CLI
def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # emoji on Windows consoles
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    web = argparse.ArgumentParser(add_help=False)
    web.add_argument("--wave", default=None,
                     help="name of this collection round; same name = resume (default: date)")
    web.add_argument("--visible", action="store_true", help="show the browser (captchas)")
    web.add_argument("--cookies", help="Netscape cookies.txt with a TikTok login")
    web.add_argument("--delay", nargs=2, type=float, default=[3, 6], metavar=("MIN", "MAX"),
                     help="seconds between page loads (default 3 6)")
    web.add_argument("--force", action="store_true", help="redo jobs finished in this wave")
    col = argparse.ArgumentParser(add_help=False, parents=[web])
    col.add_argument("--comments", type=int, default=None, help="comments per video")
    col.add_argument("--replies", action="store_true", help="also get reply threads")
    col.add_argument("--screenshots", choices=("empty", "all", "none"),
                     help="screenshot term pages: only empty ones (default), all, none")

    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("collect", parents=[col], help="collect everything in a study file")
    p.add_argument("study", help="study.toml (see study.example.toml)")
    p = sub.add_parser("run", parents=[col], help=argparse.SUPPRESS)  # old name
    p.add_argument("study")
    for kind in ("search", "hashtag", "user"):
        p = sub.add_parser(kind, parents=[col], help=f"ad hoc {kind} collection")
        p.add_argument("targets", nargs="+")
        p.add_argument("--max", type=int, default=100, help="videos per target")
        p.add_argument("--category", help="study category to record for these terms")
    p = sub.add_parser("video", parents=[col], help="ad hoc single videos")
    p.add_argument("targets", nargs="+", help="video URLs or IDs")

    p = sub.add_parser("recheck", parents=[web], help="observe known videos/comments again")
    p.add_argument("--of-wave", help="only items first seen in this wave (default: all)")
    p.add_argument("--no-comments", action="store_true", help="videos only")
    p.add_argument("--comment-limit", type=int, default=3000,
                   help="max comments to page through per list (default 3000)")
    p.add_argument("--no-authors", action="store_true",
                   help="don't check account status of removed videos' authors")
    sub.add_parser("login", help="log into TikTok once (saved to tiktok_session.json)")

    p = sub.add_parser("export", help="write CSVs")
    p.add_argument("--out", default=str(OUTPUT / "export"))
    p.add_argument("--raw-authors", action="store_true",
                   help="keep real author IDs/names and @mentions (default: pseudonymize)")
    p = sub.add_parser("sample", help="blinded stratified sample for annotation")
    p.add_argument("--per-stratum", type=int, default=100)
    p.add_argument("--seed", type=int, default=20261220)
    p.add_argument("--strata", nargs="+", default=["primary_category", "actioned"])
    p.add_argument("--out", default="annotation")
    p.add_argument("--force", action="store_true")
    p = sub.add_parser("report", help="descriptive tables (+ evaluation with --labels)")
    p.add_argument("--labels", help="CSV: item_id, label[, annotator]")
    p.add_argument("--key", default="annotation/key.csv")
    p.add_argument("--out", default=str(OUTPUT / "report.md"))
    p = sub.add_parser("import-legacy", help="load the old output/*.json files")
    p.add_argument("--folder", default=str(OUTPUT))
    p.add_argument("--wave", default="legacy")

    args = parser.parse_args()
    if getattr(args, "wave", "x") is None:
        args.wave = f"recheck-{today}" if args.command == "recheck" else today
    if args.command == "run":
        args.command = "collect"
    if args.command not in ("collect", "search", "hashtag", "user", "video", "recheck"):
        setup_logging(None)
    {"collect": cmd_collect, "search": cmd_collect, "hashtag": cmd_collect,
     "user": cmd_collect, "video": cmd_collect, "recheck": cmd_recheck, "login": cmd_login,
     "export": cmd_export, "sample": cmd_sample, "report": cmd_report,
     "import-legacy": cmd_import_legacy}[args.command](args)


if __name__ == "__main__":
    main()
