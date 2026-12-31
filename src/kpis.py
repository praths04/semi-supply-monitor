"""
Compute the KPIs defined in kpis/kpis.yaml from the clean and joined tables.

Outputs (in data/kpis/):
    kpi_values.parquet       one tidy table: kpi | product | entity | period | value | unit | as_of
    country_shares.parquet   every country's share of each product's imports (12 months)
    warnings.parquet         every early warning: product | country | month | kinds agreeing | why
    kpi_summary.md           the latest values, readable

Usage:
    python src/kpis.py
"""

import sys

import pandas as pd
import yaml

from config import CLEAN_DIR, PROJECT_ROOT

KPI_FILE = PROJECT_ROOT / "kpis" / "kpis.yaml"
JOINED_DIR = PROJECT_ROOT / "data" / "joined"
KPI_DIR = PROJECT_ROOT / "data" / "kpis"


def load_kpis() -> dict:
    return yaml.safe_load(KPI_FILE.read_text())


def months_back(month: str, n: int) -> str:
    return str(pd.Period(month, "M") - n)


def row(kpi, product, product_name, entity, period, value, unit, as_of, detail="", label=""):
    """One KPI value. `value` is always a number; `label` holds a category (a risk tier)."""
    return {"kpi": kpi, "product": product, "product_name": product_name, "entity": entity,
            "period": period, "value": float(value), "label": label, "unit": unit,
            "as_of": as_of, "detail": detail}


# ---------- Trade: one value per product x country x month ----------

def monthly_trade(trade: pd.DataFrame) -> pd.DataFrame:
    """Country rows, origin "all" only (exports also come as U.S.-made + re-exported, and
    all = both), added up per flow x product x country x month."""
    t = trade[(trade["origin"] == "all") & (trade["row_type"] == "country")]
    return (t.groupby(["flow", "hs6", "product", "country_name", "month"], as_index=False)
            ["total_value_usd"].sum())


def window_months(months: list[str], end: str, n: int) -> list[str]:
    wanted = {months_back(end, i) for i in range(n)}
    return [m for m in months if m in wanted]


def country_shares(monthly: pd.DataFrame, window: int) -> pd.DataFrame:
    """Each country's share of a product's imports over the `window` months ending each
    month (only months with a full window of data)."""
    imports = monthly[monthly["flow"] == "imports"]
    months = sorted(imports["month"].unique())
    out = []
    for end in months:
        span = window_months(months, end, window)
        if len(span) < window:
            continue
        part = imports[imports["month"].isin(span)]
        by_country = part.groupby(["hs6", "product", "country_name"], as_index=False)["total_value_usd"].sum()
        totals = by_country.groupby("hs6")["total_value_usd"].transform("sum")
        by_country["share_pct"] = 100 * by_country["total_value_usd"] / totals.where(totals > 0)
        by_country["period"] = end
        out.append(by_country.rename(columns={"total_value_usd": "imports_12m_usd"}))
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame(
        columns=["hs6", "product", "country_name", "imports_12m_usd", "share_pct", "period"])


def concentration(shares: pd.DataFrame, as_of: str) -> list[dict]:
    rows = []
    for (hs6, period), g in shares.dropna(subset=["share_pct"]).groupby(["hs6", "period"]):
        top = g.sort_values("share_pct", ascending=False).iloc[0]
        second = g.sort_values("share_pct", ascending=False).iloc[1] if len(g) > 1 else None
        detail = (f"next: {second['country_name']} {second['share_pct']:.1f}%"
                  if second is not None else "")
        rows.append(row("import_concentration", hs6, top["product"], top["country_name"], period,
                        round(top["share_pct"], 2), "% of U.S. imports", as_of, detail))
    return rows


