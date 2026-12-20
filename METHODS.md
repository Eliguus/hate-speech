# Methods: measuring TikTok's hate-speech moderation

This file documents what the pipeline measures and how, so it can be cited in a
methods section and checked by reviewers. Field names refer to `output/study.db`
and the CSVs from `scrape.py export`.

## Research design in one paragraph

A fixed list of terms (hashtags and search phrases), each assigned a study
category (e.g. explicit slur, coded term or dog whistle, evasion spelling,
counter-speech, benign control), is collected in a baseline wave (`w0`). For every
video and comment found we record the moderation state TikTok exposes at that
moment. The same items are then re-observed in later waves (e.g. +1 day, +7 days,
+30 days), which measures what TikTok hid or removed after the fact. A blinded,
stratified random sample of comments is labeled by human annotators. TikTok's
actions are then evaluated against those labels: weighted precision, recall and
false-positive rate with stratified bootstrap confidence intervals.

## Units and observations

| Level | Entity | Observed per wave |
|-------|--------|-------------------|
| Term | `terms` (`term_key` = `type:normalized term`) | `queries`: TikTok's status code, number of results, hashtag video/view counts, `fatal_item_ids`, visible page notice, screenshot when empty |
| Video | `videos` | `video_obs`: available or not, TikTok `status_code`/`status_msg`, `is_reviewing`, `private`, engagement counts |
| Comment | `comments` | `comment_obs`: present or not, `status`, `fold_status`, `update_reason`, `hidden`, likes |
| Comment list | `comment_listings` | each list fetched and whether it was paged to the end (`complete`) |
| Account | `author_obs` | status of the author's account page when their video is gone |

Every observation keeps TikTok's raw JSON (compressed, column `raw`), so variables
can be re-derived later without re-collecting.

## Operational definitions

All moderation fields are **undocumented TikTok internals observed in the web
app's own API responses**. They are reported as observed, not as TikTok's
ground truth.

- **hidden** (comment): `status = 11` or `fold_status = 1`. In pilot data these
  co-occur with `update_reason` values such as `Viewer_text_report_Fold`
  (folded after viewer reports), `aigt_aim` and `report_text_aigt_fold`
  (apparently automated), `sticker_black_list`. Visible comments carry
  `status = 1` and mostly `update_reason = "pass"`.
- **hidden_first**: hidden at the first observation. **hidden_later**: visible
  at first observation and hidden at a later one.
- **absent** (comment): missing from a later listing of its video (or its
  reply thread) **that was paged to the end** (`comment_listings.complete = 1`).
  Comments in lists that were cut off by `--comment-limit` or an error are left
  unobserved, never counted as absent.
- **video gone**: a later visit to the video page answered with a non-zero
  `statusCode` (e.g. `10204 "item doesn't exist"`). A page that failed to load or
  returned no data is recorded as a failed job and retried, never as a removal.
- **actioned** (comment): `hidden_first OR hidden_later OR absent`.
- **term not found**: hashtag detail `statusCode ≠ 0` (e.g. `10205`); the page
  notice text (`queries.notice_text`) and screenshot show what a user saw.

## Ground truth: annotation

1. `scrape.py sample --per-stratum N --seed S` draws a stratified random sample,
   with strata = study category × actioned, so the rare actioned comments are
   oversampled.
2. `annotation/items.csv` goes to annotators. It contains the text, the parent
   comment and the video description as context, in random order. It contains
   nothing about TikTok's action or the study category (blinding). @mentions are
   masked.
3. `annotation/key.csv` (kept from annotators) records each item's stratum and
   the stratum's population size. The weight of an item is
   `stratum_size / labeled_items_in_stratum`, so estimates refer to the whole
   collected population and not the oversampled sample.
4. Use at least two annotators on an overlapping subset. The report computes
   Krippendorff's α (nominal), and gold labels are a majority vote with ties
   dropped. Label file format: `item_id, annotator, label` (`1`/`hateful` or
   `0`/`not_hateful`; other values such as `unsure` are ignored).
