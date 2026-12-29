"""
Profiler: a metadata-only description of a source's raw data, for the onboarding assistant.

This is the ONLY thing about a source's data that the assistant (Claude) will ever see.
It describes the data's structure without showing any data value:

  per column   type, % empty, number of distinct values, and "shapes": every digit
               becomes 9 and every letter A (upper case) or a (lower case), so "5830"
               shows as 9999 and "2026-10" as 9999-99, never the value itself
  numbers      whether they are whole numbers, never negative, and the share of zeros,
               never the numbers themselves
  keys         which combinations of columns identify a row uniquely (computed here)
  field names  the one exception: columns a person marked in the source's config as
               holding FIELD NAMES (SEC's "tag": InventoryNet, CostOfRevenue, ...) list
               their distinct entries, because those are metadata stored in a column
               (decision: docs/decision_log.md)

Usage:
    python src/profiler.py census_trade     # profiles the newest snapshot, prints it,
                                            # saves it to data/assistant_runs/<source>/
"""

import itertools
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone

import pandas as pd

from adapters import hook, load_adapter
from config import PROJECT_ROOT, list_snapshots, load_source

RUNS_DIR = PROJECT_ROOT / "data" / "assistant_runs"
FREE_TEXT_LENGTH = 24        # longer strings are described as free text, not by shape
MAX_SHAPES = 5               # most common shapes listed per column
MAX_KEY_COLUMNS = 5          # largest column combination tried as a key
MAX_FIELD_NAMES = 300        # cap on field names listed per marked column
PIPELINE_COLUMNS = {"pulled_at"}   # added by our pipeline, not by the source: not profiled

DATE_SHAPES = {"9999-99": "YYYY-MM", "9999-99-99": "YYYY-MM-DD", "9999A9": "YYYYQn",
               "99999999A999999A": "YYYYMMDDTHHMMSSZ"}


def shape(value: str) -> str:
    """'5830' -> '9999', 'KOREA, SOUTH' -> 'AAAAA, AAAAA', '2026-10' -> '9999-99'."""
    if not value.strip():
        return "(blank)"
    out = re.sub(r"[0-9]", "9", value)
    out = re.sub(r"[A-Z]", "A", out)
    return re.sub(r"[a-z]", "a", out)


def describe_text(values: pd.Series, is_field_names: bool = False) -> dict:
    strings = values.dropna().astype(str)
    if strings.empty:
        return {"kind": "text", "note": "always empty"}
    lengths = strings.str.len()
    info = {"kind": "text", "length": f"{int(lengths.min())}-{int(lengths.max())}"}
    if is_field_names:
        return info                       # their names are listed separately
    if lengths.median() > FREE_TEXT_LENGTH:
        info["note"] = "free text (descriptions); shapes not listed"
        return info
    counts = Counter(shape(s) for s in strings)
    total = sum(counts.values())
    info["shapes"] = [{"shape": s, "share_pct": round(100 * n / total, 1)}
                      for s, n in counts.most_common(MAX_SHAPES)]
    info["distinct_shapes"] = len(counts)
    top = counts.most_common(1)[0][0]
    if top in DATE_SHAPES and counts[top] / total > 0.95:
        info["looks_like"] = DATE_SHAPES[top]
    return info


def describe_number(values: pd.Series) -> dict:
    v = values.dropna()
    if v.empty:
        return {"kind": "number", "note": "always empty"}
    return {"kind": "number",
            "whole_numbers": bool((v == v.round()).all()),
            "never_negative": bool((v >= 0).all()),
            "zero_share_pct": round(100 * float((v == 0).mean()), 1)}


def candidate_keys(df: pd.DataFrame, columns: list[str]) -> list[list[str]]:
    """Smallest combinations of columns that identify every row uniquely (up to
    MAX_KEY_COLUMNS columns; supersets of a smaller key are skipped)."""
    found = []
    for size in range(1, min(MAX_KEY_COLUMNS, len(columns)) + 1):
        for combo in itertools.combinations(columns, size):
            if any(set(k) <= set(combo) for k in found):
                continue
            if not df.duplicated(list(combo)).any():
                found.append(list(combo))
        if len(found) >= 10:
            break
    return found[:10]


