"""
Unit tests for the Census adapter (src/adapters/census.py) and the full cleaning step.

Run:  python -m pytest tests/
"""

from helpers import CENSUS, exports_by_origin, good_raw, memory_only_cfg
from adapters.census import check_labels_against_census, check_origins_add_up, prepare
from checks import check_reconciliation
from clean import clean


def test_labels_countries_totals_regions_and_blocs():
    df = prepare(good_raw(), CENSUS)
    labels = dict(zip(df["country_name"], df["row_type"]))
    assert labels == {
        "TAIWAN": "country", "KOREA, SOUTH": "country", "TOTAL FOR ALL COUNTRIES": "total",
        "ASIA": "region", "PACIFIC RIM COUNTRIES": "trade_bloc",
    }


def test_labels_compared_with_census_own_label():
    df = prepare(good_raw(), CENSUS)
    # Census labels countries and the overall total "DET", regions and blocs "CGP"
    df["summary_level"] = df["row_type"].map(lambda t: "DET" if t in ("country", "total") else "CGP")
    assert check_labels_against_census(df, CENSUS)["status"] == "pass"
    df.loc[df["country_name"] == "TAIWAN", "summary_level"] = "CGP"   # broken on purpose
    assert check_labels_against_census(df, CENSUS)["status"] == "fail"


def test_imports_with_empty_origin_still_reconcile():
    # Regression test: empty origins used to be dropped by pandas, failing every import month
    df = prepare(exports_by_origin(), CENSUS)
    assert set(df["origin"]) == {"all", "domestic", "foreign"}
    assert (df.loc[df["flow"] == "imports", "origin"] == "all").all()
    check = check_reconciliation(df, CENSUS)
    assert check["status"] == "pass", check


def test_origins_add_up_catches_a_broken_split():
    assert check_origins_add_up(prepare(exports_by_origin(), CENSUS), CENSUS)["status"] == "pass"
    broken = prepare(exports_by_origin(domestic_taiwan=55), CENSUS)
    assert check_origins_add_up(broken, CENSUS)["status"] == "fail"


def test_clean_keeps_only_countries_and_adds_lookup():
    clean_df, results = clean(good_raw(), memory_only_cfg())
    assert set(clean_df["country_name"]) == {"TAIWAN", "KOREA, SOUTH"}
    assert (clean_df["product"] == "Memory").all()
    assert (clean_df["related_companies"] == "Micron").all()
    assert not any(c["status"] == "fail" for c in results)
    # Results come back in the order the config lists the checks
    assert [c["check"] for c in results] == CENSUS["checks"]
