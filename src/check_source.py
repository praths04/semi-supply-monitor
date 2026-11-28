"""
Quick health check of a source before pulling it: are the fields still there, what is the
latest period published, does every item return data. Each adapter defines what this means.

Usage:
    python src/check_source.py census_trade
"""

import sys

from adapters import load_adapter
from config import load_source


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python src/check_source.py <source>")
    cfg = load_source(sys.argv[1])
    adapter = load_adapter(cfg["adapter"])
    if not hasattr(adapter, "check_source"):
        raise SystemExit(f"The {cfg['adapter']} adapter has no source check.")
    problems = adapter.check_source(cfg)
    print("\nAll checks passed." if problems == 0 else f"\n{problems} problem(s) found.")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
