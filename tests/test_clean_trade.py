"""
Unit tests for the cleaning step.

Each test builds a tiny table where the right answer is known, including tables that are
broken on purpose, and checks the cleaning step does the right thing.

Run:  python -m pytest tests/
"""

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from clean_trade import (  # noqa: E402
    check_completeness, check_duplicates, check_labels_against_census,
    check_origins_add_up, check_reconciliation, clean, fill_missing_periods, label_rows,
    standardize_origin,
)
from config import CLEANING  # noqa: E402


def make_raw(rows):
    """Build a raw snapshot table from (country_code, country_name, month, total) tuples."""
    df = pd.DataFrame(rows, columns=["country_code", "country_name", "month", "total_value_usd"])
    df["flow"] = "imports"
    df["hs6"] = "854232"
    df["hs6_desc"] = "MEMORIES"
    df["air_value_usd"] = df["total_value_usd"]
    df["vessel_value_usd"] = 0
    return df


def good_raw():
    """Two months; Taiwan + Korea add up to the total; Asia is a region row."""
    return make_raw([
        ("5830", "TAIWAN", "2026-01", 60), ("5800", "KOREA, SOUTH", "2026-01", 40),
        ("-", "TOTAL FOR ALL COUNTRIES", "2026-01", 100), ("5XXX", "ASIA", "2026-01", 100),
        ("0014", "PACIFIC RIM COUNTRIES", "2026-01", 100),
        ("5830", "TAIWAN", "2026-02", 70), ("5800", "KOREA, SOUTH", "2026-02", 30),
        ("-", "TOTAL FOR ALL COUNTRIES", "2026-02", 100), ("5XXX", "ASIA", "2026-02", 100),
        ("0014", "PACIFIC RIM COUNTRIES", "2026-02", 100),
    ])


def test_labels_countries_totals_regions_and_blocs():
    df = label_rows(good_raw(), CLEANING)
    labels = dict(zip(df["country_name"], df["row_type"]))
    assert labels == {
        "TAIWAN": "country", "KOREA, SOUTH": "country", "TOTAL FOR ALL COUNTRIES": "total",
        "ASIA": "region", "PACIFIC RIM COUNTRIES": "trade_bloc",
    }


def test_labels_compared_with_census_own_label():
    df = label_rows(good_raw(), CLEANING)
    # Census labels countries and the overall total "DET", regions and blocs "CGP"
    df["summary_level"] = df["row_type"].map(lambda t: "DET" if t in ("country", "total") else "CGP")
    assert check_labels_against_census(df)["status"] == "pass"
    df.loc[df["country_name"] == "TAIWAN", "summary_level"] = "CGP"   # broken on purpose
    assert check_labels_against_census(df)["status"] == "fail"


def test_reconciliation_passes_when_countries_add_up():
    df = label_rows(good_raw(), CLEANING)
    assert check_reconciliation(df, CLEANING)["status"] == "pass"


def test_reconciliation_fails_when_a_value_is_wrong():
    raw = good_raw()
    raw.loc[(raw["country_name"] == "TAIWAN") & (raw["month"] == "2026-02"), "total_value_usd"] = 75
    df = label_rows(raw, CLEANING)
    check = check_reconciliation(df, CLEANING)
    assert check["status"] == "fail"
    assert check["worst_mismatches"][0]["month"] == "2026-02"


def test_reconciliation_fails_when_total_row_is_missing():
    raw = good_raw()
    raw = raw[~((raw["country_code"] == "-") & (raw["month"] == "2026-01"))]
    df = label_rows(raw, CLEANING)
    assert check_reconciliation(df, CLEANING)["status"] == "fail"


def test_duplicates_are_caught():
    raw = pd.concat([good_raw(), good_raw().iloc[[0]]])   # Taiwan Jan appears twice
    assert check_duplicates(label_rows(raw, CLEANING), CLEANING)["status"] == "fail"
    assert check_duplicates(label_rows(good_raw(), CLEANING), CLEANING)["status"] == "pass"


def test_completeness_catches_a_missing_product():
    df = label_rows(good_raw(), CLEANING)   # only memory present
    check = check_completeness(df, expected_products={"854232", "854231"})
    assert check["status"] == "fail"
    assert "854231" in check["detail"]


def test_completeness_catches_a_missing_month():
    raw = good_raw()
    march = raw[raw["month"] == "2026-02"].assign(month="2026-04")   # skips March
    df = label_rows(pd.concat([raw, march]), CLEANING)
    check = check_completeness(df, expected_products={"854232"})
    assert check["status"] == "fail"
    assert "2026-03" in check["detail"]


def test_missing_months_filled_with_zero_and_marked():
    # Korea has no row in February: it should get a zero row, marked as filled
    raw = make_raw([
        ("5830", "TAIWAN", "2026-01", 60), ("5800", "KOREA, SOUTH", "2026-01", 40),
        ("5830", "TAIWAN", "2026-02", 70),
    ])
    filled = fill_missing_periods(label_rows(raw, CLEANING), CLEANING)
    korea_feb = filled[(filled["country_name"] == "KOREA, SOUTH") & (filled["month"] == "2026-02")]
    assert len(korea_feb) == 1
    assert korea_feb["total_value_usd"].iloc[0] == 0
    assert bool(korea_feb["is_filled"].iloc[0])
    # Real rows are untouched
    taiwan_feb = filled[(filled["country_name"] == "TAIWAN") & (filled["month"] == "2026-02")]
    assert taiwan_feb["total_value_usd"].iloc[0] == 70
    assert not bool(taiwan_feb["is_filled"].iloc[0])


def test_clean_keeps_only_countries_and_adds_lookup():
    clean_df, checks = clean(good_raw(), expected_products={"854232"})
    assert set(clean_df["country_name"]) == {"TAIWAN", "KOREA, SOUTH"}
    assert (clean_df["product"] == "Memory").all()
    assert (clean_df["related_companies"] == "Micron").all()
    assert not any(c["status"] == "fail" for c in checks)


def exports_by_origin(domestic_taiwan=60):
    """Exports split by origin (Census DF code), with imports that have no split."""
    rows = []
    for origin, taiwan, korea in [("-", 90, 40), ("1", domestic_taiwan, 30), ("2", 30, 10)]:
        part = make_raw([("5830", "TAIWAN", "2026-01", taiwan), ("5800", "KOREA, SOUTH", "2026-01", korea),
                         ("-", "TOTAL FOR ALL COUNTRIES", "2026-01", taiwan + korea)])
        rows.append(part.assign(flow="exports", origin=origin))
    imports = good_raw().assign(origin=None)   # real imports have an empty origin
    return pd.concat(rows + [imports], ignore_index=True)


def test_imports_with_empty_origin_still_reconcile():
    # Regression test: empty origins used to be dropped by pandas, failing every import month
    df = label_rows(standardize_origin(exports_by_origin(), CLEANING), CLEANING)
    assert set(df["origin"]) == {"all", "domestic", "foreign"}
    assert (df.loc[df["flow"] == "imports", "origin"] == "all").all()
    check = check_reconciliation(df, CLEANING)
    assert check["status"] == "pass", check


def test_origins_add_up_catches_a_broken_split():
    good = label_rows(standardize_origin(exports_by_origin(), CLEANING), CLEANING)
    assert check_origins_add_up(good, CLEANING)["status"] == "pass"
    broken = label_rows(standardize_origin(exports_by_origin(domestic_taiwan=55), CLEANING), CLEANING)
    assert check_origins_add_up(broken, CLEANING)["status"] == "fail"
