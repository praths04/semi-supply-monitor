"""
Unit tests for the Fed source (src/adapters/fed.py, sources/fed_capacity.yaml).

The FRED API is replaced by a fake that returns tiny, known answers, so these tests need no
network or API key.

Run:  python -m pytest tests/
"""

import copy

import pandas as pd
import pytest

from helpers import load_source
from adapters import fed
from clean import clean

FED = load_source("fed_capacity")


def fred_pull(months=("2026-08", "2026-09"), utilization=75.0, production=150.0, capacity=200.0):
    """A raw Fed pull: three series, consistent unless told otherwise."""
    rows = []
    for m in months:
        rows += [("CAPUTLG3344S", m, utilization), ("IPG3344S", m, production),
                 ("CAPG3344S", m, capacity)]
    return pd.DataFrame(rows, columns=["series_id", "month", "value"])


def status(results, name):
    return next(r for r in results if r["check"] == name)["status"]


def test_consistent_pull_passes_every_check():
    clean_df, results = clean(fred_pull(), FED)
    assert all(r["status"] == "pass" for r in results), results
    assert set(clean_df["metric"]) == {"utilization_pct", "production_index", "capacity_index"}
    assert [r["check"] for r in results] == FED["checks"]


def test_utilization_that_doesnt_match_production_over_capacity_fails():
    # 150 / 200 x 100 = 75, so 78 is inconsistent
    _, results = clean(fred_pull(utilization=78.0), FED)
    assert status(results, "utilization_matches_ratio") == "fail"


def test_impossible_utilization_fails_the_range_check():
    # 210 / 200 x 100 = 105: consistent, but a utilization above 100% is impossible
    _, results = clean(fred_pull(utilization=105.0, production=210.0), FED)
    assert status(results, "values_in_range") == "fail"
    assert status(results, "utilization_matches_ratio") == "pass"


def test_missing_value_fails_and_is_not_filled_with_zero():
    raw = fred_pull()
    raw.loc[(raw["series_id"] == "IPG3344S") & (raw["month"] == "2026-09"), "value"] = None
    clean_df, results = clean(raw, FED)
    assert status(results, "no_missing_values") == "fail"
    assert clean_df["value"].isna().sum() == 1          # still empty, never turned into 0


def test_missing_series_fails_completeness():
    raw = fred_pull()
    _, results = clean(raw[raw["series_id"] != "CAPG3344S"], FED)
    assert status(results, "complete_coverage") == "fail"


def test_fred_response_is_parsed_including_missing_marker(monkeypatch):
    # FRED sends dates as YYYY-MM-DD and marks a missing value with "."
    fake = {"observations": [
        {"realtime_start": "2026-11-24", "realtime_end": "2026-11-24", "date": "2026-09-01", "value": "74.1"},
        {"realtime_start": "2026-11-24", "realtime_end": "2026-11-24", "date": "2026-10-01", "value": "."},
    ]}
    monkeypatch.setattr(fed, "call_fred", lambda cfg, endpoint, params: fake)
    df = fed.observations(FED, "CAPUTLG3344S")
    assert df["month"].tolist() == ["2026-09", "2026-10"]
    assert df["value"].iloc[0] == pytest.approx(74.1)
    assert pd.isna(df["value"].iloc[1])


def test_gaps_are_never_zero_filled_for_the_fed():
    # A month missing from one series stays missing (the config says leave_empty)
    raw = fred_pull(months=("2026-07", "2026-08", "2026-09"))
    raw = raw[~((raw["series_id"] == "IPG3344S") & (raw["month"] == "2026-08"))]
    cfg = copy.deepcopy(FED)
    clean_df, results = clean(raw, cfg)
    assert len(clean_df) == len(raw)                     # no rows invented
    assert status(results, "complete_coverage") == "fail"


def test_pull_warns_when_fred_changes_units(monkeypatch):
    # Nov 2026: the Fed re-scaled its indexes from 2017=100 to 2022=100
    def fake_info(cfg, series_id):
        units = "Index 2017=100" if series_id == "IPG3344S" else cfg["series"][series_id]["units"]
        return {"units": units, "last_updated": "2026-11-24", "observation_end": "2026-10-01"}
    monkeypatch.setattr(fed, "series_info", fake_info)
    monkeypatch.setattr(fed, "observations", lambda cfg, sid: fred_pull().query("series_id == @sid"))
    _, details = fed.fetch(FED)
    assert [c["item"] for c in details["changes_to_review"]] == ["IPG3344S"]
    assert details["changes_to_review"][0]["config_path"] == ["series", "IPG3344S", "units"]
