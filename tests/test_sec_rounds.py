"""
Unit tests for onboarding SEC in two rounds: round 1 maps labels to metrics, round 2 is the
usual review of the other rules on the quarters built with those labels.

Uses the made-up Micron filings of tests/test_sec_quarters.py and scripted answers; no
call to Claude is made.

Run:  python -m pytest tests/
"""

import json

import pandas as pd
import pytest
import yaml

import helpers  # noqa: F401  (puts src/ on the path)
import approve
import assistant
import config
from profiler import profile, profile_stage
from test_sec_quarters import REV, facts, row

RULES_MARKER = "\n# ---------- Data rules"      # approved rules are appended after this


def before_onboarding_text() -> str:
    """sec_filings.yaml as it was before the assistant: the real file minus the approved
    rules appended at its end. The tests must not depend on what was approved."""
    return (config.SOURCES_DIR / "sec_filings.yaml").read_text().split(RULES_MARKER)[0] + "\n"


SEC = yaml.safe_load(before_onboarding_text())


def f(value, confidence="high"):
    return {"value": value, "reason": "from the label names", "confidence": confidence}


def label_proposal(revenue=(REV, "Revenues")):
    return {"metric_mapping": f([
                {"metric": "inventory", "kind": "instant", "labels_in_order": ["InventoryNet"]},
                {"metric": "revenue", "kind": "duration", "labels_in_order": list(revenue)},
                {"metric": "cogs", "kind": "duration", "labels_in_order": ["CostOfRevenue"]}]),
            "ignore_labels": f(["DeferredTaxAssetsInventory"])}


