"""
Unit tests for the SEC quarters step (src/adapters/sec.py: prepare and its checks).

One made-up company with a September-to-August fiscal year (like Micron's), where every
right answer is known:

    Fiscal Q1  Sep-Nov 2025   revenue 10   (middle: October  -> calendar 2025Q4)
    Fiscal Q2  Dec-Feb        revenue 11   (middle: January  -> calendar 2026Q1)
    Fiscal Q3  Mar-May        revenue 12   (middle: April    -> calendar 2026Q2)
    9 months   Sep-May        revenue 33
    Full year  Sep-Aug        revenue 46   -> Q4 Jun-Aug = 46 - 33 = 13 (calculated, 2026Q3)
    Inventory at Nov 30, 2025: first filed 8.0, later corrected to 7.5

The rules used are the TEST-ONLY draft (tests/sec_draft_rules.py), not the approved config.

Run:  python -m pytest tests/
"""

import pandas as pd

from helpers import load_source
from sec_draft_rules import with_draft_rules
from adapters import sec
from clean import clean

CFG = with_draft_rules(load_source("sec_filings"))
REV = "RevenueFromContractWithCustomerExcludingAssessedTax"


def row(tag, end, val, filed, start=None):
    return {"ticker": "MU", "tag": tag, "start": start, "end": end, "val": val, "fy": None,
            "fp": None, "form": "10-Q", "filed": filed, "frame": None, "accn": "x"}


def facts(nine_months=33.0, second_label_value=None, extra=()):
    rows = [
        row(REV, "2025-11-30", 10.0, "2026-01-05", "2025-09-01"),
        row(REV, "2025-11-30", 10.0, "2027-01-05", "2025-09-01"),   # repeated a year later
        row(REV, "2026-02-28", 11.0, "2026-04-05", "2025-12-01"),
        row(REV, "2026-05-31", 12.0, "2026-07-05", "2026-03-01"),
        row(REV, "2026-05-31", nine_months, "2026-07-05", "2025-09-01"),   # 9 months
        row(REV, "2026-08-31", 46.0, "2026-10-09", "2025-09-01"),          # full year
        row("InventoryNet", "2025-11-30", 8.0, "2026-01-05"),
        row("InventoryNet", "2025-11-30", 7.5, "2026-04-05"),              # corrected
        row("DeferredTaxAssetsInventory", "2025-11-30", 1.0, "2026-01-05"),  # ignored label
    ]
    if second_label_value is not None:
        rows.append(row("Revenues", "2025-11-30", second_label_value, "2026-01-05", "2025-09-01"))
    rows += list(extra)
    return pd.DataFrame(rows)


def get(df, metric, quarter):
    hit = df[(df["metric"] == metric) & (df["calendar_quarter"] == quarter)]
    assert len(hit) == 1, f"expected one {metric} row for {quarter}, got {len(hit)}"
    return hit.iloc[0]


def check(results, name):
    return next(r for r in results if r["check"] == name)


def test_fiscal_quarters_land_in_calendar_quarters_by_their_middle():
    df = sec.prepare(facts(), CFG)
    revenue = df[df["metric"] == "revenue"].set_index("calendar_quarter")["value"]
    assert revenue.to_dict() == {"2025Q4": 10.0, "2026Q1": 11.0, "2026Q2": 12.0, "2026Q3": 13.0}


def test_q4_is_annual_minus_nine_months_and_marked_calculated():
    q4 = get(sec.prepare(facts(), CFG), "revenue", "2026Q3")
    assert q4["value"] == 13.0 and bool(q4["is_calculated"])
    assert q4["period_start"] == "2026-06-01" and q4["period_end"] == "2026-08-31"
    assert not bool(get(sec.prepare(facts(), CFG), "revenue", "2025Q4")["is_calculated"])


def test_repeated_figure_keeps_latest_and_first_filed_date():
    q1 = get(sec.prepare(facts(), CFG), "revenue", "2025Q4")
    assert q1["first_filed"] == "2026-01-05" and q1["last_filed"] == "2027-01-05"
    assert not bool(q1["corrected"])                       # same value both times


def test_correction_uses_latest_value_and_is_flagged():
    inv = get(sec.prepare(facts(), CFG), "inventory", "2025Q4")
    assert inv["value"] == 7.5 and bool(inv["corrected"])
    assert inv["first_filed"] == "2026-01-05"


def test_inventory_is_paired_with_its_quarters_revenue():
    # Inventory at Nov 30 is the end of fiscal Q1 (Sep-Nov): same date, same calendar quarter
    df = sec.prepare(facts(), CFG)
    inv = get(df, "inventory", "2025Q4")
    assert inv["period_end"] == get(df, "revenue", "2025Q4")["period_end"]
    assert inv["quarter_assigned_by"] == "same_end_date_as_revenue_or_cost"


def test_inventory_without_a_matching_period_falls_back_to_45_days():
    # Inventory at Feb 15 2026 with no revenue period ending that day: Feb 15 - 45 days = Jan 1
    lone = row("InventoryNet", "2026-02-15", 9.0, "2026-04-05")
    inv = get(sec.prepare(facts(extra=[lone]), CFG), "inventory", "2026Q1")
    assert inv["quarter_assigned_by"] == "45_days_before_date"


def test_first_label_wins_and_agreeing_labels_pass():
    df = sec.prepare(facts(second_label_value=10.02), CFG)   # 0.2% apart
    q1 = get(df, "revenue", "2025Q4")
    assert q1["label_used"] == REV and q1["value"] == 10.0
    assert sec.check_labels_agree(df, CFG)["status"] == "pass"


