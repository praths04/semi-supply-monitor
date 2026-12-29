"""
Unit tests for the join proposer (src/join_assistant.py): tiny made-up tables, a fake
Claude, and proposals whose grade is known. No API call.

Run:  python -m pytest tests/
"""

import copy
import json
from types import SimpleNamespace

import helpers  # noqa: F401  (puts src/ on the path)
import join_assistant as ja
from join_proposals import as_proposal, key_to_proposal, recipe
from test_join import concordance, fed, trade
from test_join_quarters import filings, trade as monthly_trade

KEYS = ja.frozen_keys()["joins"]
GOALS = ja.load_goals()
SECRETS = ["5830", "1200.0", "79.3"]                 # a country code and two values


def tables_1():
    return {"census_trade": trade(), "concordance": concordance(), "fed_capacity": fed()}


def tables_2():
    return {"sec_filings": filings(), "trade_capacity": monthly_trade()}


def grade(name, proposal, tables):
    key = copy.deepcopy(KEYS[name])
    ours, _ = ja.run_join(key, tables)
    run = {"file": "proposal_x.json", "cost": {"usd": 0.02}, "proposal": proposal}
    return ja.grade_run(run, name, GOALS[name], key, tables, ours)


def changed(name, edit):
    """A proposal: our join with one change, written the way Claude answers."""
    r = recipe(KEYS[name])
    edit(r)
    return as_proposal(r)


def test_the_request_has_the_goal_but_no_values_and_no_answer_key():
    request = ja.build_request("company_market", GOALS["company_market"],
                               ja.table_profiles(GOALS["company_market"], tables_2()))
    sent = json.dumps(request)
    assert "all of its months of trade are in" in sent and "MU -> 854232" in sent
    for only_in_our_join in ["market_imports_usd", "market_quarter_complete", "mean_of_months: fed"]:
        assert only_in_our_join not in sent
    request = ja.build_request("trade_capacity", GOALS["trade_capacity"],
                               ja.table_profiles(GOALS["trade_capacity"], tables_1()))
    for secret in SECRETS:
        assert secret not in json.dumps(request)


def test_a_perfect_proposal_produces_our_table():
    for name, tables in (("trade_capacity", tables_1()), ("company_market", tables_2())):
        graded = grade(name, key_to_proposal(KEYS[name]), tables)
        assert graded["result"] == "match", (name, graded["notes"])
        assert graded["breakdown"] == []


def test_matching_the_industry_on_the_product_alone_is_caught_by_the_checks():
    """The doped-wafers trap: 381800 is electronics imported and a chemical exported."""
    p = changed("trade_capacity", lambda r: r["lookups"][0].update(match={"hs6": "hs6"}))
    graded = grade("trade_capacity", p, tables_1())
    assert graded["result"] == "miss"
    assert "one_value_per_match (industry)" in graded["notes"][0]
    assert any("industry match" in b for b in graded["breakdown"])


def test_forgetting_the_all_origins_filter_gives_different_numbers():
    p = changed("company_market", lambda r: r["lookups"][1].pop("where"))
    graded = grade("company_market", p, tables_2())
    assert graded["result"] == "miss"
    assert graded["notes"] == ["different values in: market_exports_usd"]


def test_the_same_values_under_another_name_are_close():
    def rename(r):
        cols = r["lookups"][1]["columns"]
        r["lookups"][1]["columns"] = {("imports_usd" if k == "market_imports_usd" else k): v
                                      for k, v in cols.items()}
    p = changed("company_market", rename)
    graded = grade("company_market", p, tables_2())
    assert graded["result"] == "close"
    assert graded["notes"] == ["same values, other name: market_imports_usd (theirs: imports_usd)"]


def test_extra_columns_are_close():
    p = changed("company_market", lambda r: r["lookups"][1]["columns"].update(
        exports_usd_again={"sum": "total_value_usd", "where": {"flow": "exports"}}))
    graded = grade("company_market", p, tables_2())
    assert graded["result"] == "close"
    assert graded["notes"] == ["extra columns: exports_usd_again"]