def filings(second_label_value=10.0):
    cogs = [row("CostOfRevenue", "2025-11-30", 6.0, "2026-01-05", "2025-09-01")]
    return facts(second_label_value=second_label_value, extra=cogs)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    sources = tmp_path / "sources"
    sources.mkdir()
    (sources / "sec_filings.yaml").write_text(before_onboarding_text())
    snap = tmp_path / "snapshots" / "20261224T000000Z"
    snap.mkdir(parents=True)
    filings().to_parquet(snap / "data.parquet")
    runs = tmp_path / "data" / "assistant_runs"
    (runs / "sec_filings").mkdir(parents=True)
    log = tmp_path / "docs" / "decision_log.md"
    log.parent.mkdir()
    log.write_text("# Decision log\n")
    for module in (config, approve):
        monkeypatch.setattr(module, "SOURCES_DIR", sources)
    monkeypatch.setattr(approve, "list_snapshots", lambda name: [snap])
    monkeypatch.setattr(approve, "RUNS_DIR", runs)
    monkeypatch.setattr(approve, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(approve, "DECISION_LOG", log)
    return {"sources": sources, "runs": runs, "log": log, "snap": snap}


def save_proposal(setup, proposal, stage="labels"):
    (setup["runs"] / "sec_filings" / f"proposal_2099010{1 if stage == 'labels' else 2}T000000Z.json"
     ).write_text(json.dumps({"model": "claude-sonnet-5-5", "round": stage,
                              "proposal": proposal, "problems": []}))


def run_review(answers):
    script, said = iter(answers), []
    record = approve.review("sec_filings", set(), ask=lambda prompt: next(script), say=said.append)
    return record, "\n".join(said)


APPROVE_LABELS = ["a", ""] * 4 + ["s"]          # 3 metrics + the ignore list, then save


def test_sec_starts_in_the_labels_round_and_moves_on_once_labels_are_approved():
    assert assistant.round_of(SEC) == "labels" and profile_stage(SEC) == "raw"
    with_labels = {**SEC, "metrics": {"inventory": {"kind": "instant", "labels": ["InventoryNet"]}}}
    assert assistant.round_of(with_labels) == "rules" and profile_stage(with_labels) == "prepared"
    assert assistant.round_of(config.load_source("fed_capacity")) == "rules"


def test_the_label_request_asks_only_for_the_mapping_and_sends_no_values():
    request = assistant.build_request(profile(filings(), SEC), SEC)
    sent = json.dumps(request)
    assert set(request["output_config"]["format"]["schema"]["properties"]) == {
        "metric_mapping", "ignore_labels"}
    assert "cost of goods sold for the period" in sent and "InventoryNet" in sent
    for value in ["46.0", "7.5", "2025-11-30"]:
        assert value not in sent


def test_label_problems_are_found_before_the_review():
    prof = profile(filings(), SEC)
    bad = label_proposal(revenue=(REV, "Revenues", "InventoryNet", "MadeUpLabel"))
    bad["metric_mapping"]["value"][2]["labels_in_order"] = []
    found = assistant.label_problems(bad, prof, SEC["metrics_wanted"])
    assert "'MadeUpLabel' is not a field name in the profile" in found
    assert "'InventoryNet' is placed more than once" in found
    assert "'CostOfRevenue' is neither mapped nor ignored" in found
    assert "metric 'cogs' has no labels" in found


def test_approving_the_labels_writes_them_into_the_config(setup):
    save_proposal(setup, label_proposal())
    record, said = run_review(APPROVE_LABELS)
    assert "[PASS] labels_agree" in said and "revenue   MU" in said
    cfg = config.load_source("sec_filings")
    assert cfg["metrics"]["revenue"] == {"kind": "duration", "labels": [REV, "Revenues"]}
    assert cfg["ignore_labels"] == ["DeferredTaxAssetsInventory"]
    assert cfg["api"] == SEC["api"]                                  # access settings kept
    text = (setup["sources"] / "sec_filings.yaml").read_text()
    assert "# revenue: AI-proposed, approved by reviewer" in text
    assert "sec_filings round 1 (label mapping)" in setup["log"].read_text()
    assert record["round"] == "labels"


def test_the_evidence_shows_agreement_and_companies_with_no_data(setup):
    save_proposal(setup, label_proposal())
    _, said = run_review(APPROVE_LABELS)
    assert f"MU reported both {REV} and Revenues for 1 period(s): they agree within 0.5% in 1" in said
    assert "covers 1 of 6 companies; NO DATA for ADI, AMAT, INTC, KLAC, MTSI" in said


def test_two_labels_that_disagree_fail_the_trial_run(setup):
    filings(second_label_value=15.0).to_parquet(setup["snap"] / "data.parquet")
    save_proposal(setup, label_proposal())
    _, said = run_review(["a", ""] * 4 + ["c"])
    assert "[FAIL] labels_agree" in said


def test_an_edited_metric_needs_known_labels_and_a_reason(setup):
    save_proposal(setup, label_proposal())
    answers = (["a", ""]                                             # inventory
               + ["e", "Revenues, NoSuchLabel", "e", "Revenues", "", "Only one label is needed"]
               + ["a", ""] * 2 + ["s"])
    record, said = run_review(answers)
    assert "Not saved: not field names in this data: ['NoSuchLabel']" in said
    assert config.load_source("sec_filings")["metrics"]["revenue"]["labels"] == ["Revenues"]
    assert record["decisions"]["metric_mapping.revenue"]["claude_value"]["labels_in_order"] == [REV, "Revenues"]
    assert "edited by reviewer: Only one label is needed" in (setup["sources"] / "sec_filings.yaml").read_text()


def test_cancel_writes_nothing(setup):
    before = (setup["sources"] / "sec_filings.yaml").read_text()
    save_proposal(setup, label_proposal())
    record, said = run_review(["a", ""] * 4 + ["c"])
    assert record is None
    assert (setup["sources"] / "sec_filings.yaml").read_text() == before
    assert list((setup["runs"] / "sec_filings").glob("review_*")) == []


def test_round_two_reviews_the_rules_on_the_quarters_built_with_the_approved_labels(setup, monkeypatch):
    save_proposal(setup, label_proposal())
    run_review(APPROVE_LABELS)
    cfg = config.load_source("sec_filings")
    assert assistant.round_of(cfg) == "rules"
    rules = {"key": f(["ticker", "metric", "calendar_quarter"]), "date_column": f("calendar_quarter"),
             "frequency": f("quarterly"), "value_columns": f(["value"]),
             "missing_periods": f("leave_empty"), "completeness_series": f(["ticker", "metric"]),
             "required_values": f(["value"]),
             "ranges": f([{"column": "value", "only_where_column": "", "only_where_value": "",
                           "has_min": True, "min": 0, "has_max": False, "max": 0}]),
             "checks": f(["no_duplicate_records", "complete_coverage", "labels_agree"]),
             "metric_mapping": f([]), "ignore_labels": f([])}
    save_proposal(setup, rules, stage="rules")
    import adapters.sec as sec_adapter
    quarters = sec_adapter.prepare(filings(), cfg)                  # what the profile would show
    monkeypatch.setattr(approve, "table_to_profile", lambda c: (quarters, "s"))
    record, said = run_review(["a", ""] * 9 + ["s"])
    assert "[PASS] complete_coverage" in said and "[PASS] labels_agree" in said
    final = config.load_source("sec_filings")
    assert final["key"] == ["ticker", "metric", "calendar_quarter"]
    assert final["completeness"] == {"series": ["ticker", "metric"], "span": "each_series"}
    assert final["metrics"] == cfg["metrics"]                        # round 1 kept
