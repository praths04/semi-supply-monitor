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

Raw snapshots are compared, not the clean table, because the raw data is what the source
actually published. The record key and value columns come from the source's config; the
adapter can make two pulls comparable when the pull itself changed (align_for_compare).

Outputs (in data/revisions/<source>/):
    <old>_vs_<new>_changes.csv   every revised, new_record and removed record, old and new values
    <old>_vs_<new>_report.md     readable summary
    <old>_vs_<new>_summary.json  the same summary, for programs
    first_seen.csv               when each month first appeared in our pulls (data freshness)

Usage:
    python src/compare_snapshots.py census_trade               # the two newest snapshots
    python src/compare_snapshots.py census_trade <old> <new>   # two snapshot folder names
"""

import json
import sys
from pathlib import Path

import pandas as pd

from adapters import hook, load_adapter
from config import REVISION_DIR, list_snapshots, load_source, snapshot_dir


def value_columns(old: pd.DataFrame, new: pd.DataFrame, cfg: dict) -> list[str]:
    """Numbers to compare: the config's value columns that both pulls have."""
    return [c for c in cfg["value_columns"] if c in old.columns and c in new.columns]


# ---------- Comparing ----------

def compare(old: pd.DataFrame, new: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Return one row per record with its class and old/new values."""
    adapter = load_adapter(cfg["adapter"])
    old, new = hook(adapter, "align_for_compare")(old, new, cfg)
    key, date_col = cfg["key"], cfg["date_column"]
    values = value_columns(old, new, cfg)

    merged = old[key + values].merge(new[key + values], on=key, how="outer",
                                     suffixes=("_old", "_new"), indicator=True)

    # Reference tables (e.g. the concordance) have no date: anything new is a new record
    old_periods = set(old[date_col]) if date_col else set()
    changed = pd.Series(False, index=merged.index)
    for col in values:
        a, b = merged[f"{col}_old"], merged[f"{col}_new"]
        changed |= ~((a == b) | (a.isna() & b.isna()))

    status = pd.Series("unchanged", index=merged.index)
    status[(merged["_merge"] == "both") & changed] = "revised"
    only_new = merged["_merge"] == "right_only"
    if date_col:
        status[only_new & merged[date_col].isin(old_periods)] = "new_record"
        status[only_new & ~merged[date_col].isin(old_periods)] = "new_month"
    else:
        status[only_new] = "new_record"
    status[merged["_merge"] == "left_only"] = "removed"

    merged = merged.drop(columns="_merge").assign(status=status)
    main = cfg["value_columns"][0]
    if pd.api.types.is_numeric_dtype(merged[f"{main}_new"]):
        merged["change"] = merged[f"{main}_new"].fillna(0) - merged[f"{main}_old"].fillna(0)
    else:
        merged["change"] = float("nan")   # text values (e.g. an industry code): no arithmetic
    return merged


def summarize(result: pd.DataFrame, old_name: str, new_name: str,
              group: list[str] | None = None, date_col: str = "month") -> dict:
    """Counts per class, plus revisions grouped by the config's revision_group
    (e.g. flow x month for Census, series x month for the Fed)."""
    group = [c for c in (group or [date_col]) if c in result.columns]
    counts = result["status"].value_counts().to_dict()
    for s in ["unchanged", "revised", "new_month", "new_record", "removed"]:
        counts.setdefault(s, 0)

    revisions = result[result["status"].isin(["revised", "new_record"])]
    by_month = (revisions.groupby(group)["change"]
                .agg(records="count", net_change=lambda c: c.sum(min_count=1)).reset_index()
                .sort_values(group))

    status = "warn" if counts["removed"] else "pass"
    return {
        "old_snapshot": old_name,
        "new_snapshot": new_name,
        "status": status,
        "counts": counts,
        "date_column": date_col,
        "new_months": (sorted(result.loc[result["status"] == "new_month", date_col].unique().tolist())
                       if date_col and date_col in result.columns else []),
        "revised_months": by_month.to_dict("records"),
    }


# ---------- First seen (data freshness) ----------

def first_seen(snapshots: list[Path], cfg: dict) -> pd.DataFrame:
    """For each series and period, the first pull in which it appeared.

    This replaces Census's LAST_UPDATE field (which is always "0") and is the starting point
    for detection latency: how long after a month became available did the report flag it.
    """
    if not cfg.get("date_column"):
        return pd.DataFrame()             # reference tables have no periods
    rows = []
    for snap in snapshots:
        manifest = json.loads((snap / "manifest.json").read_text())
        data = pd.read_parquet(snap / "data.parquet")
        group = cfg.get("revision_group", [cfg["date_column"]])
        cols = [c for c in group if c in data.columns]
        periods = data[cols].drop_duplicates()
        rows.append(periods.assign(first_seen_run=snap.name, first_seen_at=manifest["pulled_at"]))
    seen = pd.concat(rows).sort_values("first_seen_at")
    return seen.drop_duplicates(cols).sort_values(cols).reset_index(drop=True)


# ---------- Report ----------

def readable_report(summary: dict, source: str = "") -> str:
    c = summary["counts"]
    total = sum(c.values())
    lines = [
        f"# Revision report: {source} {summary['old_snapshot']} vs {summary['new_snapshot']}",
        "",
        "| Class | Records | Meaning |",
        "|---|---|---|",
        f"| unchanged | {c['unchanged']:,} | Same in both pulls |",
        f"| revised | {c['revised']:,} | The source changed a value for an existing record |",
        f"| new_record | {c['new_record']:,} | The source added a record to an already published period |",
        f"| new_month | {c['new_month']:,} | Records for a newly published period |",
        f"| removed | {c['removed']:,} | In the older pull only: check for data loss |",
        f"| **total** | **{total:,}** | |",
        "",
    ]
    if summary["new_months"]:
        lines.append(f"Newly published periods: {', '.join(summary['new_months'])}")
        lines.append("")
    if summary["revised_months"]:
        group = [k for k in summary["revised_months"][0] if k not in ("records", "net_change")]
        lines += ["## Revisions by period", "",
                  "| " + " | ".join(group) + " | Records changed | Net change |",
                  "|" + "---|" * (len(group) + 2)]
        lines += ["| " + " | ".join(str(r[g]) for g in group)
                  + f" | {r['records']:,} | "
                  + ("—" if pd.isna(r["net_change"]) else f"{r['net_change']:,.2f}") + " |"
                  for r in summary["revised_months"]]
    else:
        lines.append("No revisions: every period the older pull had is identical in the newer pull.")
    if c["removed"]:
        lines += ["", f"**Warning:** {c['removed']:,} records disappeared. Check the newer pull for "
                      "errors before trusting it."]
    return "\n".join(lines) + "\n"


# ---------- Run ----------

def main() -> None:
    if len(sys.argv) not in (2, 4):
        raise SystemExit("Usage: python src/compare_snapshots.py <source> [old new]")
    cfg = load_source(sys.argv[1])
    source = cfg["name"]
    snapshots = list_snapshots(source)
    if len(sys.argv) == 4:
        old_dir, new_dir = snapshot_dir(source) / sys.argv[2], snapshot_dir(source) / sys.argv[3]
    elif len(snapshots) >= 2:
        old_dir, new_dir = snapshots[-2], snapshots[-1]
    else:
        raise SystemExit(f"Need at least two snapshots of {source}. Pull again later.")

    print(f"Comparing {source}: {old_dir.name} (older) with {new_dir.name} (newer)\n")
    result = compare(pd.read_parquet(old_dir / "data.parquet"),
                     pd.read_parquet(new_dir / "data.parquet"), cfg)
    summary = summarize(result, old_dir.name, new_dir.name,
                        cfg.get("revision_group"), cfg["date_column"])

    out_dir = REVISION_DIR / source
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"{old_dir.name}_vs_{new_dir.name}"
    changes = result[result["status"].isin(["revised", "new_record", "removed"])]
    changes.to_csv(out_dir / f"{name}_changes.csv", index=False)
    (out_dir / f"{name}_summary.json").write_text(json.dumps(summary, indent=2, default=str))
    report = readable_report(summary, source)
    (out_dir / f"{name}_report.md").write_text(report)
    seen = first_seen(snapshots, cfg)
    if len(seen):
        seen.to_csv(out_dir / "first_seen.csv", index=False)

    print(report)
    print(f"Saved to {out_dir}")


if __name__ == "__main__":
    main()
