"""
Build the monthly report: one self-contained HTML dashboard per month.

Reads the KPI outputs (data/kpis/), the joined trade table, the Census snapshots (for when
each month was first pulled), and three small files a person can edit:
    reports/templates.yaml            the sentences and actions for each kind of warning
    reports/verified.yaml             warnings someone has checked
    reports/census_release_dates.yaml when Census published each month

Writes:
    reports/<YYYY-MM>.html   the report for that data month
    reports/latest.html      the same page, always at the same address

Numbers in the page come only from the pipeline's tables; the wording comes only from
templates.yaml. No AI writes any part of it.

Usage:
    python src/report.py
"""

import json
from datetime import date

import pandas as pd
import yaml

import kpis
from config import PROJECT_ROOT, REVISION_DIR, SNAPSHOT_DIR

REPORT_DIR = PROJECT_ROOT / "reports"
SMALL_SHARE_PCT = 10          # warnings on suppliers under this share fold into "also flagged"
HEAVY_SHARE_PCT = 25          # "a supplier we depend on heavily" in the headline
STOPPED_PCT = 10              # "stopped" story: dollars at or below this % of their average
LUMPY_ZERO_MONTHS = 6         # lumpy: at least this many $0 months in the previous 24
CHART_MONTHS = 24


# ---------- Small helpers ----------

def money(v) -> str:
    if v is None or pd.isna(v):
        return "-"
    v = float(v)
    if abs(v) >= 1e9:
        return f"${v / 1e9:.1f}B"
    if abs(v) >= 1e6:
        return f"${v / 1e6:.1f}M"
    if abs(v) >= 1e3:
        return f"${v / 1e3:.0f}K"
    return f"${v:.0f}"


def pct_change(now, before) -> str:
    if now is None or before is None or pd.isna(now) or pd.isna(before) or before == 0:
        return "-"
    return f"{100 * (now / before - 1):+.0f}%"


def month_name(month: str) -> str:
    return pd.Period(month, "M").strftime("%B %Y")


def shift(month: str, n: int) -> str:
    return str(pd.Period(month, "M") + n)


THE = {"Netherlands", "Philippines", "United Kingdom", "United Arab Emirates", "Czech Republic"}


def title_country(c: str) -> str:
    """"KOREA, SOUTH" -> "South Korea", "MALAYSIA" -> "Malaysia"."""
    if not c.isupper():
        return c
    parts = [p.strip() for p in c.split(",")]
    if len(parts) == 2:
        parts = [parts[1], parts[0]]
    return " ".join(w.capitalize() for w in " ".join(parts).split())


def in_sentence(country: str) -> str:
    """"the Netherlands" in running text."""
    return f"the {country}" if country in THE else country


SHORT = {}


def short(hs6: str, fallback: str) -> str:
    """The short product name from templates.yaml, e.g. "Processors"."""
    return SHORT.get(str(hs6), fallback.split(" (")[0])


def load_yaml(name: str) -> dict:
    path = REPORT_DIR / name
    return yaml.safe_load(path.read_text()) if path.exists() else {}


# ---------- Warnings: story, streak, verification, lumpiness ----------

def streaks(warned: pd.DataFrame, month: str) -> dict:
    """(hs6, country) -> consecutive months with a warning, ending at `month`."""
    have = set(zip(warned["hs6"], warned["country_name"], warned["month"]))
    out = {}
    for hs6, country in {(h, c) for h, c, m in have if m == month}:
        n, m = 0, month
        while (hs6, country, m) in have:
            n, m = n + 1, shift(m, -1)
        out[(hs6, country)] = n
    return out


def zero_months(pm: pd.DataFrame, hs6: str, country: str, month: str) -> int:
    """$0 (or missing) months among the 24 before `month` (months before the data starts
    don't count)."""
    s = pm[(pm["hs6"] == hs6) & (pm["country_name"] == country)].set_index("month")["value"]
    start = pm["month"].min()
    return sum(1 for i in range(1, 25) if shift(month, -i) >= start and not s.get(shift(month, -i), 0))


