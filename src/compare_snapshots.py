"""
Compare two pulls (snapshots) of the same data and report what changed.

Census revises past months after first publishing them. Every pull re-downloads the full
history, so comparing an older pull with a newer one shows exactly what changed. Every
record is put in one of these classes:

    unchanged      in both pulls, same values
    revised        in both pulls, at least one value changed
    new_month      only in the newer pull, in a month the older pull didn't have yet
                   (normal: Census published a new month)
    new_record     only in the newer pull, in a month the older pull already had
                   (a late addition to a published month: a revision)
    removed        only in the older pull (unusual: either Census deleted a record or our
                   pull lost data, so it is flagged as a warning)

Raw snapshots are compared, not the clean table, because the raw data is what Census
actually published.

Outputs (in data/revisions/):
    <old>_vs_<new>_changes.csv   every revised, new_record and removed record, old and new values
    <old>_vs_<new>_report.md     readable summary
    <old>_vs_<new>_summary.json  the same summary, for programs
    first_seen.csv               when each month first appeared in our pulls (data freshness)

Usage:
    python src/compare_snapshots.py               # the two newest snapshots
    python src/compare_snapshots.py <old> <new>   # two specific snapshot folder names
"""

import json
import re
import sys
from pathlib import Path

import pandas as pd

from config import CLEANING, PROJECT_ROOT, SNAPSHOT_DIR

REVISION_DIR = PROJECT_ROOT / "data" / "revisions"
KEY = ["flow", "hs6", "country_code", "month", "origin"]


# ---------- Loading ----------

def list_snapshots() -> list[Path]:
    return sorted(p for p in SNAPSHOT_DIR.iterdir() if p.is_dir() and re.match(r"\d{8}T", p.name))


def standardize(raw: pd.DataFrame, rules: dict = CLEANING) -> pd.DataFrame:
    """Make snapshots from different versions of the pull comparable.

    Pulls made before the origin split (DF) was added have no origin column. Their export
    rows are the all-origins figures, so they get origin "all", like imports.
    """
    df = raw.copy()
    if "origin" not in df.columns:
        df["origin"] = None
    df["origin"] = df["origin"].map(lambda v: rules["origin_labels"].get(v, v) if pd.notna(v) else v)
    df["origin"] = df["origin"].fillna(rules["origin_when_missing"])
    return df


def value_columns(old: pd.DataFrame, new: pd.DataFrame, rules: dict = CLEANING) -> list[str]:
    """Numbers to compare: the value columns that both pulls have."""
    return [c for c in rules["value_columns"] if c in old.columns and c in new.columns]


# ---------- Comparing ----------

def compare(old: pd.DataFrame, new: pd.DataFrame, rules: dict = CLEANING) -> pd.DataFrame:
    """Return one row per record with its class and old/new values.

    Only like is compared with like: if the older pull has no origin split, the newer pull's
    U.S.-made and re-export rows are left out, because they are extra detail we started
    pulling, not changes Census made.
    """
    older_had_split = "origin" in old.columns and old["origin"].notna().any()
    old, new = standardize(old, rules), standardize(new, rules)
    if not older_had_split:
        new = new[new["origin"] == rules["origin_when_missing"]]
    values = value_columns(old, new, rules)

    merged = old[KEY + values].merge(new[KEY + values], on=KEY, how="outer",
                                     suffixes=("_old", "_new"), indicator=True)

    old_months = set(old["month"])
    changed = pd.Series(False, index=merged.index)
    for col in values:
        a, b = merged[f"{col}_old"], merged[f"{col}_new"]
        changed |= ~((a == b) | (a.isna() & b.isna()))

    status = pd.Series("unchanged", index=merged.index)
    status[(merged["_merge"] == "both") & changed] = "revised"
    only_new = merged["_merge"] == "right_only"
    status[only_new & merged["month"].isin(old_months)] = "new_record"
    status[only_new & ~merged["month"].isin(old_months)] = "new_month"
    status[merged["_merge"] == "left_only"] = "removed"

    merged = merged.drop(columns="_merge").assign(status=status)
    main = rules["reconcile_column"]
    merged["change_usd"] = merged[f"{main}_new"].fillna(0) - merged[f"{main}_old"].fillna(0)
    return merged


