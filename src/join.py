"""
Join clean tables into one, as a joins/<name>.yaml config describes.

A join keeps every row of its base table and only adds columns from lookup tables. The
classic join mistakes are turned into checks that run every time:
  one_value_per_match   each lookup gives one answer per match (else rows would multiply)
  rows_unchanged        no rows gained or lost
  totals_unchanged      the base table's totals (e.g. trade dollars) are identical after
  every_row_matched     every row found its lookup value, where the config requires it
  covers_periods        a lookup that applies to a row has values for that row's period
If any check fails, the joined table is not written.

Outputs (in data/joined/):
    <output>.parquet               the joined table
    <output>_checks.json           result of every check
    <output>_checks_report.md      the same, readable
  and data/exports/<output>_<latest month>.csv, a small copy to open in a spreadsheet

Usage:
    python src/join.py trade_capacity
"""

import json
import sys

import pandas as pd
import yaml

from checks import result
from config import CLEAN_DIR, PROJECT_ROOT

JOINS_DIR = PROJECT_ROOT / "joins"
JOINED_DIR = PROJECT_ROOT / "data" / "joined"
EXPORTS_DIR = PROJECT_ROOT / "data" / "exports"      # copies to open in a spreadsheet (not tracked)


def load_join(name: str) -> dict:
    path = JOINS_DIR / f"{name}.yaml"
    if not path.exists():
        raise SystemExit(f"No join config at {path}")
    return yaml.safe_load(path.read_text())


def examples(df: pd.DataFrame, columns: list[str], n: int = 5) -> str:
    rows = df[columns].drop_duplicates().head(n).astype(str).agg(" / ".join, axis=1)
    return ", ".join(rows)


# ---------- Lookups ----------

def prepare_lookup(lookup: dict, table: pd.DataFrame) -> tuple[pd.DataFrame, list[str], dict]:
    """The lookup table reduced to: match columns (named as in the base) + new columns.
    Returns (table, new column names, the one_value_per_match check)."""
    base_cols, lookup_cols = list(lookup["match"]), list(lookup["match"].values())
    if "spread" in lookup:                         # long table -> one column per name
        s = lookup["spread"]
        wide = table.pivot_table(index=lookup_cols, columns=s["names"], values=s["values"],
                                 aggfunc="count").reset_index()
        counts = wide.drop(columns=lookup_cols)
        repeated = int((counts > 1).to_numpy().sum())
        wide = table.pivot_table(index=lookup_cols, columns=s["names"], values=s["values"],
                                 aggfunc="first").reset_index()
        wide.columns = [c if c in lookup_cols else f"{s.get('prefix', '')}{c}" for c in wide.columns]
        new = [c for c in wide.columns if c not in lookup_cols]
        out = wide.rename(columns=dict(zip(lookup_cols, base_cols)))
    else:
        out = (table[lookup_cols + list(lookup["take"])]
               .rename(columns={**dict(zip(lookup_cols, base_cols)), **lookup["take"]})
               .drop_duplicates())
        new = list(lookup["take"].values())
        repeated = int(out.duplicated(base_cols).sum())
    name = f"one_value_per_match ({lookup['name']})"
    if repeated:
        dup = out[out.duplicated(base_cols, keep=False)]
        check = result(name, "fail", f"{repeated} match(es) have more than one value, e.g. "
                                     f"{examples(dup, base_cols)}; the join would multiply rows")
    else:
        check = result(name, "pass", f"{len(out):,} {' + '.join(base_cols)} values, one answer each")
    return out, new, check


# ---------- The join ----------

def needed_rows(lookup: dict, table: pd.DataFrame, base: pd.DataFrame) -> pd.DataFrame:
    """Only the lookup rows the base can match. The concordance has 30,000 codes, and some
    unrelated ones point to two industries; that only matters for codes we actually join."""
    keys = base[list(lookup["match"])].drop_duplicates()
    keys.columns = list(lookup["match"].values())
    return table.merge(keys, on=list(keys.columns), how="inner")


