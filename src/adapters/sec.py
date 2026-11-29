"""
SEC adapter: downloading company filings (XBRL "company facts") from SEC EDGAR.

  fetch          look up each company's SEC ID (CIK) from its ticker, confirm the name,
                 download its company facts, and keep every fact for the candidate labels
                 as one row each, exactly as filed
  prepare        turn raw facts into one value per company x metric x calendar quarter,
                 following the data rules in the config (label mapping and order, ignore list)
  CHECKS         labels_agree, no_new_labels, quarters_add_up_to_year_to_date
  check_source   confirm every ticker resolves to the expected company

Every request identifies us (SEC_USER_AGENT in .env, "Name email"), as the SEC requires,
and requests are spaced out (pause_seconds) to stay well under the SEC's limit.

What one row means: one value a company reported for one label and one period, in one
filing. The same period can appear in several filings (e.g. last year's figure repeated
for comparison), so rows are not yet unique per company and quarter. Turning them into one
value per company, metric and quarter is the cleaning step, driven by data rules that the
onboarding assistant will propose.
"""

import time

import pandas as pd

from checks import result
from http_utils import get, get_setting

FACT_FIELDS = ["start", "end", "val", "fy", "fp", "form", "filed", "frame", "accn"]


# ---------- SEC API ----------

def call_sec(cfg: dict, url: str) -> dict:
    headers = {"User-Agent": get_setting(cfg["api"]["user_agent_env"])}
    resp = get(url, None, retries=3, timeout=60, headers=headers)
    if resp.status_code == 403:
        raise RuntimeError("SEC refused the request (403). Check SEC_USER_AGENT in .env: "
                           "it must be your name and email, e.g. 'Jane Doe jane@example.com'.")
    if resp.status_code != 200:
        raise RuntimeError(f"SEC error {resp.status_code} for {url}: {resp.text[:200]}")
    return resp.json()


def resolve_companies(cfg: dict) -> dict:
    """Ticker -> {cik, sec_name}. Stops if a ticker is unknown or its SEC name doesn't
    contain the name in the config (protects against a wrong or reused ticker)."""
    listing = call_sec(cfg, cfg["api"]["tickers_url"])
    by_ticker = {row["ticker"]: row for row in listing.values()}
    resolved, problems = {}, []
    for ticker, meta in cfg["companies"].items():
        row = by_ticker.get(ticker)
        if row is None:
            problems.append(f"{ticker}: not in the SEC's ticker list")
        elif meta["name"].lower() not in row["title"].lower():
            problems.append(f"{ticker}: SEC name is '{row['title']}', expected to contain "
                            f"'{meta['name']}'")
        else:
            resolved[ticker] = {"cik": int(row["cik_str"]), "sec_name": row["title"]}
    if problems:
        raise SystemExit("Company lookup failed:\n  " + "\n  ".join(problems))
    return resolved


def facts_to_rows(facts: dict, ticker: str, cfg: dict) -> pd.DataFrame:
    """Every USD fact for the candidate labels, ending on or after start_date."""
    rows = []
    for tag, body in facts.get("facts", {}).get("us-gaap", {}).items():
        if not any(word in tag for word in cfg["candidate_tags"]):
            continue
        for point in body.get("units", {}).get("USD", []):
            if point.get("end", "") < cfg["start_date"]:
                continue
            rows.append({"ticker": ticker, "tag": tag,
                         **{f: point.get(f) for f in FACT_FIELDS}})
    columns = ["ticker", "tag"] + FACT_FIELDS
    return pd.DataFrame(rows, columns=columns)


# ---------- Fetch ----------

def fetch(cfg: dict) -> tuple[pd.DataFrame, dict]:
    companies = resolve_companies(cfg)
    frames, info, errors = [], {}, []
    for ticker, meta in companies.items():
        time.sleep(cfg["api"]["pause_seconds"])
        url = cfg["api"]["facts_url"].format(cik=f"{meta['cik']:010d}")
        try:
            facts = call_sec(cfg, url)
        except RuntimeError as e:
            errors.append({"ticker": ticker, "error": str(e)})
            print(f"  {ticker:<6}ERROR: {e}")
            continue
        df = facts_to_rows(facts, ticker, cfg)
        frames.append(df)
        latest = df["filed"].max() if len(df) else None
        info[ticker] = {**meta, "tags_found": sorted(df["tag"].unique()), "facts": len(df),
                        "latest_filing": latest, "latest_period_end": df["end"].max() if len(df) else None}
        print(f"  {ticker:<6}{meta['sec_name'][:38]:<40}{len(df):>6} facts  "
              f"{df['tag'].nunique():>3} labels  latest filing {latest}")
    if not frames:
        raise SystemExit("Nothing was pulled. Check the errors above.")

    data = pd.concat(frames, ignore_index=True)
    data["val"] = pd.to_numeric(data["val"], errors="coerce")
    details = {"start_date": cfg["start_date"], "companies": info, "errors": errors}
    return data, details


