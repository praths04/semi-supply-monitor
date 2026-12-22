"""
Concordance adapter: Census's official HS -> NAICS reference table.

  fetch     download the yearly zip (falls back to last year's if this year's isn't out),
            find the data and layout file for each direction, and read every line using
            the field positions the LAYOUT FILE gives (never hard-coded positions)
  prepare   add the 6-digit product code (first 6 digits of the 10-digit code)
  align_for_compare   same, for revision tracking (which watches for industry changes)
  CHECKS    industry_codes_valid, our_products_present, one_industry_per_product

Why read positions from the layout file: each line is fixed-width text ("NAICS is
characters 266-271"). If Census moved a field and we had hard-coded positions, every
industry code would silently become a slice of some other field. Reading the layout each
run follows such a change, and stops with a clear error if a field we need is gone.
"""

import io
import re
import zipfile
from datetime import date

import pandas as pd
import requests

from checks import result
from config import load_source

LAYOUT_LINE = re.compile(r"^\s*(\d+)(?:\s*-\s*(\d+))?\s+(\S+)")


# ---------- Download ----------

def download(cfg: dict, year: int) -> bytes | None:
    """The zip for one year, or None if Census hasn't published it (404)."""
    url = cfg["url_template"].format(year=year)
    resp = requests.get(url, timeout=60, headers={"User-Agent": cfg["user_agent"]})
    if resp.status_code == 404:
        return None
    if resp.status_code != 200:
        raise RuntimeError(f"Census returned {resp.status_code} for {url}")
    return resp.content


def latest_zip(cfg: dict, today: date | None = None) -> tuple[bytes, int, bool]:
    """This year's zip, or last year's if this year's isn't published yet.
    Returns (zip bytes, year used, whether it fell back)."""
    year = (today or date.today()).year
    content = download(cfg, year)
    if content is not None:
        return content, year, False
    content = download(cfg, year - 1)
    if content is None:
        raise SystemExit(f"No concordance zip found for {year} or {year - 1}.")
    return content, year - 1, True


# ---------- Reading the files ----------

def parse_layout(text: str) -> dict[str, tuple[int, int]]:
    """Layout file -> {field name: (start, end)}, 1-based and inclusive as Census writes
    them, e.g. '266-271   NAICS' -> {'NAICS': (266, 271)}; '261   USDA' -> (261, 261)."""
    fields = {}
    for line in text.splitlines():
        m = LAYOUT_LINE.match(line)
        if m:
            start, end, name = int(m.group(1)), int(m.group(2) or m.group(1)), m.group(3)
            fields[name] = (start, end)
    return fields


def pick_files(names: list[str], rules: dict) -> tuple[str, str]:
    """Find exactly one data file and one layout file for a direction."""
    layout = [n for n in names if rules["layout_contains"] in n.lower()]
    data = [n for n in names if n.lower().startswith(rules["data_starts_with"])
            and "stru" not in n.lower() and "readme" not in n.lower()]
    if len(layout) != 1 or len(data) != 1:
        raise SystemExit(f"Expected one data and one layout file matching {rules}, found "
                         f"data={data}, layout={layout}. The zip's contents changed; check it.")
    return data[0], layout[0]


def read_fixed_width(text: str, layout: dict, fields: dict) -> pd.DataFrame:
    missing = [f for f in fields if f not in layout]
    if missing:
        raise SystemExit(f"The layout file no longer has these fields: {missing}")
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        rows.append({ours: line[layout[theirs][0] - 1: layout[theirs][1]].strip()
                     for theirs, ours in fields.items()})
    return pd.DataFrame(rows, columns=list(fields.values()))


def read_zip(content: bytes, cfg: dict) -> pd.DataFrame:
    frames = []
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        names = z.namelist()
        for flow, rules in cfg["files"].items():
            data_name, layout_name = pick_files(names, rules)
            layout = parse_layout(z.read(layout_name).decode("latin-1"))
            df = read_fixed_width(z.read(data_name).decode("latin-1"), layout, cfg["fields"])
            frames.append(df.assign(flow=flow, source_file=data_name))
    return pd.concat(frames, ignore_index=True)


def fetch(cfg: dict) -> tuple[pd.DataFrame, dict]:
    content, year, fell_back = latest_zip(cfg)
    data = read_zip(content, cfg)
    if fell_back:
        print(f"  NOTE: the {year + 1} file isn't published yet; using {year}.")
    print(f"  {year} concordance: " + ", ".join(
        f"{flow} {n:,} codes" for flow, n in data.groupby("flow").size().items()))
    return data, {"year_used": year, "fell_back_to_previous_year": fell_back}


# ---------- Prepare ----------

def prepare(raw: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    return raw.assign(hs6=raw["hs10"].str[:6])


def align_for_compare(old: pd.DataFrame, new: pd.DataFrame, cfg: dict):
    """Revision tracking groups changes by product, so both pulls need the 6-digit code."""
    return prepare(old, cfg), prepare(new, cfg)


def our_products(cfg: dict) -> list[str]:
    return list(load_source(cfg["products_from"])["products"])


# ---------- Concordance-only checks ----------

def check_industry_codes_valid(df: pd.DataFrame, cfg: dict) -> dict:
    """Every industry code is 6 digits. For our products this must hold (fail); for other
    products a bad code is only reported (warn). It also catches a misread layout."""
    bad = df[~df["naics"].str.fullmatch(r"\d{6}")]
    ours = bad[bad["hs6"].isin(our_products(cfg))]
    status = "fail" if len(ours) else "warn" if len(bad) else "pass"
    return result("industry_codes_valid", status,
                  f"{len(df) - len(bad):,} of {len(df):,} codes have a 6-digit industry code; "
                  f"{len(ours)} invalid among our products",
                  invalid_examples=bad[["flow", "hs10", "naics"]].head(5).to_dict("records"))


def check_our_products_present(df: pd.DataFrame, cfg: dict) -> dict:
    missing = {flow: sorted(set(our_products(cfg)) - set(g["hs6"]))
               for flow, g in df.groupby("flow")}
    missing = {flow: m for flow, m in missing.items() if m}
    return result("our_products_present", "fail" if missing else "pass",
                  f"missing: {missing}" if missing
                  else f"all {len(our_products(cfg))} products present for imports and exports")


def industry_map(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Our products: which industries their 10-digit codes point to, per direction."""
    ours = df[df["hs6"].isin(our_products(cfg))]
    return (ours.groupby(["flow", "hs6"])["naics"]
            .agg(industries=lambda s: sorted(set(s)), codes="count").reset_index())


def check_one_industry_per_product(df: pd.DataFrame, cfg: dict) -> dict:
    """If a product's 10-digit codes point to different industries, it needs the 90% rule
    (measure each industry's share of trade value, then a person decides)."""
    m = industry_map(df, cfg)
    split = m[m["industries"].str.len() > 1]
    return result("one_industry_per_product", "warn" if len(split) else "pass",
                  f"{len(split)} product-direction(s) split across industries (needs the 90% rule)"
                  if len(split) else
                  f"each of our products maps to one industry per direction ({len(m)} checked)",
                  mapping=m.assign(industries=m["industries"].str.join(", ")).to_dict("records"))


CHECKS = {
    "industry_codes_valid": check_industry_codes_valid,
    "our_products_present": check_our_products_present,
    "one_industry_per_product": check_one_industry_per_product,
}
