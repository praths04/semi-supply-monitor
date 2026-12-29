"""
Compute the KPIs defined in kpis/kpis.yaml from the clean and joined tables.

Outputs (in data/kpis/):
    kpi_values.parquet       one tidy table: kpi | product | entity | period | value | unit | as_of
    country_shares.parquet   every country's share of each product's imports (12 months)
    warnings.parquet         every early warning that fired: product | country | month | rule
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

def warnings(monthly: pd.DataFrame, shares: pd.DataFrame, s: dict) -> pd.DataFrame:
    """Rule A: below the same month a year earlier for N months in a row. Rule B: more than
    X% below the previous 12 months' average. Only for countries with at least the minimum
    share over the 12 months BEFORE the month (so a sudden drop doesn't hide itself)."""
    imports = monthly[monthly["flow"] == "imports"].copy()
    value = imports.set_index(["hs6", "country_name", "month"])["total_value_usd"]
    share = shares.set_index(["hs6", "country_name", "period"])["share_pct"]
    product = imports.drop_duplicates("hs6").set_index("hs6")["product"]
    out = []
    for (hs6, country), g in imports.groupby(["hs6", "country_name"]):
        for month in sorted(g["month"]):
            before = share.get((hs6, country, months_back(month, 1)))
            if before is None or pd.isna(before) or before < s["min_share_pct"]:
                continue
            now = value.get((hs6, country, month), 0)
            # Rule A: year-over-year down for N months in a row
            down = []
            for i in range(s["rule_a_months"]):
                m = months_back(month, i)
                this, last_year = value.get((hs6, country, m)), value.get((hs6, country, months_back(m, 12)))
                down.append(this is not None and last_year is not None and this < last_year)
            if all(down):
                out.append({"hs6": hs6, "product": product[hs6], "country_name": country, "month": month,
                            "rule": "A", "share_pct": round(before, 2),
                            "detail": f"below the same month a year earlier, {s['rule_a_months']} months in a row"})
            # Rule B: a sudden shock vs the previous 12 months' average
            history = [value.get((hs6, country, months_back(month, i))) for i in range(1, 13)]
            if all(h is not None for h in history):
                average = sum(history) / 12
                if average > 0 and now < average * (1 - s["rule_b_drop_pct"] / 100):
                    out.append({"hs6": hs6, "product": product[hs6], "country_name": country,
                                "month": month, "rule": "B", "share_pct": round(before, 2),
                                "detail": f"${now / 1e6:.1f}M vs a 12-month average of ${average / 1e6:.1f}M "
                                          f"({100 * (1 - now / average):.0f}% below)"})
    return pd.DataFrame(out, columns=["hs6", "product", "country_name", "month", "rule", "share_pct", "detail"])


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
    warned = warnings(monthly, shares, s)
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
        lines += [f"## Early warnings in {last}", "", "| Product | Country | Rule | Share | Detail |",
                  "|---|---|---|---|---|"]
        lines += [f"| {r.product} | {r.country_name} | {r.rule} | {r.share_pct:.1f}% | {r.detail} |"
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
