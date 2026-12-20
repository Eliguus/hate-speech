"""Export, annotation sampling, inter-annotator agreement and evaluation.

Definitions (also in METHODS.md):
    hidden_first   TikTok had hidden/folded the comment when we first saw it
    hidden_later   it was visible at first sight and hidden at a later observation
    absent         a later *complete* listing no longer contained it
    video_gone     its video answered with a non-zero status at a later check
    actioned       hidden_first or hidden_later or absent   (comment-level action)

``absent`` cannot tell TikTok removals from authors deleting their own comment;
report it separately from ``hidden_*``, which TikTok alone sets.
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
import re
import secrets
from collections import Counter, defaultdict
from pathlib import Path

from .db import Database, now

PERSONAL = ("author_id", "author_username", "author_nickname")
MENTION = re.compile(r"@[\w.]+")

# one row per comment: fixed attributes + moderation outcomes over all observations
COMMENT_STATUS = """
WITH obs AS (
    SELECT o.*, ROW_NUMBER() OVER (PARTITION BY comment_id ORDER BY obs_id) AS k
    FROM comment_obs o),
first AS (SELECT * FROM obs WHERE k = 1 AND present = 1),
later AS (
    SELECT comment_id,
           MAX(present = 1 AND hidden = 1) AS hidden_later,
           MAX(present = 0) AS absent,
           MIN(CASE WHEN present = 0 THEN observed_at END) AS absent_at,
           MIN(CASE WHEN present = 0 THEN wave END) AS absent_wave,
           MAX(observed_at) AS last_observed_at,
           COUNT(*) AS n_later_obs
    FROM obs WHERE k > 1 GROUP BY comment_id),
vid_gone AS (
    SELECT video_id, MIN(observed_at) AS gone_at, MIN(status_code) AS gone_code
    FROM video_obs WHERE available = 0 GROUP BY video_id),
video_terms AS (
    SELECT r.video_id,
           GROUP_CONCAT(DISTINCT t.category) AS categories,
           GROUP_CONCAT(DISTINCT t.target_group) AS target_groups,
           GROUP_CONCAT(DISTINCT q.term_key) AS term_keys,
           MIN(q.query_id) AS first_query
    FROM query_results r JOIN queries q USING (query_id)
    LEFT JOIN terms t ON t.term_key = q.term_key
    GROUP BY r.video_id),
primary_cat AS (
    SELECT vt.video_id, t.category AS primary_category, t.target_group AS primary_target
    FROM video_terms vt JOIN queries q ON q.query_id = vt.first_query
    LEFT JOIN terms t ON t.term_key = q.term_key)
SELECT c.comment_id, c.video_id, c.parent_comment_id, c.text, c.language, c.created,
       c.author_id, c.author_username, c.author_nickname, c.first_seen_wave,
       c.first_seen_at, f.status AS first_status, f.fold_status AS first_fold_status,
       f.update_reason AS first_update_reason, f.likes AS first_likes,
       COALESCE(f.hidden, 0) AS hidden_first,
       COALESCE(l.hidden_later, 0) * (1 - COALESCE(f.hidden, 0)) AS hidden_later,
       COALESCE(l.absent, 0) AS absent, l.absent_at, l.absent_wave,
       COALESCE(l.n_later_obs, 0) AS n_later_obs, l.last_observed_at,
       CASE WHEN g.gone_at > c.first_seen_at THEN 1 ELSE 0 END AS video_gone,
       g.gone_code AS video_gone_code,
       MAX(COALESCE(f.hidden, 0), COALESCE(l.hidden_later, 0), COALESCE(l.absent, 0))
           AS actioned,
       COALESCE(p.primary_category, 'uncategorized') AS primary_category,
       p.primary_target, vt.categories, vt.target_groups, vt.term_keys
FROM comments c
JOIN first f USING (comment_id)
LEFT JOIN later l USING (comment_id)
LEFT JOIN vid_gone g USING (video_id)
LEFT JOIN video_terms vt USING (video_id)
LEFT JOIN primary_cat p USING (video_id)
"""

VIDEO_STATUS = """
WITH gone AS (
    SELECT video_id, MIN(observed_at) AS gone_at, MIN(wave) AS gone_wave,
           GROUP_CONCAT(DISTINCT status_code) AS gone_codes
    FROM video_obs WHERE available = 0 GROUP BY video_id),