def dependence(monthly: pd.DataFrame, window: int, as_of: str) -> list[dict]:
    months = sorted(monthly["month"].unique())
    rows = []
    for end in months:
        span = window_months(months, end, window)
        if len(span) < window:
            continue
        part = monthly[monthly["month"].isin(span)]
        flows = part.groupby(["hs6", "product", "flow"])["total_value_usd"].sum().unstack("flow").fillna(0)
        for (hs6, product), r in flows.iterrows():
            imp, exp = r.get("imports", 0), r.get("exports", 0)
            if imp + exp > 0:
                rows.append(row("import_dependence", hs6, product, "U.S.", end,
                                round(100 * imp / (imp + exp), 2), "%", as_of,
                                f"imports ${imp / 1e9:.2f}B, exports ${exp / 1e9:.2f}B"))
    return rows


# ---------- Early warnings ----------
# Seven rules, grouped into five kinds of signal. A warning needs at least
# `warning_kinds_needed` kinds to agree (this month or the `warning_lookback_months` before).
# Chosen from the backtest (docs/backtest.md, decision log Dec 30, 2026).

KINDS = {"dollar_decline": "dollars", "dollar_shock": "dollars", "weight_decline": "weight",
         "weight_shock": "weight", "price_jump": "price", "share_drop": "share", "surge": "surge"}


def pair_months(trade: pd.DataFrame) -> pd.DataFrame:
    """Imports, country rows, origin "all", per product x country x month: dollars,
    air + vessel dollars, air + vessel kg (missing weight columns count as 0)."""
    t = trade[(trade["flow"] == "imports") & (trade["origin"] == "all")
              & (trade["row_type"] == "country")].copy()
    col = lambda c: t[c].fillna(0) if c in t else 0
    t["modal_value"] = col("air_value_usd") + col("vessel_value_usd")
    t["weight"] = col("air_weight_kg") + col("vessel_weight_kg")
    return (t.groupby(["hs6", "product", "country_name", "month"], as_index=False)
            .agg(value=("total_value_usd", "sum"), modal_value=("modal_value", "sum"),
                 weight=("weight", "sum")))


def _prior(s: pd.Series, how: str) -> pd.Series:
    """The previous 12 months (not this one). NaN unless all 12 are there."""
    r = s.shift(1).rolling(12, min_periods=12)
    return r.sum() if how == "sum" else r.mean()


def _declines(s: pd.Series, n: int) -> pd.Series:
    down = s < s.shift(12)              # False where either side is missing
    out = down.copy()
    for i in range(1, n):
        out &= down.shift(i, fill_value=False)
    return out


def signals(pm: pd.DataFrame, s: dict) -> pd.DataFrame:
    """Every rule's ingredients per product x country x month. A month is watched when the
    country had at least min_share_pct of the product over the previous 12 months."""
    months = pd.period_range(pm["month"].min(), pm["month"].max(), freq="M").astype(str)
    totals = pm.groupby(["hs6", "month"])["value"].sum()
    out = []
    for (hs6, country), g in pm.groupby(["hs6", "country_name"]):
        g = g.set_index("month").reindex(months)
        total = totals.loc[hs6].reindex(months)
        v, w, mv = g["value"], g["weight"], g["modal_value"]
        prior_v, prior_total, prior_w = (_prior(v.fillna(0), "sum"), _prior(total, "sum"),
                                         _prior(w.fillna(0), "sum"))
        share_before = 100 * prior_v / prior_total.where(prior_total > 0)
        coverage = 100 * _prior(mv.fillna(0), "sum") / prior_v.where(prior_v > 0)
        out.append(pd.DataFrame({
            "hs6": hs6, "product": g["product"].ffill().bfill(), "country_name": country,
            "month": months, "value": v, "weight": w,
            "watched": v.notna() & (share_before >= s["min_share_pct"]),
            "weight_ok": coverage >= s["min_weight_coverage_pct"],
            "share_before_pct": share_before,
            "avg_value": _prior(v, "mean"), "avg_weight": _prior(w, "mean"),
            "price": v / w.where(w > 0), "avg_price": prior_v / prior_w.where(prior_w > 0),
            "share": v / total.where(total > 0), "avg_share": prior_v / prior_total.where(prior_total > 0),
            "dollar_decline": _declines(v, s["decline_months"]),
            "weight_decline": _declines(w, s["decline_months"]),
        }, index=months).reset_index(drop=True))
    return pd.concat(out, ignore_index=True)


