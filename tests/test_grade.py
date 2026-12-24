"""
Unit tests for the grading (src/grade.py): made-up proposals whose grade is known.

Run:  python -m pytest tests/
"""

import json

import helpers  # noqa: F401  (puts src/ on the path)
import grade
from config import load_source

FED_KEY = grade.load_answer_key()["sources"]["fed_capacity"]


def fed_table():
    import pandas as pd
    from adapters.fed import prepare
    rows = [(sid, "2026-01", v) for sid, v in
            [("CAPG3344S", 100.0), ("IPG3344S", 80.0), ("CAPUTLG3344S", 80.0)]]
    return prepare(pd.DataFrame(rows, columns=["series_id", "month", "value"]), load_source("fed_capacity"))


def rng(column="value", where=None, lo=None, hi=None):
    return {"column": column, "only_where_column": where[0] if where else "",
            "only_where_value": where[1] if where else "",
            "has_min": lo is not None, "min": lo or 0, "has_max": hi is not None, "max": hi or 0}


FED_RANGES = [rng(where=("metric", "utilization_pct"), lo=0, hi=100),
              rng(where=("metric", "production_index"), lo=0),
              rng(where=("metric", "capacity_index"), lo=0)]


def test_same_columns_in_another_order_match():
    assert grade.grade_rule("key", ["month", "series_id"], ["series_id", "month"]) == ("match", "")


def test_a_key_with_an_unneeded_column_is_close():
    """The Fed run of Dec 23: series_id + month + metric."""
    result, detail = grade.grade_rule("key", ["series_id", "month", "metric"], ["series_id", "month"])
    assert result == "close" and "metric" in detail


def test_a_key_missing_a_column_is_a_miss():
    """e.g. a Census key without flow would merge imports and exports."""
    ours = ["flow", "hs6", "country_code", "month", "origin"]
    result, detail = grade.grade_rule("key", ["hs6", "country_code", "month", "origin"], ours)
    assert result == "miss" and "flow" in detail


def test_a_rule_our_config_lacks_is_beyond_not_wrong():
    result, _ = grade.grade_rule("ranges", [rng(column="total_value_usd", lo=0)], [], fed_table())
    assert result == "beyond"
    assert grade.grade_rule("required_values", ["value"], []) [0] == "beyond"
    assert grade.grade_rule("ranges", [], [], fed_table()) == ("match", "")


def test_ranges_are_compared_by_what_they_allow_not_how_they_are_written():
    """Fed run 1 of Dec 23: "utilization 0-100, nothing negative anywhere" allows exactly
    what ours allows ("utilization 0-100, production >= 0, capacity >= 0")."""
    other_wording = [rng(where=("metric", "utilization_pct"), lo=0, hi=100), rng(lo=0)]
    assert grade.grade_rule("ranges", FED_RANGES, FED_KEY["ranges"], fed_table())[0] == "match"
    assert grade.grade_rule("ranges", other_wording, FED_KEY["ranges"], fed_table())[0] == "match"


def test_ranges_that_let_through_what_ours_forbids_are_a_miss():
    """The raw-data run of Dec 22: no cap on utilization."""
    result, detail = grade.grade_rule("ranges", [rng(lo=0)], FED_KEY["ranges"], fed_table())
    assert result == "miss"
    assert "value where metric=utilization_pct: proposed allows 0 to -, ours 0 to 100" in detail


def test_stricter_ranges_are_close():
    stricter = FED_RANGES + [rng(where=("metric", "capacity_index"), lo=0, hi=500)]
    assert grade.grade_rule("ranges", stricter, FED_KEY["ranges"], fed_table())[0] == "close"


def test_checks_report_picked_missed_and_added():
    ours = ["no_duplicate_records", "complete_coverage", "values_in_range"]
    assert grade.grade_rule("checks", ours, ours) == ("match", "3 of 3 of ours picked")
    assert grade.grade_rule("checks", ours + ["no_missing_values"], ours) == (
        "close", "3 of 3 of ours picked; added ['no_missing_values']")
    assert grade.grade_rule("checks", ours[:2], ours) == (
        "miss", "2 of 3 of ours picked; missed ['values_in_range']")


