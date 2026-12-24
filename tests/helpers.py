"""
Shared helpers for the tests: tiny tables where the right answer is known.
"""

import copy
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from config import load_source  # noqa: E402

CENSUS = load_source("census_trade")


def census_cfg(**overrides) -> dict:
    """The real Census config, with some settings changed for a test."""
    cfg = copy.deepcopy(CENSUS)
    for path, value in overrides.items():
        target = cfg
        *parents, last = path.split("__")
        for p in parents:
            target = target[p]
        target[last] = value
    return cfg


def memory_only_cfg() -> dict:
    """Census config that only expects memory imports (what the tiny tables contain)."""
    return census_cfg(completeness__expected={"flow": ["imports"], "hs6": ["854232"]})


def make_raw(rows):
    """Build a raw snapshot table from (country_code, country_name, month, total) tuples."""
    df = pd.DataFrame(rows, columns=["country_code", "country_name", "month", "total_value_usd"])
    df["flow"] = "imports"
    df["hs6"] = "854232"
    df["hs6_desc"] = "MEMORIES"
    df["air_value_usd"] = df["total_value_usd"]
    df["vessel_value_usd"] = 0
    df["air_weight_kg"] = 0                   # the real pull has these columns too; the
    df["vessel_weight_kg"] = 0                # range check (adopted Dec 23) covers them
    df["freight_insurance_usd"] = None
    df["duty_paid_usd"] = None
    return df


def good_raw():
    """Two months; Taiwan + Korea add up to the total; Asia is a region row."""
    return make_raw([
        ("5830", "TAIWAN", "2026-01", 60), ("5800", "KOREA, SOUTH", "2026-01", 40),
        ("-", "TOTAL FOR ALL COUNTRIES", "2026-01", 100), ("5XXX", "ASIA", "2026-01", 100),
        ("0014", "PACIFIC RIM COUNTRIES", "2026-01", 100),
        ("5830", "TAIWAN", "2026-02", 70), ("5800", "KOREA, SOUTH", "2026-02", 30),
        ("-", "TOTAL FOR ALL COUNTRIES", "2026-02", 100), ("5XXX", "ASIA", "2026-02", 100),
        ("0014", "PACIFIC RIM COUNTRIES", "2026-02", 100),
    ])


def exports_by_origin(domestic_taiwan=60):
    """Exports split by origin (Census DF code), with imports that have no split."""
    rows = []
    for origin, taiwan, korea in [("-", 90, 40), ("1", domestic_taiwan, 30), ("2", 30, 10)]:
        part = make_raw([("5830", "TAIWAN", "2026-01", taiwan), ("5800", "KOREA, SOUTH", "2026-01", korea),
                         ("-", "TOTAL FOR ALL COUNTRIES", "2026-01", taiwan + korea)])
        rows.append(part.assign(flow="exports", origin=origin))
    imports = good_raw().assign(origin=None)   # real imports have an empty origin
    return pd.concat(rows + [imports], ignore_index=True)
