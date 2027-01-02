"""The SEC coverage check: every company x metric exists and starts by coverage_start."""
import pandas as pd

from adapters.sec import check_every_series_starts_on_time as check

CFG = {"coverage_start": "2020Q1", "companies": {"MU": {}, "INTC": {}}, "metrics_wanted": {"inventory": "", "revenue": ""}}


def rows(*series):
    return pd.DataFrame([{"ticker": t, "metric": m, "calendar_quarter": q} for t, m, q in series])


def test_passes_when_every_series_starts_on_time():
    df = rows(("MU", "inventory", "2019Q4"), ("MU", "revenue", "2020Q1"),
              ("INTC", "inventory", "2020Q1"), ("INTC", "revenue", "2020Q1"), ("INTC", "revenue", "2020Q2"))
    assert check(df, CFG)["status"] == "pass"


def test_warns_about_a_late_start_and_a_missing_series():
    df = rows(("MU", "inventory", "2020Q1"), ("MU", "revenue", "2021Q3"), ("INTC", "inventory", "2020Q1"))
    r = check(df, CFG)
    assert r["status"] == "warn"
    assert r["late"] == ["MU revenue (starts 2021Q3)"] and r["absent"] == ["INTC revenue"]
    assert "2 of 4" in r["detail"]
