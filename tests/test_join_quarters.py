"""
Unit tests for the second join (joins/company_market.yaml): company filings, one row per
company-quarter, next to their product's market trade flows added up from months.

Tiny made-up tables where every right answer is known.

Run:  python -m pytest tests/
"""

import pandas as pd

import helpers  # noqa: F401  (puts src/ on the path)
import join
from config import RELATED_COMPANIES, load_source

CFG = join.load_join("company_market")


def filings(extra=()):
    rows = [("MU", "target", m, q, v) for q, (inv, rev, cogs) in
            {"2026Q2": (8.0, 40.0, 6.0), "2026Q3": (10.0, 54.0, 7.0)}.items()
            for m, v in (("inventory", inv), ("revenue", rev), ("cogs", cogs))]
    rows += [("KLAC", "equipment supplier", "inventory", "2026Q3", 4.0),
             ("KLAC", "equipment supplier", "revenue", "2026Q3", 3.0),
             ("KLAC", "equipment supplier", "cogs", "2026Q3", 1.5)]
    rows += list(extra)
    return pd.DataFrame(rows, columns=["ticker", "role", "metric", "calendar_quarter", "value"])


def trade(months=("2026-04", "2026-05", "2026-06", "2026-07", "2026-08", "2026-09")):
    """Memory (Fed applies) and equipment (it doesn't), every month imports 10 / exports 5,
    plus export rows split by origin that must NOT be counted (all = domestic + foreign)."""
    rows = []
    for m in months:
        util = {"2026-07": 78.0, "2026-08": 80.0, "2026-09": 82.0}.get(m, 79.0)
        for hs6, applies in (("854232", True), ("848620", False)):
            for country in ("5830", "5880"):                      # two countries per month
                rows.append((hs6, "imports", "all", country, m, 10.0, applies, util if applies else None))
                rows.append((hs6, "exports", "all", country, m, 5.0, applies, util if applies else None))
                rows.append((hs6, "exports", "domestic", country, m, 3.0, applies, util if applies else None))
                rows.append((hs6, "exports", "foreign", country, m, 2.0, applies, util if applies else None))
    return pd.DataFrame(rows, columns=["hs6", "flow", "origin", "country_code", "month",
                                       "total_value_usd", "fed_applies", "fed_utilization_pct"])


def run(base=None, trade_table=None):
    return join.join(filings() if base is None else base, CFG,
                     {"trade_capacity": trade() if trade_table is None else trade_table})


def status(results, name):
    return next(r for r in results if r["check"] == name)["status"]


def row(df, ticker, quarter):
    return df[(df["ticker"] == ticker) & (df["calendar_quarter"] == quarter)].iloc[0]


def test_one_row_per_company_quarter_with_a_column_per_metric():
    df, results = run()
    assert all(r["status"] == "pass" for r in results), results
    assert len(df) == 3
    mu = row(df, "MU", "2026Q3")
    assert (mu["inventory"], mu["revenue"], mu["cogs"]) == (10.0, 54.0, 7.0)


def test_months_are_added_up_into_quarters_counting_only_all_origins():
    """2 countries x 3 months x 10 = 60 imports; exports 2 x 3 x 5 = 30 (the U.S.-made and
    re-exported rows would make it 60 if they were wrongly added)."""
    df, _ = run()
    mu = row(df, "MU", "2026Q3")
    assert mu["market_imports_usd"] == 60.0 and mu["market_exports_usd"] == 30.0


def test_fed_utilization_is_the_average_of_the_three_months_where_it_applies():
    df, _ = run()
    assert row(df, "MU", "2026Q3")["fed_utilization_pct"] == 80.0        # (78 + 80 + 82) / 3
    assert pd.isna(row(df, "KLAC", "2026Q3")["fed_utilization_pct"])     # equipment: no Fed


def test_companies_sharing_a_product_get_the_same_market():
    df, _ = run()
    amat = filings(extra=[("AMAT", "equipment supplier", "inventory", "2026Q3", 6.0),
                          ("AMAT", "equipment supplier", "revenue", "2026Q3", 7.0),
                          ("AMAT", "equipment supplier", "cogs", "2026Q3", 3.0)])
    both, _ = run(base=amat)
    assert row(both, "AMAT", "2026Q3")["market_imports_usd"] == row(both, "KLAC", "2026Q3")["market_imports_usd"]


def test_a_quarter_with_fewer_than_three_months_is_flagged_and_left_empty():
    """Census runs behind: here 2026Q3 has only July and August."""
    df, results = run(trade_table=trade(months=("2026-04", "2026-05", "2026-06", "2026-07", "2026-08")))
    q3 = row(df, "MU", "2026Q3")
    assert not q3["market_quarter_complete"] and pd.isna(q3["market_imports_usd"])
    assert row(df, "MU", "2026Q2")["market_quarter_complete"]
    assert "2026Q3" in next(r for r in results if r["check"].startswith("incomplete_quarters"))["detail"]


def test_a_company_without_a_product_stops_the_join():
    unknown = filings(extra=[("NVDA", "chipmaker", "inventory", "2026Q3", 1.0)])
    _, results = run(base=unknown)
    assert status(results, "every_row_matched (product)") == "fail"


def test_a_metric_reported_twice_for_one_quarter_stops_the_join():
    twice = filings(extra=[("MU", "target", "inventory", "2026Q3", 11.0)])
    _, results = run(base=twice)
    assert status(results, "one_value_per_match (base)") == "fail"


def test_totals_and_quarter_sums_are_checked():
    _, results = run()
    for name in ("totals_unchanged (inventory)", "totals_unchanged (revenue)",
                 "quarters_add_up_to_months (market_imports_usd)", "rows_unchanged"):
        assert status(results, name) == "pass"


def test_the_company_to_product_lookup_matches_the_one_used_to_label_trade():
    """The same knowledge lives in src/config.py (to label Census rows with company names)
    and in the join config (by ticker). They must not drift apart."""
    names = {t: c["name"] for t, c in load_source("sec_filings")["companies"].items()}
    by_ticker = CFG["lookups"][0]["assign"]["values"]
    for ticker, hs6 in by_ticker.items():
        assert names[ticker] in RELATED_COMPANIES[hs6], f"{ticker} -> {hs6} not in config.py"
