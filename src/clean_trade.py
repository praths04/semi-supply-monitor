"""
Clean a Census trade snapshot into one standard table, with data quality checks.

Steps (each rule comes from config.CLEANING, not hardcoded):
  0. Standardize the origin column (exports: all / domestic / foreign; imports: all)
  1. Label every row: country, total, region or trade bloc
  2. Check for duplicate records
  3. Reconcile: individual countries must add up to the official total
  4. Check completeness: every product and flow, no gaps between months
  5. Fill months with no row as zero (nothing was traded)
  6. Add derived columns (other transport) and the product lookup

Outputs:
    data/clean/trade_clean.parquet   one row per flow x product x country x month
    data/clean/checks.json           result of every check, for this run

Usage:
    python src/clean_trade.py                 # cleans the newest snapshot
    python src/clean_trade.py <snapshot_dir>  # cleans a specific one
"""

import json
import re
import sys
from pathlib import Path

import pandas as pd

from config import CLEANING, PRODUCTS, PROJECT_ROOT, RELATED_COMPANIES, SNAPSHOT_DIR

CLEAN_DIR = PROJECT_ROOT / "data" / "clean"


def result(name: str, status: str, detail: str, **extra) -> dict:
    """One check result. status: pass, warn or fail (fail stops the pipeline)."""
    return {"check": name, "status": status, "detail": detail, **extra}


# ---------- 0. Origin ----------

def standardize_origin(df: pd.DataFrame, rules: dict) -> pd.DataFrame:
    """Give every row a readable origin. Imports have no split, so they get "all".

    Without this, imports have an empty origin, and pandas silently drops rows with an
    empty grouping key, which broke the reconciliation check.
    """
    if "origin" not in df.columns:
        return df
    origin = df["origin"].map(lambda v: rules["origin_labels"].get(v, v) if pd.notna(v) else v)
    return df.assign(origin=origin.fillna(rules["origin_when_missing"]))


def check_origins_add_up(df: pd.DataFrame, rules: dict) -> dict:
    """For exports, U.S.-made + re-exported must equal the all-origins total."""
    if "origin" not in df.columns or not {"domestic", "foreign"} & set(df["origin"]):
        return result("origins_add_up", "pass", "no origin split in this data")
    col = rules["reconcile_column"]
    totals = df[df["row_type"] == "total"]
    by_origin = totals.pivot_table(index=["flow", "hs6", "month"], columns="origin",
                                   values=col, aggfunc="sum")
    by_origin = by_origin[by_origin.get("domestic").notna() | by_origin.get("foreign").notna()]
    parts = by_origin.get("domestic", 0).fillna(0) + by_origin.get("foreign", 0).fillna(0)
    diff = (parts - by_origin["all"]).abs()
    bad = int((diff > rules["reconcile_tolerance_usd"]).sum())
    return result("origins_add_up", "pass" if bad == 0 else "fail",
                  f"{len(diff) - bad} of {len(diff)} export product-months: "
                  f"U.S.-made + re-exported = all origins")


# ---------- 1. Labels ----------

def label_rows(df: pd.DataFrame, rules: dict) -> pd.DataFrame:
    """Add row_type: country / total / region / trade_bloc, from the code patterns."""
    code = df[rules["entity_column"]]
    row_type = pd.Series("country", index=df.index)
    row_type[code.str.match(rules["bloc_pattern"])] = "trade_bloc"
    row_type[code.str.match(rules["region_pattern"])] = "region"
    row_type[code == rules["total_code"]] = "total"
    return df.assign(row_type=row_type)