checks AS (
    SELECT video_id, COUNT(*) AS n_rechecks FROM video_obs
    WHERE source = 'recheck' GROUP BY video_id),
cats AS (
    SELECT r.video_id, GROUP_CONCAT(DISTINCT t.category) AS categories,
           GROUP_CONCAT(DISTINCT q.term_key) AS term_keys, MIN(r.rank) AS best_rank
    FROM query_results r JOIN queries q USING (query_id)
    LEFT JOIN terms t ON t.term_key = q.term_key GROUP BY r.video_id)
SELECT v.*, COALESCE(k.n_rechecks, 0) AS n_rechecks,
       CASE WHEN g.video_id IS NULL THEN 0 ELSE 1 END AS gone, g.gone_at, g.gone_wave,
       g.gone_codes, c.categories, c.term_keys, c.best_rank
FROM videos v LEFT JOIN gone g USING (video_id) LEFT JOIN checks k USING (video_id)
LEFT JOIN cats c USING (video_id)
"""


# ====================================================================== export
class Pseudonymizer:
    """Salted SHA-256 pseudonyms, stable across exports (salt kept next to the db)."""

    def __init__(self, salt_file: Path, enabled: bool = True) -> None:
        self.enabled = enabled
        if enabled and not salt_file.exists():
            salt_file.write_text(secrets.token_hex(16))
        self.salt = salt_file.read_text().strip() if enabled else ""

    def row(self, row: dict) -> dict:
        if not self.enabled:
            return row
        row = dict(row)
        for col in PERSONAL:
            if row.get(col):
                row[col] = hashlib.sha256(f"{self.salt}{row[col]}".encode()).hexdigest()[:16]
        for col in ("text", "description", "parent_text", "video_description"):
            if row.get(col):
                row[col] = MENTION.sub("@user", row[col])
        if row.get("url") and row.get("video_id"):
            row["url"] = f"https://www.tiktok.com/@/video/{row['video_id']}"
        return row


def _write_csv(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = list(rows[0]) if rows else []
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:  # -sig: Excel shows emoji
        writer = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return path


def export(db: Database, out: Path, pseudonymize: bool = True) -> list[Path]:
    """Every table as CSV (raw JSON left out), plus per-comment / per-video status."""
    pz = Pseudonymizer(db.path.parent / ".salt", pseudonymize)
    tables = {
        "runs": "SELECT * FROM runs",
        "terms": "SELECT * FROM terms",
        "queries": "SELECT * FROM queries",
        "query_results": "SELECT * FROM query_results",
        "videos": "SELECT * FROM videos",
        "video_observations": "SELECT * FROM video_obs",
        "comments": "SELECT * FROM comments",
        "comment_observations": "SELECT * FROM comment_obs",
        "comment_listings": "SELECT * FROM comment_listings",
        "author_observations": "SELECT * FROM author_obs",
        "comment_status": COMMENT_STATUS,
        "video_status": VIDEO_STATUS,
    }
    paths = []
    for name, sql in tables.items():
        rows = [pz.row({k: r[k] for k in r.keys() if k != "raw"}) for r in db.q(sql)]
        if pseudonymize and name == "author_observations":
            rows = [{**r, "username": pz.row({"author_username": r["username"]})
                     ["author_username"]} for r in rows]
        paths.append(_write_csv(out / f"{name}.csv", rows))
    return paths


# ====================================================================== sampling
def sample(db: Database, out: Path, per_stratum: int, seed: int,
           strata: tuple[str, ...] = ("primary_category", "actioned"),
           min_chars: int = 1) -> dict:
    """Blinded, stratified random sample of comments for human annotation.

    items.csv goes to annotators: text and context only, in random order, nothing
    that reveals TikTok's action or the study category. key.csv links item_id to
    the comment and holds the stratum sizes for inverse-probability weights.
    """
    pz = Pseudonymizer(db.path.parent / ".salt", True)
    rows = [dict(r) for r in db.q(COMMENT_STATUS) if len((r["text"] or "").strip()) >= min_chars]
    texts = {r["comment_id"]: r["text"] for r in db.q("SELECT comment_id, text FROM comments")}
    videos = {r["video_id"]: r["description"]
              for r in db.q("SELECT video_id, description FROM videos")}
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        groups[tuple(r[s] for s in strata)].append(r)

    rng = random.Random(seed)
    chosen, key = [], []
    for stratum in sorted(groups, key=str):
        members = sorted(groups[stratum], key=lambda r: r["comment_id"])  # order-independent
        picked = rng.sample(members, min(per_stratum, len(members)))
        for r in picked:
            chosen.append(r)
            key.append({"comment_id": r["comment_id"],
                        "stratum": "|".join(str(s) for s in stratum),
                        "stratum_size": len(members), "stratum_sampled": len(picked)})
    order = list(range(len(chosen)))
    rng.shuffle(order)
    items, keys = [], []
    for n, i in enumerate(order, 1):
        r, k = chosen[i], key[i]
        item_id = f"I{n:05d}"
        items.append(pz.row({
            "item_id": item_id, "text": r["text"], "language": r["language"],
            "is_reply": int(bool(r["parent_comment_id"])),
            "parent_text": texts.get(r["parent_comment_id"], "") if r["parent_comment_id"] else "",
            "video_description": videos.get(r["video_id"], ""),
            "label": "", "target_group": "", "notes": ""}))
        keys.append({"item_id": item_id, **k})
    manifest = {"created_at": now(), "seed": seed, "per_stratum": per_stratum,
                "strata": list(strata), "population": len(rows), "sampled": len(items),
                "stratum_sizes": {"|".join(map(str, s)): len(g) for s, g in groups.items()}}
    out.mkdir(parents=True, exist_ok=True)
    _write_csv(out / "items.csv", items)
    _write_csv(out / "key.csv", keys)
    (out / "sample_manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return manifest


# ====================================================================== labels
POSITIVE = {"1", "hate", "hateful", "yes", "y", "true", "hs"}
NEGATIVE = {"0", "not", "no", "n", "false", "not_hateful", "none", "nothate", "normal"}


def parse_label(value: str) -> int | None:
    value = (value or "").strip().lower().replace(" ", "_").replace("-", "_")
    return 1 if value in POSITIVE else 0 if value in NEGATIVE else None


def read_labels(path: Path) -> dict[str, dict[str, int]]:
    """labels CSV with columns item_id, label [, annotator] -> {item: {annotator: 0/1}}."""
    out: dict[str, dict[str, int]] = defaultdict(dict)
    with open(path, encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            label = parse_label(row.get("label", ""))
            if label is not None and row.get("item_id"):
                out[row["item_id"].strip()][(row.get("annotator") or "a1").strip()] = label
    return out


def krippendorff_alpha(units: dict[str, dict[str, int]]) -> float | None:
    """Krippendorff's alpha, nominal data, any number of coders, missing values allowed."""
    coincidence: Counter = Counter()
    for values in units.values():
        vals = list(values.values())
        m = len(vals)
        if m < 2:
            continue
        for i, a in enumerate(vals):
            for j, b in enumerate(vals):
                if i != j:
                    coincidence[(a, b)] += 1 / (m - 1)
    n = sum(coincidence.values())
    if n == 0:
        return None
    marg: Counter = Counter()
    for (a, _), v in coincidence.items():
        marg[a] += v
    observed = sum(v for (a, b), v in coincidence.items() if a != b)
    expected = sum(marg[a] * marg[b] for a in marg for b in marg if a != b) / (n - 1)
    return 1.0 if expected == 0 else 1 - observed / expected


