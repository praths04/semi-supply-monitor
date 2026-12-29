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

def rows_matching(df: pd.DataFrame, where: dict | None) -> pd.DataFrame:
    for column, value in (where or {}).items():
        df = df[df[column] == value]
    return df


def quarter_of(months: pd.Series) -> pd.Series:
    """'2026-09' -> '2026Q3' (calendar quarters, the same format as the SEC table)."""
    quarters = pd.PeriodIndex(months.astype(str), freq="M").asfreq("Q").astype(str)
    return pd.Series(quarters, index=months.index)


def complete_quarters(lookup: dict, table: pd.DataFrame) -> set[str]:
    """Quarters with all 3 months in the lookup table (after its filter)."""
    q = lookup["to_quarter"]
    rows = rows_matching(table, lookup.get("where"))
    months = pd.Series(rows[q["from"]].unique())
    counts = quarter_of(months).value_counts() if len(months) else pd.Series(dtype=int)
    return set(counts[counts == 3].index)


def aggregate(lookup: dict, table: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """Months -> calendar quarters, one row per `by` group, only for complete quarters."""
    q = lookup["to_quarter"]
    rows = rows_matching(table, lookup.get("where")).copy()
    rows[q["new"]] = quarter_of(rows[q["from"]])
    complete = complete_quarters(lookup, table)
    rows = rows[rows[q["new"]].isin(complete)]
    by = lookup["by"]
    parts = []
    for name, spec in lookup["columns"].items():
        part = rows_matching(rows, spec.get("where"))
        if "sum" in spec:
            parts.append(part.groupby(by)[spec["sum"]].sum(min_count=1).rename(name))
        else:                                      # one value per month, then the mean
            monthly = part.drop_duplicates(by + [q["from"]])
            parts.append(monthly.groupby(by)[spec["mean_of_months"]].mean().rename(name))
    keys = rows[by].drop_duplicates().set_index(by)
    out = keys.join(parts, how="left").reset_index()
    return out, list(lookup["columns"])


def prepare_lookup(lookup: dict, table: pd.DataFrame) -> tuple[pd.DataFrame, list[str], dict]:
    """The lookup table reduced to: match columns (named as in the base) + new columns.
    Returns (table, new column names, the one_value_per_match check)."""
    if "assign" in lookup:                         # a fixed lookup written in the config
        a = lookup["assign"]
        out = pd.DataFrame({a["from_column"]: list(a["values"]),
                            a["new_column"]: [str(v) for v in a["values"].values()]})
        return out, [a["new_column"]], result(f"one_value_per_match ({lookup['name']})", "pass",
                                              f"{len(out)} {a['from_column']} values, one answer each")
    base_cols, lookup_cols = list(lookup["match"]), list(lookup["match"].values())
    if "by" in lookup:                             # add months up into quarters
        out, new = aggregate(lookup, table)
        repeated = int(out.duplicated(lookup_cols).sum())
        out = out.rename(columns=dict(zip(lookup_cols, base_cols)))
    elif "spread" in lookup:                       # long table -> one column per name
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


def spread_base(base: pd.DataFrame, spec: dict) -> tuple[pd.DataFrame, dict]:
    """A long base (one row per metric) -> one row per index, one column per metric."""
    repeated = int(base.duplicated(spec["index"] + [spec["names"]]).sum())
    wide = base.pivot_table(index=spec["index"], columns=spec["names"], values=spec["values"],
                            aggfunc="first").reset_index()
    wide.columns.name = None
    check = (result("one_value_per_match (base)", "fail",
                    f"{repeated} {' + '.join(spec['index'])} + {spec['names']} repeated")
             if repeated else
             result("one_value_per_match (base)", "pass",
                    f"{len(base):,} rows became {len(wide):,} rows, one per {' + '.join(spec['index'])}"))
    return wide, check


def base_total(long: pd.DataFrame, cfg: dict, col: str) -> float:
    """A total as it was in the base table, before any reshaping."""
    spec = cfg.get("base_spread")
    if spec and col == spec["values"]:             # all the numbers that were spread out
        return long[spec["values"]].sum()
    if spec:
        return long.loc[long[spec["names"]] == col, spec["values"]].sum()
    return long[col].sum()


def joined_total(df: pd.DataFrame, long: pd.DataFrame, cfg: dict, col: str) -> float:
    """The same total after the join. For the column a spread base's numbers came from
    (e.g. SEC's value), that is the sum of the columns they were spread into."""
    spec = cfg.get("base_spread")
    if spec and col == spec["values"]:
        spread_into = [c for c in long[spec["names"]].unique() if c in df.columns]
        return df[spread_into].sum().sum()
    return df[col].sum()


def join(base: pd.DataFrame, cfg: dict, tables: dict[str, pd.DataFrame]) -> tuple[pd.DataFrame, list[dict]]:
    results = []
    long = base
    if "base_spread" in cfg:
        base, check = spread_base(long, cfg["base_spread"])
        results.append(check)
        if check["status"] == "fail":
            return base, results
    df = base.copy()
    for lookup in cfg["lookups"]:
        source = tables.get(lookup.get("from"))
        if "by" in lookup:
            table, new, check = prepare_lookup(lookup, source)
        elif "assign" in lookup:
            table, new, check = prepare_lookup(lookup, None)
        else:
            table, new, check = prepare_lookup(lookup, needed_rows(lookup, source, df))
        results.append(check)
        if check["status"] == "fail":
            return df, results                        # merging would multiply rows
        match = list(lookup["match"]) if "match" in lookup else [lookup["assign"]["from_column"]]
        df = df.merge(table, on=match, how="left")
        unmatched = df[new].isna().all(axis=1)
        if lookup.get("every_row_must_match"):
            name = f"every_row_matched ({lookup['name']})"
            results.append(
                result(name, "fail", f"{int(unmatched.sum()):,} rows found no {lookup['name']}: "
                                     f"{examples(df[unmatched], match)}")
                if unmatched.any() else
                result(name, "pass", f"all {len(df):,} rows found their {lookup['name']}"))
        if "by" in lookup:
            complete = complete_quarters(lookup, source)
            new_q = lookup["to_quarter"]["new"]          # the lookup's name for the quarter;
            qcol = next((b for b, l in lookup["match"].items() if l == new_q), new_q)   # the base's
            df[lookup["flag"]] = df[qcol].isin(complete)
            rows = rows_matching(source, lookup.get("where"))
            in_complete = quarter_of(rows[lookup["to_quarter"]["from"]]).isin(complete).to_numpy()
            for name, spec in lookup["columns"].items():
                if "sum" not in spec:
                    continue
                part = rows_matching(rows[in_complete], spec.get("where"))
                group = lookup["by"][0]                    # e.g. hs6: only the products joined
                used = df[group].unique()
                before = part[part[group].isin(used)][spec["sum"]].sum()
                after = table[table[group].isin(used)][name].sum()
                label = f"quarters_add_up_to_months ({name})"
                results.append(
                    result(label, "pass", f"{before:,.0f} in the months = {after:,.0f} in the quarters "
                                          f"({len(complete)} complete quarters)")
                    if abs(before - after) < 0.5 else
                    result(label, "fail", f"{before:,.0f} in the months, {after:,.0f} in the quarters"))
            missing = sorted(set(df.loc[~df[lookup["flag"]], qcol]))
            results.append(result(f"incomplete_quarters_left_empty ({lookup['name']})", "pass",
                                  f"{len(missing)} quarter(s) without all 3 months are flagged and "
                                  f"left empty: {', '.join(missing) or 'none'}"))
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
        result("rows_unchanged", "pass", f"{len(df):,} rows before and after the lookups")
        if len(df) == len(base) else
        result("rows_unchanged", "fail", f"{len(base):,} rows before, {len(df):,} after"))
    for col in cfg.get("totals", []):
        before, after = base_total(long, cfg, col), joined_total(df, long, cfg, col)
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
    where = {cfg["base"]: CLEAN_DIR}
    where.update({lk["from"]: JOINED_DIR if lk.get("folder") == "joined" else CLEAN_DIR
                  for lk in cfg["lookups"] if "from" in lk})
    missing = [n for n, folder in where.items() if not (folder / f"{n}.parquet").exists()]
    if missing:
        raise SystemExit("Build these first: " + ", ".join(
            f"python src/{'join' if where[n] == JOINED_DIR else 'clean'}.py {n}" for n in missing))
    tables = {n: pd.read_parquet(folder / f"{n}.parquet") for n, folder in where.items()}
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
    date = next((lk["match"] for lk in cfg["lookups"] if "month" in lk.get("match", {})), None)
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    if not date:                                   # small table: the whole of it
        df.to_csv(EXPORTS_DIR / f"{out}.csv", index=False)
        print(f"A copy to look at: data/exports/{out}.csv")
    else:
        latest = df["month"].max()
        df[df["month"] == latest].to_csv(EXPORTS_DIR / f"{out}_{latest}.csv", index=False)
        print(f"A copy of {latest} to look at: data/exports/{out}_{latest}.csv")


if __name__ == "__main__":
    main()
