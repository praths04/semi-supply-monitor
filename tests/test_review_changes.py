"""
Unit tests for the review tool (src/reviews.py, src/review_changes.py).

Each test builds two fake Fed pulls in a temporary folder, where we know exactly how the
values moved, so the real project files are never touched.

Run:  python -m pytest tests/
"""

import json
import shutil

import pandas as pd
import pytest

import config
import reviews
from helpers import load_source

MONTHS = ["2026-07", "2026-08", "2026-09"]


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A temporary project: its own sources/, snapshots and reviews folders."""
    sources = tmp_path / "sources"
    sources.mkdir()
    shutil.copy(config.SOURCES_DIR / "fed_capacity.yaml", sources / "fed_capacity.yaml")
    monkeypatch.setattr(config, "SOURCES_DIR", sources)
    monkeypatch.setattr(reviews, "SOURCES_DIR", sources)
    monkeypatch.setattr(config, "SNAPSHOT_DIR", tmp_path / "snapshots")
    monkeypatch.setattr(reviews, "REVIEW_DIR", tmp_path / "reviews")
    monkeypatch.setattr(reviews, "DECISION_LOG", tmp_path / "decision_log.md")
    return tmp_path


def save_pull(run_id, values, title="Industrial Production: ... (NAICS = 3344)"):
    folder = config.snapshot_dir("fed_capacity") / run_id
    folder.mkdir(parents=True)
    pd.DataFrame({"series_id": "IPG3344S", "month": MONTHS, "value": values}).to_parquet(
        folder / "data.parquet")
    (folder / "manifest.json").write_text(json.dumps(
        {"series_info": {"IPG3344S": {"title": title}}}))


def open_units_review(new_units="Index 2025=100"):
    """Two pulls exist; the newer one reported different units."""
    return reviews.register("fed_capacity", "20261201T000000Z", [{
        "item": "IPG3344S", "kind": "units", "config_value": "Index 2022=100",
        "source_value": new_units, "config_path": ["series", "IPG3344S", "units"],
        "where": {"series_id": "IPG3344S"}}])[0]


def evidence_for(review):
    return reviews.gather_evidence(review, load_source("fed_capacity"))


def test_same_factor_every_month_is_described_as_a_rescale(project):
    save_pull("20261101T000000Z", [100.0, 110.0, 120.0])
    save_pull("20261201T000000Z", [84.0, 92.4, 100.8])          # every value x0.84
    evidence = evidence_for(open_units_review())
    assert evidence["shared"] == 3 and evidence["changed"] == 3
    assert "same factor (x0.8400)" in evidence["pattern"]
    assert "you decide" in evidence["pattern"]


def test_no_change_is_described_as_a_reworded_label(project):
    save_pull("20261101T000000Z", [100.0, 110.0, 120.0])
    save_pull("20261201T000000Z", [100.0, 110.0, 120.0])
    assert "No values changed" in evidence_for(open_units_review())["pattern"]


def test_uneven_change_is_flagged_for_investigation(project):
    save_pull("20261101T000000Z", [100.0, 110.0, 120.0])
    save_pull("20261201T000000Z", [80.0, 104.5, 114.0])         # x0.80, x0.95, x0.95
    assert "different amounts" in evidence_for(open_units_review())["pattern"]


def test_accepting_a_rescale_updates_only_that_line_and_closes(project):
    save_pull("20261101T000000Z", [100.0, 110.0, 120.0])
    save_pull("20261201T000000Z", [84.0, 92.4, 100.8])
    before = (project / "sources" / "fed_capacity.yaml").read_text()
    review = open_units_review()
    outcome = reviews.decide(review, "2", "Fed annual revision", evidence_for(review))

    assert outcome["closed"]
    cfg = load_source("fed_capacity")
    assert cfg["series"]["IPG3344S"]["units"] == "Index 2025=100"
    assert cfg["series"]["CAPG3344S"]["units"] == "Index 2022=100"    # other series untouched
    after = (project / "sources" / "fed_capacity.yaml").read_text()
    changed = [a for a, b in zip(before.split("\n"), after.split("\n")) if a != b]
    assert len(changed) == 1                                           # exactly one line edited
    assert reviews.open_reviews("fed_capacity") == []
    log = (project / "decision_log.md").read_text()
    assert "IPG3344S units" in log and "Fed annual revision" in log


def test_investigate_writes_evidence_and_keeps_the_review_open(project):
    save_pull("20261101T000000Z", [100.0, 110.0, 120.0])
    save_pull("20261201T000000Z", [80.0, 104.5, 114.0])
    review = open_units_review()
    outcome = reviews.decide(review, "4", "", evidence_for(review),
                             "https://fred.stlouisfed.org/series/IPG3344S")
    assert not outcome["closed"]
    csv = pd.read_csv(next(f for f in outcome["files"] if f.endswith(".csv")))
    assert list(csv["month"]) == MONTHS and "ratio" in csv.columns
    md = open(next(f for f in outcome["files"] if f.endswith(".md"))).read()
    assert "alfred.stlouisfed.org" in md                               # link to past versions
    assert len(reviews.open_reviews("fed_capacity")) == 1
    assert load_source("fed_capacity")["series"]["IPG3344S"]["units"] == "Index 2022=100"


def test_skip_changes_nothing_and_keeps_it_open(project):
    save_pull("20261101T000000Z", [100.0, 110.0, 120.0])
    save_pull("20261201T000000Z", [84.0, 92.4, 100.8])
    review = open_units_review()
    reviews.decide(review, "5", "", evidence_for(review))
    assert len(reviews.open_reviews("fed_capacity")) == 1
    assert load_source("fed_capacity")["series"]["IPG3344S"]["units"] == "Index 2022=100"


def test_definition_change_needs_a_note(project):
    save_pull("20261101T000000Z", [100.0, 110.0, 120.0])
    save_pull("20261201T000000Z", [80.0, 104.5, 114.0])
    review = open_units_review()
    with pytest.raises(ValueError):
        reviews.decide(review, "3", "", evidence_for(review))


def test_same_change_seen_again_is_not_added_twice(project):
    save_pull("20261101T000000Z", [100.0, 110.0, 120.0])
    save_pull("20261201T000000Z", [84.0, 92.4, 100.8])
    open_units_review()
    again = reviews.register("fed_capacity", "20261202T000000Z", [{
        "item": "IPG3344S", "kind": "units", "config_value": "Index 2022=100",
        "source_value": "Index 2025=100", "config_path": ["series", "IPG3344S", "units"]}])
    assert again == []
    assert len(reviews.open_reviews("fed_capacity")) == 1


def test_first_ever_pull_has_nothing_to_compare(project):
    save_pull("20261201T000000Z", [84.0, 92.4, 100.8])
    evidence = evidence_for(open_units_review())
    assert evidence["shared"] == 0
    assert "first pull" in evidence["pattern"]