def story(r, kinds_now: set, kinds_all: set, last_year=None, demand_boom: bool = True) -> str:
    """Which story a warning gets (reports/templates.yaml), checked in order. `demand_boom`
    is off in the report unless templates.yaml marks that story live."""
    if r.avg_value and r.value <= r.avg_value * STOPPED_PCT / 100:
        return "stopped"
    if demand_boom and "surge" in kinds_now and is_demand_boom(r, last_year):
        return "demand_boom"
    if "surge" in kinds_now:
        return "surge"
    if {"weight", "price"} <= kinds_all:
        return "fewer_pricier"
    return "falling"


def is_demand_boom(r, last_year) -> bool:
    """A surge while the supplier's share held up and dollars beat a year earlier: looks like
    more buying rather than a supplier in trouble (decision log, Jan 2, 2027)."""
    share, before = r.get("share"), r.get("avg_share")
    return (share is not None and before is not None and not pd.isna(share) and not pd.isna(before)
            and share >= before and last_year is not None and not pd.isna(last_year) and r.value > last_year)


def verification_status(entry: dict | None, streak_start: str, n_kinds: int):
    """How a verification applies to this month's warning: None (no check), "hidden",
    "worse" (more kinds than when checked) or "again" (cleared, then fired again)."""
    if not entry:
        return None
    if str(entry["data_month"]) < streak_start:
        return "again"
    return "worse" if n_kinds > int(entry.get("kinds", 0)) else "hidden"


def latest_verifications(verified: list) -> dict:
    out = {}
    for e in sorted(verified or [], key=lambda e: str(e["data_month"])):
        out[(str(e["product"]), str(e["country"]).upper())] = e
    return out


def fill(text: str, values: dict) -> str:
    return text.format(**values)


def backup_suppliers(shares: pd.DataFrame, hs6: str, country: str, month: str) -> str:
    s = shares[(shares["hs6"] == hs6) & (shares["period"] == month) & (shares["country_name"] != country)]
    top = s.sort_values("share_pct", ascending=False).head(2)
    parts = [f"{in_sentence(title_country(c))} ({v:.0f}%)" for c, v in zip(top["country_name"], top["share_pct"])]
    return " and ".join(parts) if parts else "other suppliers"


def pair_chart(pm: pd.DataFrame, sig_pair: pd.DataFrame, month: str) -> dict:
    """24 months of dollars, kilos, price per kilo and share for one product x country."""
    months = [shift(month, -i) for i in range(CHART_MONTHS - 1, -1, -1)]
    g = sig_pair.set_index("month").reindex(months)
    weight_ok = bool(g["weight_ok"].fillna(False).iloc[-1])
    num = lambda s: [None if pd.isna(v) else round(float(v), 4) for v in s]
    return {"months": months, "value": num(g["value"]), "weight": num(g["weight"]) if weight_ok else None,
            "price": num(g["price"]) if weight_ok else None, "share": num(100 * g["share"]),
            "weight_ok": weight_ok}


