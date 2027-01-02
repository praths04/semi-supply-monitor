"""
Census adapter: the parts of the Census trade source that a config file can't describe.

  fetch               call the Census API, one request per flow x product x year
  prepare             readable origin labels; label rows as country / total / region / bloc
  CHECKS              labels_match_census, origins_add_up (before cleaning)
  POST_CHECKS         transport_split_consistent (on the clean table)
  enrich              "other" transport value; product names and related companies
  align_for_compare   compare pulls made before and after the origin split was added
  check_source        quick health check of the API (python src/check_source.py census_trade)
"""

import time
from datetime import date

import pandas as pd

from adapters.census_api import NoDataYet, call_api, list_variables
from checks import result
from config import PROJECT_ROOT, RELATED_COMPANIES


# ---------- Fetch ----------

def year_chunks(start_month: str) -> list[tuple[str, str]]:
    """Split the range from start_month to today into one request per calendar year."""
    start_year = int(start_month[:4])
    today = date.today()
    chunks = []
    for year in range(start_year, today.year + 1):
        first = start_month if year == start_year else f"{year}-01"
        last = f"{year}-12" if year < today.year else f"{year}-{today.month:02d}"
        chunks.append((first, last))
    return chunks


def plan_fields(cfg: dict) -> tuple[dict, dict]:
    """Decide which fields to pull per flow, based on what the API offers right now.
    Also saves the full field list ("the menu") to docs/census_fields.txt."""
    plan, menu_report, menu_lines = {}, {}, []
    for flow, fcfg in cfg["flows"].items():
        menu = list_variables(cfg["api"], fcfg["endpoint"])
        missing_required = [f for f in fcfg["required"] if f not in menu]
        if missing_required:
            raise SystemExit(f"{flow}: required fields missing from the API: {missing_required}")
        optional_found = {f: name for f, name in fcfg["optional"].items() if f in menu}
        plan[flow] = {**fcfg["required"], **optional_found}
        menu_report[flow] = {
            "optional_found": sorted(optional_found),
            "optional_missing": sorted(set(fcfg["optional"]) - set(optional_found)),
        }
        menu_lines.append(f"===== {fcfg['endpoint']}: {len(menu)} fields =====")
        menu_lines += [f"{name:<22}{menu[name]}" for name in sorted(menu)]
        menu_lines.append("")

    out = PROJECT_ROOT / "docs" / "census_fields.txt"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(menu_lines))
    return plan, menu_report


def pull_one(cfg: dict, flow: str, fields: dict, hs: str, first: str, last: str) -> pd.DataFrame:
    fcfg = cfg["flows"][flow]
    df = call_api(cfg["api"], fcfg["endpoint"], {
        "get": ",".join(fields),
        "time": f"from {first} to {last}",
        fcfg["commodity_var"]: hs,
        "COMM_LVL": "HS6",
    })
    df = df[list(fields) + ["time"]].rename(columns={**fields, "time": "month"})
    df.insert(0, "flow", flow)
    return df


def fetch(cfg: dict) -> tuple[pd.DataFrame, dict]:
    """Pull every flow x product x year. Returns the table and details for the manifest."""
    chunks = year_chunks(cfg["start_month"])
    plan, menu_report = plan_fields(cfg)
    for flow, rep in menu_report.items():
        print(f"{flow}: optional fields found {rep['optional_found']}")
        if rep["optional_missing"]:
            print(f"{flow}: optional fields not offered {rep['optional_missing']}")
    print(f"\n{len(cfg['flows'])} flows x {len(cfg['products'])} products x {len(chunks)} years\n")

    frames, log = [], []
    for flow in cfg["flows"]:
        for hs in cfg["products"]:
            for first, last in chunks:
                t0 = time.time()
                entry = {"flow": flow, "hs6": hs, "from": first, "to": last}
                try:
                    df = pull_one(cfg, flow, plan[flow], hs, first, last)
                    frames.append(df)
                    entry.update(status="ok", rows=len(df))
                except NoDataYet:
                    entry.update(status="no_data", rows=0)
                except RuntimeError as e:
                    entry.update(status="error", rows=0, error=str(e)[:300])
                entry["seconds"] = round(time.time() - t0, 1)
                log.append(entry)
                print(f"  {flow:<8}{hs}  {first}..{last}  {entry['status']:<8}{entry['rows']:>7} rows")

    if not frames:
        raise SystemExit("Nothing was pulled. Check the errors above.")

    data = pd.concat(frames, ignore_index=True)
    for col in data.columns:
        if col not in cfg["text_columns"] and col != "flow":
            data[col] = pd.to_numeric(data[col], errors="coerce")

    details = {
        "start_month": cfg["start_month"],
        "fields": menu_report,
        "latest_period_by_flow": data.groupby("flow")["month"].max().to_dict(),
        "errors": [e for e in log if e["status"] == "error"],
        "requests": log,
    }
    return data, details


