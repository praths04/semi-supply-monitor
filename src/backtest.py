"""
Backtest candidate warning rules on real past disruptions (kpis/backtest_events.yaml).

Events, rules, thresholds and agreement levels were all written down and approved before
this was run. For each rule, each threshold X and each agreement level N it asks:
  1. Caught?   A warning on the event's product x country in the start month or the
               3 months after it, and how many months after the start (the lag).
  2. Control   For an event where nothing serious happened, a warning is a false alarm.
  3. Load      How many warnings a month the planning team would get.

The rules DETECT, they don't predict. Nothing here changes the live settings.

Outputs:
    docs/backtest.md                    the readable result (generated; do not edit by hand)
    data/kpis/backtest_results.parquet  one row per setting x event x product

Usage:
    python src/backtest.py
"""

import numpy as np
import pandas as pd
import yaml

import kpis
from config import PROJECT_ROOT

EVENTS_FILE = PROJECT_ROOT / "kpis" / "backtest_events.yaml"
REPORT = PROJECT_ROOT / "docs" / "backtest.md"

KINDS = {"dollar_decline": "dollars", "dollar_shock": "dollars", "weight_decline": "weight",
         "weight_shock": "weight", "price_jump": "price", "share_drop": "share", "surge": "surge"}
NEEDS_X = ["dollar_shock", "weight_shock", "price_jump", "share_drop", "surge"]


def load_events() -> dict:
    return yaml.safe_load(EVENTS_FILE.read_text())


def month_shift(month: str, n: int) -> str:
    return str(pd.Period(month, "M") + n)


# ---------- Inputs: one row per product x country x month ----------

def pair_months(trade: pd.DataFrame) -> pd.DataFrame:
    """Imports, country rows, origin "all": dollars, air + vessel dollars, air + vessel kg."""
    t = trade[(trade["flow"] == "imports") & (trade["origin"] == "all")
              & (trade["row_type"] == "country")].copy()
    t["modal_value"] = t["air_value_usd"].fillna(0) + t["vessel_value_usd"].fillna(0)
    t["weight"] = t["air_weight_kg"].fillna(0) + t["vessel_weight_kg"].fillna(0)
    return (t.groupby(["hs6", "product", "country_name", "month"], as_index=False)
            .agg(value=("total_value_usd", "sum"), modal_value=("modal_value", "sum"),
                 weight=("weight", "sum")))


def _prior(s: pd.Series, how: str) -> pd.Series:
    """The previous 12 months (not this one). NaN unless all 12 are there."""
    r = s.shift(1).rolling(12, min_periods=12)
    return r.sum() if how == "sum" else r.mean()


def _three_down(s: pd.Series) -> pd.Series:
    down = s < s.shift(12)              # False where either side is missing
    return down & down.shift(1, fill_value=False) & down.shift(2, fill_value=False)


def signals(pm: pd.DataFrame, min_share: float, min_coverage: float) -> pd.DataFrame:
    """Every rule's ingredients per product x country x month. A month is watched when the
    country had at least min_share of the product over the previous 12 months."""
    months = pd.period_range(pm["month"].min(), pm["month"].max(), freq="M").astype(str)
    totals = pm.groupby(["hs6", "month"])["value"].sum()
    out = []
    for (hs6, country), g in pm.groupby(["hs6", "country_name"]):
        g = g.set_index("month").reindex(months)
        total = totals.loc[hs6].reindex(months)
        v, w, mv = g["value"], g["weight"], g["modal_value"]
        present = v.notna()
        prior_v, prior_total = _prior(v.fillna(0), "sum"), _prior(total, "sum")
        share_before = 100 * prior_v / prior_total.where(prior_total > 0)
        coverage = 100 * _prior(mv.fillna(0), "sum") / prior_v.where(prior_v > 0)
        w_pos = w.where(w > 0)
        prior_w = _prior(w.fillna(0), "sum")
        f = pd.DataFrame({
            "hs6": hs6, "product": g["product"].ffill().bfill(), "country_name": country,
            "month": months, "value": v, "weight": w,
            "watched": present & (share_before >= min_share),
            "weight_ok": coverage >= min_coverage,
            "share_before_pct": share_before,
            "avg_value": _prior(v, "mean"), "avg_weight": _prior(w, "mean"),
            "price": v / w_pos, "avg_price": prior_v / prior_w.where(prior_w > 0),
            "share": v / total.where(total > 0), "avg_share": prior_v / prior_total.where(prior_total > 0),
            "dollar_decline": _three_down(v), "weight_decline": _three_down(w),
        }, index=months)
        out.append(f.reset_index(drop=True))
    return pd.concat(out, ignore_index=True)


