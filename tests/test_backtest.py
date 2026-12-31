"""
Unit tests for the backtest (src/backtest.py), with tiny made-up tables where every answer
is known.

Run:  python -m pytest tests/
"""

import pandas as pd

import helpers  # noqa: F401  (puts src/ on the path)
import backtest
import kpis

S = kpis.load_kpis()["settings"]
N = 24                       # months, from 2020-01; index 17 = 2021-06


def pm(series: dict, weights: dict | None = None, modal_share: float = 1.0):
    """series: {(hs6, country): [dollars per month]}; weights the same in kg (default:
    1 kg per $100). modal_share: the part of the value carried by air + vessel."""
    rows = []
    for (hs6, country), values in series.items():
        w = (weights or {}).get((hs6, country), [v / 100 for v in values])
        for i, (v, kg) in enumerate(zip(values, w)):
            rows.append((hs6, "Chips", country, str(pd.Period("2020-01", "M") + i),
                         float(v), float(v) * modal_share, float(kg)))
    return pd.DataFrame(rows, columns=["hs6", "product", "country_name", "month", "value",
                                       "modal_value", "weight"])


def events(start="2021-06", country="MALAYSIA", products=("854231",), control=False):
    e = {"id": "test_event", "name": "Test event", "products": list(products),
         "country": country, "start": start}
    if control:
        e["control"] = True
    return {"settings": {"catch_window_months": 3, "thresholds_pct": [30, 50, 70],
                         "first_possible_month": "2021-01", "min_weight_coverage_pct": 80,
                         "agreement_levels": [1, 2, 3], "agreement_lookback_months": 2},
            "events": [e]}


def flat(v=100.0):
    return [v] * N


def with_month(series, i, v):
    s = list(series)
    s[i] = v
    return s


def two_countries(mys, twn=None, **kw):
    return pm({("854231", "MALAYSIA"): mys, ("854231", "TAIWAN"): twn or flat()}, **kw)


def run(p, ev=None):
    return backtest.run(p, S, ev or events())


def row(table, setting, x):
    t = table[table["setting"] == setting]
    return t[t["x_pct"].isna()].iloc[0] if x is None else t[t["x_pct"] == x].iloc[0]


def fired_at(p, x, month="2021-06", country="MALAYSIA"):
    sig = backtest.signals(p, S["min_share_pct"], 80)
    f = backtest.fired(sig, x)
    at = (sig["month"] == month) & (sig["country_name"] == country)
    return {r for r in f if f.loc[at, r].any()}


# ---------- Each rule ----------

def test_rules_1_and_2_are_todays_rules_a_and_b():
    # the same tiny table through kpis.warnings and through the backtest's two dollar rules
    p = two_countries(with_month(flat(), 17, 20))
    monthly = p.rename(columns={"value": "total_value_usd"}).assign(flow="imports")
    old = kpis.warnings(monthly, kpis.country_shares(monthly, 12), S)
    sig = backtest.signals(p, S["min_share_pct"], 80)
    f = backtest.fired(sig, S["rule_b_drop_pct"])
    new_b = set(zip(sig.loc[f["dollar_shock"], "country_name"], sig.loc[f["dollar_shock"], "month"]))
    assert new_b == set(zip(old.loc[old["rule"] == "B", "country_name"], old.loc[old["rule"] == "B", "month"]))


def test_dollar_shock_fires_on_a_drop_and_surge_on_a_jump():
    assert "dollar_shock" in fired_at(two_countries(with_month(flat(), 17, 20)), 50)
    assert "surge" in fired_at(two_countries(with_month(flat(), 17, 200)), 50)
    assert fired_at(two_countries(flat()), 30) == set()


def test_weight_shock_fires_when_kilos_fall_but_dollars_dont():
    kg = with_month([1.0] * N, 17, 0.3)
    fired = fired_at(two_countries(flat(), weights={("854231", "MALAYSIA"): kg}), 50)
    assert "weight_shock" in fired and "dollar_shock" not in fired


def test_price_jump_fires_when_each_kilo_costs_much_more():
    # same dollars, half the kilos: the price per kilo doubles
    kg = with_month([1.0] * N, 17, 0.5)
    assert "price_jump" in fired_at(two_countries(flat(), weights={("854231", "MALAYSIA"): kg}), 50)


def test_share_drop_fires_when_others_grow_and_this_country_doesnt():
    # Taiwan triples in 2021-06: Malaysia's share falls from 50% to 25%
    fired = fired_at(two_countries(flat(), twn=with_month(flat(), 17, 300)), 40)
    assert "share_drop" in fired and "dollar_shock" not in fired


def test_weight_rules_skip_pairs_without_enough_air_and_vessel():
    kg = with_month([1.0] * N, 17, 0.1)
    p = two_countries(flat(), weights={("854231", "MALAYSIA"): kg}, modal_share=0.5)
    assert not {"weight_shock", "price_jump"} & fired_at(p, 30)