def check_labels_against_census(df: pd.DataFrame) -> dict:
    """If Census's own label (SUMMARY_LVL) was pulled, our labels must agree with it.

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


# ---------- 2-4. Checks ----------

def key_columns(df: pd.DataFrame, rules: dict) -> list[str]:
    return [c for c in rules["unique_key"] if c in df.columns]


def check_duplicates(df: pd.DataFrame, rules: dict) -> dict:
    key = key_columns(df, rules)
    dups = int(df.duplicated(key).sum())
    return result("no_duplicate_records", "pass" if dups == 0 else "fail",
                  f"{dups} duplicate records on key {key}")


def check_reconciliation(df: pd.DataFrame, rules: dict) -> dict:
    """Countries must add up to the official total for every flow x product x month."""
    col = rules["reconcile_column"]
    group = [c for c in key_columns(df, rules) if c != rules["entity_column"]]
    countries = df[df["row_type"] == "country"].groupby(group)[col].sum()
    totals = df[df["row_type"] == "total"].set_index(group)[col]
    joined = pd.concat([countries.rename("countries"), totals.rename("official")], axis=1)

    missing_total = int(joined["official"].isna().sum())
    diff = (joined["countries"].fillna(0) - joined["official"]).abs()
    mismatched = joined[diff > rules["reconcile_tolerance_usd"]]
    worst = mismatched.assign(diff=diff).nlargest(3, "diff").reset_index().to_dict("records")

    status = "pass" if len(mismatched) == 0 and missing_total == 0 else "fail"
    return result("countries_add_up_to_total", status,
                  f"{len(joined) - len(mismatched)} of {len(joined)} groups reconcile; "
                  f"{missing_total} groups have no official total row",
                  worst_mismatches=worst)


def check_completeness(df: pd.DataFrame, expected_products=None) -> dict:
    """Every flow x product present, and no gaps between the first and last month."""
    expected_products = PRODUCTS if expected_products is None else expected_products
    months = sorted(df["month"].unique())
    expected = pd.period_range(months[0], months[-1], freq="M").strftime("%Y-%m").tolist()
    gaps = sorted(set(expected) - set(months))
    combos = df.groupby(["flow", "hs6"])["month"].nunique()
    short = combos[combos < len(expected)]
    missing_products = sorted(set(expected_products) - set(df["hs6"]))

    problems = []
    if gaps:
        problems.append(f"months missing entirely: {gaps}")
    if len(short):
        problems.append(f"flow/product combinations missing months: {short.to_dict()}")
    if missing_products:
        problems.append(f"products with no data: {missing_products}")
    detail = "; ".join(problems) or f"all {len(combos)} flow/product combinations cover {len(expected)} months"
    return result("complete_coverage", "fail" if problems else "pass", detail,
                  first_month=months[0], latest_month=months[-1])


# ---------- 5. Fill missing periods ----------

def fill_missing_periods(countries: pd.DataFrame, rules: dict) -> pd.DataFrame:
    """Give every country that ever traded a product a row for every month.

    Months with no row mean nothing was traded, so they get zeros (rules say "zero").
    Filled rows are marked is_filled=True so they can always be told apart.
    """
    if rules["fill_missing_periods"] != "zero":
        return countries.assign(is_filled=False)

    series_key = [c for c in key_columns(countries, rules) if c != "month"]
    entity_key = [c for c in series_key if c != rules["entity_column"]]
    all_months = pd.period_range(countries["month"].min(), countries["month"].max(),
                                 freq="M").strftime("%Y-%m")

    # Every series (flow x product x country [x origin]) gets every month
    series = countries[series_key].drop_duplicates()
    grid = series.merge(pd.DataFrame({"month": all_months}), how="cross")
    filled = grid.merge(countries, on=series_key + ["month"], how="left", indicator=True)
    filled["is_filled"] = filled.pop("_merge") == "left_only"

    value_cols = [c for c in rules["value_columns"] if c in filled.columns]
    filled[value_cols] = filled[value_cols].fillna(0)

    # Carry descriptive text onto the filled rows
    for col in ["country_name", "hs6_desc", "row_type", "summary_level"]:
        if col in filled.columns:
            filled[col] = filled.groupby(series_key)[col].transform("first")
    return filled


# ---------- 6. Derived columns and lookups ----------

def add_derived_columns(df: pd.DataFrame) -> pd.DataFrame:
    other = df["total_value_usd"] - df["air_value_usd"] - df["vessel_value_usd"]
    return df.assign(other_value_usd=other)


def check_other_not_negative(df: pd.DataFrame) -> dict:
    negative = int((df["other_value_usd"] < 0).sum())
    return result("transport_split_consistent", "pass" if negative == 0 else "warn",
                  f"{negative} rows where air + vessel exceed the total")


def add_product_lookup(df: pd.DataFrame) -> pd.DataFrame:
    lookup = pd.DataFrame([
        {"hs6": hs, "stage": info["stage"], "product": info["name"],
         "related_companies": ", ".join(RELATED_COMPANIES.get(hs, []))}
        for hs, info in PRODUCTS.items()
    ])
    return df.merge(lookup, on="hs6", how="left")


# ---------- Run ----------

def latest_snapshot() -> Path:
    snapshots = sorted(p for p in SNAPSHOT_DIR.iterdir() if p.is_dir() and re.match(r"\d{8}T", p.name))
    if not snapshots:
        raise SystemExit(f"No snapshots found in {SNAPSHOT_DIR}. Run pull_trade.py first.")
    return snapshots[-1]


def clean(raw: pd.DataFrame, rules: dict = CLEANING,
          expected_products=None) -> tuple[pd.DataFrame, list[dict]]:
    """The whole cleaning step. Returns the clean country-level table and all check results."""
    df = label_rows(standardize_origin(raw, rules), rules)
    checks = [
        check_labels_against_census(df),
        check_duplicates(df, rules),
        check_reconciliation(df, rules),
        check_origins_add_up(df, rules),
        check_completeness(df, expected_products),
    ]
    countries = df[df["row_type"] == "country"]
    countries = fill_missing_periods(countries, rules)
    countries = add_derived_columns(countries)
    checks.append(check_other_not_negative(countries))
    countries = add_product_lookup(countries)

    filled = int(countries["is_filled"].sum())
    checks.append(result("missing_months_filled", "pass",
                         f"{filled:,} country-months had no row and were filled with zero"))
    return countries, checks


def main() -> None:
    snapshot = Path(sys.argv[1]) if len(sys.argv) > 1 else latest_snapshot()
    raw = pd.read_parquet(snapshot / "trade.parquet")
    print(f"Cleaning snapshot {snapshot.name}: {len(raw):,} raw rows\n")

    clean_df, checks = clean(raw)

    for c in checks:
        mark = {"pass": "PASS", "warn": "WARN", "fail": "FAIL"}[c["status"]]
        print(f"  [{mark}] {c['check']}: {c['detail']}")

    CLEAN_DIR.mkdir(parents=True, exist_ok=True)
    (CLEAN_DIR / "checks.json").write_text(
        json.dumps({"snapshot": snapshot.name, "checks": checks}, indent=2, default=str))

    if any(c["status"] == "fail" for c in checks):
        print("\nAt least one check FAILED. Clean table not written; see data/clean/checks.json")
        sys.exit(1)

    clean_df.to_parquet(CLEAN_DIR / "trade_clean.parquet", index=False)
    print(f"\nWrote {len(clean_df):,} clean country-level rows to {CLEAN_DIR / 'trade_clean.parquet'}")


if __name__ == "__main__":
    main()
