"""
Unit tests for the monthly report (src/report.py, src/report_html.py), with tiny made-up
tables where every answer is known.

Run:  python -m pytest tests/
"""

import json

import pandas as pd

import helpers  # noqa: F401  (puts src/ on the path)
import kpis
import report
import report_html

CFG = kpis.load_kpis()
S = CFG["settings"]
TEMPLATES = report.load_yaml("templates.yaml")


def months(n, start="2024-01"):
    return [str(pd.Period(start, "M") + i) for i in range(n)]


def trade(values: dict, weights: dict | None = None, hs6="854231", product="Processors and controllers"):
    rows = []
    for country, series in values.items():
        kg = (weights or {}).get(country, [v / 100 for v in series])
        for m, v, w in zip(months(len(series)), series, kg):
            rows.append(("imports", hs6, product, country, m, float(v), "all", "country", float(v), 0.0, float(w), 0.0))
    return pd.DataFrame(rows, columns=["flow", "hs6", "product", "country_name", "month", "total_value_usd",
                                       "origin", "row_type", "air_value_usd", "vessel_value_usd",
                                       "air_weight_kg", "vessel_weight_kg"])


def fed():
    return pd.DataFrame({"metric": "utilization_pct", "month": months(24), "value": [80.0] * 24})


def companies():
    return pd.DataFrame({"ticker": ["MU"] * 6, "role": ["target"] * 6, "hs6": ["854232"] * 6,
                         "calendar_quarter": ["2024Q3", "2024Q4", "2025Q1", "2025Q2", "2025Q3", "2025Q4"],
                         "inventory": [8e9] * 6, "cogs": [6e9] * 6})


def build(t, verified=None, releases=None):
    values, shares, warned = kpis.compute(t, fed(), companies(), CFG)
    return report.build(t, values, warned, shares, S, TEMPLATES, verified or [], releases or {}, today="2026-01-15")


COLLAPSE = {"MALAYSIA": [100] * 23 + [0], "TAIWAN": [100] * 24}     # Malaysia stops in 2025-12


# ---------- Stories and wording ----------

def test_every_story_in_the_templates_fills_without_errors():
    values = {k: "x" for k in ["country", "product", "product_lc", "share", "month_name", "value", "avg_value",
                               "last_year", "times", "drop_pct", "weight_pct", "price_pct", "backup",
                               "share_now", "share_before"]}
    for name, t in TEMPLATES["stories"].items():
        for text in [t["sentence"], t.get("sentence_zero", ""), *t["steps"]]:
            report.fill(text, values)
    assert set(TEMPLATES["stories"]) == {"stopped", "demand_boom", "surge", "fewer_pricier", "falling"}


def test_the_story_is_chosen_in_order():
    row = lambda value, avg: pd.Series({"value": value, "avg_value": avg})
    assert report.story(row(5, 100), {"surge"}, {"surge"}) == "stopped"          # stopped comes first
    assert report.story(row(300, 100), {"surge"}, {"surge", "weight"}) == "surge"
    assert report.story(row(60, 100), set(), {"weight", "price", "dollars"}) == "fewer_pricier"
    assert report.story(row(60, 100), set(), {"dollars", "share", "weight"}) == "falling"


def test_a_stop_gets_the_zero_sentence_with_backup_suppliers():
    data = build(trade(COLLAPSE))
    w = data["warnings"][0]
    assert w["country"] == "Malaysia" and w["story"] == "stopped" and w["new"]
    assert w["sentence"].startswith("Imports stopped in December: $0")
    assert w["steps"][1].startswith("Check backup supply from Taiwan (5")      # 52%: Malaysia's $0 month counts


def test_country_names_read_naturally():
    assert report.title_country("KOREA, SOUTH") == "South Korea"
    assert report.title_country("MALAYSIA") == "Malaysia"
    assert report.in_sentence("Netherlands") == "the Netherlands" and report.in_sentence("Japan") == "Japan"


# ---------- New, cleared, streaks ----------

def test_streaks_count_consecutive_months():
    w = pd.DataFrame({"hs6": "1", "country_name": "A", "month": ["2025-08", "2025-10", "2025-11", "2025-12"]})
    assert report.streaks(w, "2025-12") == {("1", "A"): 3}