def build_warnings(warned, pm, sig, shares, risk, month, templates, verified):
    """Cards for this month's warnings, sorted by share; verified ones split off."""
    now = warned[warned["month"] == month]
    prev = warned[warned["month"] == shift(month, -1)]
    streak = streaks(warned, month)
    checks = latest_verifications(verified)
    f = kpis.fired(sig, kpis.load_kpis()["settings"]["warning_threshold_pct"])
    cards, hidden = [], []
    for w in now.sort_values("share_pct", ascending=False).itertuples():
        key = (w.hs6, w.country_name)
        row = sig[(sig["hs6"] == w.hs6) & (sig["country_name"] == w.country_name) & (sig["month"] == month)].iloc[0]
        rules_now = f.loc[row.name]
        kinds_all = set(w.kinds.split(", "))
        kinds_now = {kpis.KINDS[r] for r in rules_now.index if rules_now[r]}
        last_year = sig[(sig["hs6"] == w.hs6) & (sig["country_name"] == w.country_name)
                        & (sig["month"] == shift(month, -12))]["value"]
        name = short(w.hs6, w.product)
        plain = name.split(" (")[0]
        values = {"country": in_sentence(title_country(w.country_name)), "product": name,
                  "product_lc": plain[0].lower() + plain[1:], "share": f"{w.share_pct:.0f}%",
                  "month_name": pd.Period(month, "M").strftime("%B"),
                  "value": money(row.value), "avg_value": money(row.avg_value),
                  "last_year": money(last_year.iloc[0]) if len(last_year) else "-",
                  "times": f"{row.value / row.avg_value:.1f}" if row.avg_value else "-",
                  "drop_pct": pct_change(row.value, row.avg_value),
                  "weight_pct": pct_change(row.weight, row.avg_weight),
                  "price_pct": pct_change(row.price, row.avg_price),
                  "backup": backup_suppliers(shares, w.hs6, w.country_name, month),
                  "share_now": f"{100 * row.share:.0f}%" if not pd.isna(row.share) else "-",
                  "share_before": f"{100 * row.avg_share:.0f}%" if not pd.isna(row.avg_share) else "-"}
        boom_live = bool(templates["stories"].get("demand_boom", {}).get("live", False))
        kind = story(row, kinds_now, kinds_all, last_year.iloc[0] if len(last_year) else None, boom_live)
        t = templates["stories"][kind]
        sentence = t["sentence_zero"] if kind == "stopped" and not row.value and "sentence_zero" in t else t["sentence"]
        n = streak.get(key, 1)
        zeros = zero_months(pm, w.hs6, w.country_name, month)
        notes = []
        if zeros >= LUMPY_ZERO_MONTHS:
            notes.append(fill(templates["notes"]["lumpy"], {"zero_months": zeros}))
        check = checks.get(key)
        status = verification_status(check, shift(month, -(n - 1)), w.n_kinds)
        if status in ("worse", "again"):
            notes.append(fill(templates["notes"]["worse_since" if status == "worse" else "again"],
                              {"verified_on": check["verified_on"], "verified_by": check["verified_by"],
                               "kinds_now": w.n_kinds, "kinds_then": check.get("kinds", "?")}))
        card = {"hs6": w.hs6, "country": title_country(w.country_name), "country_raw": w.country_name,
                "product": name, "product_full": w.product, "share": round(float(w.share_pct), 1),
                "tier": risk.get(key, "Low"), "new": n == 1, "months": n, "story": kind,
                "sentence": fill(sentence, values), "steps": [fill(s, values) for s in t["steps"]],
                "notes": notes, "kinds": w.kinds, "n_kinds": int(w.n_kinds),
                "evidence": evidence(row, rules_now, kinds_all, kinds_now),
                "chart": pair_chart(pm, sig[(sig["hs6"] == w.hs6) & (sig["country_name"] == w.country_name)], month),
                "small": w.share_pct < SMALL_SHARE_PCT}
        (hidden if status == "hidden" else cards).append({**card, "check": check} if status else card)
    cleared = sorted({(title_country(c), short(h, p)) for h, c, p in zip(prev["hs6"], prev["country_name"], prev["product"])}
                     - {(title_country(c), short(h, p)) for h, c, p in zip(now["hs6"], now["country_name"], now["product"])})
    return cards, hidden, cleared


