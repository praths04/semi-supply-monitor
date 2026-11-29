"""
Unit tests for the universal checks (src/checks.py), run with the Census config.

Each test builds a tiny table where the right answer is known, including tables broken on
purpose, and checks the check does the right thing. These checks are the same for every
source; only the config changes.

Run:  python -m pytest tests/
"""

import pandas as pd

from helpers import CENSUS, census_cfg, good_raw, make_raw, memory_only_cfg
from adapters.census import prepare
from checks import check_completeness, check_duplicates, check_reconciliation, fill_missing_periods


def test_reconciliation_passes_when_countries_add_up():
    assert check_reconciliation(prepare(good_raw(), CENSUS), CENSUS)["status"] == "pass"


def test_reconciliation_fails_when_a_value_is_wrong():
    raw = good_raw()
    raw.loc[(raw["country_name"] == "TAIWAN") & (raw["month"] == "2026-02"), "total_value_usd"] = 75
    check = check_reconciliation(prepare(raw, CENSUS), CENSUS)
    assert check["status"] == "fail"
    assert check["worst_mismatches"][0]["month"] == "2026-02"


def test_reconciliation_fails_when_total_row_is_missing():
    raw = good_raw()
    raw = raw[~((raw["country_code"] == "-") & (raw["month"] == "2026-01"))]
    assert check_reconciliation(prepare(raw, CENSUS), CENSUS)["status"] == "fail"


def test_duplicates_are_caught():
    raw = pd.concat([good_raw(), good_raw().iloc[[0]]])   # Taiwan Jan appears twice
    assert check_duplicates(prepare(raw, CENSUS), CENSUS)["status"] == "fail"
    assert check_duplicates(prepare(good_raw(), CENSUS), CENSUS)["status"] == "pass"


def test_completeness_catches_a_missing_product():
    cfg = census_cfg(completeness__expected={"hs6": ["854232", "854231"]})
    check = check_completeness(prepare(good_raw(), cfg), cfg)   # only memory present
    assert check["status"] == "fail"
    assert "854231" in check["detail"]


def test_completeness_catches_a_missing_month():
    raw = good_raw()
    april = raw[raw["month"] == "2026-02"].assign(month="2026-04")   # skips March
    cfg = memory_only_cfg()
    check = check_completeness(prepare(pd.concat([raw, april]), cfg), cfg)
    assert check["status"] == "fail"
    assert "2026-03" in check["detail"]


def test_missing_months_filled_with_zero_and_marked():
    # Korea has no row in February: it should get a zero row, marked as filled
    raw = make_raw([
        ("5830", "TAIWAN", "2026-01", 60), ("5800", "KOREA, SOUTH", "2026-01", 40),
        ("5830", "TAIWAN", "2026-02", 70),
    ])
    filled = fill_missing_periods(prepare(raw, CENSUS), CENSUS)
    korea_feb = filled[(filled["country_name"] == "KOREA, SOUTH") & (filled["month"] == "2026-02")]
    assert len(korea_feb) == 1
    assert korea_feb["total_value_usd"].iloc[0] == 0
    assert bool(korea_feb["is_filled"].iloc[0])
    # Real rows are untouched
    taiwan_feb = filled[(filled["country_name"] == "TAIWAN") & (filled["month"] == "2026-02")]
    assert taiwan_feb["total_value_usd"].iloc[0] == 70
    assert not bool(taiwan_feb["is_filled"].iloc[0])


def test_gaps_left_empty_when_config_says_so():
    # For sources like company filings, a missing period is unknown, not zero
    raw = make_raw([("5830", "TAIWAN", "2026-01", 60), ("5800", "KOREA, SOUTH", "2026-01", 40),
                    ("5830", "TAIWAN", "2026-02", 70)])
    cfg = census_cfg(missing_periods="leave_empty")
    filled = fill_missing_periods(prepare(raw, cfg), cfg)
    assert len(filled) == 3                      # no rows added
    assert not filled["is_filled"].any()


def test_completeness_understands_quarters():
    # A quarterly source (e.g. company filings) missing 2026Q2 between Q1 and Q3
    df = pd.DataFrame({"company": "MU", "quarter": ["2026Q1", "2026Q3"], "value": [1.0, 2.0]})
    cfg = {"frequency": "quarterly", "date_column": "quarter",
           "completeness": {"series": ["company"], "expected": {}}}
    check = check_completeness(df, cfg)
    assert check["status"] == "fail"
    assert "2026Q2" in check["detail"]


def test_quarterly_gaps_filled_when_config_says_zero():
    df = pd.DataFrame({"company": ["MU", "MU", "INTC"], "quarter": ["2026Q1", "2026Q2", "2026Q1"],
                       "value": [1.0, 2.0, 3.0]})
    cfg = {"frequency": "quarterly", "date_column": "quarter", "key": ["company", "quarter"],
           "missing_periods": "zero", "value_columns": ["value"]}
    filled = fill_missing_periods(df, cfg)
    intc_q2 = filled[(filled["company"] == "INTC") & (filled["quarter"] == "2026Q2")]
    assert len(intc_q2) == 1 and bool(intc_q2["is_filled"].iloc[0])
