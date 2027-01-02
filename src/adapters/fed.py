"""
Fed adapter: the parts of the Federal Reserve G.17 source (via FRED) that a config file
can't describe.

  fetch          call the FRED API once per series; record each series' title, units and
                 last update in the run manifest
  prepare        label each row with its metric name and units (needed by the range checks)
  CHECKS         utilization_matches_ratio: utilization = production / capacity x 100
  check_source   quick health check (python src/check_source.py fed_capacity)
"""

import pandas as pd

from checks import result
from http_utils import get, get_api_key


# ---------- FRED API ----------

def call_fred(cfg: dict, endpoint: str, params: dict) -> dict:
    """Call a FRED endpoint (e.g. 'series/observations') and return its JSON."""
    api = cfg["api"]
    resp = get(f"{api['base_url']}/{endpoint}",
               {**params, "api_key": get_api_key(api["key_env"]), "file_type": "json"},
               retries=3, timeout=60)
    if resp.status_code != 200:
        # FRED explains errors in the body, e.g. a bad series ID or an invalid key
        raise RuntimeError(f"FRED API error {resp.status_code}: {resp.text[:300]}")
    return resp.json()


def series_info(cfg: dict, series_id: str) -> dict:
    """Title, units, frequency and last update of one series."""
    info = call_fred(cfg, "series", {"series_id": series_id})["seriess"][0]
    return {k: info.get(k) for k in
            ["title", "units", "frequency", "seasonal_adjustment", "last_updated",
             "observation_end"]}


def observations(cfg: dict, series_id: str) -> pd.DataFrame:
    """Every monthly value of one series since start_month, as currently published."""
    data = call_fred(cfg, "series/observations", {
        "series_id": series_id,
        "observation_start": f"{cfg['start_month']}-01",
    })
    df = pd.DataFrame(data["observations"], columns=["date", "value"])
    return pd.DataFrame({
        "series_id": series_id,
        "month": df["date"].str[:7],                           # 2026-10-01 -> 2026-10
        "value": pd.to_numeric(df["value"], errors="coerce"),  # FRED marks missing with "."
    })


# ---------- Fetch ----------

def fetch(cfg: dict) -> tuple[pd.DataFrame, dict]:
    frames, info, errors = [], {}, []
    for series_id in cfg["series"]:
        try:
            info[series_id] = series_info(cfg, series_id)
            df = observations(cfg, series_id)
            frames.append(df)
            print(f"  {series_id:<14}{len(df):>5} months  last updated "
                  f"{info[series_id]['last_updated']}  latest {df['month'].max()}")
        except RuntimeError as e:
            errors.append({"series_id": series_id, "error": str(e)})
            print(f"  {series_id:<14}ERROR: {e}")
    if not frames:
        raise SystemExit("Nothing was pulled. Check the errors above.")

    # If FRED's units differ from the config, a person decides why (a reworded label, a
    # re-scale to a new base year as in Nov 2026, or a change in what is measured).
    # pull.py records each one as an open review; see src/review_changes.py.
    changes = [
        {"item": sid, "kind": "units",
         "config_value": cfg["series"][sid]["units"], "source_value": meta["units"],
         "config_path": ["series", sid, "units"], "where": {"series_id": sid},
         "link": f"https://fred.stlouisfed.org/series/{sid}"}
        for sid, meta in info.items() if meta["units"] != cfg["series"][sid]["units"]
    ]
    for c in changes:
        print(f"\n  WARNING: {c['item']} units differ. Config: '{c['config_value']}'. "
              f"FRED now: '{c['source_value']}'.")

    data = pd.concat(frames, ignore_index=True)
    details = {
        "changes_to_review": changes,
        "start_month": cfg["start_month"],
        "series_info": info,
        "latest_period_by_series": data.groupby("series_id")["month"].max().to_dict(),
        "errors": errors,
    }
    return data, details


# ---------- Prepare ----------

def prepare(raw: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Label each row with its readable metric name and units."""
    df = raw
    lookup = pd.DataFrame([{"series_id": sid, **meta} for sid, meta in cfg["series"].items()])
    return df.merge(lookup, on="series_id", how="left")


# ---------- Fed-only check ----------

def check_utilization_identity(df: pd.DataFrame, cfg: dict) -> dict:
    """Utilization is defined as production / capacity x 100, so the three series must agree
    every month. A mismatch means a series was pulled wrong or revised inconsistently."""
    tolerance = cfg["utilization_identity"]["tolerance_pct_points"]
    wide = df.pivot_table(index="month", columns="metric", values="value")
    needed = {"utilization_pct", "production_index", "capacity_index"}
    if not needed <= set(wide.columns):
        return result("utilization_matches_ratio", "fail",
                      f"missing series: {sorted(needed - set(wide.columns))}")
    wide = wide.dropna(subset=list(needed))
    implied = wide["production_index"] / wide["capacity_index"] * 100
    gap = (implied - wide["utilization_pct"]).abs()
    bad = gap[gap > tolerance]
    return result("utilization_matches_ratio", "pass" if bad.empty else "fail",
                  f"{len(gap) - len(bad)} of {len(gap)} months: utilization = production / "
                  f"capacity x 100 (largest gap {gap.max():.3f} points)",
                  worst_months=bad.sort_values(ascending=False).head(3).round(3).to_dict())


CHECKS = {"utilization_matches_ratio": check_utilization_identity}


# ---------- Source health check ----------

def latest_month(cfg: dict) -> str | None:
    """The newest month published across the configured series (YYYY-MM)."""
    ends = [series_info(cfg, s)["observation_end"] for s in cfg["series"]]
    ends = [e[:7] for e in ends if e]
    return max(ends) if ends else None


def check_source(cfg: dict) -> int:
    """Confirm every series exists, and show when each was last updated."""
    problems = 0
    for series_id, meta in cfg["series"].items():
        try:
            info = series_info(cfg, series_id)
            print(f"  {series_id:<14}{meta['metric']:<18}latest {info['observation_end'][:7]}  "
                  f"updated {info['last_updated']}")
            print(f"  {'':<14}{info['title']}")
        except RuntimeError as e:
            problems += 1
            print(f"  {series_id:<14}PROBLEM: {e}")
    return problems