def summarize(result: pd.DataFrame, old_name: str, new_name: str) -> dict:
    counts = result["status"].value_counts().to_dict()
    for s in ["unchanged", "revised", "new_month", "new_record", "removed"]:
        counts.setdefault(s, 0)

    revisions = result[result["status"].isin(["revised", "new_record"])]
    by_month = (revisions.groupby(["flow", "month"])["change_usd"]
                .agg(records="count", net_change_usd="sum").reset_index()
                .sort_values(["flow", "month"]))

    status = "warn" if counts["removed"] else "pass"
    return {
        "old_snapshot": old_name,
        "new_snapshot": new_name,
        "status": status,
        "counts": counts,
        "new_months": sorted(result.loc[result["status"] == "new_month", "month"].unique().tolist()),
        "revised_months": by_month.to_dict("records"),
    }


# ---------- First seen (data freshness) ----------

def first_seen(snapshots: list[Path]) -> pd.DataFrame:
    """For each flow and month, the first pull in which it appeared.

    This replaces Census's LAST_UPDATE field (which is always "0") and is the starting point
    for detection latency: how long after a month became available did the report flag it.
    """
    rows = []
    for snap in snapshots:
        manifest = json.loads((snap / "manifest.json").read_text())
        months = pd.read_parquet(snap / "trade.parquet", columns=["flow", "month"]).drop_duplicates()
        rows.append(months.assign(first_seen_run=snap.name, first_seen_at=manifest["pulled_at"]))
    seen = pd.concat(rows).sort_values("first_seen_at")
    return seen.drop_duplicates(["flow", "month"]).sort_values(["flow", "month"]).reset_index(drop=True)


# ---------- Report ----------

def readable_report(summary: dict) -> str:
    c = summary["counts"]
    total = sum(c.values())
    lines = [
        f"# Revision report: {summary['old_snapshot']} vs {summary['new_snapshot']}",
        "",
        "| Class | Records | Meaning |",
        "|---|---|---|",
        f"| unchanged | {c['unchanged']:,} | Same in both pulls |",
        f"| revised | {c['revised']:,} | Census changed a value for an existing record |",
        f"| new_record | {c['new_record']:,} | Census added a record to an already published month |",
        f"| new_month | {c['new_month']:,} | Records for a newly published month |",
        f"| removed | {c['removed']:,} | In the older pull only: check for data loss |",
        f"| **total** | **{total:,}** | |",
        "",
    ]
    if summary["new_months"]:
        lines.append(f"Newly published months: {', '.join(summary['new_months'])}")
        lines.append("")
    if summary["revised_months"]:
        lines += ["## Revisions by month", "", "| Flow | Month | Records changed | Net change |",
                  "|---|---|---|---|"]
        lines += [f"| {r['flow']} | {r['month']} | {r['records']:,} | ${r['net_change_usd']:,.0f} |"
                  for r in summary["revised_months"]]
    else:
        lines.append("No revisions: every month the older pull had is identical in the newer pull.")
    if c["removed"]:
        lines += ["", f"**Warning:** {c['removed']:,} records disappeared. Check the newer pull for "
                      "errors before trusting it."]
    return "\n".join(lines) + "\n"


# ---------- Run ----------

def main() -> None:
    snapshots = list_snapshots()
    if len(sys.argv) == 3:
        old_dir, new_dir = SNAPSHOT_DIR / sys.argv[1], SNAPSHOT_DIR / sys.argv[2]
    elif len(snapshots) >= 2:
        old_dir, new_dir = snapshots[-2], snapshots[-1]
    else:
        raise SystemExit("Need at least two snapshots. Run pull_trade.py again later.")

    print(f"Comparing {old_dir.name} (older) with {new_dir.name} (newer)\n")
    result = compare(pd.read_parquet(old_dir / "trade.parquet"),
                     pd.read_parquet(new_dir / "trade.parquet"))
    summary = summarize(result, old_dir.name, new_dir.name)

    REVISION_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{old_dir.name}_vs_{new_dir.name}"
    changes = result[result["status"].isin(["revised", "new_record", "removed"])]
    changes.to_csv(REVISION_DIR / f"{name}_changes.csv", index=False)
    (REVISION_DIR / f"{name}_summary.json").write_text(json.dumps(summary, indent=2, default=str))
    report = readable_report(summary)
    (REVISION_DIR / f"{name}_report.md").write_text(report)
    first_seen(snapshots).to_csv(REVISION_DIR / "first_seen.csv", index=False)

    print(report)
    print(f"Saved to {REVISION_DIR}")


if __name__ == "__main__":
    main()