def evidence(r, rules, kinds_all, kinds_now) -> list:
    """The table behind the +: each agreeing kind, this month vs its normal level."""
    rows = []
    for kind in ["dollars", "weight", "price", "share", "surge"]:
        if kind not in kinds_all:
            continue
        if kind not in kinds_now:
            rows.append([kind.capitalize(), "fired in the 2 months before", "", ""])
        elif kind in ("dollars", "surge"):
            if rules["dollar_shock"] or rules["surge"]:
                rows.append([kind.capitalize(), money(r.value), f"{money(r.avg_value)} avg", pct_change(r.value, r.avg_value)])
            if kind == "dollars" and rules["dollar_decline"]:
                rows.append(["Dollars", "below a year earlier", "3 months in a row", ""])
        elif kind == "weight":
            if rules["weight_shock"]:
                rows.append(["Weight", f"{r.weight / 1e3:,.1f} t", f"{r.avg_weight / 1e3:,.1f} t avg", pct_change(r.weight, r.avg_weight)])
            if rules["weight_decline"]:
                rows.append(["Weight", "below a year earlier", "3 months in a row", ""])
        elif kind == "price":
            rows.append(["Price per kg", f"${r.price:,.0f}", f"${r.avg_price:,.0f}", pct_change(r.price, r.avg_price)])
        elif kind == "share":
            rows.append(["Share", f"{100 * r.share:.1f}%", f"{100 * r.avg_share:.1f}%", pct_change(r.share, r.avg_share)])
    return rows


# ---------- Market, context, freshness ----------

def market(shares: pd.DataFrame, pm: pd.DataFrame, month: str) -> dict:
    now = shares[shares["period"] == month]
    before = shares[shares["period"] == shift(month, -12)]
    products = []
    for hs6, g in now.groupby("hs6"):
        g = g.sort_values("share_pct", ascending=False)
        total, total_before = g["imports_12m_usd"].sum(), before[before["hs6"] == hs6]["imports_12m_usd"].sum()
        top = [{"country": title_country(c), "share": round(float(s), 1)} for c, s in zip(g["country_name"][:3], g["share_pct"][:3])]
        months = [shift(month, -i) for i in range(CHART_MONTHS - 1, -1, -1)]
        p = pm[(pm["hs6"] == hs6) & pm["month"].isin(months)]
        series = {}
        for c in list(g["country_name"][:3]):
            s = p[p["country_name"] == c].set_index("month")["value"].reindex(months).fillna(0)
            series[title_country(c)] = [round(float(v)) for v in s]
        allm = p.groupby("month")["value"].sum().reindex(months).fillna(0)
        series["All others"] = [round(float(a - sum(series[k][i] for k in series))) for i, a in enumerate(allm)]
        products.append({"hs6": hs6, "product": short(hs6, g["product"].iloc[0]), "imports_12m": float(total),
                         "imports_12m_label": money(total), "change": pct_change(total, total_before),
                         "top": top, "months": months, "series": series})
    products.sort(key=lambda p: -p["imports_12m"])
    shifts = []                   # the biggest change among each product's top 3, one per product
    for p in products:
        best = None
        for raw in now[now["hs6"] == p["hs6"]].sort_values("share_pct", ascending=False)["country_name"][:3]:
            a = before[(before["hs6"] == p["hs6"]) & (before["country_name"] == raw)]["share_pct"]
            b = now[(now["hs6"] == p["hs6"]) & (now["country_name"] == raw)]["share_pct"]
            if len(a) and len(b) and (best is None or abs(b.iloc[0] - a.iloc[0]) > best["size"]):
                name = p["product"][0].lower() + p["product"][1:]
                best = {"text": f"{title_country(raw)}'s share of {name} "
                                f"{'rose' if b.iloc[0] > a.iloc[0] else 'fell'} from {a.iloc[0]:.0f}% to {b.iloc[0]:.0f}%.",
                        "size": abs(float(b.iloc[0] - a.iloc[0]))}
        if best:
            shifts.append(best)
    shifts = [s["text"] for s in sorted(shifts, key=lambda s: -s["size"])[:4]]
    return {"products": products, "shifts": shifts}