def fired(sig: pd.DataFrame, x: float) -> pd.DataFrame:
    """True/False per rule per row, at threshold x (%). Only watched rows can fire; the
    weight-based rules (weight and price) also need enough air + vessel coverage."""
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


def kinds_fired(sig: pd.DataFrame, f: pd.DataFrame, lookback: int):
    """Per row: which kinds fired this month, and which fired this month or `lookback` before."""
    now = pd.DataFrame({kind: f[[r for r in f if KINDS[r] == kind]].any(axis=1)
                        for kind in dict.fromkeys(KINDS.values())})
    recent = now.groupby([sig["hs6"], sig["country_name"]]).transform(
        lambda c: c.astype(int).rolling(lookback + 1, min_periods=1).max()).astype(bool)
    return now, recent


def agreement(sig: pd.DataFrame, f: pd.DataFrame, n: int, lookback: int) -> pd.Series:
    """A warning when some rule fires this month and at least n different kinds fired on that
    product x country this month or the `lookback` months before."""
    now, recent = kinds_fired(sig, f, lookback)
    return now.any(axis=1) & (recent.sum(axis=1) >= n)


def _why(r, rules: pd.Series, kind: str, fired_now: bool, s: dict) -> str:
    """The numbers behind one kind, naming the rule that fired."""
    if not fired_now:
        return f"{kind}: earlier"
    pct = lambda a, b: f"{100 * (a / b - 1):+.0f}%"
    n = s["decline_months"]
    parts = []
    if rules["dollar_shock"] or rules["surge"]:
        parts.append(f"${r.value / 1e6:.1f}M vs ${r.avg_value / 1e6:.1f}M avg ({pct(r.value, r.avg_value)})")
    if kind == "dollars" and rules["dollar_decline"]:
        parts.append(f"below a year earlier {n} months in a row")
    if kind == "weight":
        if rules["weight_shock"]:
            parts = [f"{r.weight / 1e3:,.1f}t vs {r.avg_weight / 1e3:,.1f}t avg ({pct(r.weight, r.avg_weight)})"]
        if rules["weight_decline"]:
            parts.append(f"kilos below a year earlier {n} months in a row")
    if kind == "price":
        parts = [f"${r.price:,.0f}/kg vs ${r.avg_price:,.0f}/kg ({pct(r.price, r.avg_price)})"]
    if kind == "share":
        parts = [f"{100 * r.share:.1f}% vs {100 * r.avg_share:.1f}% ({pct(r.share, r.avg_share)})"]
    return f"{kind}: " + ", ".join(parts)


WARNING_COLUMNS = ["hs6", "product", "country_name", "month", "kinds", "n_kinds", "share_pct", "detail"]


def warnings(pm: pd.DataFrame, s: dict) -> pd.DataFrame:
    """One row per product x country x month with a warning: which kinds agreed, and the
    numbers behind each (vs its 12-month level). "earlier" = fired in the 2 months before."""
    sig = signals(pm, s)
    f = fired(sig, s["warning_threshold_pct"])
    now, recent = kinds_fired(sig, f, s["warning_lookback_months"])
    warn = now.any(axis=1) & (recent.sum(axis=1) >= s["warning_kinds_needed"])
    out = []
    for i in sig.index[warn]:
        r = sig.loc[i]
        kinds = [k for k in recent.columns if recent.at[i, k]]
        out.append({"hs6": r.hs6, "product": r["product"], "country_name": r.country_name,
                    "month": r.month, "kinds": ", ".join(kinds), "n_kinds": len(kinds),
                    "share_pct": round(float(r.share_before_pct), 2),
                    "detail": "; ".join(_why(r, f.loc[i], k, bool(now.at[i, k]), s) for k in kinds)})
    return pd.DataFrame(out, columns=WARNING_COLUMNS)


def tier(share_pct: float, warned: bool, s: dict) -> str:
    if share_pct >= s["high_share_pct"] and warned:
        return "High"
    if share_pct >= s["high_share_pct"] or (warned and share_pct >= s["medium_warning_share_pct"]):
        return "Medium"
    return "Low"