def test_disagreeing_labels_fail():
    df = sec.prepare(facts(second_label_value=11.0), CFG)    # 10% apart
    result = sec.check_labels_agree(df, CFG)
    assert result["status"] == "fail"
    assert result["disagreements"][0]["calendar_quarter"] == "2025Q4"


def test_new_label_is_a_warning_and_ignored_labels_are_not():
    new = row("InventoryFinishedGoods", "2025-11-30", 2.0, "2026-01-05")
    result = sec.check_no_new_labels(sec.prepare(facts(extra=[new]), CFG), CFG)
    assert result["status"] == "warn"
    assert result["unmapped"] == {"MU": ["InventoryFinishedGoods"]}
    assert sec.check_no_new_labels(sec.prepare(facts(), CFG), CFG)["status"] == "pass"


def test_quarters_must_add_up_to_nine_months():
    assert sec.check_quarters_add_up(sec.prepare(facts(), CFG), CFG)["status"] == "pass"
    broken = sec.prepare(facts(nine_months=35.0), CFG)       # 10 + 11 + 12 = 33, not 35
    assert sec.check_quarters_add_up(broken, CFG)["status"] == "fail"


def test_full_clean_runs_every_check_with_the_draft_rules():
    clean_df, results = clean(facts(), CFG)
    assert [r["check"] for r in results] == CFG["checks"]
    assert all(r["status"] == "pass" for r in results), results
    assert set(clean_df["metric"]) == {"revenue", "inventory"}


def test_company_still_reporting_is_not_missing():
    # A second company whose latest quarter isn't filed yet: no gap inside its own range
    later = [dict(r, ticker="KLAC") for r in facts().to_dict("records")
             if r["end"] <= "2026-02-28" and r["tag"] == REV and r["start"] != "2025-09-01"
             or (r["tag"] == REV and r["end"] == "2025-11-30")]
    raw = pd.concat([facts(), pd.DataFrame(later)], ignore_index=True)
    _, results = clean(raw, CFG)
    assert check(results, "complete_coverage")["status"] == "pass"


# ---------- Q4 across two labels (like ADI, fiscal 2020) ----------
OLD, NEW = "CostOfRevenue", "CostOfGoodsAndServicesSold"


def adi_like(overlaps):
    """Q1-Q3 and 9 months under the old label, full year under the new one (a label switch),
    plus `overlaps`: (old value, new value) pairs for quarters reported under both labels."""
    rows = [
        row(OLD, "2025-11-30", 4.5, "2026-01-05", "2025-09-01"),
        row(OLD, "2026-02-28", 4.7, "2026-04-05", "2025-12-01"),
        row(OLD, "2026-05-31", 4.8, "2026-07-05", "2026-03-01"),
        row(OLD, "2026-05-31", 14.0, "2026-07-05", "2025-09-01"),      # 9 months, old label
        row(NEW, "2026-08-31", 19.0, "2026-10-09", "2025-09-01"),      # full year, new label
    ]
    starts = ["2024-09-01", "2024-12-01", "2025-03-01"]
    ends = ["2024-11-30", "2025-02-28", "2025-05-31"]
    for (old_v, new_v), s, e in zip(overlaps, starts, ends):
        rows += [row(OLD, e, old_v, "2025-07-05", s), row(NEW, e, new_v, "2026-07-05", s)]
    return pd.DataFrame(rows)


def q4_check(df):
    return sec.check_q4_across_labels(df, CFG)


def test_q4_across_agreeing_labels_is_calculated_and_traceable():
    df = sec.prepare(adi_like([(4.0, 4.0), (4.1, 4.1), (4.2, 4.2)]), CFG)   # 3 agreeing overlaps
    q4 = get(df, "cogs", "2026Q3")
    assert q4["value"] == 19.0 - 14.0 and bool(q4["is_calculated"])
    assert OLD in q4["calculated_from"] and NEW in q4["calculated_from"]
    assert q4_check(df)["status"] == "pass"


def test_q4_across_labels_without_enough_evidence_needs_a_person():
    df = sec.prepare(adi_like([(4.0, 4.0)]), CFG)                          # only 1 overlap
    assert df[(df["metric"] == "cogs") & (df["calendar_quarter"] == "2026Q3")].empty
    result = q4_check(df)
    assert result["status"] == "warn"
    assert result["notes"][0]["outcome"] == "no_evidence"


def test_q4_across_disagreeing_labels_is_left_empty_and_fails():
    df = sec.prepare(adi_like([(4.0, 4.0), (4.1, 4.6)]), CFG)              # 2nd overlap 12% apart
    assert df[(df["metric"] == "cogs") & (df["calendar_quarter"] == "2026Q3")].empty
    result = q4_check(df)
    assert result["status"] == "fail"
    assert result["notes"][0]["outcome"] == "disagree"


def test_a_clean_table_can_be_written_to_parquet(tmp_path):
    """Found Dec 24 on the first real SEC clean: the checks' working notes (df.attrs) held
    numbers parquet can't store, so writing the table failed after every check passed."""
    from clean import save_table
    clean_df, results = clean(facts(), CFG)
    assert clean_df.attrs                                  # the notes are there for the checks
    save_table(clean_df, tmp_path / "sec.parquet")
    assert len(pd.read_parquet(tmp_path / "sec.parquet")) == len(clean_df)