def context(values: pd.DataFrame, warned: pd.DataFrame, month: str, first_month: str) -> dict:
    u = values[values["kpi"] == "capacity_utilization"].sort_values("period")
    uc = values[values["kpi"] == "capacity_utilization_change"].sort_values("period")
    dio = values[values["kpi"] == "days_of_inventory"]
    quarters = sorted(dio["period"].unique())[-12:]
    companies = {}
    for t, g in dio.groupby("entity"):
        s = g.set_index("period")["value"].reindex(quarters)
        companies[t] = [None if pd.isna(v) else round(float(v)) for v in s]
    mu = dio[dio["entity"] == "MU"].sort_values("period")
    counts = warned.groupby("month").size()
    all_months = [str(p) for p in pd.period_range(first_month, month, freq="M")]
    typical = float(pd.Series([counts.get(m, 0) for m in all_months]).median())
    return {"utilization": {"months": list(u["period"][-24:]), "values": [round(float(v), 1) for v in u["value"][-24:]],
                            "latest": round(float(u["value"].iloc[-1]), 1), "latest_month": u["period"].iloc[-1],
                            "change": round(float(uc["value"].iloc[-1]), 1) if len(uc) else None},
            "dio": {"quarters": quarters, "companies": companies,
                    "mu_latest": round(float(mu["value"].iloc[-1])), "mu_quarter": mu["period"].iloc[-1],
                    "mu_year_ago": round(float(mu["value"].iloc[-5])) if len(mu) > 4 else None},
            "typical_warnings": typical}


def first_pulled(month: str):
    """When our pipeline first pulled a trade month, from the Census snapshots. None if the
    month was already in our very first snapshot (pulled before we started recording)."""
    found = []
    for d in sorted(p for p in (SNAPSHOT_DIR / "census_trade").glob("*") if p.is_dir()):   # skip .DS_Store etc.
        try:
            manifest = json.loads((d / "manifest.json").read_text())
            months = pd.read_parquet(d / "data.parquet", columns=["month"])["month"]
        except (OSError, ValueError, KeyError):
            continue
        found.append((manifest["pulled_at"], month in set(months)))
    if not found or found[0][1]:
        return None
    hit = [t for t, has in found if has]
    return hit[0][:10] if hit else None


def freshness(month: str, releases: dict, today: str) -> dict:
    end = (pd.Period(month, "M").end_time.date())
    released, pulled = releases.get(month), first_pulled(month)
    days = lambda a, b: (date.fromisoformat(b) - date.fromisoformat(a)).days
    out = {"month": month, "month_end": str(end), "released": released, "pulled": pulled, "report": today}
    out["census_days"] = days(str(end), released) if released else None
    out["our_days"] = days(released, pulled) if released and pulled else None
    out["total_days"] = days(str(end), pulled) if pulled else None
    return out


# ---------- Revisions: numbers a source changed since our previous pull ----------

REVISION_SOURCES = {"census_trade": "Census trade", "fed_capacity": "Fed capacity", "sec_filings": "SEC filings"}


def snapshot_date(run_id: str) -> str:
    return f"{run_id[:4]}-{run_id[4:6]}-{run_id[6:8]}" if len(run_id) >= 8 else run_id


def series_names(source: str) -> dict:
    """Readable names for a source's series codes, e.g. CAPUTLG3344S -> "capacity use (%)"."""
    try:
        from config import load_source
        series = load_source(source).get("series") or {}
        return {k: str(v.get("metric", k)).replace("utilization_pct", "capacity use (%)")
                .replace("_", " ") for k, v in series.items()}
    except Exception:
        return {}


def revisions(revision_dir=None, snapshot_dir=None) -> list[dict]:
    """For each source, what its latest pull changed in earlier months, from the comparison
    src/compare_snapshots.py saved. Revisions don't stop the pipeline; they are shown so a
    planner knows why a number they saw before has moved."""
    revision_dir = revision_dir or REVISION_DIR
    snapshot_dir = snapshot_dir or SNAPSHOT_DIR
    out = []
    for source, label in REVISION_SOURCES.items():
        pulls = sorted(p.name for p in (snapshot_dir / source).glob("*") if p.is_dir()) if (snapshot_dir / source).exists() else []
        summaries = sorted((revision_dir / source).glob("*_summary.json")) if (revision_dir / source).exists() else []
        latest = json.loads(summaries[-1].read_text()) if summaries else None
        if not latest or not pulls or latest.get("new_snapshot") != pulls[-1]:
            out.append({"source": label, "compared": False, "revised": 0, "months": []})
            continue
        names = series_names(source)
        months = []
        for m in latest.get("revised_months", []):
            item = ", ".join(names.get(str(v), str(v)) for k, v in m.items() if k not in ("month", "records", "net_change"))
            months.append({"item": item, "month": m.get("month"), "records": m.get("records"),
                           "net_change": m.get("net_change")})
        out.append({"source": label, "compared": True, "revised": int(latest.get("counts", {}).get("revised", 0)),
                    "months": months, "old": snapshot_date(latest["old_snapshot"]), "new": snapshot_date(latest["new_snapshot"])})
    return out


