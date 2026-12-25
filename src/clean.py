"""
Clean the newest snapshot of a source into one standard table, with data quality checks.

Steps (rules come from sources/<source>.yaml; source-only steps from its adapter):
  1. Prepare: the adapter standardizes and labels the raw rows
  2. Checks before cleaning: duplicates, reconciliation, completeness, plus the adapter's own
  3. Keep only the rows the config asks for (e.g. single countries)
  4. Fill missing periods, if the config says gaps mean zero
  5. Enrich: the adapter adds derived columns and lookups
  6. Checks after cleaning: the adapter's own
If any check fails, the clean table is not written.

Outputs (in data/clean/):
    <source>.parquet               the clean table
    <source>_checks.json           result of every check (for programs)
    <source>_checks_report.md      the same results, readable (for people)

Usage:
    python src/clean.py census_trade                 # newest snapshot
    python src/clean.py census_trade <snapshot_dir>  # a specific one
"""

import json
import sys
from pathlib import Path

import pandas as pd

import checks as universal
from adapters import hook, load_adapter
from config import CLEAN_DIR, list_snapshots, load_source
from reviews import print_open_reviews


def clean(raw: pd.DataFrame, cfg: dict) -> tuple[pd.DataFrame, list[dict]]:
    """The whole cleaning step. Returns the clean table and all check results, in the
    order the config lists the checks."""
    adapter = load_adapter(cfg["adapter"])
    pre_checks = {**universal.CHECKS, **getattr(adapter, "CHECKS", {})}
    post_checks = getattr(adapter, "POST_CHECKS", {})
    unknown = set(cfg["checks"]) - set(pre_checks) - set(post_checks) - {"missing_months_filled"}
    if unknown:
        raise SystemExit(f"Config lists checks that don't exist: {sorted(unknown)}")

    results = {}
    df = hook(adapter, "prepare")(raw, cfg)
    for name in cfg["checks"]:
        if name in pre_checks:
            results[name] = pre_checks[name](df, cfg)

    kept = df[universal.rows_where(df, cfg.get("keep_rows", {}))]
    kept = universal.fill_missing_periods(kept, cfg)
    kept = hook(adapter, "enrich")(kept, cfg)

    for name in cfg["checks"]:
        if name in post_checks:
            results[name] = post_checks[name](kept, cfg)
    if "missing_months_filled" in cfg["checks"]:
        results["missing_months_filled"] = universal.report_filled(kept)

    return kept, [results[name] for name in cfg["checks"]]


def save_table(df: pd.DataFrame, path: Path) -> None:
    """Write a clean table. df.attrs holds working notes for the checks (e.g. SEC's
    nine-month comparisons); they are already in the checks report and are not part of the
    table, so they are dropped (found Dec 24: parquet can't store them)."""
    df = df.copy()
    df.attrs = {}
    df.to_parquet(path, index=False)


def write_readable_report(source: str, snapshot: str, results: list[dict], path: Path) -> None:
    """The check results as a short readable page. What each check means is in
    docs/quality_checks.md."""
    failed = any(c["status"] == "fail" for c in results)
    lines = [
        f"# Data quality report: {source}, snapshot {snapshot}",
        "",
        "**Result: FAILED. The clean table was not written.**" if failed
        else "**Result: all checks passed. The clean table was written.**",
        "",
        "| Check | Result | Detail |",
        "|---|---|---|",
    ]
    lines += [f"| {c['check']} | {c['status'].upper()} | {c['detail']} |" for c in results]
    lines += ["", "What each check means: see docs/quality_checks.md"]
    path.write_text("\n".join(lines) + "\n")


def main() -> None:
    if len(sys.argv) not in (2, 3):
        raise SystemExit("Usage: python src/clean.py <source> [snapshot_dir]")
    cfg = load_source(sys.argv[1])
    source = cfg["name"]
    if "checks" not in cfg:
        raise SystemExit(f"{source} has no data rules yet (key, checks, cleaning rules), so it "
                         f"can't be cleaned. Its pull still works.")
    if len(sys.argv) == 3:
        snapshot = Path(sys.argv[2])
    else:
        snapshots = list_snapshots(source)
        if not snapshots:
            raise SystemExit(f"No snapshots for {source}. Run: python src/pull.py {source}")
        snapshot = snapshots[-1]

    raw = pd.read_parquet(snapshot / "data.parquet")
    print(f"Cleaning {source}, snapshot {snapshot.name}: {len(raw):,} raw rows\n")
    clean_df, results = clean(raw, cfg)

    for c in results:
        print(f"  [{c['status'].upper()}] {c['check']}: {c['detail']}")

    CLEAN_DIR.mkdir(parents=True, exist_ok=True)
    (CLEAN_DIR / f"{source}_checks.json").write_text(
        json.dumps({"source": source, "snapshot": snapshot.name, "checks": results},
                   indent=2, default=str))
    write_readable_report(source, snapshot.name, results, CLEAN_DIR / f"{source}_checks_report.md")

    if any(c["status"] == "fail" for c in results):
        print(f"\nAt least one check FAILED. Clean table not written; see "
              f"data/clean/{source}_checks_report.md")
        sys.exit(1)

    out = CLEAN_DIR / f"{source}.parquet"
    save_table(clean_df, out)
    print(f"\nWrote {len(clean_df):,} clean rows to {out}")
    print_open_reviews(source)


if __name__ == "__main__":
    main()
