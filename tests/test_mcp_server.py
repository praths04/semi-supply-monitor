"""The question server (src/mcp_server.py): six read-only tools over the report's own data."""
import hashlib
import json
from pathlib import Path

import pytest

import helpers  # noqa: F401  (puts src/ on the path)
import kpis
import mcp_server as m

ROOT = Path(__file__).resolve().parent.parent


def card(hs6, product, country, weight_ok=True, **extra):
    months = [f"2025-{i:02d}" for i in range(1, 13)] + [f"2026-{i:02d}" for i in range(1, 13)]
    return {"hs6": hs6, "product": product, "product_full": product.upper(), "country": country,
            "country_raw": country.upper(), "share": 40.0, "tier": "Medium", "months": 2, "new": False,
            "kinds": "dollars, share, surge", "n_kinds": 3, "story": "falling", "sentence": "Imports fell.",
            "steps": ["Call suppliers."], "notes": [],
            "evidence": [["Dollars", "$1M", "$3M avg", "-67%"]],
            "chart": {"months": months, "value": list(range(24)), "weight": list(range(24)) if weight_ok else None,
                      "price": [1.0] * 24 if weight_ok else None, "share": [40.0] * 24, "weight_ok": weight_ok},
            **extra}


@pytest.fixture
def report(tmp_path):
    data = {"month": "2026-12", "generated": "2027-02-20", "headline": "2 supply warnings this month",
            "freshness": {"released": "2027-02-05", "pulled": "2027-02-19"},
            "warnings": [card("854232", "Memory chips", "Malaysia"),
                         card("854239", "Other chips", "South Korea", weight_ok=False)],
            "verified_hidden": [card("280429", "Rare gases (mostly helium)", "Qatar",
                                     check={"verified_by": "reviewer"})],
            "cleared": ["Thailand · Other chips"],
            "revisions": [{"source": "Census trade", "revised": 3}], "revision_line": "Census trade: 3 values"}
    path = tmp_path / "latest_data.json"
    path.write_text(json.dumps(data))
    return path


def test_every_answer_says_where_its_numbers_come_from(report):
    about = m.latest_warnings(report)["about"]
    assert about["data_month"] == "2026-12" and about["census_released"] == "2027-02-05"
    assert about["pulled"] == "2027-02-19"


def test_latest_warnings_lists_the_shown_cards(report):
    r = m.latest_warnings(report)
    assert [w["country"] for w in r["warnings"]] == ["Malaysia", "South Korea"]
    assert r["verified_and_hidden"] == 1 and r["cleared_since_last_month"] == ["Thailand · Other chips"]


def test_a_warning_is_found_by_any_part_of_its_name_or_code(report):
    assert m.warning_detail("memory", "malay", report)["hs6"] == "854232"
    assert m.warning_detail("854239", "korea", report)["country"] == "South Korea"
    d = m.warning_detail("helium", "qatar", report)          # verified ones can be asked about too
    assert d["verified"] is True and d["verification"]["verified_by"] == "reviewer"
    assert d["evidence"][0] == {"signal": "Dollars", "this_month": "$1M", "usual": "$3M avg", "change": "-67%"}


def test_no_match_or_several_matches_lists_the_choices(report):
    r = m.warning_detail("chips", "", report)                 # two cards match "chips"
    assert "error" in r and "Memory chips / Malaysia" in r["warnings_this_month"]


def test_series_gives_the_cards_24_months(report):
    r = m.series("memory", "malaysia", report)
    assert len(r["months"]) == 24 and r["months"][-1] == {"month": "2026-12", "dollars": 23, "kilos": 23,
                                                          "dollars_per_kilo": 1.0, "share_pct": 40.0}
    assert r["kilos_note"] is None


def test_series_leaves_out_kilos_where_the_weight_rules_dont_apply(report):
    r = m.series("other chips", "korea", report)
    assert r["months"][0]["kilos"] is None and "80%" in r["kilos_note"]


def test_series_only_covers_pairs_in_this_months_report(report):
    r = m.series("polysilicon", "germany", report)
    assert "error" in r and "months" not in r


def test_explain_rule_knows_the_seven_rules_and_the_kpis():
    assert set(m.RULE_KINDS) == set(kpis.KINDS) and m.RULE_KINDS == kpis.KINDS   # no drift from kpis.py
    r = m.explain_rule("surge")
    assert r["kind"] == "surge" and r["settings"]["warning_threshold_pct"] == 60
    assert "single biggest supplier" in m.explain_rule("import_concentration")["definition"]
    assert "warning_rules" in m.explain_rule("nonsense")


def test_search_decisions_is_newest_first_and_capped():
    r = m.search_decisions("the")
    assert r["matches"] > m.MAX_DECISIONS and r["shown"] == m.MAX_DECISIONS
    assert r["newest_first"][0]["title"].startswith("2027")
    assert all(len(e["text"]) <= m.MAX_ENTRY_CHARS + 3 for e in r["newest_first"])
    assert m.search_decisions("neon")["matches"] >= 1


def test_no_report_yet_gives_a_plain_message(tmp_path):
    r = m.latest_warnings(tmp_path / "missing.json")
    assert "run `python src/report.py` first" in r["error"]


def test_the_server_is_read_only(report):
    """No tool changes a file, and the module can't write or reach the network."""
    watched = [report, m.KPI_FILE, m.DECISION_LOG]
    before = [hashlib.md5(p.read_bytes()).hexdigest() for p in watched]
    m.latest_warnings(report); m.warning_detail("memory", "malaysia", report); m.series("memory", "malaysia", report)
    m.explain_rule("surge"); m.revisions(report); m.search_decisions("neon")
    assert [hashlib.md5(p.read_bytes()).hexdigest() for p in watched] == before
    code = Path(m.__file__).read_text()
    for banned in ("write_text", "write_bytes", '"w"', "'w'", "requests", "http_utils", "urllib", "subprocess"):
        assert banned not in code, banned


def test_the_mcp_server_offers_six_read_only_tools():
    pytest.importorskip("mcp")
    import asyncio
    server = m.build_server()
    tools = asyncio.run(server.list_tools())
    assert sorted(t.name for t in tools) == sorted(f.__name__ for f in m.TOOLS)
    assert all(t.annotations.read_only_hint for t in tools)
    series_args = next(t for t in tools if t.name == "series").input_schema["properties"]
    assert set(series_args) == {"product", "country"}          # the tests-only path is hidden


def test_every_tool_call_is_logged(report, caplog):
    with caplog.at_level("INFO", logger="semi-supply-monitor"):
        m.warning_detail("memory", "malaysia", report)
    assert "tool call: warning_detail ['memory', 'malaysia']" in caplog.text