def fired(sig: pd.DataFrame, x: float) -> pd.DataFrame:
    """True/False per rule per row, at threshold x (%). Only watched rows can fire;
    weight-based rules also need enough weight coverage."""
    k = x / 100
    f = pd.DataFrame({
        "dollar_decline": sig["dollar_decline"],
        "dollar_shock": (sig["avg_value"] > 0) & (sig["value"] < sig["avg_value"] * (1 - k)),
        "weight_decline": sig["weight_decline"] & sig["weight_ok"],
        "weight_shock": sig["weight_ok"] & (sig["avg_weight"] > 0) & (sig["weight"] < sig["avg_weight"] * (1 - k)),
        "price_jump": sig["weight_ok"] & (sig["price"] > sig["avg_price"] * (1 + k)),
        "share_drop": (sig["avg_share"] > 0) & (sig["share"] < sig["avg_share"] * (1 - k)),
        "surge": (sig["avg_value"] > 0) & (sig["value"] > sig["avg_value"] * (1 + k)),
    }).fillna(False).astype(bool)
    return f.mul(sig["watched"].fillna(False).astype(bool), axis=0)


def agreement(sig: pd.DataFrame, f: pd.DataFrame, n: int, lookback: int) -> pd.Series:
    """A warning in month m when some rule fires in m and at least n different kinds of
    signal fired on that product x country in m or the `lookback` months before."""
    kinds = pd.DataFrame({kind: f[[r for r in f if KINDS[r] == kind]].any(axis=1)
                          for kind in dict.fromkeys(KINDS.values())})
    keys = [sig["hs6"], sig["country_name"]]
    recent = kinds.groupby(keys).transform(
        lambda s: s.astype(int).rolling(lookback + 1, min_periods=1).max())
    return (kinds.any(axis=1)) & (recent.sum(axis=1) >= n)


# ---------- Scoring ----------

def score(sig: pd.DataFrame, warn: pd.Series, monthly_value: pd.DataFrame, events: dict) -> pd.DataFrame:
    """One row per event x product: watched, caught (or false alarm), lag."""
    window = events["settings"]["catch_window_months"]
    w = sig.loc[warn, ["hs6", "country_name", "month"]]
    idx = sig.set_index(["hs6", "country_name", "month"])
    rows = []
    for e in events["events"]:
        catch = [month_shift(e["start"], i) for i in range(window + 1)]
        for hs6 in e["products"]:
            key = (hs6, e["country"], e["start"])
            watched = bool(idx["watched"].get(key, False)) if key in idx.index else False
            share = idx["share_before_pct"].get(key) if key in idx.index else None
            hits = w[(w["hs6"] == hs6) & (w["country_name"] == e["country"]) & w["month"].isin(catch)]
            first = hits["month"].min() if len(hits) else None
            rows.append({"event": e["id"], "event_name": e["name"], "control": bool(e.get("control")),
                         "hs6": hs6, "country": e["country"], "start": e["start"],
                         "share_before_pct": None if share is None or pd.isna(share) else round(float(share), 2),
                         "watched": watched, "warned": first is not None, "first_warning": first,
                         "lag_months": (pd.Period(first, "M") - pd.Period(e["start"], "M")).n
                                       if first else None,
                         "imports_change_pct": import_change_pct(monthly_value, hs6, e["country"],
                                                                 e["start"], window)})
    return pd.DataFrame(rows)


