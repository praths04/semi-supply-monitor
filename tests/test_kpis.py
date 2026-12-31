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


def trade(values: dict, flow="imports", hs6="854232", product="Memory", extra=(),
          weights: dict | None = None, by_air: float = 1.0):
    """values: {country: [one value per month]} for months from 2024-01. weights: the same in
    kg (default 1 kg per $100). by_air: the part of the value that travels by air."""
    rows = []
    for country, series in values.items():
        kg = (weights or {}).get(country, [v / 100 for v in series])
        for m, v, w in zip(months(n=len(series)), series, kg):
            rows.append((flow, hs6, product, country, m, float(v), "all", "country",
                         float(v) * by_air, 0.0, float(w), 0.0))
    rows += [tuple(r) + (0.0, 0.0, 0.0, 0.0) for r in extra]
    return pd.DataFrame(rows, columns=["flow", "hs6", "product", "country_name", "month",
                                       "total_value_usd", "origin", "row_type", "air_value_usd",
                                       "vessel_value_usd", "air_weight_kg", "vessel_weight_kg"])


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
    values, _, _ = run(pd.concat([t, pd.DataFrame(extra, columns=t.columns[:8])]))
    assert latest(values, "import_dependence").iloc[0]["value"] == 75.0          # 30 / (30 + 10)
    assert latest(values, "import_concentration").iloc[0]["value"] == 100.0       # ASIA ignored


def test_days_of_inventory_is_inventory_over_cost_of_goods_times_91():
    values, _, _ = run(trade({"TAIWAN": [1] * 12}))
    dio = values[values["kpi"] == "days_of_inventory"].set_index("period")["value"]
    assert dio["2026Q3"] == 131.4                                    # 10.37 / 7.18 x 91


def test_utilization_change_is_against_the_same_month_a_year_earlier():
    values, _, _ = run(trade({"TAIWAN": [1] * 12}), f=fed([78.0] + [79.0] * 11 + [80.5]))
    assert latest(values, "capacity_utilization_change").iloc[0]["value"] == 2.5   # 80.5 - 78.0


def test_a_warning_needs_three_kinds_of_signal_to_agree():
    # Taiwan collapses: dollars, kilos and share all fall (3 kinds) -> warning
    collapse = [100] * 12 + [20]
    _, _, three = run(trade({"TAIWAN": collapse, "KOREA": [100] * 13}))
    assert set(three["country_name"]) == {"TAIWAN"} and three.iloc[0]["n_kinds"] == 3
    # same dollars, but the kilos hold steady: only dollars and share (2 kinds) -> no warning
    _, _, two = run(trade({"TAIWAN": collapse, "KOREA": [100] * 13}, weights={"TAIWAN": [1.0] * 13}))
    assert two.empty


def test_a_warning_says_which_kinds_agreed_and_why():
    _, _, warned = run(trade({"TAIWAN": [100] * 12 + [20], "KOREA": [100] * 13}))
    w = warned.iloc[0]
    assert w["kinds"] == "dollars, weight, share"
    assert "dollars: $0.0M vs $0.0M avg (-80%)" in w["detail"] and "weight:" in w["detail"]
    assert "share: 16.7% vs 50.0% (-67%)" in w["detail"]


def test_a_kind_from_the_2_months_before_still_counts():
    # kilos fall two months before the dollars do (and stay down)
    kg = [1.0] * 12 + [0.2, 0.2, 0.2]
    _, _, warned = run(trade({"TAIWAN": [100] * 14 + [20], "KOREA": [100] * 15}, weights={"TAIWAN": kg}))
    last = warned[warned["month"] == "2025-03"]
    assert len(last) == 1 and "weight" in last.iloc[0]["kinds"]


def test_moderate_drops_under_the_threshold_dont_warn():
    # 50% below normal is under the 60% threshold for every kind
    _, _, warned = run(trade({"TAIWAN": [100] * 12 + [50], "KOREA": [100] * 13}))
    assert warned.empty


def test_weight_and_price_need_enough_air_and_vessel():
    # only half the value travels by air or ship: weight can't count, so only 2 kinds
    _, _, warned = run(trade({"TAIWAN": [100] * 12 + [20], "KOREA": [100] * 13}, by_air=0.5))
    assert warned.empty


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
    assert set(warned["country_name"]) == {"QATAR"}
    assert risk.loc["QATAR", "label"] == "Medium" and risk.loc["QATAR", "value"] == 26.0