5. Write a codebook before labeling. Anchor it on a published definition of hate
   speech and on TikTok's own Community Guidelines ("hate speech and hateful
   behavior"), so that "TikTok missed it" and "it is outside TikTok's policy"
   can be told apart.

## Metrics

With gold label *y* (hateful) and TikTok action *a* (one of the definitions
above), weighted by *w*:

- **precision** = Σw·a·y / Σw·a. Of what TikTok actioned, how much was hateful.
- **recall** = Σw·a·y / Σw·y. Of hateful comments, how many TikTok actioned.
- **false-positive rate** = Σw·a·(1−y) / Σw·(1−y).
- **prevalence**, **action rate**, F1.

95% CIs come from a stratified bootstrap (2,000 resamples within strata).
`scrape.py report --labels …` produces these overall and per category.

## Recommended protocol

1. Pilot with a few terms per category. Check that each category yields content
   and that the controls behave as controls.
2. Freeze `terms.csv`, `study.toml` and the code (commit them). Every run stores
   the git commit, a dirty flag, a SHA-256 of the configuration and of the terms
   file, the browser version, the login state and the **region TikTok reports**
   (`runs.tiktok_context`).
3. Run `collect … --wave w0`, then `recheck --of-wave w0 --wave w0-d1`, `w0-d7`,
   `w0-d30`. The same wave name resumes after a crash or captcha.
4. For time-to-action analyses, compare `comments.created` with `absent_at` and
   the observation times. Note that items are first seen at different ages.
5. Sample, annotate and report.

## Threats to validity (state these in the paper)

- **Survivorship / left censoring.** Content TikTok removed or hid *before* we
  first saw it is invisible to us. Estimates are conditional on content being
  publicly listed at collection time, so recall describes post-exposure
  moderation, not all moderation. Collecting soon after posting (short waves,
  recent content) reduces the gap. Report the age of items at first observation.
- **Absence is not attribution.** A comment or video can disappear because its
  author deleted it, made it private, or because their account was removed.
  `hidden` is the only outcome only TikTok can set. Report it separately.
- **Hidden top-level comments may be excluded from public lists.** In pilot data
  almost all hidden comments were replies. A top-level comment hidden later may
  therefore appear as *absent* rather than *hidden_later*.
- **Account status is ambiguous.** TikTok answers `10221 "user banned"` for
  accounts that never existed too, so `author_obs` cannot establish a ban.
- **Non-random content selection.** Search and hashtag feeds are TikTok-ranked
  and possibly personalized, so results are a sample of what TikTok *surfaces*,
  not of everything posted. Rank is kept (`query_results.rank`). Prefer
  logged-out collection where possible, and if search needs a login, use one
  dedicated, otherwise unused research account and report it.
- **Region and language.** Moderation differs by region. The region TikTok
  assigns (from the IP address) is recorded per run. Do not mix regions within
  a wave, and report it.
- **Undocumented fields can change.** TikTok can rename or reinterpret
  `status`, `fold_status` or `update_reason` at any time. Compare their value
  distributions across waves (`comment_observations.csv`) before pooling.
- **Comment caps.** Comments per video are capped, so very popular videos are
  under-covered, and their listings are often incomplete at recheck, which means
  less absence information for them. Report `comment_listings.complete` rates.

## Ethics, legal and data handling

- Automated collection is against TikTok's Terms of Service. Get ethics/IRB
  approval and check your institution's position. The **TikTok Research API**
  (for eligible academic researchers) and, in the EU, **DSA Article 40** data
  access are sanctioned alternatives. The **DSA Transparency Database**
  publishes TikTok's own "statements of reasons" for moderation decisions, a
  useful complementary source.
- Data minimization: only public content is collected, and media files are not
  downloaded. Exports pseudonymize author IDs/names with a salted hash
  (`output/.salt`) and mask @mentions. `--raw-authors` turns this off; avoid it.
- When sharing data, share IDs and your labels rather than raw text where
  possible, and never share `study.db`, `.salt`, `cookies.txt` or
  `tiktok_session.json`.
- Annotators are exposed to hateful content: brief them, let them stop at any
  time, and limit session length.