def test_new_and_cleared_compare_with_last_month():
    # Malaysia collapses in 2025-11 and is back to normal in 2025-12 -> cleared
    t = trade({"MALAYSIA": [100] * 22 + [0, 100], "TAIWAN": [100] * 24})
    data = build(t)
    assert data["warnings"] == [] and data["cleared"] == ["Malaysia · Processors"]


# ---------- Verification ----------

def test_verification_status_rules():
    check = {"data_month": "2025-11", "kinds": 3}
    assert report.verification_status(None, "2025-11", 3) is None
    assert report.verification_status(check, "2025-11", 3) == "hidden"       # same episode, no worse
    assert report.verification_status(check, "2025-11", 4) == "worse"        # more kinds agree now
    assert report.verification_status(check, "2025-12", 3) == "again"        # cleared, fired again


def test_a_verified_warning_moves_to_the_verified_tab():
    check = [{"product": "854231", "country": "MALAYSIA", "data_month": "2025-12", "kinds": 5,
              "verified_by": "planner", "verified_on": "2026-01-10", "note": "ok"}]
    data = build(trade(COLLAPSE), verified=check)
    assert data["warnings"] == [] and len(data["verified_hidden"]) == 1
    assert data["verification_log"] == check


def test_a_verified_warning_that_got_worse_comes_back_with_a_note():
    check = [{"product": "854231", "country": "MALAYSIA", "data_month": "2025-12", "kinds": 1,
              "verified_by": "planner", "verified_on": "2026-01-10"}]
    data = build(trade(COLLAPSE), verified=check)
    assert len(data["warnings"]) == 1 and "worse since" in data["warnings"][0]["notes"][-1]


# ---------- Lumpy suppliers ----------

def test_lumpy_suppliers_get_a_note():
    lumpy = [0, 100] * 11 + [100, 0]          # 11 of the 24 months before are $0
    data = build(trade({"MALAYSIA": lumpy, "TAIWAN": [100] * 24}))
    assert len(data["warnings"]) == 1
    assert "ships in lumps (11 of the last 24 months" in data["warnings"][0]["notes"][0]


def test_a_steady_supplier_gets_no_lumpy_note():
    data = build(trade(COLLAPSE))
    assert not any("lumps" in n for n in data["warnings"][0]["notes"])


# ---------- Charts, market, freshness ----------

def test_every_warning_has_24_months_of_chart_data():
    data = build(trade(COLLAPSE))
    c = data["warnings"][0]["chart"]
    assert len(c["months"]) == 24 and c["months"][-1] == "2025-12" and len(c["value"]) == 24
    assert c["weight_ok"] and len(c["weight"]) == 24


def test_market_shares_and_top_suppliers():
    data = build(trade(COLLAPSE))
    p = data["market"]["products"][0]
    assert [t["country"] for t in p["top"]][:2] == ["Taiwan", "Malaysia"] and p["top"][0]["share"] > 50


def test_freshness_splits_the_latency():
    f = report.freshness("2025-12", {"2025-12": "2026-02-05"}, "2026-03-01")
    assert (f["census_days"], f["released"]) == (36, "2026-02-05")
    assert f["pulled"] is None and f["total_days"] is None        # no snapshots in this test


def test_first_pulled_reads_the_snapshots(tmp_path, monkeypatch):
    for run, months_in in [("20251201T000000Z", ["2025-10"]), ("20260210T000000Z", ["2025-10", "2025-12"])]:
        d = tmp_path / "census_trade" / run
        d.mkdir(parents=True)
        pd.DataFrame({"month": months_in}).to_parquet(d / "data.parquet")
        (d / "manifest.json").write_text(json.dumps({"pulled_at": f"{run[:4]}-{run[4:6]}-{run[6:8]}T00:00:00+00:00"}))
    (tmp_path / "census_trade" / ".DS_Store").write_text("x")     # Finder's hidden file (found on a Mac, Dec 31)
    monkeypatch.setattr(report, "SNAPSHOT_DIR", tmp_path)
    assert report.first_pulled("2025-12") == "2026-02-10"
    assert report.first_pulled("2025-10") is None                  # in our very first pull: not recorded


# ---------- The page ----------