# ---------- Prepare: facts -> one value per company x metric x calendar quarter ----------
#
# Rules (approved Nov 2026):
#  1. The same figure repeated in later filings: the latest filing wins. Keep the first-filed
#     date (when it became public) and flag it if the value ever changed (a correction).
#  2. Revenue and cost: keep ~3-month periods only. There is no separate Q4 filing, so
#     Q4 = annual figure minus the 9-month figure with the same start date, marked calculated.
#  3. Calendar quarter of a period = the quarter its middle date falls in. Inventory is a
#     single date (the end of a quarter), so it gets the calendar quarter of the 3-month
#     period ending on that date, keeping it paired with that quarter's revenue and cost.
#  4. Several labels for the same metric and period: the first label in the mapping wins;
#     the others must agree (checked by labels_agree).

QUARTER_DAYS = (80, 100)
NINE_MONTH_DAYS = (260, 285)
YEAR_DAYS = (350, 375)


def labels_for(cfg: dict, ticker: str) -> dict:
    """metric -> ordered list of labels, for one company (a company override wins)."""
    mapping = {m: rules["labels"] for m, rules in cfg["metrics"].items()}
    mapping.update(cfg.get("company_labels", {}).get(ticker, {}))
    return mapping


def latest_versions(facts: pd.DataFrame) -> pd.DataFrame:
    """One row per ticker x label x period: the latest filing's value, plus first-filed date
    and whether the value ever changed between filings."""
    facts = facts.assign(start=facts["start"].fillna(""))
    key = ["ticker", "tag", "start", "end"]
    facts = facts.sort_values("filed")
    grouped = facts.groupby(key, sort=False)
    out = grouped.agg(value=("val", "last"), first_value=("val", "first"),
                      first_filed=("filed", "first"), last_filed=("filed", "last"),
                      versions=("val", "nunique")).reset_index()
    out["corrected"] = out.pop("versions") > 1
    out["start"] = out["start"].replace("", None)
    return out


def calendar_quarter(dates: pd.Series) -> pd.Series:
    return pd.to_datetime(dates).dt.to_period("Q").astype(str)


def build_quarters(versions: pd.DataFrame) -> pd.DataFrame:
    """3-month periods as filed, plus Q4 calculated as annual minus 9 months."""
    d = versions[versions["start"].notna()].copy()
    d["days"] = (pd.to_datetime(d["end"]) - pd.to_datetime(d["start"])).dt.days
    quarters = d[d["days"].between(*QUARTER_DAYS)].assign(is_calculated=False)

    nine = d[d["days"].between(*NINE_MONTH_DAYS)]
    year = d[d["days"].between(*YEAR_DAYS)]
    pairs = year.merge(nine, on=["ticker", "tag", "start"], suffixes=("_y", "_9"))
    q4 = pd.DataFrame({
        "ticker": pairs["ticker"], "tag": pairs["tag"],
        "start": (pd.to_datetime(pairs["end_9"]) + pd.Timedelta(days=1)).dt.strftime("%Y-%m-%d"),
        "end": pairs["end_y"],
        "value": pairs["value_y"] - pairs["value_9"],
        "first_filed": pairs["first_filed_y"], "last_filed": pairs["last_filed_y"],
        "corrected": pairs["corrected_y"] | pairs["corrected_9"],
        "is_calculated": True,
    })
    # If a company did file that 3-month quarter itself, the filed figure wins
    filed = set(zip(quarters["ticker"], quarters["tag"], quarters["end"]))
    q4 = q4[[(t, g, e) not in filed for t, g, e in zip(q4["ticker"], q4["tag"], q4["end"])]]

    out = pd.concat([quarters.drop(columns=["days", "first_value"]), q4], ignore_index=True)
    middle = pd.to_datetime(out["start"]) + (pd.to_datetime(out["end"]) - pd.to_datetime(out["start"])) / 2
    out["calendar_quarter"] = calendar_quarter(middle)
    return out


def build_balances(versions: pd.DataFrame) -> pd.DataFrame:
    """Point-in-time values (inventory), each paired with the quarter ending on its date."""
    b = versions[versions["start"].isna()].drop(columns=["first_value"]).assign(is_calculated=False)
    b["calendar_quarter"] = calendar_quarter(pd.to_datetime(b["end"]) - pd.Timedelta(days=45))
    return b


def ytd_comparisons(versions: pd.DataFrame) -> list[dict]:
    """For every 9-month figure, the three filed quarters inside it, summed."""
    d = versions[versions["start"].notna()].copy()
    d["days"] = (pd.to_datetime(d["end"]) - pd.to_datetime(d["start"])).dt.days
    q = d[d["days"].between(*QUARTER_DAYS)]
    out = []
    for _, n in d[d["days"].between(*NINE_MONTH_DAYS)].iterrows():
        inside = q[(q["ticker"] == n["ticker"]) & (q["tag"] == n["tag"])
                   & (q["start"] >= n["start"]) & (q["end"] <= n["end"])]
        if len(inside) == 3:
            out.append({"ticker": n["ticker"], "tag": n["tag"], "end": n["end"],
                        "nine_months": n["value"], "sum_of_quarters": inside["value"].sum()})
    return out