def import_change_pct(pm: pd.DataFrame, hs6: str, country: str, start: str, window: int):
    """Average monthly dollars in the catch window vs the 12 months before the start, in %."""
    s = pm[(pm["hs6"] == hs6) & (pm["country_name"] == country)].set_index("month")["value"]
    during = [s.get(month_shift(start, i)) for i in range(window + 1)]
    before = [s.get(month_shift(start, -i)) for i in range(1, 13)]
    during, before = [v for v in during if v is not None], [v for v in before if v is not None]
    if not during or not before or sum(before) == 0:
        return None
    return round(100 * (sum(during) / len(during)) / (sum(before) / len(before)) - 100, 1)


def alerts_per_month(sig: pd.DataFrame, warn: pd.Series, first: str, last: str) -> float:
    """Warnings (product x country x month) per month, every month counted."""
    n = (pd.Period(last, "M") - pd.Period(first, "M")).n + 1
    in_range = (sig["month"] >= first) & (sig["month"] <= last)
    return round(float((warn & in_range).sum()) / n, 1)


def summarize(scored: pd.DataFrame) -> dict:
    per_event = scored.groupby(["event", "control"], sort=False)["warned"].any().reset_index()
    real, ctrl = per_event[~per_event["control"]], per_event[per_event["control"]]
    return {"caught": int(real["warned"].sum()), "events": len(real),
            "which": ", ".join(real.loc[real["warned"], "event"]) or "none",
            "false_alarms": int(ctrl["warned"].sum()), "controls": len(ctrl)}


def run(pm: pd.DataFrame, settings: dict, events: dict):
    es = events["settings"]
    first, last = es["first_possible_month"], pm["month"].max()
    sig = signals(pm, settings["min_share_pct"], es["min_weight_coverage_pct"])
    results, singles, together = [], [], []

    def record(table, label, x, warn, **extra):
        scored = score(sig, warn, pm, events)
        scored.insert(0, "x_pct", x)
        scored.insert(0, "setting", label)
        results.append(scored)
        table.append({"setting": label, "x_pct": x, **extra, **summarize(scored),
                      "alerts_per_month": alerts_per_month(sig, warn, first, last)})

    for x in es["thresholds_pct"]:
        f = fired(sig, x)
        for rule in f:
            if rule in NEEDS_X or x == es["thresholds_pct"][0]:
                record(singles, rule, x if rule in NEEDS_X else None, f[rule], kind=KINDS[rule])
        if x == settings["rule_b_drop_pct"]:
            record(singles, "today (A or B)", x, f["dollar_decline"] | f["dollar_shock"], kind="dollars")
        for n in es["agreement_levels"]:
            record(together, f"at least {n} kinds", x,
                   agreement(sig, f, n, es["agreement_lookback_months"]), n=n)
    return pd.DataFrame(singles), pd.DataFrame(together), pd.concat(results, ignore_index=True), last


# ---------- Report ----------

def _pct(v):
    return "-" if v is None or pd.isna(v) else f"{v:+.1f}%"