def not_refreshed(path=None) -> list[dict]:
    """Sources the last full run couldn't refresh (data/run_notes.json, written by run_all)."""
    path = path or PROJECT_ROOT / "data" / "run_notes.json"
    try:
        notes = json.loads(path.read_text()).get("not_refreshed", {})
    except (OSError, ValueError):
        return []
    return [{"source": REVISION_SOURCES.get(s, s), "step": n.get("step", ""), "last_pulled": n.get("last_pulled", "")}
            for s, n in notes.items()]


def revision_line(revs: list[dict]) -> str:
    parts = []
    for r in revs:
        if not r["compared"]:
            parts.append(f"{r['source']}: not compared yet")
        elif r["revised"]:
            n = len({m["month"] for m in r["months"]})
            parts.append(f"{r['source']}: {r['revised']} value{'s' if r['revised'] != 1 else ''} in "
                         f"{n} earlier month{'s' if n != 1 else ''}")
        else:
            parts.append(f"{r['source']}: none")
    return " · ".join(parts)


# ---------- Tables for the "Data and tables" tab ----------

def tables(values: pd.DataFrame, warned: pd.DataFrame, month: str) -> dict:
    def latest(kpi):
        v = values[values["kpi"] == kpi]
        return v[v["period"] == v["period"].max()]
    c, d, r = latest("import_concentration"), latest("import_dependence"), latest("chokepoint_risk")
    dio = values[values["kpi"] == "days_of_inventory"].sort_values("period").groupby("entity").tail(1)
    w = warned[warned["month"] == month]
    return {
        "Import concentration": {"cols": ["Product", "Top supplier", "Share", "Next"],
                                 "rows": [[x.product_name, title_country(x.entity), f"{x.value:.1f}%", x.detail] for x in c.itertuples()]},
        "Import dependence": {"cols": ["Product", "Imports / (imports + exports)", "Detail"],
                              "rows": [[x.product_name, f"{x.value:.1f}%", x.detail] for x in d.itertuples()]},
        "Days of inventory": {"cols": ["Company", "Role", "Quarter", "Days"],
                              "rows": [[x.entity, x.product_name, x.period, f"{x.value:.0f}"] for x in dio.itertuples()]},
        "Chokepoint risk": {"cols": ["Product", "Country", "Share (previous 12 months)", "Tier"],
                            "rows": [[x.product_name, title_country(x.entity), f"{x.value:.1f}%", x.label]
                                     for x in r.sort_values("value", ascending=False).itertuples()]},
        "Warnings this month": {"cols": ["Product", "Country", "Kinds agreeing", "Share", "Why"],
                                "rows": [[short(x.hs6, x.product), title_country(x.country_name), x.kinds, f"{x.share_pct:.1f}%", x.detail]
                                         for x in w.sort_values("share_pct", ascending=False).itertuples()]},
    }


# ---------- Assemble and write ----------