def test_a_country_under_the_minimum_share_is_not_watched():
    p = two_countries(with_month(flat(), 17, 0), twn=flat(5000))
    assert fired_at(p, 30) == set()


# ---------- Agreement ----------

def test_two_rules_of_the_same_kind_count_as_one_kind():
    # a collapse fires dollar_shock and dollar_decline (both "dollars") and share_drop
    p = two_countries(with_month(flat(), 17, 20), weights={("854231", "MALAYSIA"): [1.0] * N})
    sig = backtest.signals(p, S["min_share_pct"], 80)
    f = backtest.fired(sig, 50)
    at = (sig["month"] == "2021-06") & (sig["country_name"] == "MALAYSIA")
    kinds = {backtest.KINDS[r] for r in f if f.loc[at, r].any()}
    for n in (1, 2, 3):
        warned = bool(backtest.agreement(sig, f, n, 2)[at].iloc[0])
        assert warned == (len(kinds) >= n)


def test_agreement_counts_kinds_from_the_2_months_before():
    # weight fires in month 0, dollars in month 2, nothing else: two kinds within 3 months
    months = ["2021-04", "2021-05", "2021-06", "2021-07"]
    sig = pd.DataFrame({"hs6": "854231", "country_name": "MALAYSIA", "month": months})
    f = pd.DataFrame(False, index=sig.index, columns=list(backtest.KINDS))
    f.loc[0, "weight_shock"] = True
    f.loc[2, "dollar_shock"] = True
    assert backtest.agreement(sig, f, 2, 2).tolist() == [False, False, True, False]
    assert backtest.agreement(sig, f, 2, 1).tolist() == [False, False, False, False]
    assert backtest.agreement(sig, f, 1, 2).tolist() == [True, False, True, False]


# ---------- Scoring ----------

def test_a_drop_in_the_start_month_is_caught_with_lag_zero():
    singles, _, results, _ = run(two_countries(with_month(flat(), 17, 20)))
    r = results[(results["setting"] == "dollar_shock") & (results["x_pct"] == 50)].iloc[0]
    assert (r["warned"], r["first_warning"], r["lag_months"]) == (True, "2021-06", 0)
    assert row(singles, "dollar_shock", 50)["caught"] == 1


def test_the_threshold_decides_whether_a_moderate_drop_is_caught():
    singles, _, _, _ = run(two_countries(with_month(flat(), 17, 60)))   # 40% below
    caught = {x: row(singles, "dollar_shock", x)["caught"] for x in (30, 50, 70)}
    assert caught == {30: 1, 50: 0, 70: 0}


def test_warnings_outside_the_catch_window_do_not_count():
    for i in (16, 21):   # the month before the start; 4 months after
        singles, _, _, _ = run(two_countries(with_month(flat(), i, 20)))
        assert row(singles, "dollar_shock", 50)["caught"] == 0


def test_a_warning_on_a_control_event_is_a_false_alarm_not_a_catch():
    singles, _, _, _ = run(two_countries(with_month(flat(), 17, 20)), events(control=True))
    r = row(singles, "dollar_shock", 50)
    assert (r["caught"], r["events"], r["false_alarms"], r["controls"]) == (0, 0, 1, 1)


def test_an_event_is_caught_if_any_of_its_products_is():
    hit = with_month(flat(), 17, 10)
    p = pm({("854231", "MALAYSIA"): flat(), ("854233", "MALAYSIA"): hit,
            ("854231", "TAIWAN"): flat(), ("854233", "TAIWAN"): flat()})
    singles, _, results, _ = run(p, events(products=("854231", "854233")))
    assert row(singles, "dollar_shock", 50)["caught"] == 1
    r = results[(results["setting"] == "dollar_shock") & (results["x_pct"] == 50)]
    assert r["warned"].tolist() == [False, True]


def test_alerts_a_month_count_months_with_no_warnings():
    sig = pd.DataFrame({"month": ["2021-01", "2021-01", "2021-03", "2021-05"]})
    warn = pd.Series([True, True, True, True])
    assert backtest.alerts_per_month(sig, warn, "2021-01", "2021-04") == round(3 / 4, 1)


def test_import_change_explains_a_miss():
    _, _, results, _ = run(two_countries(flat()))
    assert results.iloc[0]["imports_change_pct"] == 0.0 and not results["warned"].any()


# ---------- The real config ----------

def test_the_real_events_file_is_complete():
    ev = backtest.load_events()
    assert len(ev["events"]) == 8 and sum(bool(e.get("control")) for e in ev["events"]) == 1
    for e in ev["events"]:
        assert e["sources"] and e["products"] and e["expectation"]
        assert e["start"] >= ev["settings"]["first_possible_month"]
    assert set(ev["rules"]) == set(backtest.KINDS)


def test_the_backtest_does_not_change_the_live_settings():
    before = dict(S)
    run(two_countries(with_month(flat(), 17, 20)))
    assert S == before