def chokepoints(shares: pd.DataFrame, warned: pd.DataFrame, s: dict, as_of: str) -> list[dict]:
    """Per product x country x month. The share is the one the warnings use: the 12 months
    BEFORE the month, so a sudden collapse can't lower a country's own risk tier."""
    active = set(zip(warned["hs6"], warned["country_name"], warned["month"]))
    before = shares.copy()
    before["period"] = [months_back(p, -1) for p in before["period"]]     # applies to the next month
    months = set(shares["period"])
    rows = []
    for r in before[(before["share_pct"] >= s["min_share_pct"]) & before["period"].isin(months)].itertuples():
        w = (r.hs6, r.country_name, r.period) in active
        rows.append(row("chokepoint_risk", r.hs6, r.product, r.country_name, r.period,
                        round(r.share_pct, 2), "% share in the previous 12 months (label: tier)", as_of,
                        "active warning" if w else "", label=tier(r.share_pct, w, s)))
    return rows


# ---------- Fed and SEC ----------

def utilization(fed: pd.DataFrame) -> list[dict]:
    u = fed[fed["metric"] == "utilization_pct"].set_index("month")["value"].sort_index()
    as_of = u.index.max()
    rows = []
    for month, v in u.items():
        rows.append(row("capacity_utilization", "3344", "semiconductors and components", "U.S.",
                        month, round(v, 2), "% of capacity", as_of))
        last_year = u.get(months_back(month, 12))
        if last_year is not None:
            rows.append(row("capacity_utilization_change", "3344", "semiconductors and components",
                            "U.S.", month, round(v - last_year, 2), "points vs a year ago", as_of))
    return rows


def days_of_inventory(companies: pd.DataFrame, days: int) -> list[dict]:
    c = companies.dropna(subset=["inventory", "cogs"])
    c = c[c["cogs"] > 0]
    as_of = c["calendar_quarter"].max()
    return [row("days_of_inventory", r.hs6, r.role, r.ticker, r.calendar_quarter,
                round(r.inventory / r.cogs * days, 1), "days", as_of,
                f"inventory ${r.inventory / 1e9:.2f}B, cost of goods ${r.cogs / 1e9:.2f}B")
            for r in c.itertuples()]


# ---------- All together ----------

def compute(trade: pd.DataFrame, fed: pd.DataFrame, companies: pd.DataFrame, cfg: dict):
    s = cfg["settings"]
    monthly = monthly_trade(trade)
    as_of = monthly["month"].max()
    shares = country_shares(monthly, s["window_months"])
    warned = warnings(pair_months(trade), s)
    rows = (concentration(shares, as_of) + dependence(monthly, s["window_months"], as_of)
            + chokepoints(shares, warned, s, as_of) + utilization(fed)
            + days_of_inventory(companies, s["days_per_quarter"]))
    values = pd.DataFrame(rows)
    counts = warned.groupby("month").size()
    values = pd.concat([values, pd.DataFrame([
        row("early_warnings", "all", "all products", "all countries", m, int(n), "warnings", as_of)
        for m, n in counts.items()])], ignore_index=True)
    return values, shares, warned


