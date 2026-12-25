"""
Project settings, and loading a source's config file.

Anything about one data source lives in sources/<name>.yaml. This file only holds what
belongs to the whole project: folders, the target company, and the company-to-product
lookup used to join sources together.
"""

from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SOURCES_DIR = PROJECT_ROOT / "sources"
SNAPSHOT_DIR = PROJECT_ROOT / "data" / "snapshots"     # one subfolder per source
CLEAN_DIR = PROJECT_ROOT / "data" / "clean"
REVISION_DIR = PROJECT_ROOT / "data" / "revisions"     # one subfolder per source

# The company the report is built for. Changing this retargets the report.
TARGET_COMPANY = "Micron"

# Company-to-product lookup (HS6 codes): which products each tracked company makes or
# supplies. Used to label trade data now, and to join Census with SEC filings later.
RELATED_COMPANIES = {
    "854232": ["Micron"],
    "854231": ["Intel"],
    "854239": ["Analog Devices"],
    "854233": ["MACOM"],
    "848620": ["Applied Materials", "KLA"],
}


def load_source(name: str) -> dict:
    """Read sources/<name>.yaml and fill in values that point at other settings."""
    path = SOURCES_DIR / f"{name}.yaml"
    if not path.exists():
        available = sorted(p.stem for p in SOURCES_DIR.glob("*.yaml"))
        raise SystemExit(f"No config for source '{name}'. Available: {available}")
    cfg = yaml.safe_load(path.read_text())

    # completeness_span can be set by a person apart from the completeness rules (SEC)
    if "completeness_span" in cfg and "completeness" in cfg:
        cfg["completeness"].setdefault("span", cfg["completeness_span"])

    # "hs6: products" in completeness means "every product code listed in this file"
    expected = cfg.get("completeness", {}).get("expected", {})
    for column, values in expected.items():
        if isinstance(values, str):
            expected[column] = list(cfg[values])
    return cfg


def snapshot_dir(source: str) -> Path:
    return SNAPSHOT_DIR / source


def list_snapshots(source: str) -> list[Path]:
    """All saved pulls of a source, oldest first (folder names are timestamps)."""
    folder = snapshot_dir(source)
    if not folder.exists():
        return []
    return sorted(p for p in folder.iterdir() if p.is_dir() and p.name[:8].isdigit())