# ---------- Prepare ----------

def standardize_origin(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Give every row a readable origin (all / domestic / foreign). Imports have no split,
    so they get "all". Also used for pulls made before the origin field was added.

    Without this, imports have an empty origin, and pandas silently drops rows with an
    empty grouping value, which broke the reconciliation check (Nov 2026).
    """
    rules = cfg["origin"]
    df = df if "origin" in df.columns else df.assign(origin=None)
    origin = df["origin"].map(lambda v: rules["labels"].get(v, v) if pd.notna(v) else v)
    return df.assign(origin=origin.fillna(rules["when_missing"]))


def label_rows(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Add row_type: country / total / region / trade_bloc, from Census's code patterns."""
    rules = cfg["row_types"]
    code = df["country_code"]
    row_type = pd.Series("country", index=df.index)
    row_type[code.str.match(rules["bloc_pattern"])] = "trade_bloc"
    row_type[code.str.match(rules["region_pattern"])] = "region"
    row_type[code == rules["total_code"]] = "total"
    return df.assign(row_type=row_type)


def prepare(raw: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    return label_rows(standardize_origin(raw, cfg), cfg)


# ---------- Census-only checks ----------

def check_labels_against_census(df: pd.DataFrame, cfg: dict) -> dict:
    """Our labels must agree with Census's own (SUMMARY_LVL), if it was pulled.

    Census marks single countries AND the overall total as DET ("detail"), and regions and
    trade blocs as CGP ("country grouping").
    """
    if "summary_level" not in df.columns:
        return result("labels_match_census", "warn", "SUMMARY_LVL not pulled; using code patterns only")
    ours_detail = df["row_type"].isin(["country", "total"])
    census_detail = df["summary_level"] == "DET"
    mismatches = int((ours_detail != census_detail).sum())
    status = "pass" if mismatches == 0 else "fail"
    return result("labels_match_census", status, f"{mismatches} rows where our label disagrees with Census")


def check_origins_add_up(df: pd.DataFrame, cfg: dict) -> dict:
    """For exports, U.S.-made + re-exported must equal the all-origins total."""
    if "origin" not in df.columns or not {"domestic", "foreign"} & set(df["origin"]):
        return result("origins_add_up", "pass", "no origin split in this data")
    col = cfg["reconcile"]["value_column"]
    tolerance = cfg["reconcile"]["tolerance_usd"]
    totals = df[df["row_type"] == "total"]
    by_origin = totals.pivot_table(index=["flow", "hs6", "month"], columns="origin",
                                   values=col, aggfunc="sum")
    by_origin = by_origin[by_origin.get("domestic").notna() | by_origin.get("foreign").notna()]
    parts = by_origin.get("domestic", 0).fillna(0) + by_origin.get("foreign", 0).fillna(0)
    diff = (parts - by_origin["all"]).abs()
    bad = int((diff > tolerance).sum())
    return result("origins_add_up", "pass" if bad == 0 else "fail",
                  f"{len(diff) - bad} of {len(diff)} export product-months: "
                  f"U.S.-made + re-exported = all origins")


def check_other_not_negative(df: pd.DataFrame, cfg: dict) -> dict:
    """Air + vessel can't exceed the total (the remainder is truck, rail, mail, etc.)."""
    negative = int((df["other_value_usd"] < 0).sum())
    return result("transport_split_consistent", "pass" if negative == 0 else "warn",
                  f"{negative} rows where air + vessel exceed the total")


CHECKS = {
    "labels_match_census": check_labels_against_census,
    "origins_add_up": check_origins_add_up,
}
POST_CHECKS = {
    "transport_split_consistent": check_other_not_negative,
}


# ---------- Enrich ----------

def enrich(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Add "other" transport value, product names and stages, and related companies."""
    df = df.assign(other_value_usd=df["total_value_usd"] - df["air_value_usd"] - df["vessel_value_usd"])
    lookup = pd.DataFrame([
        {"hs6": hs, "stage": info["stage"], "product": info["name"],
         "related_companies": ", ".join(RELATED_COMPANIES.get(hs, []))}
        for hs, info in cfg["products"].items()
    ])
    return df.merge(lookup, on="hs6", how="left")


# ---------- Revision tracking ----------

def align_for_compare(old: pd.DataFrame, new: pd.DataFrame, cfg: dict):
    """Make two pulls comparable. If the older pull has no origin split, leave out the newer
    pull's U.S.-made and re-export rows: they are extra detail we started pulling, not
    changes Census made."""
    older_had_split = "origin" in old.columns and old["origin"].notna().any()
    old, new = standardize_origin(old, cfg), standardize_origin(new, cfg)
    if not older_had_split:
        new = new[new["origin"] == cfg["origin"]["when_missing"]]
    return old, new


# ---------- Source health check ----------

def recent_months(n: int = 6) -> list[str]:
    """The last n months before the current one, newest first."""
    y, m = date.today().year, date.today().month
    out = []
    for _ in range(n):
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        out.append(f"{y}-{m:02d}")
    return out


def latest_month(cfg: dict, verbose: bool = False) -> str | None:
    """The newest month Census has published imports for (one small request per month,
    newest first, over the last 6 months). None if none of them has data."""
    imports = cfg["flows"]["imports"]
    first_product = next(iter(cfg["products"]))
    for month in recent_months():
        try:
            call_api(cfg["api"], imports["endpoint"], {
                "get": "GEN_VAL_MO", "time": month,
                imports["commodity_var"]: first_product, "COMM_LVL": "HS6"})
            return month
        except NoDataYet:
            if verbose:
                print(f"   {month}: not published yet")
    return None


def check_source(cfg: dict) -> int:
    """Confirm required fields exist, find the latest published month, and check every
    product returns data for it. Returns the number of problems."""
    problems = 0
    print("1) Checking required fields exist")
    for flow, fcfg in cfg["flows"].items():
        available = list_variables(cfg["api"], fcfg["endpoint"])
        missing = [f for f in fcfg["required"] if f not in available]
        if missing:
            problems += 1
            print(f"   {flow}: MISSING {missing}")
        else:
            print(f"   {flow}: all {len(fcfg['required'])} required fields found")

    print("\n2) Finding the latest published month")
    imports = cfg["flows"]["imports"]
    try:
        latest = latest_month(cfg, verbose=True)
    except RuntimeError as e:
        print(f"   STOPPED: {e}")
        return problems + 1
    if latest is None:
        print("   No data found in the last 6 months.")
        return problems + 1
    print(f"   Latest published month: {latest}")

    print(f"\n3) Checking each product returns imports for {latest}")
    for hs, info in cfg["products"].items():
        try:
            df = call_api(cfg["api"], imports["endpoint"], {
                "get": "CTY_CODE,GEN_VAL_MO", "time": latest,
                imports["commodity_var"]: hs, "COMM_LVL": "HS6"})
            total = df.loc[df["CTY_CODE"] == "-", "GEN_VAL_MO"]
            total_m = float(total.iloc[0]) / 1e6 if len(total) else float("nan")
            print(f"   {hs}  {info['name'][:45]:<47}{len(df):>5} rows  ${total_m:,.1f}M")
        except (NoDataYet, RuntimeError) as e:
            problems += 1
            print(f"   {hs}  {info['name'][:45]:<47}PROBLEM: {str(e)[:100]}")
    return problems