def test_a_check_that_cant_run_for_the_source_is_a_miss():
    """Census run of Dec 23 added our_products_present, a concordance check."""
    ours = ["no_duplicate_records", "complete_coverage"]
    runnable = {"no_duplicate_records", "complete_coverage", "values_in_range"}
    assert grade.grade_rule("checks", ours + ["values_in_range"], ours, runnable=runnable)[0] == "close"
    result, detail = grade.grade_rule("checks", ours + ["our_products_present"], ours, runnable=runnable)
    assert result == "miss" and "can't run for this source: ['our_products_present']" in detail


def test_a_rule_whose_check_fails_on_the_real_data_becomes_a_miss():
    """Census, Dec 23: every country x product x origin every month 'looks close', but the
    complete_coverage check fails with it, because not every country trades every month."""
    key = grade.load_answer_key()["sources"]["census_trade"]
    def f(v):
        return {"value": v}
    proposal = {r: f(key[r]) for r in grade.GRADED_RULES}
    proposal["ranges"] = f([])
    proposal["completeness_series"] = f(["flow", "hs6", "country_code", "origin"])
    trial = [{"check": "complete_coverage", "status": "fail", "detail": "gaps in 900 series"}]
    grades = grade.grade_proposal(proposal, key, fed_table(), None, trial)
    assert grades["completeness_series"]["result"] == "miss"
    assert "complete_coverage check FAILS" in grades["completeness_series"]["detail"]
    assert grade.grade_proposal(proposal, key, fed_table())["completeness_series"]["result"] == "close"


def test_the_answer_key_is_frozen_and_ignores_config_changes():
    """Census got two adopted rules on Dec 23. The config has them; the frozen answer key
    doesn't, so the exam is unchanged."""
    frozen = grade.load_answer_key()
    assert frozen["frozen_on"] == "2026-12-23"
    assert load_source("census_trade").get("ranges")                 # config: improved
    assert frozen["sources"]["census_trade"]["ranges"] == []         # answer key: as it was
    assert frozen["sources"]["census_trade"]["required_values"] == []
    assert grade.graded_sources() == ["census_trade", "concordance", "fed_capacity"]


def test_value_columns_with_the_main_measure_are_close():
    ours = ["total_value_usd", "air_value_usd", "vessel_value_usd"]
    assert grade.grade_rule("value_columns", ["total_value_usd"], ours)[0] == "close"
    assert grade.grade_rule("value_columns", ["air_value_usd"], ours)[0] == "miss"


def test_a_reference_table_has_no_date_column():
    key = grade.answer_key(load_source("concordance"))
    assert key["date_column"] == "none" and key["frequency"] == "reference"


def test_the_report_counts_and_never_gives_half_points():
    def f(v):
        return {"value": v}
    proposal = {"key": f(["series_id", "month", "metric"]), "date_column": f("month"),
                "frequency": f("monthly"), "value_columns": f(["value"]),
                "missing_periods": f("leave_empty"), "completeness_series": f(["series_id"]),
                "required_values": f(["value"]), "ranges": f(FED_RANGES),
                "checks": f(FED_KEY["checks"])}
    grades = grade.grade_proposal(proposal, FED_KEY, fed_table())
    trial = [{"check": "values_in_range", "status": "pass", "detail": ""}]
    graded = {"fed_capacity": {"stage": "prepared", "key": FED_KEY, "earlier_raw": [],
                               "snapshot": "s", "runs": [{"file": "proposal_x.json", "cost": 0.02,
                                                          "trial": trial, "grades": grades}]}}
    t = grade.totals(graded)
    assert (t["match"], t["close"], t["miss"]) == (8, 1, 0)
    text = grade.report(graded)
    assert "**8 of 9 graded rules matched our hand-written rules** (89%)" in text
    assert "frozen on 2026-12-23" in text and "Run 1: 1 of 1 pass" in text


def test_older_runs_get_their_profile_stage_from_what_was_sent():
    cfg = load_source("fed_capacity")
    def run_with(columns):
        profile = {"columns": [{"name": c} for c in columns]}
        return {"request": {"messages": [{"content": "...Profile (JSON):\n" + json.dumps(profile)}]}}
    assert grade.profile_stage(run_with(["series_id", "month", "value"]), cfg) == "raw"
    assert grade.profile_stage(run_with(["series_id", "month", "value", "metric", "units"]), cfg) == "prepared"
    assert grade.profile_stage({"profile_stage": "raw"}, cfg) == "raw"
