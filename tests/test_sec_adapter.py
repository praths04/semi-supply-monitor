"""
Unit tests for the SEC adapter's download step (src/adapters/sec.py).

The SEC is replaced by a fake that returns tiny responses shaped like the real ones, so
these tests need no network.

Run:  python -m pytest tests/
"""

import pandas as pd
import pytest

from helpers import load_source
from adapters import sec

SEC = load_source("sec_filings")

TICKERS = {
    "0": {"cik_str": 723125, "ticker": "MU", "title": "MICRON TECHNOLOGY INC"},
    "1": {"cik_str": 50863, "ticker": "INTC", "title": "INTEL CORP"},
}


def fact(end, val, start=None, fp="Q1", form="10-Q", filed="2026-01-05"):
    point = {"end": end, "val": val, "fy": 2026, "fp": fp, "form": form, "filed": filed,
             "frame": None, "accn": "0000000000-26-000001"}
    if start:
        point["start"] = start
    return point


def company_facts():
    """Like the real data: inventory, two revenue labels (a switch in 2021, as Applied
    Materials did), a non-dollar unit, an old fact, and an unrelated label."""
    return {"entityName": "Micron Technology, Inc.", "facts": {"us-gaap": {
        "InventoryNet": {"units": {"USD": [fact("2025-11-27", 8.0e9), fact("2019-11-28", 5.0e9)]}},
        "Revenues": {"units": {"USD": [fact("2020-11-26", 5.7e9, start="2020-08-28")]}},
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": [
            fact("2025-11-27", 13.6e9, start="2025-08-29")]}},
        "CostOfGoodsAndServicesSold": {"units": {"USD": [fact("2025-11-27", 6.0e9, start="2025-08-29")]}},
        "EarningsPerShareBasic": {"units": {"USD/shares": [fact("2025-11-27", 4.6)]}},
        "Cash": {"units": {"USD": [fact("2025-11-27", 9.0e9)]}},
    }}}


@pytest.fixture
def fake_sec(monkeypatch):
    calls = []

    def fake_call(cfg, url):
        calls.append(url)
        return TICKERS if url == cfg["api"]["tickers_url"] else company_facts()

    monkeypatch.setattr(sec, "call_sec", fake_call)
    monkeypatch.setattr(sec.time, "sleep", lambda s: None)
    return calls


def two_companies():
    cfg = dict(SEC)
    cfg["companies"] = {"MU": {"name": "Micron", "role": "target"},
                        "INTC": {"name": "Intel", "role": "complementary chipmaker"}}
    return cfg


def test_tickers_resolve_to_sec_ids(fake_sec):
    resolved = sec.resolve_companies(two_companies())
    assert resolved["MU"]["cik"] == 723125 and resolved["INTC"]["cik"] == 50863


def test_wrong_company_behind_a_ticker_stops_the_pull(fake_sec):
    cfg = two_companies()
    cfg["companies"]["MU"]["name"] = "Texas Instruments"     # wrong on purpose
    with pytest.raises(SystemExit) as e:
        sec.resolve_companies(cfg)
    assert "MU" in str(e.value)


def test_unknown_ticker_stops_the_pull(fake_sec):
    cfg = two_companies()
    cfg["companies"]["ZZZZ"] = {"name": "Nobody", "role": "test"}
    with pytest.raises(SystemExit):
        sec.resolve_companies(cfg)


def test_keeps_only_candidate_labels_in_dollars_since_start_date():
    rows = sec.facts_to_rows(company_facts(), "MU", SEC)
    assert set(rows["tag"]) == {"InventoryNet", "Revenues",
                                "RevenueFromContractWithCustomerExcludingAssessedTax",
                                "CostOfGoodsAndServicesSold"}   # no EPS (not USD), no Cash
    assert rows["end"].min() >= SEC["start_date"]              # the 2019 inventory is dropped


def test_both_labels_kept_when_a_company_switches_labels():
    # Choosing between them is a data rule for later; the download must keep both
    rows = sec.facts_to_rows(company_facts(), "MU", SEC)
    revenue = rows[rows["tag"].str.contains("Revenue")]
    assert set(revenue["tag"]) == {"Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax"}


def test_period_start_kept_for_flows_and_empty_for_balances():
    rows = sec.facts_to_rows(company_facts(), "MU", SEC).set_index("tag")
    assert rows.loc["CostOfGoodsAndServicesSold", "start"] == "2025-08-29"  # a 3-month flow
    assert pd.isna(rows.loc["InventoryNet", "start"])                      # a point in time


def test_fetch_builds_one_table_and_spaces_requests(fake_sec):
    data, details = sec.fetch(two_companies())
    assert set(data["ticker"]) == {"MU", "INTC"}
    assert len(fake_sec) == 3                              # ticker list + one per company
    assert details["companies"]["MU"]["latest_filing"] == "2026-01-05"
    assert data["val"].dtype.kind == "f"
