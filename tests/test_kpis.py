"""
Unit tests for the KPIs (src/kpis.py), with tiny made-up tables where every answer is known.

Run:  python -m pytest tests/
"""

import pandas as pd

import helpers  # noqa: F401  (puts src/ on the path)
import kpis

CFG = kpis.load_kpis()
S = CFG["settings"]


def months(start="2024-01", n=24):
    return [str(pd.Period(start, "M") + i) for i in range(n)]


def trade(values: dict, flow="imports", hs6="854232", product="Memory", extra=()):
    """values: {country: [one value per month]} for months from 2024-01."""
    rows = []
    for country, series in values.items():
        for m, v in zip(months(n=len(series)), series):
            rows.append((flow, hs6, product, country, m, float(v), "all", "country"))
    rows += list(extra)
    return pd.DataFrame(rows, columns=["flow", "hs6", "product", "country_name", "month",
                                       "total_value_usd", "origin", "row_type"])


def latest(values, kpi):
    v = values[values["kpi"] == kpi]
    return v[v["period"] == v["period"].max()]


def fed(series):
    return pd.DataFrame({"metric": "utilization_pct", "month": months(n=len(series)), "value": series})


def companies():
    return pd.DataFrame({"ticker": ["MU", "MU"], "role": ["target", "target"], "hs6": ["854232"] * 2,
                         "calendar_quarter": ["2026Q2", "2026Q3"],
                         "inventory": [8.57e9, 10.37e9], "cogs": [6.40e9, 7.18e9]})


def run(t, f=None, c=None):
    return kpis.compute(t, fed([80.0] * 13) if f is None else f, companies() if c is None else c, CFG)


def test_concentration_is_the_top_countrys_share_over_12_months():
    values, _, _ = run(trade({"TAIWAN": [60] * 12, "KOREA": [40] * 12}))
    c = latest(values, "import_concentration").iloc[0]
    assert (c["entity"], c["value"], c["period"]) == ("TAIWAN", 60.0, "2024-12")
    assert c["detail"] == "next: KOREA 40.0%"


def test_no_concentration_until_there_are_12_months():
    values, _, _ = run(trade({"TAIWAN": [60] * 11, "KOREA": [40] * 11}))
    assert latest(values, "import_concentration").empty


def test_only_all_origins_and_country_rows_are_counted():
    """Export rows split by origin, and a regional total row, must not be added in."""
    extra = [("exports", "854232", "Memory", "TAIWAN", m, 999.0, "domestic", "country") for m in months(n=12)]
    extra += [("imports", "854232", "Memory", "ASIA", m, 999.0, "all", "grouping") for m in months(n=12)]
    t = pd.concat([trade({"TAIWAN": [30] * 12}), trade({"TAIWAN": [10] * 12}, flow="exports")])
    values, _, _ = run(pd.concat([t, pd.DataFrame(extra, columns=t.columns)]))
    assert latest(values, "import_dependence").iloc[0]["value"] == 75.0          # 30 / (30 + 10)
    assert latest(values, "import_concentration").iloc[0]["value"] == 100.0       # ASIA ignored


def test_days_of_inventory_is_inventory_over_cost_of_goods_times_91():
    values, _, _ = run(trade({"TAIWAN": [1] * 12}))
    dio = values[values["kpi"] == "days_of_inventory"].set_index("period")["value"]
    assert dio["2026Q3"] == 131.4                                    # 10.37 / 7.18 x 91


def test_utilization_change_is_against_the_same_month_a_year_earlier():
    values, _, _ = run(trade({"TAIWAN": [1] * 12}), f=fed([78.0] + [79.0] * 11 + [80.5]))
    assert latest(values, "capacity_utilization_change").iloc[0]["value"] == 2.5   # 80.5 - 78.0


def test_rule_a_needs_three_year_over_year_declines_in_a_row():
    two = [100] * 12 + [100] * 9 + [100, 90, 90]            # only the last 2 months below a year ago
    three = [100] * 12 + [100] * 9 + [90, 90, 90]
    _, _, warned2 = run(trade({"TAIWAN": two, "KOREA": [100] * 24}))
    _, _, warned3 = run(trade({"TAIWAN": three, "KOREA": [100] * 24}))
    assert "A" not in set(warned2[warned2["month"] == "2025-12"]["rule"])
    assert "A" in set(warned3[(warned3["month"] == "2025-12") & (warned3["country_name"] == "TAIWAN")]["rule"])


def test_rule_b_fires_only_more_than_50_percent_below_the_12_month_average():
    _, _, at_45 = run(trade({"TAIWAN": [100] * 12 + [45], "KOREA": [100] * 13}))
    _, _, at_60 = run(trade({"TAIWAN": [100] * 12 + [60], "KOREA": [100] * 13}))
    assert set(at_45["rule"]) == {"B"} and at_60.empty


def test_tiny_countries_dont_trigger_warnings():
    """A country with under 5% of imports drops to zero: no warning."""
    _, _, warned = run(trade({"TAIWAN": [100] * 13, "ESTONIA": [3] * 12 + [0]}))
    assert warned.empty


def test_risk_tiers():
    assert kpis.tier(60, True, S) == "High"
    assert kpis.tier(60, False, S) == "Medium"
    assert kpis.tier(30, True, S) == "Medium"
    assert kpis.tier(20, True, S) == "Low"
    assert kpis.tier(40, False, S) == "Low"


def test_a_collapse_cant_lower_a_countrys_own_risk_tier():
    """Found on real data (Dec 28): Qatar's rare gases. The tier uses the share BEFORE the
    month, the same one the warning uses."""
    t = trade({"QATAR": [26] * 12 + [0], "CANADA": [74] * 13})
    values, _, warned = run(t)
    risk = latest(values, "chokepoint_risk").set_index("entity")
    assert set(warned["rule"]) == {"B"}
    assert risk.loc["QATAR", "label"] == "Medium" and risk.loc["QATAR", "value"] == 26.0