def gold(units: dict[str, dict[str, int]]) -> dict[str, int]:
    """Majority label per item; ties are left out."""
    out = {}
    for item, values in units.items():
        counts = Counter(values.values())
        top = counts.most_common()
        if len(top) == 1 or top[0][1] > top[1][1]:
            out[item] = top[0][0]
    return out


# ====================================================================== evaluation
def _metrics(rows: list[dict], action: str) -> dict:
    """Weighted confusion counts. Each row: weight, y (gold), and the action column."""
    tp = sum(r["w"] for r in rows if r[action] and r["y"])
    fp = sum(r["w"] for r in rows if r[action] and not r["y"])
    fn = sum(r["w"] for r in rows if not r[action] and r["y"])
    tn = sum(r["w"] for r in rows if not r[action] and not r["y"])
    total = tp + fp + fn + tn

    def div(a, b):
        return a / b if b else None

    p, r = div(tp, tp + fp), div(tp, tp + fn)
    return {"precision": p, "recall": r,
            "f1": div(2 * p * r, p + r) if p is not None and r is not None else None,
            "hate_prevalence": div(tp + fn, total), "action_rate": div(tp + fp, total),
            "false_positive_rate": div(fp, fp + tn)}


def evaluate(rows: list[dict], action: str, reps: int = 2000, seed: int = 0) -> dict:
    """Point estimates + stratified bootstrap 95% CIs (resampling within strata)."""
    by_stratum: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_stratum[r["stratum"]].append(r)
    point = _metrics(rows, action)
    rng = random.Random(seed)
    draws: dict[str, list[float]] = defaultdict(list)
    for _ in range(reps):
        boot = [rng.choice(group) for group in by_stratum.values() for _ in group]
        for k, v in _metrics(boot, action).items():
            if v is not None:
                draws[k].append(v)
    out = {"n_labeled": len(rows)}
    for k, v in point.items():
        d = sorted(draws[k])
        ci = (d[int(0.025 * len(d))], d[min(int(0.975 * len(d)), len(d) - 1)]) if d else None
        out[k] = (v, ci)
    return out


