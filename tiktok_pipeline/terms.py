"""Load the study's term list (CSV) and turn it into collection jobs.

Columns (header row required; only ``type`` and ``term`` are mandatory):

    type          hashtag | search | user | both   (both = hashtag + search)
    term          the hashtag (without #), search phrase or username
    category      your study category, e.g. explicit, coded, counter_speech, control
    target_group  group the term targets, e.g. religion, ethnicity, lgbtq, none
    source        where the term comes from (lexicon name + version, paper, ...)
    notes         anything else

Lines starting with # are ignored.
"""

from __future__ import annotations

import csv
import io
import logging
from pathlib import Path

from .collectors import normalize_target

log = logging.getLogger(__name__)

TYPES = {"hashtag", "search", "user"}
FIELDS = ("category", "target_group", "source", "notes")


def term_key(kind: str, target: str) -> str:
    return f"{kind}:{normalize_target(kind, target)}"


def load(path: str | Path) -> list[dict]:
    text = Path(path).read_text(encoding="utf-8-sig")
    lines = [line for line in text.splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    terms, seen = [], set()
    for n, row in enumerate(csv.DictReader(io.StringIO("\n".join(lines))), 2):
        row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
        kind, term = row.get("type", "").lower(), row.get("term", "")
        if not term:
            raise ValueError(f"{path}, row {n}: empty term")
        kinds = ["hashtag", "search"] if kind == "both" else [kind]
        for k in kinds:
            if k not in TYPES:
                raise ValueError(f"{path}, row {n}: type must be hashtag, search, user or "
                                 f"both, not {kind!r}")
            key = term_key(k, term)
            if key in seen:
                log.warning("%s: duplicate term %s (row %d) ignored", path, key, n)
                continue
            seen.add(key)
            terms.append({"term_key": key, "type": k, "term": term,
                          **{f: row.get(f) or None for f in FIELDS}})
    categories = {t["category"] for t in terms}
    if not any(c and "control" in c.lower() for c in categories):
        log.warning("No 'control' category in %s: without benign control terms, moderation "
                    "rates on hate terms have no baseline to compare against", path)
    return terms


def jobs_from_terms(terms: list[dict], defaults: dict) -> list[dict]:
    return [{"type": t["type"], "target": t["term"], "term_key": t["term_key"], **defaults}
            for t in terms]
