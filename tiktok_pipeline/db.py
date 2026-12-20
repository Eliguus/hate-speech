"""SQLite study database: append-only observations plus run provenance.

Entities (what a thing *is*) and observations (what it looked like at a given
time) are kept apart, so a video or comment can be observed in many waves and
changes, e.g. removal or hiding, are measurable:

    runs              one row per invocation: code version, config hash, browser,
                      login state, the region TikTok reports
    terms             the search/hashtag terms and their study categories
    jobs              finished work per wave (a re-run of the same wave resumes)
    queries           one observation of a term's search/hashtag page
    query_results     videos a query returned, in TikTok's order
    videos            fixed video attributes     video_obs    per-observation state
    comments          fixed comment attributes   comment_obs  per-observation state
    comment_listings  each comment list fetched, and whether it was complete
    author_obs        account status checks

Raw TikTok JSON is kept, zlib-compressed, with every observation (column raw).
"""

from __future__ import annotations

import json
import sqlite3
import zlib
from datetime import datetime, timezone
from pathlib import Path

from .normalize import comment_row, comment_state, video_row, video_state

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, wave TEXT, command TEXT, started_at TEXT, finished_at TEXT,
    status TEXT, config_json TEXT, config_sha256 TEXT, code_commit TEXT, code_dirty INTEGER,
    python TEXT, playwright TEXT, browser TEXT, user_agent TEXT, logged_in INTEGER,
    tiktok_context TEXT, summary TEXT);
CREATE TABLE IF NOT EXISTS terms (
    term_key TEXT PRIMARY KEY, type TEXT, term TEXT, category TEXT, target_group TEXT,
    source TEXT, notes TEXT);
CREATE TABLE IF NOT EXISTS jobs (
    wave TEXT, job_key TEXT, run_id TEXT, status TEXT, items INTEGER, error TEXT,
    finished_at TEXT, PRIMARY KEY (wave, job_key));
CREATE TABLE IF NOT EXISTS queries (
    query_id INTEGER PRIMARY KEY, run_id TEXT, wave TEXT, term_key TEXT, type TEXT,
    target TEXT, observed_at TEXT, logged_in INTEGER, status_code INTEGER, status_msg TEXT,
    n_results INTEGER, max_requested INTEGER, has_more INTEGER, tag_video_count INTEGER,
    tag_view_count INTEGER, fatal_item_ids TEXT, notice_text TEXT, screenshot TEXT,
    meta_json TEXT);
CREATE TABLE IF NOT EXISTS query_results (
    query_id INTEGER, rank INTEGER, video_id TEXT, PRIMARY KEY (query_id, rank));
CREATE TABLE IF NOT EXISTS videos (
    video_id TEXT PRIMARY KEY, url TEXT, description TEXT, hashtags TEXT, language TEXT,
    created TEXT, author_id TEXT, author_username TEXT, author_nickname TEXT,
    author_verified INTEGER, duration_sec INTEGER, music_title TEXT, music_author TEXT,
    first_seen_at TEXT, first_seen_wave TEXT);
CREATE TABLE IF NOT EXISTS video_obs (
    obs_id INTEGER PRIMARY KEY, run_id TEXT, wave TEXT, video_id TEXT, observed_at TEXT,
    source TEXT, available INTEGER, status_code INTEGER, status_msg TEXT,
    is_reviewing INTEGER, private INTEGER, comment_status INTEGER, views INTEGER,
    likes INTEGER, comments INTEGER, shares INTEGER, saves INTEGER,
    author_followers INTEGER, raw BLOB);
CREATE TABLE IF NOT EXISTS comments (
    comment_id TEXT PRIMARY KEY, video_id TEXT, parent_comment_id TEXT, text TEXT,
    language TEXT, created TEXT, author_id TEXT, author_username TEXT,
    author_nickname TEXT, first_seen_at TEXT, first_seen_wave TEXT);
