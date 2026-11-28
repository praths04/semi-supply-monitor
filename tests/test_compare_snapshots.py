"""
Unit tests for the revision comparison.

Each test builds an "older pull" and a "newer pull" where we know exactly what changed,
and checks every record lands in the right class.

Run:  python -m pytest tests/
"""

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from compare_snapshots import compare, summarize  # noqa: E402


def pull(rows, with_origin=True):
    """Build a pull from (flow, country_code, month, total, origin) tuples."""
    df = pd.DataFrame(rows, columns=["flow", "country_code", "month", "total_value_usd", "origin"])
    df["hs6"] = "854232"
    df["air_value_usd"] = df["total_value_usd"]
    df["vessel_value_usd"] = 0
    return df if with_origin else df.drop(columns="origin")


OLD = [
    ("imports", "5830", "2026-08", 100, None),   # Taiwan, August
    ("imports", "5800", "2026-08", 50, None),    # Korea, August
    ("imports", "5830", "2026-09", 120, None),   # Taiwan, September
]


def status_of(result, country, month):
    row = result[(result["country_code"] == country) & (result["month"] == month)]
    assert len(row) == 1
    return row["status"].iloc[0]


def test_identical_pulls_are_all_unchanged():
    result = compare(pull(OLD), pull(OLD))
    assert set(result["status"]) == {"unchanged"}
    assert summarize(result, "a", "b")["status"] == "pass"


def test_changed_value_is_a_revision_with_the_right_change():
    new = [r if r[1:3] != ("5830", "2026-09") else ("imports", "5830", "2026-09", 125, None) for r in OLD]
    result = compare(pull(OLD), pull(new))
    assert status_of(result, "5830", "2026-09") == "revised"
    assert result.loc[result["status"] == "revised", "change_usd"].iloc[0] == 5
    assert status_of(result, "5830", "2026-08") == "unchanged"


def test_newly_published_month_is_not_a_revision():
    new = OLD + [("imports", "5830", "2026-10", 130, None)]
    result = compare(pull(OLD), pull(new))
    assert status_of(result, "5830", "2026-10") == "new_month"
    assert summarize(result, "a", "b")["new_months"] == ["2026-10"]
    assert summarize(result, "a", "b")["revised_months"] == []


def test_late_addition_to_a_published_month_is_a_revision():
    new = OLD + [("imports", "5800", "2026-09", 10, None)]   # Korea appears in September later
    result = compare(pull(OLD), pull(new))
    assert status_of(result, "5800", "2026-09") == "new_record"
    assert summarize(result, "a", "b")["revised_months"][0]["month"] == "2026-09"


def test_disappearing_record_is_flagged():
    new = OLD[:2]   # Taiwan September is gone
    result = compare(pull(OLD), pull(new))
    assert status_of(result, "5830", "2026-09") == "removed"
    assert summarize(result, "a", "b")["status"] == "warn"


def test_pull_without_origin_compares_with_pull_that_has_it():
    # Older pulls had no origin column; their exports are the all-origins figures
    old = pull([("exports", "5830", "2026-09", 90, None)], with_origin=False)
    new = pull([("exports", "5830", "2026-09", 90, "-"), ("exports", "5830", "2026-09", 60, "1"),
                ("exports", "5830", "2026-09", 30, "2")])
    result = compare(old, new)
    # Only the all-origins row is compared; the U.S.-made and re-export rows are extra detail
    # we started pulling, not changes by Census, so they must not count as revisions
    assert len(result) == 1
    assert result["origin"].iloc[0] == "all"
    assert result["status"].iloc[0] == "unchanged"
