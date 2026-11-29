"""
Pull a source and save it as a dated snapshot, exactly as received.

    data/snapshots/<source>/<run_id>/data.parquet
    data/snapshots/<source>/<run_id>/manifest.json   what was pulled, when, and any errors

Keeping every snapshot is what makes revision tracking possible: comparing two snapshots
shows which past values the source changed.

Usage:
    python src/pull.py census_trade
"""

import json
import sys
from datetime import datetime, timezone

from adapters import load_adapter
from config import load_source, snapshot_dir
from reviews import print_open_reviews, register


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python src/pull.py <source>   e.g. python src/pull.py census_trade")
    cfg = load_source(sys.argv[1])
    adapter = load_adapter(cfg["adapter"])

    started = datetime.now(timezone.utc)
    run_id = started.strftime("%Y%m%dT%H%M%SZ")
    print(f"Pulling {cfg['name']} (run {run_id})\n")

    data, details = adapter.fetch(cfg)
    data["pulled_at"] = started.isoformat(timespec="seconds")

    out_dir = snapshot_dir(cfg["name"]) / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    data.to_parquet(out_dir / "data.parquet", index=False)
    manifest = {
        "source": cfg["name"],
        "run_id": run_id,
        "pulled_at": started.isoformat(timespec="seconds"),
        "rows": len(data),
        "columns": list(data.columns),
        **details,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))

    print(f"\nSaved {len(data):,} rows and {len(data.columns)} columns to {out_dir}")
    if "latest_period_by_flow" in details:
        print("Latest period:", details["latest_period_by_flow"])
    if details.get("errors"):
        print(f"{len(details['errors'])} request(s) failed; details in manifest.json")

    # Changes the adapter can't judge on its own become open reviews for a person
    added = register(cfg["name"], run_id, details.get("changes_to_review", []))
    if added:
        print(f"\n{len(added)} new change(s) need a person to review them.")
    print_open_reviews(cfg["name"])


if __name__ == "__main__":
    main()
