"""
Unit tests for the proposer (src/assistant.py), using a fake Claude: no API call, no cost.

They check that the request never carries data values or our hand-written rules, that
Python catches impossible proposals before a person sees them, that an answer Claude didn't
finish is thrown out, and that the cost shown is right.

Run:  python -m pytest tests/
"""

import copy
import json
from types import SimpleNamespace

import pandas as pd
import pytest

import helpers  # noqa: F401  (puts src/ on the path)
import assistant
from adapters import load_adapter
from config import load_source
from profiler import profile

SOURCES = ["census_trade", "fed_capacity", "sec_filings", "concordance"]
SECRETS = ["ZQXV7731", "MERIDIANCORP", "987654.321"]


def table():
    return pd.DataFrame({"series_id": ["ZQXV7731", "ZQXV7731", "MERIDIANCORP"],
                         "month": ["2026-09", "2026-10", "2026-10"],
                         "value": [987654.321, 75.5, 80.25]})


def source_cfg():
    return {"name": "test_source", "description": "test", "adapter": "fed"}


def good_proposal(**changes):
    def f(value):
        return {"value": value, "reason": "from the profile", "confidence": "high"}
    p = {"key": f(["series_id", "month"]), "date_column": f("month"), "frequency": f("monthly"),
         "value_columns": f(["value"]), "missing_periods": f("leave_empty"),
         "completeness_series": f(["series_id"]), "required_values": f(["value"]),
         "ranges": f([{"column": "value", "only_where_column": "", "only_where_value": "",
                       "has_min": True, "min": 0, "has_max": False, "max": 0}]),
         "checks": f(["no_duplicate_records", "complete_coverage"]),
         "metric_mapping": f([]), "ignore_labels": f([])}
    for rule, value in changes.items():
        p[rule] = f(value)
    return p


class FakeClaude:
    """Stands in for the anthropic client: records the request, returns a set answer."""
    def __init__(self, answer, stop_reason="end_turn"):
        self.sent = None
        self.answer, self.stop_reason = answer, stop_reason
        self.messages = self

    def create(self, **request):
        self.sent = request
        return SimpleNamespace(stop_reason=self.stop_reason,
                               content=[SimpleNamespace(type="text", text=json.dumps(self.answer))],
                               usage=SimpleNamespace(input_tokens=12_000, output_tokens=3_000))


def test_request_never_contains_data_values():
    request = assistant.build_request(profile(table(), source_cfg()), source_cfg())
    dumped = json.dumps(request)
    for secret in SECRETS:
        assert secret not in dumped


@pytest.mark.parametrize("source", SOURCES)
def test_request_ignores_our_hand_written_rules(source):
    """Our configs are the answer key. Changing or deleting every rule in them must not
    change what is sent at all, which proves none of it reaches Claude."""
    cfg = load_source(source)
    prof = profile(table(), cfg)
    import approve
    # An approved label mapping (SEC round 1) stays: it decides which table is profiled
    # in round 2. Everything else that is a rule goes.
    rules = [k for k in approve.RULE_SETTINGS if k not in ("metrics", "ignore_labels")]
    stripped = {k: v for k, v in cfg.items() if k not in rules + ["completeness"]}
    assert assistant.build_request(prof, cfg) == assistant.build_request(prof, stripped)


def test_claude_sees_every_check_for_every_source():
    """Decided Dec 22: the same full list for every source, not the few written for it."""
    lists = [assistant.check_catalog() for _ in SOURCES]
    assert all(c == lists[0] for c in lists)
    for name in ["utilization_matches_ratio", "labels_agree", "one_industry_per_product"]:
        assert name in lists[0]


def test_every_check_in_the_code_has_a_description():
    for source in SOURCES:
        adapter = load_adapter(load_source(source)["adapter"])
        for name in {**getattr(adapter, "CHECKS", {}), **getattr(adapter, "POST_CHECKS", {})}:
            assert name in assistant.CHECK_NOTES, f"add a description for '{name}'"


def check_problems(proposal):
    prof = profile(table(), source_cfg())
    return assistant.problems(proposal, prof, assistant.check_catalog(),
                              assistant.runnable_checks(source_cfg()))


def test_a_sound_proposal_has_no_problems():
    assert check_problems(good_proposal()) == []


def test_a_made_up_column_is_flagged():
    found = check_problems(good_proposal(key=["series_id", "period"]))
    assert found == ["key: 'period' is not a column in the profile"]


def test_a_check_from_another_source_is_flagged():
    found = check_problems(good_proposal(checks=["no_duplicate_records", "labels_agree"]))
    assert found == ["checks: 'labels_agree' was written for another source and can't run here"]


def test_field_names_must_exist_in_the_profile():
    found = check_problems(good_proposal(ignore_labels=["SomeTag"]))
    assert found == ["ignore_labels: 'SomeTag' is not a field name in the profile"]


@pytest.mark.parametrize("stop", ["max_tokens", "refusal"])
def test_an_unfinished_answer_is_thrown_out(stop):
    fake = FakeClaude(good_proposal(), stop_reason=stop)
    with pytest.raises(SystemExit, match=stop):
        assistant.read_response(fake.create(model="x"))


def test_cost_uses_the_price_per_million_tokens():
    spent = assistant.cost(SimpleNamespace(input_tokens=12_000, output_tokens=3_000))
    assert spent == {"input": 12_000, "output": 3_000, "usd": 0.054}   # 0.024 + 0.030


def test_a_full_run_saves_the_audit_file_and_writes_no_config(tmp_path, monkeypatch):
    monkeypatch.setattr(assistant, "table_to_profile", lambda cfg: (table(), "run1"))
    monkeypatch.setattr(assistant, "load_source", lambda name: source_cfg())
    monkeypatch.setattr(assistant, "RUNS_DIR", tmp_path / "runs")
    fake = FakeClaude(good_proposal())

    run = assistant.propose("test_source", client=fake)

    saved = json.loads(open(run["saved_to"]).read())
    assert saved["proposal"] == good_proposal()
    assert saved["request"] == fake.sent            # exactly what was sent is on record
    assert saved["cost"]["usd"] == 0.054
    assert saved["problems"] == []
