"""
Unit tests for the concordance source (src/adapters/concordance.py).

Most tests build a tiny zip in the same format as Census's: fixed-width data lines plus a
layout file that says where each field sits. One test uses the real 2026 file if it has
been downloaded (data/explore/sbsdf_2026.zip, not on GitHub), and is skipped otherwise.

Run:  python -m pytest tests/
"""

import io
import zipfile
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from helpers import load_source
from adapters import concordance as conc
from clean import clean
from compare_snapshots import compare

CFG = load_source("concordance")
OUR = list(load_source("census_trade")["products"])
REAL_ZIP = Path(__file__).resolve().parent.parent / "data" / "explore" / "sbsdf_2026.zip"

LAYOUT = {  # field: (start, end), 1-based inclusive, as Census writes them
    "COMMODITY": (1, 10), "Descrip_1": (15, 65), "Descrip_2": (70, 219),
    "QUANTITY_1": (225, 227), "QUANTITY_2": (233, 235), "SITC": (241, 245),
    "END_USE": (251, 255), "USDA": (261, 261), "NAICS": (266, 271), "HITECH": (277, 278),
}


def layout_text(layout):
    lines = ["CHARACTER       NAME            DESCRIPTION OF FIELD"]
    for name, (a, b) in layout.items():
        pos = f"{a}" if a == b else f"{a}-{b}"
        lines.append(f"{pos:<16}{name:<16}some description")
    return "\n".join(lines)


def data_line(layout, **values):
    width = max(b for _, b in layout.values())
    line = [" "] * width
    for name, (a, b) in layout.items():
        text = str(values.get(name, "")).ljust(b - a + 1)[: b - a + 1]
        line[a - 1:b] = list(text)
    return "".join(line)


def rows_for(naics_by_product, extra=()):
    """One 10-digit code per product, plus any extra (hs10, naics) pairs."""
    pairs = [(hs6 + "0010", naics_by_product.get(hs6, "334413")) for hs6 in OUR] + list(extra)
    return pairs


def make_zip(import_rows, export_rows, layout=LAYOUT, names=("iconcord.txt", "econcord.txt",
                                                             "imp-stru.txt", "exp-stru.txt")):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, rows in [(names[0], import_rows), (names[1], export_rows)]:
            z.writestr(name, "\n".join(data_line(layout, COMMODITY=c, Descrip_1="X", NAICS=n)
                                       for c, n in rows))
        z.writestr(names[2], layout_text(layout))
        z.writestr(names[3], layout_text(layout))
        z.writestr("readme.txt", "IMP-CODE.TXT ...")
    return buf.getvalue()


def status(results, name):
    return next(r for r in results if r["check"] == name)["status"]


def test_layout_file_is_read_including_single_positions():
    parsed = conc.parse_layout(layout_text(LAYOUT))
    assert parsed["NAICS"] == (266, 271) and parsed["USDA"] == (261, 261)


def test_fields_follow_the_layout_even_when_census_moves_them():
    moved = {**LAYOUT, "NAICS": (281, 286), "HITECH": (290, 291)}   # Census widened something
    raw = conc.read_zip(make_zip(rows_for({}), rows_for({}), layout=moved), CFG)
    assert set(raw["naics"]) == {"334413"}                          # still read correctly


def test_missing_field_in_layout_stops_the_pull():
    without = {k: v for k, v in LAYOUT.items() if k != "NAICS"}
    with pytest.raises(SystemExit) as e:
        conc.read_zip(make_zip(rows_for({}), rows_for({}), layout=without), CFG)
    assert "NAICS" in str(e.value)


def test_unexpected_file_names_stop_the_pull():
    with pytest.raises(SystemExit):
        conc.read_zip(make_zip(rows_for({}), rows_for({}),
                               names=("imports.txt", "exports.txt", "layout_a.txt", "layout_b.txt")),
                      CFG)


def test_good_table_passes_every_check():
    raw = conc.read_zip(make_zip(rows_for({}), rows_for({})), CFG)
    _, results = clean(raw, CFG)
    assert all(r["status"] == "pass" for r in results), results


def test_missing_product_fails():
    imports = [r for r in rows_for({}) if not r[0].startswith("854232")]
    _, results = clean(conc.read_zip(make_zip(imports, rows_for({})), CFG), CFG)
    assert status(results, "our_products_present") == "fail"


def test_product_split_across_industries_warns():
    split = rows_for({}, extra=[("3818000020", "325998")])          # wafers: 334413 and 325998
    _, results = clean(conc.read_zip(make_zip(split, rows_for({})), CFG), CFG)
    assert status(results, "one_industry_per_product") == "warn"


def test_invalid_industry_code_fails_for_ours_and_warns_for_others():
    other = rows_for({}, extra=[("0102210010", "1121XX")])         # Census's broad category
    _, results = clean(conc.read_zip(make_zip(other, rows_for({})), CFG), CFG)
    assert status(results, "industry_codes_valid") == "warn"
    ours_bad = rows_for({"854232": "33441X"})
    _, results = clean(conc.read_zip(make_zip(ours_bad, rows_for({})), CFG), CFG)
    assert status(results, "industry_codes_valid") == "fail"


def test_falls_back_to_last_years_file_and_says_so(monkeypatch):
    content = make_zip(rows_for({}), rows_for({}))
    monkeypatch.setattr(conc, "download", lambda cfg, year: None if year == 2027 else content)
    _, year, fell_back = conc.latest_zip(CFG, today=date(2027, 1, 5))
    assert year == 2026 and fell_back


def test_no_file_for_this_or_last_year_stops(monkeypatch):
    monkeypatch.setattr(conc, "download", lambda cfg, year: None)
    with pytest.raises(SystemExit):
        conc.latest_zip(CFG, today=date(2027, 1, 5))


def test_revision_tracking_flags_an_industry_change():
    old = conc.read_zip(make_zip(rows_for({}), rows_for({})), CFG)
    new = conc.read_zip(make_zip(rows_for({"848620": "333249"}), rows_for({})), CFG)
    result = compare(old, new, CFG)
    revised = result[result["status"] == "revised"]
    assert list(revised["hs10"]) == ["8486200010"] and list(revised["naics_new"]) == ["333249"]


@pytest.mark.skipif(not REAL_ZIP.exists(), reason="real concordance file not downloaded")
def test_real_2026_mapping_for_our_products():
    raw = conc.read_zip(REAL_ZIP.read_bytes(), CFG)
    m = conc.industry_map(conc.prepare(raw, CFG), CFG)
    got = {(r.flow, r.hs6): r.industries for r in m.itertuples()}
    for flow in ("imports", "exports"):
        for chip in ("854231", "854232", "854233", "854239"):
            assert got[(flow, chip)] == ["334413"]
        assert got[(flow, "848620")] == ["333242"]
        assert got[(flow, "280429")] == ["325120"]
        assert got[(flow, "280461")] == ["331410"]
    assert got[("imports", "381800")] == ["334413"]   # doped wafers: semiconductors coming in
    assert got[("exports", "381800")] == ["325998"]   # ...and chemicals going out
