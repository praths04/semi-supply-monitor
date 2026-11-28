"""
Pull U.S. imports and exports for our 8 semiconductor products, by country and month.

Each run:
  1. reads the API's field list ("the menu") and saves it to docs/census_fields.txt
  2. pulls every required field plus every optional field the API currently offers
  3. saves a dated snapshot, exactly as received, plus a manifest describing the run:
        data/snapshots/<run_id>/trade.parquet
        data/snapshots/<run_id>/manifest.json

Keeping every snapshot is what makes revision tracking possible: comparing two
snapshots shows which past values the Census Bureau changed.

Usage:
    python src/pull_trade.py
"""

import json
import time
from datetime import date, datetime, timezone

import pandas as pd

from census_client import NoDataYet, call_api, list_variables
from config import FLOWS, PRODUCTS, PROJECT_ROOT, SNAPSHOT_DIR, START_MONTH, TEXT_COLUMNS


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


def plan_fields() -> tuple[dict, dict]:
    """Decide which fields to pull per flow, based on what the API offers right now."""
    plan, menu_report = {}, {}
    menu_lines = []
    for flow, cfg in FLOWS.items():
        menu = list_variables(cfg["endpoint"])
        missing_required = [f for f in cfg["required"] if f not in menu]
        if missing_required:
            raise SystemExit(f"{flow}: required fields missing from the API: {missing_required}")
        optional_found = {f: name for f, name in cfg["optional"].items() if f in menu}
        plan[flow] = {**cfg["required"], **optional_found}
        menu_report[flow] = {
            "optional_found": sorted(optional_found),
            "optional_missing": sorted(set(cfg["optional"]) - set(optional_found)),
        }
        menu_lines.append(f"===== {cfg['endpoint']}: {len(menu)} fields =====")
        menu_lines += [f"{name:<22}{menu[name]}" for name in sorted(menu)]
        menu_lines.append("")

    out = PROJECT_ROOT / "docs" / "census_fields.txt"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(menu_lines))
    return plan, menu_report


def pull_one(flow: str, fields: dict, hs: str, first: str, last: str) -> pd.DataFrame:
    cfg = FLOWS[flow]
    df = call_api(cfg["endpoint"], {
        "get": ",".join(fields),
        "time": f"from {first} to {last}",
        cfg["commodity_var"]: hs,
        "COMM_LVL": "HS6",
    })
    df = df[list(fields) + ["time"]].rename(columns={**fields, "time": "month"})
    df.insert(0, "flow", flow)
    return df


def main() -> None:
    run_started = datetime.now(timezone.utc)
    run_id = run_started.strftime("%Y%m%dT%H%M%SZ")
    chunks = year_chunks(START_MONTH)

    plan, menu_report = plan_fields()
    for flow, rep in menu_report.items():
        print(f"{flow}: optional fields found {rep['optional_found']}")
        if rep["optional_missing"]:
            print(f"{flow}: optional fields not offered {rep['optional_missing']}")
    print(f"\nRun {run_id}: {len(FLOWS)} flows x {len(PRODUCTS)} products x {len(chunks)} years\n")

    frames, log = [], []
    for flow in FLOWS:
        for hs in PRODUCTS:
            for first, last in chunks:
                t0 = time.time()
                entry = {"flow": flow, "hs6": hs, "from": first, "to": last}
                try:
                    df = pull_one(flow, plan[flow], hs, first, last)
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
        if col not in TEXT_COLUMNS and col != "flow":
            data[col] = pd.to_numeric(data[col], errors="coerce")
    data["pulled_at"] = run_started.isoformat(timespec="seconds")

    out_dir = SNAPSHOT_DIR / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    data.to_parquet(out_dir / "trade.parquet", index=False)

    manifest = {
        "run_id": run_id,
        "pulled_at": run_started.isoformat(timespec="seconds"),
        "start_month": START_MONTH,
        "rows": len(data),
        "columns": list(data.columns),
        "fields": menu_report,
        "latest_month_by_flow": data.groupby("flow")["month"].max().to_dict(),
        "errors": [e for e in log if e["status"] == "error"],
        "requests": log,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))

    print(f"\nSaved {len(data):,} rows and {len(data.columns)} columns to {out_dir}")
    print("Latest month by flow:", manifest["latest_month_by_flow"])
    if manifest["errors"]:
        print(f"{len(manifest['errors'])} request(s) failed; details in manifest.json")
    print("Field list saved to docs/census_fields.txt")


if __name__ == "__main__":
    main()