def report(singles, together, results, events, settings, last) -> str:
    es = events["settings"]
    n_real = sum(not e.get("control") for e in events["events"])
    n_ctrl = len(events["events"]) - n_real
    lines = [
        "# Backtest of the warning rules", "",
        "Generated by `python src/backtest.py`. Events, rules, thresholds and agreement levels: "
        "kpis/backtest_events.yaml, all approved before this was run.", "",
        f"- **Caught**: a warning on the event's product x country in the start month or the "
        f"{es['catch_window_months']} months after it ({n_real} real events).",
        f"- **False alarm**: a warning in that window on a control event, where nothing serious "
        f"happened ({n_ctrl} control).",
        f"- **Alerts a month**: product x country warnings per month, {es['first_possible_month']} "
        f"to {last}, every month counted (including months with none).",
        f"- Only countries with at least {settings['min_share_pct']}% of a product's imports over "
        f"the previous 12 months are watched. Weight rules skip a pair where air + vessel carry "
        f"under {es['min_weight_coverage_pct']}% of its value.",
        "- The rules detect, they don't predict: Census publishes a month about 2 months later.", "",
        "## Each rule on its own", "",
        "| Rule | Kind | X | Events caught | Which | False alarms | Alerts a month |",
        "|---|---|---|---|---|---|---|"]
    for r in singles.itertuples():
        x = "-" if r.x_pct is None or pd.isna(r.x_pct) else f"{int(r.x_pct)}%"
        lines.append(f"| {r.setting} | {r.kind} | {x} | {r.caught} of {r.events} | {r.which} | "
                     f"{r.false_alarms} of {r.controls} | {r.alerts_per_month} |")
    lines += ["", "\"today (A or B)\" is the live setting in kpis/kpis.yaml: Rule A or Rule B at "
              f"{settings['rule_b_drop_pct']}%.", ""]
    lines += ["X is the threshold: how far below (or, for price_jump and surge, above) its "
              "12-month level a month must be. dollar_decline and weight_decline have no X.", "",
              "## Rules together: at least N kinds of signal must agree", "",
              "Kinds: dollars (dollar_decline or dollar_shock), weight (weight_decline or "
              "weight_shock), price, share, surge. A warning needs a rule firing this month and "
              f"at least N different kinds firing on that product x country this month or the "
              f"{es['agreement_lookback_months']} months before. X applies to every rule that has one.", "",
              "| N | X | Events caught | Which | False alarms | Alerts a month |", "|---|---|---|---|---|---|"]
    for r in together.itertuples():
        lines.append(f"| {r.n} | {int(r.x_pct)}% | {r.caught} of {r.events} | {r.which} | "
                     f"{r.false_alarms} of {r.controls} | {r.alerts_per_month} |")
    mid = es["thresholds_pct"][len(es["thresholds_pct"]) // 2]
    lines += ["", f"## Each event: which rules fired (X = {mid}%)", "",
              "First warning month in the catch window; \"-\" = none.", "",
              "| Event | Product | Country | Start | Share before | Watched | Dollars vs 12 months before | "
              + " | ".join(KINDS) + " |", "|---" * (7 + len(KINDS)) + "|"]
    at = results[(results["x_pct"].isna()) | (results["x_pct"] == mid)]
    base = at[at["setting"] == "dollar_decline"]
    for b in base.itertuples():
        cells = []
        for rule in KINDS:
            r = at[(at["setting"] == rule) & (at["event"] == b.event) & (at["hs6"] == b.hs6)].iloc[0]
            cells.append(r["first_warning"] if isinstance(r["first_warning"], str) else "-")
        name = b.event_name
        share = "-" if b.share_before_pct is None or pd.isna(b.share_before_pct) else f"{b.share_before_pct}%"
        lines.append(f"| {name} | {b.hs6} | {b.country} | {b.start} | {share} | "
                     f"{'yes' if b.watched else 'no'} | {_pct(b.imports_change_pct)} | " + " | ".join(cells) + " |")
    lines += ["", "## Limits", "",
              f"- {n_real} real events and {n_ctrl} control is a small sample: this shows how the "
              "rules behave on known cases, not a measured hit rate.",
              "- Values are in dollars; during shortages prices rise, which can hide a drop in volume.",
              "- Weight is air + vessel only (no truck, rail or pipeline), and a kilo of chips can "
              "be a few expensive ones or many cheap ones.",
              "- U.S. imports by country of origin only: a disruption absorbed by inventory or "
              "rerouting, or felt by other countries, may not show here.",
              f"- Countries under {settings['min_share_pct']}% of a product's imports are not watched.",
              "- A surge can be stockpiling, but also a demand boom.", ""]
    return "\n".join(lines)


def main() -> None:
    path = kpis.JOINED_DIR / "trade_capacity.parquet"
    if not path.exists():
        raise SystemExit("Build the trade join first: python src/join.py")
    settings, events = kpis.load_kpis()["settings"], load_events()
    pm = pair_months(pd.read_parquet(path))
    singles, together, results, last = run(pm, settings, events)
    kpis.KPI_DIR.mkdir(parents=True, exist_ok=True)
    results.to_parquet(kpis.KPI_DIR / "backtest_results.parquet", index=False)
    text = report(singles, together, results, events, settings, last)
    REPORT.write_text(text)
    print(text)
    print("Wrote docs/backtest.md and data/kpis/backtest_results.parquet")


if __name__ == "__main__":
    main()