def labeled_rows(db: Database, key_path: Path, labels_path: Path) -> tuple[list[dict], dict]:
    """Join labels with the sampling key and current moderation outcomes."""
    units = read_labels(labels_path)
    g = gold(units)
    with open(key_path, encoding="utf-8-sig", newline="") as fh:
        key = {r["item_id"]: r for r in csv.DictReader(fh)}
    status = {r["comment_id"]: dict(r) for r in db.q(COMMENT_STATUS)}
    labeled_per_stratum: Counter = Counter(key[i]["stratum"] for i in g if i in key)
    rows = []
    for item, y in g.items():
        k = key.get(item)
        s = status.get(k["comment_id"]) if k else None
        if not s:
            continue
        w = int(k["stratum_size"]) / labeled_per_stratum[k["stratum"]]
        rows.append({**s, "item_id": item, "y": y, "w": w, "stratum": k["stratum"]})
    info = {"items_labeled": len(units), "items_with_gold": len(g),
            "annotators": sorted({a for v in units.values() for a in v}),
            "alpha": krippendorff_alpha(units),
            "multi_coded_items": sum(len(v) > 1 for v in units.values())}
    return rows, info


# ====================================================================== report
def _pct(num, den) -> str:
    return f"{100 * num / den:.1f}%" if den else "–"


def _reobserved(rows: list[dict]) -> int:
    return sum(r["n_later_obs"] > 0 for r in rows)


def _fmt(est) -> str:
    v, ci = est
    if v is None:
        return "–"
    return f"{v:.3f} [{ci[0]:.3f}, {ci[1]:.3f}]" if ci else f"{v:.3f}"


def _table(header: list[str], rows: list[list]) -> list[str]:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join("" if c is None else str(c).replace("|", "/") for c in row) + " |"
            for row in rows]
    return out + [""]