def summary(values: pd.DataFrame, warned: pd.DataFrame) -> str:
    def latest(kpi):
        v = values[values["kpi"] == kpi]
        return v[v["period"] == v["period"].max()]
    lines = ["# KPI summary (latest values)", "",
             "Generated by `python src/kpis.py`. Definitions: kpis/kpis.yaml.", ""]
    c = latest("import_concentration")
    if len(c):
        lines += [f"## Import concentration, 12 months to {c['period'].iloc[0]}", "",
                  "| Product | Top supplier | Share | Next |", "|---|---|---|---|"]
        lines += [f"| {r.product_name} | {r.entity} | {r.value:.1f}% | {r.detail} |"
                  for r in c.sort_values("value", ascending=False).itertuples()]
        lines.append("")
    d = latest("import_dependence")
    if len(d):
        lines += [f"## Import dependence, 12 months to {d['period'].iloc[0]}", "",
                  "| Product | Imports / (imports + exports) | |", "|---|---|---|"]
        lines += [f"| {r.product_name} | {r.value:.1f}% | {r.detail} |"
                  for r in d.sort_values("value", ascending=False).itertuples()]
        lines.append("")
    u, uc = latest("capacity_utilization"), latest("capacity_utilization_change")
    if len(u):
        change = f", {uc['value'].iloc[0]:+.1f} points vs a year ago" if len(uc) else ""
        lines += [f"## Capacity utilization, {u['period'].iloc[0]}", "",
                  f"{u['value'].iloc[0]:.1f}% of U.S. chip-industry capacity{change}.", ""]
    dio = values[values["kpi"] == "days_of_inventory"]
    if len(dio):
        # Companies file on different calendars: each one's own latest quarter
        latest_each = dio.sort_values("period").groupby("entity").tail(1)
        lines += ["## Days of inventory (each company's latest quarter, and a year earlier)", "",
                  "| Company | Role | Quarter | Days | A year earlier |", "|---|---|---|---|---|"]
        for r in latest_each.sort_values("value", ascending=False).itertuples():
            prev = str(pd.Period(r.period, "Q") - 4)
            before = dio[(dio["entity"] == r.entity) & (dio["period"] == prev)]["value"]
            lines.append(f"| {r.entity} | {r.product_name} | {r.period} | {r.value:.0f} | "
                         + (f"{before.iloc[0]:.0f} |" if len(before) else "- |"))
        lines.append("")
    risk = latest("chokepoint_risk")
    if len(risk):
        lines += [f"## Chokepoint risk, {risk['period'].iloc[0]}", "",
                  "| Product | Country | Tier | Why |", "|---|---|---|---|"]
        order = {"High": 0, "Medium": 1, "Low": 2}
        for r in sorted(risk.itertuples(), key=lambda r: (order[r.label], -r.value)):
            if r.label != "Low":
                why = f"share {r.value:.1f}%" + (f"; {r.detail}" if r.detail else "")
                lines.append(f"| {r.product_name} | {r.entity} | {r.label} | {why} |")
        low = int((risk["label"] == "Low").sum())
        lines += ["", f"{low} other product-country pairs (at least 5% share) are Low.", ""]
    if len(warned):
        last = warned["month"].max()
        recent = warned[warned["month"] == last]
        lines += [f"## Early warnings in {last}", "",
                  "A warning needs at least 3 kinds of signal to agree (this month or the 2 before); "
                  "each is compared with its 12-month level.", "",
                  "| Product | Country | Kinds agreeing | Share | Why |", "|---|---|---|---|---|"]
        lines += [f"| {r.product} | {r.country_name} | {r.kinds} | {r.share_pct:.1f}% | {r.detail} |"
                  for r in recent.itertuples()]
        lines.append("")
    lines += ["Trade values are in dollars: when prices jump, shares and trends partly reflect "
              "price, not volume.", ""]
    return "\n".join(lines)


def main() -> None:
    needed = {"trade_capacity": JOINED_DIR, "company_market": JOINED_DIR, "fed_capacity": CLEAN_DIR}
    missing = [n for n, d in needed.items() if not (d / f"{n}.parquet").exists()]
    if missing:
        raise SystemExit(f"Build these first: {', '.join(missing)} (python src/join.py / clean.py)")
    trade = pd.read_parquet(JOINED_DIR / "trade_capacity.parquet")
    companies = pd.read_parquet(JOINED_DIR / "company_market.parquet")
    fed = pd.read_parquet(CLEAN_DIR / "fed_capacity.parquet")
    values, shares, warned = compute(trade, fed, companies, load_kpis())
    KPI_DIR.mkdir(parents=True, exist_ok=True)
    values.to_parquet(KPI_DIR / "kpi_values.parquet", index=False)
    shares.to_parquet(KPI_DIR / "country_shares.parquet", index=False)
    warned.to_parquet(KPI_DIR / "warnings.parquet", index=False)
    text = summary(values, warned)
    (KPI_DIR / "kpi_summary.md").write_text(text)
    print(text)
    print(f"Wrote {len(values):,} KPI values, {len(warned):,} warnings to data/kpis/")


if __name__ == "__main__":
    main()