def test_the_page_carries_every_warning_and_escapes_text():
    t = trade(COLLAPSE)
    data = build(t)
    data["warnings"][0]["sentence"] = "<script>bad</script>"
    page = report_html.render(data)
    assert "7 supply" not in page and data["headline"] in page
    assert "bad</script>" not in page and "bad<\\/script>" in page     # data can't close the script tag
    payload = json.loads(page.split("const R=")[1].split(";</script>")[0].replace("<\\/", "</"))
    assert len(payload["warnings"]) == len(data["warnings"]) and payload["warnings"][0]["chart"]["months"]


# ---------- Revisions ----------

def _revision_files(tmp_path, source, old, new, revised_months, revised):
    (tmp_path / "snap" / source / old).mkdir(parents=True)
    (tmp_path / "snap" / source / new).mkdir(parents=True)
    d = tmp_path / "rev" / source
    d.mkdir(parents=True)
    (d / f"{old}_vs_{new}_summary.json").write_text(json.dumps(
        {"old_snapshot": old, "new_snapshot": new, "counts": {"revised": revised}, "revised_months": revised_months}))


def test_revisions_since_the_previous_pull_are_listed(tmp_path):
    months = [{"series_id": "X1", "month": "2026-09", "records": 2, "net_change": 0.88},
              {"series_id": "X1", "month": "2026-08", "records": 1, "net_change": -0.07}]
    _revision_files(tmp_path, "fed_capacity", "20261129T001123Z", "20261222T014243Z", months, 3)
    _revision_files(tmp_path, "census_trade", "20261124T025359Z", "20261222T013326Z", [], 0)
    revs = report.revisions(tmp_path / "rev", tmp_path / "snap")
    fed = [r for r in revs if r["source"] == "Fed capacity"][0]
    assert fed["revised"] == 3 and fed["old"] == "2026-11-29" and fed["months"][0]["month"] == "2026-09"
    assert report.revision_line(revs) == ("Census trade: none · Fed capacity: 3 values in 2 earlier months"
                                          " · SEC filings: not compared yet")


def test_an_old_comparison_is_not_shown_as_the_latest(tmp_path):
    # the newest pull hasn't been compared yet: don't show an older comparison as current
    _revision_files(tmp_path, "fed_capacity", "20261129T001123Z", "20261222T014243Z",
                    [{"month": "2026-09", "records": 1, "net_change": 1}], 1)
    (tmp_path / "snap" / "fed_capacity" / "20270107T000000Z").mkdir()
    fed = [r for r in report.revisions(tmp_path / "rev", tmp_path / "snap") if r["source"] == "Fed capacity"][0]
    assert not fed["compared"] and fed["revised"] == 0


# ---------- "Possible demand boom" (not live) ----------

def test_the_demand_boom_rule_needs_all_three_conditions():
    r = lambda share, before, value: pd.Series({"share": share, "avg_share": before, "value": value, "avg_value": 100})
    assert report.is_demand_boom(r(0.5, 0.4, 300), last_year=200)
    assert not report.is_demand_boom(r(0.3, 0.4, 300), last_year=200)      # share dropped
    assert not report.is_demand_boom(r(0.5, 0.4, 300), last_year=350)      # below a year earlier
    assert not report.is_demand_boom(r(0.5, 0.4, 300), last_year=None)


def test_the_demand_boom_label_stays_off_while_not_live():
    boom = pd.Series({"share": 0.5, "avg_share": 0.4, "value": 300, "avg_value": 100})
    assert report.story(boom, {"surge"}, {"surge"}, 200, demand_boom=False) == "surge"
    assert report.story(boom, {"surge"}, {"surge"}, 200, demand_boom=True) == "demand_boom"
    assert TEMPLATES["stories"]["demand_boom"]["live"] is False      # failed its backtest (Jan 2, 2027)


def test_the_report_says_which_sources_were_not_refreshed(tmp_path):
    notes = tmp_path / "run_notes.json"
    notes.write_text(json.dumps({"not_refreshed": {"sec_filings": {"step": "Pulling sec_filings",
                                                                   "last_pulled": "2026-12-22"}}}))
    assert report.not_refreshed(notes) == [{"source": "SEC filings", "step": "Pulling sec_filings",
                                            "last_pulled": "2026-12-22"}]
    assert report.not_refreshed(tmp_path / "missing.json") == []
