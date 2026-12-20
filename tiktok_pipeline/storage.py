"""Store results as JSON and CSV files in one folder.

    videos.json / comments.json   every field, plus TikTok's original object under "raw"
    videos.csv  / comments.csv    the flat columns only (for Excel, pandas, R ...)
    jobs.json                     finished jobs and the videos each one found,
                                  so re-running skips work that is already done

Rows are keyed by ID, so re-collecting a video or comment updates it in place.
Files are rewritten at most every 30 s during a run and always at the end.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

from .normalize import comment_row, video_row

PERSONAL = ("author_id", "author_username", "author_nickname")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _read(path: Path, key: str | None):
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {row[key]: row for row in data} if key else data


def _write(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")  # write then rename: a crash never leaves half a file
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


class Store:
    def __init__(self, folder: str | Path) -> None:
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.videos = _read(self.folder / "videos.json", "video_id")
        self.comments = _read(self.folder / "comments.json", "comment_id")
        self.jobs = _read(self.folder / "jobs.json", None)
        self._saved_at = time.time()

    def save_videos(self, items: list[dict], job: str) -> None:
        for item in items:
            row = video_row(item)
            self.videos[row["video_id"]] = {**row, "scraped_at": _now(), "raw": item}
        self.jobs.setdefault(job, {})["video_ids"] = [str(i["id"]) for i in items]

    def save_comments(self, comments: list[dict]) -> None:
        for c in comments:
            row = comment_row(c)
            self.comments[row["comment_id"]] = {**row, "scraped_at": _now(), "raw": c}

    # ------------------------------------------------------------------ jobs
    def is_done(self, job: str) -> bool:
        return self.jobs.get(job, {}).get("status") == "done"

    def finish(self, job: str, items: int, error: str | None = None) -> None:
        self.jobs.setdefault(job, {}).update(
            status="failed" if error else "done", items=items, error=error, finished_at=_now())
        if time.time() - self._saved_at > 30:
            self.flush()

    def videos_of(self, job: str) -> list[str]:
        return self.jobs.get(job, {}).get("video_ids", [])

    def comment_count(self, vid: str) -> int | None:
        return self.videos.get(vid, {}).get("comments")

    def summary(self) -> str:
        failed = sum(j.get("status") == "failed" for j in self.jobs.values())
        return f"{len(self.videos)} videos, {len(self.comments)} comments, {failed} failed jobs"

    # ------------------------------------------------------------------ files
    def flush(self) -> None:
        """Write the JSON files (data and job status together, so they stay consistent)."""
        _write(self.folder / "videos.json", list(self.videos.values()))
        _write(self.folder / "comments.json", list(self.comments.values()))
        _write(self.folder / "jobs.json", self.jobs)
        self._saved_at = time.time()

    def write_csv(self, hash_authors: bool = False) -> list[Path]:
        """videos.csv and comments.csv. ``hash_authors`` replaces author IDs and names
        with salted hashes (salt kept in .salt, so pseudonyms are stable between runs)."""
        salt_file = self.folder / ".salt"
        if hash_authors and not salt_file.exists():
            salt_file.write_text(secrets.token_hex(16))
        salt = salt_file.read_text() if hash_authors else ""

        paths = []
        for name, rows in (("videos", self.videos), ("comments", self.comments)):
            path = self.folder / f"{name}.csv"
            cols = [c for c in next(iter(rows.values()), {}) if c != "raw"]
            # utf-8-sig so Excel shows emoji and non-Latin text correctly
            with open(path, "w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
                writer.writeheader()
                for row in rows.values():
                    row = dict(row)
                    if hash_authors:
                        for col in PERSONAL:
                            if row.get(col):
                                row[col] = hashlib.sha256(
                                    f"{salt}{row[col]}".encode()).hexdigest()[:16]
                        if name == "videos":
                            row["url"] = f"https://www.tiktok.com/video/{row['video_id']}"
                    writer.writerow(row)
            paths.append(path)
        return paths