def prepare(raw: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    if "metrics" not in cfg:
        raise SystemExit("sec_filings has no label mapping yet ('metrics' in its config).")
    rows, unmapped, ytd = [], {}, []
    ignore = set(cfg.get("ignore_labels", []))
    for ticker, facts in raw.groupby("ticker"):
        mapping = labels_for(cfg, ticker)
        mapped = {tag for labels in mapping.values() for tag in labels}
        new = sorted(set(facts["tag"]) - mapped - ignore)
        if new:
            unmapped[ticker] = new
        for metric, labels in mapping.items():
            f = facts[facts["tag"].isin(labels)]
            if f.empty:
                continue
            versions = latest_versions(f)
            kind = cfg["metrics"][metric]["kind"]
            built = build_balances(versions) if kind == "instant" else build_quarters(versions)
            built["metric"] = metric
            built["priority"] = built["tag"].map({t: i for i, t in enumerate(labels)})
            rows.append(built)
            if kind != "instant":
                ytd += [{**c, "metric": metric} for c in ytd_comparisons(versions)]

    allq = pd.concat(rows, ignore_index=True)
    # Several labels for the same period: the first in the mapping wins; record how far the
    # others are from it, for the labels_agree check
    allq = allq.sort_values("priority")
    period = ["ticker", "metric", "start", "end"]
    allq["start"] = allq["start"].fillna("")
    first = allq.groupby(period, sort=False)["value"].transform("first")
    allq["gap_pct"] = ((allq["value"] - first).abs() / first.abs().where(first != 0)) * 100
    labels_seen = allq.groupby(period)["tag"].transform(lambda t: ", ".join(sorted(set(t))))
    worst_gap = allq.groupby(period)["gap_pct"].transform("max")
    chosen = allq.assign(labels_available=labels_seen, label_disagreement_pct=worst_gap)
    chosen = chosen.drop_duplicates(period, keep="first")
    chosen["start"] = chosen["start"].replace("", None)

    roles = {t: m["role"] for t, m in cfg["companies"].items()}
    out = chosen.rename(columns={"tag": "label_used", "start": "period_start",
                                 "end": "period_end"})
    out["role"] = out["ticker"].map(roles)
    out = out[["ticker", "role", "metric", "calendar_quarter", "period_start", "period_end",
               "value", "label_used", "labels_available", "label_disagreement_pct",
               "first_filed", "last_filed", "corrected", "is_calculated"]]
    out = out.sort_values(["ticker", "metric", "calendar_quarter"]).reset_index(drop=True)
    out.attrs["unmapped_labels"] = unmapped
    out.attrs["ytd"] = ytd
    return out


# ---------- SEC-only checks ----------

def check_labels_agree(df: pd.DataFrame, cfg: dict) -> dict:
    """Where a period was reported under several mapped labels, the values must agree."""
    tolerance = cfg.get("label_agreement_tolerance_pct", 0.5)
    multi = df[df["labels_available"].str.contains(",")]
    bad = multi[multi["label_disagreement_pct"] > tolerance]
    worst = (bad.sort_values("label_disagreement_pct", ascending=False)
             [["ticker", "metric", "calendar_quarter", "labels_available", "label_disagreement_pct"]]
             .head(5).round(2).to_dict("records"))
    return result("labels_agree", "fail" if len(bad) else "pass",
                  f"{len(multi) - len(bad)} of {len(multi)} periods reported under several labels "
                  f"agree within {tolerance}%", disagreements=worst)


def check_no_new_labels(df: pd.DataFrame, cfg: dict) -> dict:
    """Labels that look like inventory / revenue / cost but are neither mapped nor ignored."""
    unmapped = df.attrs.get("unmapped_labels", {})
    count = sum(len(v) for v in unmapped.values())
    return result("no_new_labels", "warn" if count else "pass",
                  f"{count} label(s) neither mapped nor ignored: {unmapped}" if count
                  else "every downloaded label is mapped or ignored", unmapped=unmapped)


def check_quarters_add_up(df: pd.DataFrame, cfg: dict) -> dict:
    """Q1 + Q2 + Q3 as filed must equal the 9-month figure the company reported."""
    tolerance = cfg.get("label_agreement_tolerance_pct", 0.5)
    comps = df.attrs.get("ytd", [])
    bad = [c for c in comps
           if abs(c["sum_of_quarters"] - c["nine_months"]) > abs(c["nine_months"]) * tolerance / 100]
    return result("quarters_add_up_to_year_to_date", "fail" if bad else "pass",
                  f"{len(comps) - len(bad)} of {len(comps)} nine-month figures equal the sum of "
                  f"their three quarters", mismatches=bad[:5])


CHECKS = {
    "labels_agree": check_labels_agree,
    "no_new_labels": check_no_new_labels,
    "quarters_add_up_to_year_to_date": check_quarters_add_up,
}


# ---------- Source health check ----------

def check_source(cfg: dict) -> int:
    """Confirm every ticker resolves to the expected company."""
    try:
        companies = resolve_companies(cfg)
    except (RuntimeError, SystemExit) as e:
        print(f"  PROBLEM: {e}")
        return 1
    for ticker, meta in companies.items():
        print(f"  {ticker:<6}CIK {meta['cik']:<9}{meta['sec_name']}")
    return 0
