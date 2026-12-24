"""
Unit tests for joins (src/join.py), with tiny made-up tables and the real join config
(joins/trade_capacity.yaml).

Run:  python -m pytest tests/
"""

import sys

import pandas as pd
import pytest

import helpers  # noqa: F401  (puts src/ on the path)
import join

CFG = join.load_join("trade_capacity")


def trade():
    return pd.DataFrame({
        "flow":    ["imports", "imports", "exports", "imports", "imports"],
        "hs6":     ["854232",  "381800",  "381800",  "848620",  "854232"],
        "country_code": ["5830", "5880", "5880", "5880", "5830"],
        "month":   ["2026-09", "2026-09", "2026-09", "2026-09", "2026-10"],
        "total_value_usd": [1200.0, 50.0, 30.0, 410.0, 900.0],
    })


def concordance():
    return pd.DataFrame({
        "flow":  ["imports", "imports", "exports", "imports", "imports", "imports"],
        "hs10":  ["8542320001", "3818000000", "3818000000", "8486200000", "0102390000", "0102390010"],
        "hs6":   ["854232", "381800", "381800", "848620", "010239", "010239"],
        "naics": ["334413", "334413", "325998", "333242", "112111", "112120"],   # last: a split we don't use
    })


def fed(months=("2026-09", "2026-10")):
    rows = [(m, metric, v) for m in months for metric, v in
            [("utilization_pct", 79.3), ("production_index", 133.1), ("capacity_index", 167.8)]]
    return pd.DataFrame(rows, columns=["month", "metric", "value"])


def run(base=None, conc=None, fed_table=None):
    tables = {"concordance": concordance() if conc is None else conc,
              "fed_capacity": fed() if fed_table is None else fed_table}
    return join.join(trade() if base is None else base, CFG, tables)


def status(results, name):
    return next(r for r in results if r["check"] == name)["status"]


def test_every_row_gets_its_industry_and_the_fed_only_where_it_applies():
    df, results = run()
    assert all(r["status"] == "pass" for r in results)
    assert list(df["industry"]) == ["334413", "334413", "325998", "333242", "334413"]
    assert list(df["fed_applies"]) == [True, True, False, False, True]
    assert df.loc[0, "fed_utilization_pct"] == 79.3
    assert df.loc[[2, 3], ["fed_utilization_pct", "fed_capacity_index"]].isna().all().all()


def test_doped_wafers_get_the_fed_numbers_when_imported_but_not_when_exported():
    df, _ = run()
    wafers = df[df["hs6"] == "381800"].set_index("flow")
    assert wafers.loc["imports", "fed_applies"] and not wafers.loc["exports", "fed_applies"]


def test_a_product_with_two_industries_stops_the_join():
    conc = pd.concat([concordance(), pd.DataFrame({"flow": ["imports"], "hs10": ["8542320099"],
                                                   "hs6": ["854232"], "naics": ["334418"]})])
    df, results = run(conc=conc)
    assert status(results, "one_value_per_match (industry)") == "fail"
    assert "industry" not in df.columns                       # nothing was merged


def test_a_split_in_a_product_we_dont_trade_doesnt_matter():
    """010239 points to two industries in the made-up concordance, as 1,563 real codes do."""
    _, results = run()
    assert status(results, "one_value_per_match (industry)") == "pass"


def test_a_product_missing_from_the_concordance_stops_the_join():
    _, results = run(conc=concordance()[concordance()["hs6"] != "848620"])
    assert status(results, "every_row_matched (industry)") == "fail"


def test_a_missing_fed_month_fails_only_where_the_fed_applies():
    _, results = run(fed_table=fed(months=("2026-09",)))      # October missing
    assert status(results, "covers_periods (fed)") == "fail"  # chips trade in October
    only_equipment = trade()[trade()["hs6"] == "848620"]
    _, results = run(base=only_equipment, fed_table=fed(months=()))
    assert status(results, "covers_periods (fed)") == "pass"  # the Fed never applies


def test_rows_and_totals_checks_catch_a_join_that_multiplies_rows(monkeypatch):
    """Turn off the one-answer guard and feed a duplicated lookup: the safety net catches it."""
    real = join.prepare_lookup
    def leaky(lookup, table):
        out, new, check = real(lookup, table)
        if lookup["name"] == "industry":
            out = pd.concat([out, out.head(1)])
        return out, new, {**check, "status": "pass"}
    monkeypatch.setattr(join, "prepare_lookup", leaky)
    _, results = run()
    assert status(results, "rows_unchanged") == "fail"
    assert status(results, "totals_unchanged (total_value_usd)") == "fail"


def test_a_failed_check_writes_no_joined_table(tmp_path, monkeypatch):
    clean = tmp_path / "clean"
    clean.mkdir()
    trade().to_parquet(clean / "census_trade.parquet")
    concordance()[concordance()["hs6"] != "848620"].to_parquet(clean / "concordance.parquet")
    fed().to_parquet(clean / "fed_capacity.parquet")
    monkeypatch.setattr(join, "CLEAN_DIR", clean)
    monkeypatch.setattr(join, "JOINED_DIR", tmp_path / "joined")
    monkeypatch.setattr(join, "EXPORTS_DIR", tmp_path / "exports")
    monkeypatch.setattr(sys, "argv", ["join.py", "trade_capacity"])
    with pytest.raises(SystemExit, match="not written"):
        join.main()
    assert not (tmp_path / "joined" / "trade_capacity.parquet").exists()
    assert (tmp_path / "joined" / "trade_capacity_checks_report.md").exists()
