"""
SEC adapter: downloading company filings (XBRL "company facts") from SEC EDGAR.

  fetch          look up each company's SEC ID (CIK) from its ticker, confirm the name,
                 download its company facts, and keep every fact for the candidate labels
                 as one row each, exactly as filed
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
