"""
Unit tests for the review step (src/approve.py), with scripted answers instead of a person
typing and a tiny Fed-like table instead of real data. No call to Claude is made.

They check that the evidence is right, that edits and rejections need a reason, that cancel
writes nothing, that our hand-written configs (the answer key) are never touched, and that
a source with no rules gets them written into its config.

Run:  python -m pytest tests/
"""

import copy
import json

import pandas as pd
import pytest
import yaml

import helpers  # noqa: F401  (puts src/ on the path)
import approve
import assistant
from config import load_source
from profiler import profile, table_to_profile

FED = load_source("fed_capacity")
MONTHS = ["2026-01", "2026-02", "2026-03"]


def raw():
    rows = []
    for m in MONTHS:
        rows += [("CAPG3344S", m, 100.0), ("IPG3344S", m, 80.0), ("CAPUTLG3344S", m, 80.0)]
    return pd.DataFrame(rows, columns=["series_id", "month", "value"])


def prepared():
    from adapters.fed import prepare
    return prepare(raw(), FED)


def f(value, confidence="high"):
    return {"value": value, "reason": "from the profile", "confidence": confidence}


def proposal():
    return {"key": f(["series_id", "month"]), "date_column": f("month"),
            "frequency": f("monthly"), "value_columns": f(["value"]),
            "missing_periods": f("leave_empty"), "completeness_series": f(["series_id"]),
            "required_values": f(["value"]),
            "ranges": f([{"column": "value", "only_where_column": "", "only_where_value": "",
                          "has_min": True, "min": 0, "has_max": False, "max": 0}], "medium"),
            "checks": f(["no_duplicate_records", "complete_coverage", "no_missing_values",
                         "values_in_range", "utilization_matches_ratio"]),
            "metric_mapping": f([]), "ignore_labels": f([])}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """A project in tmp_path: the review reads the tiny table and writes only here."""
    snap = tmp_path / "snapshots" / "20261223T000000Z"
    snap.mkdir(parents=True)
    raw().to_parquet(snap / "data.parquet")
    runs = tmp_path / "data" / "assistant_runs"
    (runs / "fed_capacity").mkdir(parents=True)
    proposal_file = runs / "fed_capacity" / "proposal_20261223T000000Z.json"
    proposal_file.write_text(json.dumps({"model": "claude-sonnet-5-5", "proposal": proposal(),
                                         "problems": []}))
    sources = tmp_path / "sources"
    sources.mkdir()
    log = tmp_path / "docs" / "decision_log.md"
    log.parent.mkdir()
    log.write_text("# Decision log\n")
    cfg = copy.deepcopy(FED)
    monkeypatch.setattr(approve, "load_source", lambda name: copy.deepcopy(cfg))
    monkeypatch.setattr(approve, "table_to_profile", lambda c: (prepared(), snap.name))
    monkeypatch.setattr(approve, "list_snapshots", lambda name: [snap])
    monkeypatch.setattr(approve, "RUNS_DIR", runs)
    monkeypatch.setattr(approve, "SOURCES_DIR", sources)
    monkeypatch.setattr(approve, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(approve, "DECISION_LOG", log)
    return {"runs": runs, "log": log, "sources": sources, "cfg": cfg, "tmp": tmp_path}


def run_review(answers, runnable=None):
    script = iter(answers)
    said = []
    runnable = runnable or assistant.runnable_checks(FED)
    record = approve.review("fed_capacity", runnable, ask=lambda prompt: next(script),
                            say=said.append)
    return record, "\n".join(said)


APPROVE_ALL = ["a", ""] * 9 + ["s"]       # 9 rules (no field-name mapping for Fed), then save


def test_approving_everything_saves_a_separate_file_and_never_touches_the_answer_key(setup):
    before = (approve.PROJECT_ROOT / "sources").iterdir()
    record, said = run_review(APPROVE_ALL)
    assert "[PASS] utilization_matches_ratio" in said
    saved = list((setup["runs"] / "fed_capacity").glob("approved_*.yaml"))
    assert len(saved) == 1 and record["saved_to"].endswith(saved[0].name)
    assert list(before) == []                                  # no config written
    rules = yaml.safe_load(saved[0].read_text())
    assert rules["key"] == ["series_id", "month"]
    assert "# key: AI-proposed, approved by reviewer" in saved[0].read_text()
    assert "fed_capacity / data rules reviewed" in setup["log"].read_text()


def test_an_edit_needs_a_valid_value_and_a_reason(setup):
    ranges = "value 0 100 where metric=utilization_pct; value 0 -"
    answers = (["a", ""] * 7                                    # key ... required_values
               + ["e", "value zero 100", "e", ranges, "", "Utilization is a percentage"]
               + ["a", ""] + ["s"])
    record, said = run_review(answers)
    assert "Not saved: min and max must be numbers" in said
    assert record["decisions"]["ranges"]["decision"] == "edited"
    assert record["decisions"]["ranges"]["claude_value"] == proposal()["ranges"]["value"]
    text = open(setup["tmp"] / record["saved_to"]).read()
    assert "edited by reviewer: Utilization is a percentage" in text
    assert {"where": {"metric": "utilization_pct"}, "column": "value", "min": 0.0,
            "max": 100.0} in yaml.safe_load(text)["ranges"]
    assert "ranges: edited. Utilization is a percentage" in setup["log"].read_text()


def test_a_needed_rule_cant_be_rejected_and_a_rejection_needs_a_reason(setup):
    answers = (["r", "a", ""]                                   # key: refused, then approved
               + ["a", ""] * 5
               + ["r", "", "Already covered by no_missing_values"]   # required_values
               + ["a", ""] * 2 + ["s"])
    record, said = run_review(answers)
    assert "needed for the pipeline to run" in said
    assert record["decisions"]["required_values"] == {
        "decision": "rejected", "reason": "Already covered by no_missing_values",
        "claude_value": ["value"]}


def test_cancel_writes_nothing(setup):
    log_before = setup["log"].read_text()
    record, said = run_review(["a", ""] * 9 + ["c"])
    assert record is None and "Nothing was saved" in said
    assert list((setup["runs"] / "fed_capacity").glob("approved_*")) == []
    assert list((setup["runs"] / "fed_capacity").glob("review_*")) == []
    assert setup["log"].read_text() == log_before


def test_a_source_with_no_rules_gets_them_written_into_its_config(setup, monkeypatch):
    no_rules = {k: v for k, v in setup["cfg"].items()
                if k not in approve.RULE_SETTINGS + ["completeness"]}
    config_file = setup["sources"] / "fed_capacity.yaml"
    config_file.write_text(yaml.safe_dump(no_rules, sort_keys=False))
    monkeypatch.setattr(approve, "load_source",
                        lambda name: yaml.safe_load(config_file.read_text()))
    run_review(APPROVE_ALL)
    cfg = yaml.safe_load(config_file.read_text())
    assert cfg["series"] == no_rules["series"]                 # access settings kept
    assert cfg["key"] == ["series_id", "month"] and "values_in_range" in cfg["checks"]
    assert "AI-proposed, approved by reviewer" in config_file.read_text()


def test_range_evidence_shows_the_actual_spread_by_label(setup):
    values = {r: p["value"] for r, p in proposal().items()}
    lines = approve.evidence("ranges", values, prepared(), FED)
    assert "  value where metric=utilization_pct: actual 80 to 80" in lines
    assert "value: 9 values, actual 80 to 100; 0 below the minimum, 0 above the maximum" in lines


def test_key_evidence_counts_duplicates():
    values = {r: p["value"] for r, p in proposal().items()}
    assert approve.evidence("key", values, prepared(), FED) == ["9 rows; 0 duplicates on series_id + month"]
    values["key"] = ["series_id"]
    assert approve.evidence("key", values, prepared(), FED) == ["9 rows; 6 duplicates on series_id"]


def test_key_evidence_names_a_column_the_key_doesnt_need():
    """Fed, Dec 23: series_id + month + metric. metric adds nothing."""
    values = {r: p["value"] for r, p in proposal().items()}
    values["key"] = ["series_id", "month", "metric"]
    lines = approve.evidence("key", values, prepared(), FED)
    assert "metric isn't needed: series_id + month is already unique" in lines


def test_the_review_never_calls_claude(setup, monkeypatch):
    def no_call(*args, **kwargs):
        raise AssertionError("the review must not send anything to Claude")
    monkeypatch.setattr(assistant, "call_claude", no_call)
    record, _ = run_review(APPROVE_ALL)
    assert record is not None


def test_a_prepared_profile_shows_label_names_but_no_values(tmp_path, monkeypatch):
    """Decided Dec 23: the Fed is profiled after prepare, and its label columns are shown."""
    snap = tmp_path / "20261223T000000Z"
    snap.mkdir()
    secret = raw().assign(value=[81.2345, 97.6543, 83.1872] * 3)
    secret.to_parquet(snap / "data.parquet")
    import profiler
    monkeypatch.setattr(profiler, "list_snapshots", lambda name: [snap])
    df, _ = table_to_profile(FED)
    dumped = json.dumps(profile(df, FED))
    for label in ["utilization_pct", "production_index", "Percent"]:
        assert label in dumped
    for number in ["81.2345", "97.6543", "83.1872"]:
        assert number not in dumped


def test_a_mistyped_answer_at_the_end_asks_again_instead_of_rerunning(setup):
    """Found on Dec 23: typing 'a' at the save prompt re-ran the trial silently."""
    record, said = run_review(["a", ""] * 9 + ["a", "s"])
    assert "Type s, e or c." in said
    assert said.count("--- Trial run") == 1
    assert record is not None


def test_a_check_that_cant_run_is_reported_and_the_others_still_run(setup):
    values = {r: p["value"] for r, p in proposal().items()}
    values["checks"] = ["no_duplicate_records", "labels_agree"]      # labels_agree is SEC's
    results = approve.trial_run(FED, values, raw())
    assert {"check": "labels_agree", "status": "fail",
            "detail": "can't run for this source (skipped)"} in results
    assert any(r["check"] == "no_duplicate_records" and r["status"] == "pass" for r in results)
