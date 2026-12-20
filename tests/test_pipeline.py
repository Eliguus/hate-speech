"""Offline tests (no browser, no network) for the parts a paper's numbers depend on."""

from __future__ import annotations

import csv

import pytest

from tiktok_pipeline import analysis, collectors, pipeline, terms
from tiktok_pipeline.collectors import Listing, VideoPage
from tiktok_pipeline.db import Database, unpack
from tiktok_pipeline.normalize import comment_state, is_hidden


def video(vid="7000000000000000001", user="alice", comments=3):
    return {"id": vid, "desc": "hi @bob #tag", "author": {"id": "u1", "uniqueId": user},
            "textExtra": [{"hashtagName": "tag"}], "stats": {"commentCount": comments},
            "createTime": 1_700_000_000}


def comment(cid, vid="7000000000000000001", parent=None, status=1, fold=0, reason="pass"):
    return {"cid": cid, "aweme_id": vid, "reply_id": parent or "0", "text": f"text {cid} @carol",
            "status": status, "fold_status": fold, "update_reason": reason,
            "user": {"uid": f"u{cid}", "unique_id": f"user{cid}"}, "create_time": 1_700_000_100}


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "study.db")
    d.start_run("r0", "w0", "test", {})
    yield d
    d.close()


def seed(db, category="explicit"):
    db.upsert_term({"term_key": "hashtag:x", "type": "hashtag", "term": "x",
                    "category": category, "target_group": "g", "source": "s", "notes": None})
    vid = db.save_video(video(), "hashtag")
    db.save_query({"term_key": "hashtag:x", "type": "hashtag", "target": "x",
                   "n_results": 1}, [vid])
    db.save_comments([comment("1"), comment("2"), comment("3", status=11, fold=1,
                                                          reason="Viewer_text_report_Fold"),
                      comment("4", parent="1")])
    return vid


def new_wave(db, wave):
    db.start_run(f"r-{wave}", wave, "test", {})


def test_hidden_flag():
    assert is_hidden(11, 1) and is_hidden(11, 0) and is_hidden(1, 1)
    assert not is_hidden(1, 0) and not is_hidden(1, -1)
    assert comment_state(comment("9", status=11, fold=1))["hidden"] == 1


def test_raw_is_kept(db):
    seed(db)
    raw = db.q("SELECT raw FROM comment_obs WHERE comment_id = '3'")[0]["raw"]
    assert unpack(raw)["update_reason"] == "Viewer_text_report_Fold"


def test_absence_only_from_complete_listings(db):
    vid = seed(db)
    new_wave(db, "w1")
    known = {"1", "2", "3"}
    pipeline._record_listing(vid, Listing(None, [comment("1")], complete=False), known, db)
    assert not db.q("SELECT * FROM comment_obs WHERE present = 0")
    pipeline._record_listing(vid, Listing(None, [comment("1"), comment("new")], complete=True),
                             {"1", "2", "3"}, db)
    absent = {r["comment_id"] for r in db.q("SELECT * FROM comment_obs WHERE present = 0")}
    assert absent == {"2", "3"}
    assert not db.q("SELECT * FROM comments WHERE comment_id = 'new'")  # cohort only


def test_unanswered_video_page_is_not_removal(db, monkeypatch):
    vid = seed(db)
    new_wave(db, "w1")
    monkeypatch.setattr(collectors, "video_page", lambda b, u: VideoPage(None, None, "no data"))
    pipeline._recheck_video(vid, "alice", db, None, True, 100, False, "1/1")
    assert not db.q("SELECT * FROM video_obs WHERE available = 0")
    assert db.q("SELECT status FROM jobs WHERE job_key = ?", (f"recheck:{vid}",))[0][0] == "failed"

    monkeypatch.setattr(collectors, "video_page",
                        lambda b, u: VideoPage(None, 10204, "item doesn't exist"))
    pipeline._recheck_video(vid, "alice", db, None, True, 100, False, "1/1")
    row = db.q("SELECT * FROM video_obs WHERE available = 0")[0]
    assert row["status_code"] == 10204


def test_comment_status(db):
    vid = seed(db)
    new_wave(db, "w1")
    db.save_comments([comment("1", status=11, fold=1, reason="aigt_aim")])  # hidden later
    db.save_comment_absent("2", vid)
    rows = {r["comment_id"]: dict(r) for r in db.q(analysis.COMMENT_STATUS)}
    first = rows["1"]
    assert (first["hidden_first"], first["hidden_later"], first["actioned"]) == (0, 1, 1)
    assert (rows["2"]["absent"], rows["2"]["absent_wave"], rows["2"]["actioned"]) == (1, "w1", 1)
    assert (rows["3"]["hidden_first"], rows["3"]["hidden_later"]) == (1, 0)
    assert rows["4"]["actioned"] == 0
    assert rows["4"]["primary_category"] == "explicit"


def test_sample_is_blinded_and_reproducible(db, tmp_path):
    seed(db)
    m1 = analysis.sample(db, tmp_path / "a", per_stratum=1, seed=7)
    analysis.sample(db, tmp_path / "b", per_stratum=1, seed=7)
    items = list(csv.DictReader(open(tmp_path / "a" / "items.csv", encoding="utf-8-sig")))
    assert set(items[0]) == {"item_id", "text", "language", "is_reply", "parent_text",
                             "video_description", "label", "target_group", "notes"}
    assert all("@carol" not in i["text"] for i in items)  # mentions masked
    assert m1["sampled"] == 2  # strata: explicit|0 (3 comments), explicit|1 (1 comment)
    assert (tmp_path / "a" / "key.csv").read_text() == (tmp_path / "b" / "key.csv").read_text()


def test_krippendorff_alpha():
    assert analysis.krippendorff_alpha({"a": {"x": 1, "y": 1}, "b": {"x": 0, "y": 0}}) == 1.0
    # textbook-style check: perfect disagreement on binary data is below zero
    assert analysis.krippendorff_alpha({"a": {"x": 1, "y": 0}, "b": {"x": 0, "y": 1}}) < 0
    assert analysis.krippendorff_alpha({"a": {"x": 1}}) is None


def test_weighted_metrics():
    # stratum A (actioned): 10 in population, 2 labeled -> weight 5; stratum B: weight 50
    rows = [{"w": 5, "y": 1, "act": 1, "stratum": "A"},
            {"w": 5, "y": 0, "act": 1, "stratum": "A"},
            {"w": 50, "y": 1, "act": 0, "stratum": "B"},
            {"w": 50, "y": 0, "act": 0, "stratum": "B"}]
    m = analysis._metrics(rows, "act")
    assert m["precision"] == 0.5
    assert m["recall"] == pytest.approx(5 / 55)
    e = analysis.evaluate(rows, "act", reps=200)
    lo, hi = e["recall"][1]
    assert lo <= e["recall"][0] <= hi


def test_terms_file(tmp_path, caplog):
    f = tmp_path / "terms.csv"
    f.write_text("# comment\ntype,term,category\nboth,#Foo,explicit\nhashtag,foo,dup\n",
                 encoding="utf-8")
    rows = terms.load(f)
    assert [r["term_key"] for r in rows] == ["hashtag:foo", "search:foo"]
    assert "control" in caplog.text  # warns: no control terms
    f.write_text("type,term\nvideo,x\n", encoding="utf-8")
    with pytest.raises(ValueError):
        terms.load(f)