def join(base: pd.DataFrame, cfg: dict, tables: dict[str, pd.DataFrame]) -> tuple[pd.DataFrame, list[dict]]:
    results = []
    df = base.copy()
    for lookup in cfg["lookups"]:
        table, new, check = prepare_lookup(lookup, needed_rows(lookup, tables[lookup["from"]], df))
        results.append(check)
        if check["status"] == "fail":
            return df, results                        # merging would multiply rows
        match = list(lookup["match"])
        df = df.merge(table, on=match, how="left")
        unmatched = df[new].isna().all(axis=1)
        if lookup.get("every_row_must_match"):
            name = f"every_row_matched ({lookup['name']})"
            results.append(
                result(name, "fail", f"{int(unmatched.sum()):,} rows found no {lookup['name']}: "
                                     f"{examples(df[unmatched], match)}")
                if unmatched.any() else
                result(name, "pass", f"all {len(df):,} rows found their {lookup['name']}"))
        if "applies_when" in lookup:
            rule = lookup["applies_when"]
            applies = df[rule["column"]].astype(str).str.startswith(str(rule["starts_with"]))
            df.loc[~applies, new] = pd.NA
            df[lookup["flag"]] = applies
        else:
            applies = pd.Series(True, index=df.index)
        if lookup.get("must_cover_periods"):
            name = f"covers_periods ({lookup['name']})"
            gaps = df[applies & df[new].isna().any(axis=1)]
            results.append(
                result(name, "fail", f"{len(gaps):,} rows where {lookup['name']} applies have no values, "
                                     f"for {examples(gaps, match)}")
                if len(gaps) else
                result(name, "pass", f"{int(applies.sum()):,} rows where {lookup['name']} applies all "
                                     f"have values ({df.loc[applies, match[0]].nunique()} "
                                     f"{match[0]} values)" if applies.any() else "no rows where it applies"))
    results.append(
        result("rows_unchanged", "pass", f"{len(df):,} rows before and after")
        if len(df) == len(base) else
        result("rows_unchanged", "fail", f"{len(base):,} rows before, {len(df):,} after"))
    for col in cfg.get("totals", []):
        before, after = base[col].sum(), df[col].sum()
        results.append(
            result(f"totals_unchanged ({col})", "pass", f"{before:,.0f} before and after")
            if before == after else
            result(f"totals_unchanged ({col})", "fail", f"{before:,.0f} before, {after:,.0f} after"))
    return df, results


# ---------- Running it ----------

def write_report(cfg: dict, results: list[dict], path) -> None:
    lines = [f"# Join checks: {cfg['name']}", "", cfg["description"].strip(), "",
             "| Status | Check | Detail |", "|---|---|---|"]
    lines += [f"| {r['status'].upper()} | {r['check']} | {r['detail']} |" for r in results]
    lines += ["", "What each check means: see the docstring of src/join.py and docs/quality_checks.md"]
    path.write_text("\n".join(lines) + "\n")


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python src/join.py <join name>   (a file in joins/)")
    cfg = load_join(sys.argv[1])
    needed = [cfg["base"]] + [lk["from"] for lk in cfg["lookups"]]
    missing = [n for n in needed if not (CLEAN_DIR / f"{n}.parquet").exists()]
    if missing:
        raise SystemExit(f"Clean these first: " + ", ".join(f"python src/clean.py {n}" for n in missing))
    tables = {n: pd.read_parquet(CLEAN_DIR / f"{n}.parquet") for n in needed}
    print(f"Joining {cfg['name']}: base {cfg['base']} ({len(tables[cfg['base']]):,} rows)\n")
    df, results = join(tables[cfg["base"]], cfg, tables)
    for r in results:
        print(f"  [{r['status'].upper()}] {r['check']}: {r['detail']}")
    JOINED_DIR.mkdir(parents=True, exist_ok=True)
    out = cfg["output"]
    (JOINED_DIR / f"{out}_checks.json").write_text(json.dumps(results, indent=2, default=str))
    write_report(cfg, results, JOINED_DIR / f"{out}_checks_report.md")
    if any(r["status"] == "fail" for r in results):
        raise SystemExit(f"\nA check failed, so the joined table was not written. "
                         f"See data/joined/{out}_checks_report.md")
    df.to_parquet(JOINED_DIR / f"{out}.parquet", index=False)
    print(f"\nWrote {len(df):,} joined rows to data/joined/{out}.parquet")
    # A small copy to open in Numbers or Excel: the latest month only
    date = next((lk["match"] for lk in cfg["lookups"] if "month" in lk["match"]), None)
    if date:
        latest = df["month"].max()
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        df[df["month"] == latest].to_csv(EXPORTS_DIR / f"{out}_{latest}.csv", index=False)
        print(f"A copy of {latest} to look at: data/exports/{out}_{latest}.csv")


if __name__ == "__main__":
    main()
