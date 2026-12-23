"""
Unit tests for the profiler (src/profiler.py): the only description of a source's data the
onboarding assistant will ever see.

The most important test is the privacy test: it fills a table with distinctive values and
checks that none of them appear anywhere in the profile, except in a column a person marked
as holding field names.

Run:  python -m pytest tests/
"""

import json

import pandas as pd

from profiler import candidate_keys, profile, shape

SECRET_TEXT = ["ZQXV7731", "MERIDIANCORP", "Acme Taiwan Fab 12"]
SECRET_NUMBERS = [987654.321, 123456789.0, 4242.4242]


def table():
    return pd.DataFrame({
        "company": ["ZQXV7731", "MERIDIANCORP", "ZQXV7731"],
        "site": ["Acme Taiwan Fab 12", "Acme Taiwan Fab 12", "Acme Taiwan Fab 12"],
        "month": ["2026-09", "2026-09", "2026-10"],
        "tag": ["InventoryNet", "CostOfRevenue", "InventoryNet"],
        "value": SECRET_NUMBERS,
    })


def cfg(field_name_columns=()):
    return {"name": "test_source", "description": "test",
            "profile": {"field_name_columns": list(field_name_columns)}}


def test_no_data_value_appears_in_the_profile():
    dumped = json.dumps(profile(table(), cfg()))
    for secret in SECRET_TEXT + ["InventoryNet", "CostOfRevenue", "2026-09"]:
        assert secret not in dumped, f"'{secret}' leaked into the profile"
    for number in SECRET_NUMBERS:
        assert str(number) not in dumped and str(int(number)) not in dumped


def test_only_marked_field_name_columns_show_their_entries():
    dumped = json.dumps(profile(table(), cfg(field_name_columns=["tag"])))
    assert "InventoryNet" in dumped and "CostOfRevenue" in dumped   # marked: shown
    for secret in SECRET_TEXT:
        assert secret not in dumped                                 # everything else: hidden


def test_shapes_replace_every_letter_and_digit():
    assert shape("5830") == "9999"
    assert shape("2026-10") == "9999-99"
    assert shape("KOREA, SOUTH") == "AAAAA, AAAAA"
    assert shape("5XXX") == "9AAA"


def test_dates_are_recognised_from_their_shape():
    month = next(c for c in profile(table(), cfg())["columns"] if c["name"] == "month")
    assert month["looks_like"] == "YYYY-MM"


def test_numbers_are_described_without_their_values():
    value = next(c for c in profile(table(), cfg())["columns"] if c["name"] == "value")
    assert value["kind"] == "number"
    assert value["whole_numbers"] is False and value["never_negative"] is True
    assert set(value) == {"name", "empty_pct", "distinct_values", "kind", "whole_numbers",
                          "never_negative", "zero_share_pct"}       # nothing else, no min/max


def test_long_text_is_described_as_free_text_not_shapes():
    df = pd.DataFrame({"desc": ["ELECTRONIC INTEGRATED CIRCUITS, MEMORY, DRAM OVER 1 GIGABIT"] * 3})
    col = profile(df, cfg())["columns"][0]
    assert "free text" in col["note"] and "shapes" not in col


def test_candidate_keys_are_the_smallest_unique_combinations():
    df = pd.DataFrame({"flow": ["i", "i", "e", "e"], "product": ["a", "b", "a", "b"],
                       "month": ["m1", "m1", "m1", "m1"]})
    assert candidate_keys(df, ["flow", "product", "month"]) == [["flow", "product"]]


def test_field_name_columns_are_not_free_text_and_can_be_part_of_a_key():
    df = pd.DataFrame({"tag": ["CostOfGoodsAndServicesSold", "RevenueFromContractWithCustomer"] * 2,
                       "period": ["2026Q1", "2026Q1", "2026Q2", "2026Q2"]})
    p = profile(df, cfg(field_name_columns=["tag"]))
    tag = p["columns"][0]
    assert "note" not in tag and tag["field_names"]
    assert ["tag", "period"] in p["candidate_keys"]


def test_columns_added_by_the_pipeline_are_not_profiled():
    df = table().assign(pulled_at="2026-12-22T01:00:00+00:00")
    assert "pulled_at" not in [c["name"] for c in profile(df, cfg())["columns"]]


def test_blank_entries_show_as_blank():
    assert shape("   ") == "(blank)" and shape("") == "(blank)"