def profile(df: pd.DataFrame, cfg: dict, find_keys: bool = True) -> dict:
    field_name_cols = cfg.get("profile", {}).get("field_name_columns", [])
    columns, key_candidates = [], []
    for col in [c for c in df.columns if c not in PIPELINE_COLUMNS]:
        s = df[col]
        entry = {"name": col,
                 "empty_pct": round(100 * float(s.isna().mean()), 1),
                 "distinct_values": int(s.nunique(dropna=True))}
        if pd.api.types.is_numeric_dtype(s):
            entry.update(describe_number(s))
        else:
            entry.update(describe_text(s, is_field_names=col in field_name_cols))
            if "free text" not in entry.get("note", ""):
                key_candidates.append(col)
        if col in field_name_cols:
            names = sorted(s.dropna().astype(str).unique())
            entry["field_names"] = names[:MAX_FIELD_NAMES]
            entry["field_names_note"] = ("marked in the config as holding field names; "
                                         "listed because they are metadata")
            if col == cfg.get("profile", {}).get("labels_to_map"):
                entry["labels_to_map"] = True
        columns.append(entry)
    return {
        "source": cfg["name"],
        "description": cfg.get("description", ""),
        "rows": int(len(df)),
        "columns": columns,
        "candidate_keys": candidate_keys(df, key_candidates) if find_keys else [],
    }


def readable(p: dict) -> str:
    lines = [f"Profile of {p['source']}: {p['rows']:,} rows, {len(p['columns'])} columns", ""]
    for c in p["columns"]:
        head = f"  {c['name']:<24}{c['kind']:<7} empty {c['empty_pct']:>5}%   distinct {c['distinct_values']:>8,}"
        lines.append(head)
        if c["kind"] == "number" and "whole_numbers" in c:
            lines.append(f"{'':28}whole numbers: {c['whole_numbers']}, never negative: "
                         f"{c['never_negative']}, zeros: {c['zero_share_pct']}%")
        if c.get("shapes"):
            shapes = ", ".join(f"{s['shape']} ({s['share_pct']}%)" for s in c["shapes"])
            lines.append(f"{'':28}shapes: {shapes}")
        if c.get("looks_like"):
            lines.append(f"{'':28}looks like: {c['looks_like']}")
        if c.get("note"):
            lines.append(f"{'':28}{c['note']}")
        if c.get("field_names"):
            lines.append(f"{'':28}field names ({len(c['field_names'])}): "
                         + ", ".join(c["field_names"][:8]) + (" ..." if len(c["field_names"]) > 8 else ""))
    lines += ["", "  Column combinations that identify every row uniquely:"]
    lines += [f"    {' + '.join(k)}" for k in p["candidate_keys"]] or ["    none found (up to 5 columns)"]
    return "\n".join(lines)


def profile_stage(cfg: dict) -> str:
    """The config's profile.stage; a source with labels to map moves to "prepared" once its
    label mapping is approved (SEC: the quarters table, built with the approved labels)."""
    p = cfg.get("profile", {})
    if p.get("labels_to_map") and "metrics" in cfg:
        return "prepared"
    return p.get("stage", "raw")


def table_to_profile(cfg: dict) -> tuple[pd.DataFrame, str]:
    """The newest snapshot, as the assistant should see it.

    profile.stage (config, set by a person):
      raw        (default) the data exactly as downloaded
      prepared   after the adapter's prepare step, which adds readable labels from the
                 source's setup (e.g. the Fed's metric names). Not for a source whose prepare
                 step needs the very rules being proposed (SEC: quarters need the label mapping).
    """
    snapshots = list_snapshots(cfg["name"])
    if not snapshots:
        raise SystemExit(f"No snapshots for {cfg['name']}. Run: python src/pull.py {cfg['name']}")
    df = pd.read_parquet(snapshots[-1] / "data.parquet")
    if profile_stage(cfg) == "prepared":
        df = hook(load_adapter(cfg["adapter"]), "prepare")(df, cfg)
    return df, snapshots[-1].name


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python src/profiler.py <source>")
    cfg = load_source(sys.argv[1])
    df, snapshot = table_to_profile(cfg)
    p = profile(df, cfg)
    p["snapshot"] = snapshot

    out_dir = RUNS_DIR / cfg["name"]
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    (out_dir / f"profile_{stamp}.json").write_text(json.dumps(p, indent=2))
    print(readable(p))
    print(f"\nThis is everything the assistant would see about {cfg['name']}'s data.")
    print(f"Saved to {out_dir / f'profile_{stamp}.json'}")


if __name__ == "__main__":
    main()