CREATE TABLE IF NOT EXISTS comment_obs (
    obs_id INTEGER PRIMARY KEY, run_id TEXT, wave TEXT, comment_id TEXT, video_id TEXT,
    observed_at TEXT, present INTEGER, status INTEGER, fold_status INTEGER,
    update_reason TEXT, no_show INTEGER, user_buried INTEGER, hidden INTEGER, labels TEXT,
    likes INTEGER, replies INTEGER, raw BLOB);
CREATE TABLE IF NOT EXISTS comment_listings (
    run_id TEXT, wave TEXT, video_id TEXT, parent_comment_id TEXT, observed_at TEXT,
    n_seen INTEGER, complete INTEGER, total_reported INTEGER);
CREATE TABLE IF NOT EXISTS author_obs (
    run_id TEXT, wave TEXT, username TEXT, observed_at TEXT, status_code INTEGER,
    status_msg TEXT);
CREATE INDEX IF NOT EXISTS video_obs_vid ON video_obs (video_id);
CREATE INDEX IF NOT EXISTS comment_obs_cid ON comment_obs (comment_id);
CREATE INDEX IF NOT EXISTS comments_vid ON comments (video_id);
CREATE INDEX IF NOT EXISTS query_results_vid ON query_results (video_id);
"""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def pack(obj) -> bytes:
    return zlib.compress(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def unpack(blob: bytes | None):
    return json.loads(zlib.decompress(blob)) if blob else None


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(self.path)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.executescript(SCHEMA)
        self.run_id: str | None = None
        self.wave: str | None = None

    def close(self) -> None:
        self.con.commit()
        self.con.close()

    def commit(self) -> None:
        self.con.commit()

    def q(self, sql: str, params=()) -> list[sqlite3.Row]:
        return self.con.execute(sql, params).fetchall()

    def _insert(self, table: str, row: dict, verb: str = "INSERT") -> int:
        cols = ", ".join(row)
        marks = ", ".join("?" * len(row))
        cur = self.con.execute(f"{verb} INTO {table} ({cols}) VALUES ({marks})",
                               tuple(row.values()))
        return cur.lastrowid

    # ------------------------------------------------------------------ runs
    def start_run(self, run_id: str, wave: str, command: str, provenance: dict) -> None:
        self.run_id, self.wave = run_id, wave
        self._insert("runs", {"run_id": run_id, "wave": wave, "command": command,
                              "started_at": now(), "status": "running", **provenance})
        self.commit()

    def update_run(self, **fields) -> None:
        sets = ", ".join(f"{k} = ?" for k in fields)
        self.con.execute(f"UPDATE runs SET {sets} WHERE run_id = ?",
                         (*fields.values(), self.run_id))
        self.commit()

    # ------------------------------------------------------------------ terms and jobs
    def upsert_term(self, term: dict) -> None:
        self._insert("terms", term, "INSERT OR REPLACE")

    def is_done(self, job_key: str) -> bool:
        row = self.q("SELECT status FROM jobs WHERE wave = ? AND job_key = ?",
                     (self.wave, job_key))
        return bool(row) and row[0]["status"] == "done"

    def finish(self, job_key: str, items: int, error: str | None = None) -> None:
        self._insert("jobs", {"wave": self.wave, "job_key": job_key, "run_id": self.run_id,
                              "status": "failed" if error else "done", "items": items,
                              "error": error, "finished_at": now()}, "INSERT OR REPLACE")
        self.commit()

    # ------------------------------------------------------------------ observations
    def save_query(self, query: dict, video_ids: list[str]) -> int:
        qid = self._insert("queries", {"run_id": self.run_id, "wave": self.wave,
                                       "observed_at": now(), **query})
        self.con.executemany("INSERT INTO query_results VALUES (?, ?, ?)",
                             [(qid, rank, vid) for rank, vid in enumerate(video_ids, 1)])
        return qid

    def save_video(self, item: dict, source: str) -> str:
        """Record a video that was seen (so it was available at that moment)."""
        row = video_row(item)
        self._insert("videos", {**row, "first_seen_at": now(), "first_seen_wave": self.wave},
                     "INSERT OR IGNORE")
        self.con.execute("UPDATE videos SET url = ? WHERE video_id = ? AND url LIKE '%/@/%'",
                         (row["url"], row["video_id"]))
        self._insert("video_obs", {"run_id": self.run_id, "wave": self.wave,
                                   "video_id": row["video_id"], "observed_at": now(),
                                   "source": source, "available": 1, "status_code": 0,
                                   **video_state(item), "raw": pack(item)})
        return row["video_id"]

    def save_video_unavailable(self, vid: str, status_code: int, status_msg: str,
                               raw: dict | None) -> None:
        self._insert("video_obs", {"run_id": self.run_id, "wave": self.wave, "video_id": vid,
                                   "observed_at": now(), "source": "recheck", "available": 0,
                                   "status_code": status_code, "status_msg": status_msg,
                                   "raw": pack(raw)})

    def save_comments(self, found: list[dict]) -> None:
        for c in found:
            row = comment_row(c)
            self._insert("comments", {**row, "first_seen_at": now(),
                                      "first_seen_wave": self.wave}, "INSERT OR IGNORE")
            self._insert("comment_obs", {"run_id": self.run_id, "wave": self.wave,
                                         "comment_id": row["comment_id"],
                                         "video_id": row["video_id"], "observed_at": now(),
                                         "present": 1, **comment_state(c), "raw": pack(c)})

    def save_comment_absent(self, cid: str, vid: str) -> None:
        self._insert("comment_obs", {"run_id": self.run_id, "wave": self.wave,
                                     "comment_id": cid, "video_id": vid,
                                     "observed_at": now(), "present": 0})

    def save_listing(self, vid: str, parent: str | None, n_seen: int, complete: bool,
                     total_reported: int | None) -> None:
        self._insert("comment_listings", {"run_id": self.run_id, "wave": self.wave,
                                          "video_id": vid, "parent_comment_id": parent,
                                          "observed_at": now(), "n_seen": n_seen,
                                          "complete": int(complete),
                                          "total_reported": total_reported})

    def save_author(self, username: str, status_code: int | None, status_msg: str | None):
        self._insert("author_obs", {"run_id": self.run_id, "wave": self.wave,
                                    "username": username, "observed_at": now(),
                                    "status_code": status_code, "status_msg": status_msg})

    # ------------------------------------------------------------------ lookups
    def video_url(self, vid: str) -> str:
        row = self.q("SELECT url FROM videos WHERE video_id = ?", (vid,))
        return row[0]["url"] if row else f"https://www.tiktok.com/@/video/{vid}"

    def reported_comment_count(self, vid: str) -> int | None:
        row = self.q("SELECT comments FROM video_obs WHERE video_id = ? AND available = 1 "
                     "ORDER BY obs_id DESC LIMIT 1", (vid,))
        return row[0]["comments"] if row else None

    def known_comments(self, vid: str, parent: str | None) -> set[str]:
        if parent is None:
            rows = self.q("SELECT comment_id FROM comments WHERE video_id = ? "
                          "AND parent_comment_id IS NULL", (vid,))
        else:
            rows = self.q("SELECT comment_id FROM comments WHERE video_id = ? "
                          "AND parent_comment_id = ?", (vid, parent))
        return {r["comment_id"] for r in rows}

    def summary(self) -> str:
        counts = {t: self.q(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"]
                  for t in ("queries", "videos", "video_obs", "comments", "comment_obs")}
        failed = self.q("SELECT COUNT(*) AS n FROM jobs WHERE wave = ? AND status = 'failed'",
                        (self.wave,))[0]["n"]
        return (f"{counts['videos']} videos ({counts['video_obs']} observations), "
                f"{counts['comments']} comments ({counts['comment_obs']} observations), "
                f"{counts['queries']} queries; {failed} failed jobs in wave {self.wave}")