def build(trade, values, warned, shares, settings, templates, verified, releases, today=None) -> dict:
    SHORT.clear()
    SHORT.update({str(k): v for k, v in (templates.get("short_names") or {}).items()})
    pm = kpis.pair_months(trade)
    month = pm["month"].max()
    sig = kpis.signals(pm, settings)
    risk = {(r.product, r.entity): r.label for r in
            values[(values["kpi"] == "chokepoint_risk") & (values["period"] == month)].itertuples()}
    cards, hidden, cleared = build_warnings(warned, pm, sig, shares, risk, month, templates, verified)
    heavy = [c for c in cards if c["share"] >= HEAVY_SHARE_PCT]
    new = sum(c["new"] for c in cards)
    n = len(cards)
    headline = f"{n} supply warning{'s' if n != 1 else ''} this month" + (f", {new} new" if new else "")
    sub = ""
    if heavy:
        names = [f"{c['product'][0].lower() + c['product'][1:]} from {c['country']}" for c in heavy]
        sub = (f"{len(heavy)} of them sit on suppliers we depend on heavily ({HEAVY_SHARE_PCT}%+ of U.S. imports): "
               + " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names) + ".")
    today = today or date.today().isoformat()       # the local date where the report is made
    return _finish({"month": month, "month_name": month_name(month), "generated": today,
            "headline": headline, "subheadline": sub, "warnings": cards, "verified_hidden": hidden,
            "verification_log": verified or [], "cleared": [f"{c} · {p}" for c, p in cleared],
            "new_count": new, "market": market(shares, pm, month),
            "context": context(values, warned, month, settings.get("first_report_month", "2021-01")),
            "freshness": freshness(month, (releases or {}).get("releases", {}), today),
            "revisions": revisions(), "revision_line": "", "not_refreshed": not_refreshed(),
            "tables": tables(values, warned, month),
            "settings": {"kinds": settings["warning_kinds_needed"], "x": settings["warning_threshold_pct"],
                         "small": SMALL_SHARE_PCT},
            "links": links(templates.get("repo_url"))})


def _finish(data: dict) -> dict:
    data["revision_line"] = revision_line(data["revisions"])
    return data


def links(repo: str | None) -> dict:
    """Where anyone can read the decisions behind the report (files on GitHub)."""
    if not repo:
        return {}
    blob = repo.rstrip("/") + "/blob/main/"
    return {"Decision log": blob + "docs/decision_log.md", "Verified checks": blob + "reports/verified.yaml",
            "Warning rules": blob + "kpis/kpis.yaml", "Report wording": blob + "reports/templates.yaml",
            "Backtest": blob + "docs/backtest.md",
            "Ask Claude about this report": repo.rstrip("/") + "#ask-claude-about-the-report-mcp-server",
            "Project": repo}


def main() -> None:
    from report_html import render
    need = {"trade_capacity": kpis.JOINED_DIR, "kpi_values": kpis.KPI_DIR, "warnings": kpis.KPI_DIR,
            "country_shares": kpis.KPI_DIR}
    missing = [n for n, d in need.items() if not (d / f"{n}.parquet").exists()]
    if missing:
        raise SystemExit(f"Build these first: {', '.join(missing)} (python src/join.py, then python src/kpis.py)")
    data = build(pd.read_parquet(kpis.JOINED_DIR / "trade_capacity.parquet"),
                 pd.read_parquet(kpis.KPI_DIR / "kpi_values.parquet"),
                 pd.read_parquet(kpis.KPI_DIR / "warnings.parquet"),
                 pd.read_parquet(kpis.KPI_DIR / "country_shares.parquet"),
                 kpis.load_kpis()["settings"], load_yaml("templates.yaml"),
                 load_yaml("verified.yaml").get("verified") or [], load_yaml("census_release_dates.yaml"))
    html = render(data)
    REPORT_DIR.mkdir(exist_ok=True)
    (REPORT_DIR / f"{data['month']}.html").write_text(html)
    (REPORT_DIR / "latest.html").write_text(html)
    summary = {k: data[k] for k in ("month", "month_name", "headline", "new_count")}
    summary["warnings"] = [{k: w[k] for k in ("country", "product", "share", "new", "sentence", "steps")}
                           for w in data["warnings"]]
    (REPORT_DIR / "latest.json").write_text(json.dumps(summary, indent=2))
    # Everything the page shows, for the question server (src/mcp_server.py): it answers
    # from this file only, so its answers match the dashboard exactly.
    (REPORT_DIR / "latest_data.json").write_text(json.dumps(data))
    print(f"{data['headline']}. Wrote reports/{data['month']}.html and reports/latest.html")


if __name__ == "__main__":
    main()