def report(db: Database, out: Path, key_path: Path | None = None,
           labels_path: Path | None = None) -> Path:
    lines = [f"# Moderation report ({now()} UTC)", "",
             "Definitions: see METHODS.md. Percentages are of the rows in each line.", ""]

    lines += ["## Runs", ""]
    lines += _table(["run", "wave", "command", "started", "status", "logged in",
                     "TikTok context", "commit"],
                    [[r["run_id"], r["wave"], r["command"], r["started_at"], r["status"],
                      r["logged_in"], r["tiktok_context"],
                      (r["code_commit"] or "")[:10] + ("+dirty" if r["code_dirty"] else "")]
                     for r in db.q("SELECT * FROM runs ORDER BY started_at")])

    lines += ["## Term-level outcomes (latest observation of each term)", ""]
    qrows = db.q("""SELECT q.*, t.category, t.target_group FROM queries q
                    LEFT JOIN terms t USING (term_key)
                    WHERE q.query_id IN (SELECT MAX(query_id) FROM queries GROUP BY term_key)
                    ORDER BY t.category, q.term_key""")
    by_cat: dict[str, list] = defaultdict(list)
    for r in qrows:
        by_cat[r["category"] or "uncategorized"].append(r)
    lines += _table(["category", "terms", "zero results", "not found (hashtag)", "median results"],
                    [[c, len(rs), _pct(sum(r["n_results"] == 0 for r in rs), len(rs)),
                      _pct(sum(r["type"] == "hashtag" and (r["status_code"] or 0) != 0
                               for r in rs), sum(r["type"] == "hashtag" for r in rs)),
                      sorted(r["n_results"] for r in rs)[len(rs) // 2]]
                     for c, rs in sorted(by_cat.items())])
    lines += _table(["term", "category", "status", "results", "tag videos", "page notice"],
                    [[r["term_key"], r["category"], r["status_code"], r["n_results"],
                      r["tag_video_count"], (r["notice_text"] or "")[:90]
                      if r["n_results"] == 0 else ""] for r in qrows])

    lines += ["## Videos", ""]
    vids = [dict(r) for r in db.q(VIDEO_STATUS)]
    vcat: dict[str, list] = defaultdict(list)
    for v in vids:
        for c in (v["categories"] or "uncategorized").split(","):
            vcat[c].append(v)
    lines += _table(["category", "videos", "re-checked", "gone at a re-check", "status codes"],
                    [[c, len(vs), sum(v["n_rechecks"] > 0 for v in vs),
                      _pct(sum(v["gone"] for v in vs), sum(v["n_rechecks"] > 0 for v in vs)),
                      dict(Counter(code for v in vs if v["gone"]
                                   for code in (v["gone_codes"] or "").split(",")))]
                     for c, vs in sorted(vcat.items())])

    lines += ["## Comments", ""]
    comments = [dict(r) for r in db.q(COMMENT_STATUS)]
    ccat: dict[str, list] = defaultdict(list)
    for c in comments:
        ccat[c["primary_category"]].append(c)
    lines += _table(["category", "comments", "hidden at first sight", "re-observed",
                     "hidden later", "absent later", "video gone"],
                    [[c, len(cs), _pct(sum(x["hidden_first"] for x in cs), len(cs)),
                      _reobserved(cs),
                      _pct(sum(x["hidden_later"] for x in cs), _reobserved(cs)),
                      _pct(sum(x["absent"] for x in cs), _reobserved(cs)),
                      _pct(sum(x["video_gone"] for x in cs), len(cs))]
                     for c, cs in sorted(ccat.items())])
    reasons = Counter(c["first_update_reason"] for c in comments if c["hidden_first"])
    lines += ["TikTok's `update_reason` on comments hidden at first sight:", ""]
    lines += _table(["update_reason", "comments"], reasons.most_common(20))

    if key_path and labels_path:
        rows, info = labeled_rows(db, key_path, labels_path)
        alpha = f"{info['alpha']:.3f}" if info["alpha"] is not None else "– (one coder)"
        lines += ["## Evaluation against human labels", "",
                  f"{info['items_with_gold']} items with a gold label (of {info['items_labeled']} "
                  f"labeled; annotators: {', '.join(info['annotators'])}). "
                  f"Krippendorff's alpha = {alpha} over {info['multi_coded_items']} "
                  "multiply-coded items.", "",
                  "Weighted by inverse sampling probability; 95% stratified bootstrap CIs. "
                  "Positive class = hateful (gold); prediction = TikTok's action.", ""]
        metrics = ("precision", "recall", "f1", "false_positive_rate", "hate_prevalence",
                   "action_rate")
        for action, title in (("actioned", "any action (hidden or absent)"),
                              ("hidden_first", "hidden at first sight"),
                              ("hidden_any", "hidden at any time")):
            for r in rows:
                r["hidden_any"] = int(bool(r["hidden_first"] or r["hidden_later"]))
            table = []
            groups = {"all": rows}
            for r in rows:
                groups.setdefault(f"category={r['primary_category']}", []).append(r)
            for name, group in groups.items():
                e = evaluate(group, action)
                table.append([name, e["n_labeled"], *(_fmt(e[m]) for m in metrics)])
            lines += [f"### TikTok action = {title}", ""]
            lines += _table(["subset", "n", *metrics], table)

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    return out