def test_a_missing_fed_condition_puts_numbers_where_they_dont_apply():
    def no_condition(r):
        r["lookups"][1].pop("applies_when")
        r["lookups"][1].pop("flag")
    p = changed("trade_capacity", no_condition)
    graded = grade("trade_capacity", p, tables_1())
    assert graded["result"] == "miss"
    assert "different values in" in graded["notes"][0]


def test_a_join_that_cant_run_is_a_miss():
    p = changed("company_market", lambda r: r["lookups"][1].update(by=["no_such_column", "calendar_quarter"]))
    graded = grade("company_market", p, tables_2())
    assert graded["result"] == "miss" and "join check failed: join runs" in graded["notes"][0]


def test_the_quarter_column_can_have_another_name_on_each_side():
    """Found on the first real exam (Dec 27): like SQL ON s.calendar_quarter = t.quarter."""
    def quarter(r):
        lk = r["lookups"][1]
        lk["to_quarter"]["new"] = "quarter"
        lk["by"] = ["hs6", "quarter"]
        lk["match"] = {"hs6": "hs6", "calendar_quarter": "quarter"}
    graded = grade("company_market", changed("company_market", quarter), tables_2())
    assert graded["result"] == "match", graded["notes"]


def test_totals_can_name_the_column_the_metrics_came_from():
    """Found on the first real exam: totals [value] = inventory + revenue + cogs after the spread."""
    graded = grade("company_market", changed("company_market", lambda r: r.update(totals=["value"])), tables_2())
    assert graded["result"] == "match", graded["notes"]


def test_dropping_a_descriptive_base_column_is_close():
    """Found on the first real exam: role left out of the spread; every number still the same."""
    def no_role(r):
        r["base_spread"]["index"] = ["ticker", "calendar_quarter"]
    graded = grade("company_market", changed("company_market", no_role), tables_2())
    assert graded["result"] == "close"
    assert graded["notes"] == ["drops the base's column: role"]


def test_a_recipe_that_cant_be_read_is_a_miss():
    for text, why in (("base: [unclosed", "isn't valid YAML"),
                      ("just text", "no base"),
                      ("base: sec_filings\nlookups:\n  - {name: x, from: secret_table}", "not offered")):
        graded = grade("company_market", {"recipe_yaml": text, "parts": []}, tables_2())
        assert graded["result"] == "miss" and why in graded["notes"][0]


def test_the_answer_format_is_small():
    """Dec 27: the first, detailed format was refused ("the compiled grammar is too large")."""
    assert set(ja.answer_schema()["properties"]) == {"recipe_yaml", "parts"}


def test_the_answer_key_is_frozen():
    frozen = ja.frozen_keys()
    assert frozen["frozen_on"] == "2026-12-27"
    assert set(frozen["joins"]) == {"trade_capacity", "company_market"} == set(GOALS)


def test_a_proposal_is_saved_with_what_was_sent_and_its_cost(tmp_path, monkeypatch):
    perfect = key_to_proposal(KEYS["company_market"])

    class FakeClaude:
        def __init__(self):
            self.messages = self

        def create(self, **request):
            self.sent = request
            return SimpleNamespace(stop_reason="end_turn",
                                   content=[SimpleNamespace(type="text", text=json.dumps(perfect))],
                                   usage=SimpleNamespace(input_tokens=10_000, output_tokens=2_000))

    monkeypatch.setattr(ja, "tables_for", lambda goal: tables_2())
    monkeypatch.setattr(ja, "RUNS_DIR", tmp_path)
    fake = FakeClaude()
    run = ja.propose("company_market", client=fake)
    saved = json.loads(next((tmp_path / "joins" / "company_market").glob("proposal_*.json")).read_text())
    assert saved["proposal"] == perfect and saved["request"] == fake.sent
    assert run["cost"]["usd"] == 0.04                           # 0.02 in + 0.02 out
