# TikTok moderation study pipeline

Measures how TikTok moderates hate speech. It collects videos and comments for a
list of terms, records the moderation state TikTok exposes (hidden/folded
comments and TikTok's own `update_reason`, unavailable videos, blocked hashtags),
re-checks the same items later to see what was removed, and evaluates TikTok's
actions against human labels. No API keys: it opens TikTok in Chrome (Playwright)
and keeps the data TikTok's own website loads.

**Read [METHODS.md](METHODS.md)** for the operational definitions, the
annotation protocol and the threats to validity before running a study.

## Setup

```powershell
uv sync
.venv\Scripts\activate
```

Uses your installed Google Chrome (otherwise run `playwright install chromium`).
Hashtag, user and video pages work logged out. Keyword search needs a login:
run `python scrape.py login` once, preferably with a dedicated research account.

## A study, step by step

```powershell
copy study.example.toml study.toml     # settings
copy terms.example.csv terms.csv       # your terms: type, term, category, target_group, source

python scrape.py collect study.toml --wave w0                 # baseline wave
python scrape.py recheck --of-wave w0 --wave w0-d1            # next day
python scrape.py recheck --of-wave w0 --wave w0-d7            # a week later
python scrape.py recheck --of-wave w0 --wave w0-d30           # a month later

python scrape.py sample --per-stratum 150                     # -> annotation/items.csv
#   annotators fill in a label for each item; collect into annotation/labels.csv:
#   item_id,annotator,label   (label: 1/hateful or 0/not_hateful)
python scrape.py report --labels annotation/labels.csv        # -> output/report.md
python scrape.py export                                       # -> output/export/*.csv
```

- **Waves**: a wave is one round of observation. Re-running a command with the
  same `--wave` resumes it, so after a crash, captcha or Ctrl+C just run it again.
  A new wave name records everything again as new observations; nothing is
  overwritten.
- **Captchas** stop a headless run (finished work is kept). Re-run with
  `--visible` and solve it in the window.
- **Scale**: hundreds of terms are fine. Work goes one page at a time at a
  modest rate (`--delay`, default 3–6 s), and everything is written to SQLite
  as it arrives. A schedule such as Windows Task Scheduler can run the rechecks.

Ad hoc collection still works and goes into the same database:

```powershell
python scrape.py hashtag election --max 50 --comments 100 --category pilot
python scrape.py search "some phrase" --max 100 --comments 50
python scrape.py user nasa --max 30
python scrape.py video https://www.tiktok.com/@user/video/7709486971546062086 --comments 500 --replies
python scrape.py import-legacy        # load output/*.json from the earlier JSON version
```

| Option | Meaning |
|--------|---------|
| `--wave NAME` | observation round (default: today's date, or `recheck-<date>`) |
| `--comments N` / `--replies` | comments per video / also reply threads (override the study file) |
| `--screenshots empty\|all\|none` | screenshot term pages (default: only those with zero results) |
| `--visible` | show the browser, e.g. to solve a captcha |
| `--cookies FILE` | Netscape cookies.txt with a TikTok login |
| `--delay MIN MAX` | seconds between page loads (default 3 6) |
| `--force` | redo jobs already finished in this wave |
| `recheck --comment-limit N` | comments paged per list (default 3000); larger = more complete absence data |
| `export --raw-authors` | keep real author names and @mentions (default: pseudonymized) |

## Output

| Path | Contents |
|------|----------|
| `output/study.db` | everything (SQLite; tables described in [tiktok_pipeline/db.py](tiktok_pipeline/db.py)) |
| `output/export/comment_status.csv` | one row per comment: text, first moderation state, `hidden_first`, `hidden_later`, `absent`, `video_gone`, `actioned`, study categories |
| `output/export/video_status.csv` | one row per video, with `gone`, status codes and categories |
| `output/export/*.csv` | every table: runs (provenance), terms, queries, observations ... |
| `output/report.md` | descriptive tables (+ evaluation with `--labels`) |
| `output/screenshots/` | term pages that returned nothing |
| `output/logs/` | one log per run |
| `annotation/` | `items.csv` (for annotators), `key.csv` (not for annotators), sample manifest |

```python
import pandas as pd
c = pd.read_csv("output/export/comment_status.csv")
c.groupby("primary_category")[["hidden_first", "absent", "actioned"]].mean()
```

## Code

```
scrape.py                 command line, run provenance
tiktok_pipeline/
    browser.py            Chrome session: scroll pages, record API responses
    collectors.py         search / hashtag / user feeds, video pages, comment lists
    normalize.py          TikTok JSON -> flat rows, moderation fields
    db.py                 SQLite: entities + append-only observations
    pipeline.py           collect and recheck runs, resumable per wave
    terms.py              terms CSV -> jobs
    analysis.py           export, annotation sampling, agreement, metrics, report
tests/                    offline tests:  uv run pytest
```

## Notes

- Automated collection is against TikTok's Terms of Service. Get ethics/IRB
  approval; see METHODS.md for data handling and sanctioned alternatives.
- `cookies.txt`, `tiktok_session.json`, `output/` (including `.salt`), `annotation/`,
  `study.toml` and `terms.csv` are git-ignored. Keep them private.
