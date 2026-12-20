# TikTok Scraper

Collects TikTok videos, comments and reply threads for research, without API keys.
It opens TikTok in Chrome (via Playwright) and saves the data TikTok's own website
loads: the same approach as the earlier pyktok browser scraper, cleaned up.

| Collect | Works logged out? |
|---------|-------------------|
| hashtag pages | yes |
| a user's videos | yes |
| single videos | yes |
| comments + replies | yes |
| keyword search | no, run `python scrape.py login` once (or use `--cookies cookies.txt`) |

## Setup

```powershell
uv sync
.venv\Scripts\activate
```

Uses your installed Google Chrome (otherwise run `playwright install chromium`).

## Usage

```powershell
python scrape.py hashtag election --max 50 --comments 100
python scrape.py user nasa --max 30
python scrape.py video https://www.tiktok.com/@user/video/7709486971546062086 --comments 500 --replies
python scrape.py search "ethiopia election" --max 100 --comments 50 --cookies cookies.txt
python scrape.py run jobs.toml          # several jobs; see jobs.example.toml
```

| Option | Meaning |
|--------|---------|
| `--max N` | videos per hashtag/user/search (default 100) |
| `--comments N` | top-level comments per video (default 0) |
| `--replies` | also collect reply threads |
| `--visible` | show the browser, e.g. to solve a captcha |
| `--cookies FILE` | Netscape cookies.txt with a TikTok login |
| `--delay MIN MAX` | seconds between page loads (default 3 6) |
| `--force` | redo jobs that already finished |
| `--hash-authors` | replace author IDs/names in the CSVs with stable pseudonyms |

Re-running a command skips jobs that already finished, so after a crash, captcha
or Ctrl+C just run it again.

## Output (`output/`)

| File | Contents |
|------|----------|
| `videos.csv` | one row per video: `video_id, url, description, hashtags, language, created, author_*, views, likes, comments, shares, saves, duration_sec, music_*` |
| `comments.csv` | one row per comment/reply: `comment_id, video_id, parent_comment_id` (empty = top-level), `text, language, created, likes, replies, author_*` |
| `videos.json`, `comments.json` | the same rows, each with TikTok's complete original object under `"raw"` |
| `jobs.json` | finished/failed jobs and the videos each job found, in TikTok's order |

```python
import pandas as pd
videos = pd.read_csv("output/videos.csv")
comments = pd.read_csv("output/comments.csv")
data = comments.merge(videos[["video_id", "description", "hashtags"]], on="video_id")
```

## Code

```
scrape.py                 command line
tiktok_pipeline/
    browser.py            Chrome session: scroll pages and record API responses
    collectors.py         search / hashtag / user / video / comments
    normalize.py          TikTok JSON -> flat rows
    storage.py            JSON + CSV files, job tracking
    pipeline.py           runs jobs, skips finished ones
```

## Notes

- Collect only public content at a modest rate. Automated collection is against
  TikTok's Terms of Service; check your ethics/IRB and data-protection requirements.
- `cookies.txt` and `tiktok_session.json` contain your TikTok login: keep them private.
  Both are in `.gitignore`, as is `output/`.
