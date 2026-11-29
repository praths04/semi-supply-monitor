"""
Universal data quality checks and cleaning steps.

Nothing here knows about Census, the Federal Reserve or the SEC. Every column name and
rule comes from the source's config file (sources/<name>.yaml), so the same code checks
any source. Checks that only make sense for one source live in that source's adapter.

Each check returns a result: pass, warn or fail. A fail stops the pipeline.
"""

import pandas as pd


def result(name: str, status: str, detail: str, **extra) -> dict:
    """One check result. status: pass, warn or fail (fail stops the pipeline)."""
    return {"check": name, "status": status, "detail": detail, **extra}


def rows_where(df: pd.DataFrame, condition: dict) -> pd.Series:
    """True for rows matching every column: value pair, e.g. {"row_type": "country"}."""
    mask = pd.Series(True, index=df.index)
    for column, value in condition.items():
        mask &= df[column] == value
    return mask


def key_columns(df: pd.DataFrame, cfg: dict) -> list[str]:
    """The record key from the config, limited to columns this table has."""
    return [c for c in cfg["key"] if c in df.columns]


# ---------- Periods ----------

PERIOD_FORMATS = {
    "monthly": ("M", lambda p: p.strftime("%Y-%m")),   # 2026-10
    "quarterly": ("Q", lambda p: str(p)),              # 2026Q3 (calendar quarter)
}


def all_periods(first: str, last: str, frequency: str) -> list[str]:
    """Every period from first to last, inclusive, in the source's frequency."""
    if frequency not in PERIOD_FORMATS:
        raise SystemExit(f"Unknown frequency '{frequency}'. Known: {list(PERIOD_FORMATS)}")
    freq, fmt = PERIOD_FORMATS[frequency]
    return [fmt(p) for p in pd.period_range(first, last, freq=freq)]


# ---------- Checks ----------

def check_duplicates(df: pd.DataFrame, cfg: dict) -> dict:
    """Every record appears once on the key columns."""
    key = key_columns(df, cfg)
    dups = int(df.duplicated(key).sum())
    return result("no_duplicate_records", "pass" if dups == 0 else "fail",
                  f"{dups} duplicate records on key {key}")


def check_reconciliation(df: pd.DataFrame, cfg: dict) -> dict:
    """The parts (e.g. countries) must add up to the source's own total, group by group."""
    rules = cfg["reconcile"]
    col = rules["value_column"]
    group = [c for c in key_columns(df, cfg) if c != rules["entity_column"]]
    parts = df[rows_where(df, rules["parts"])].groupby(group)[col].sum()
    totals = df[rows_where(df, rules["total"])].set_index(group)[col]
    joined = pd.concat([parts.rename("parts"), totals.rename("official")], axis=1)

    missing_total = int(joined["official"].isna().sum())
    diff = (joined["parts"].fillna(0) - joined["official"]).abs()
    mismatched = joined[diff > rules["tolerance_usd"]]
    worst = mismatched.assign(diff=diff).nlargest(3, "diff").reset_index().to_dict("records")

    status = "pass" if len(mismatched) == 0 and missing_total == 0 else "fail"
    return result("countries_add_up_to_total", status,
                  f"{len(joined) - len(mismatched)} of {len(joined)} groups reconcile; "
                  f"{missing_total} groups have no official total row",
                  worst_mismatches=worst)


def check_completeness(df: pd.DataFrame, cfg: dict) -> dict:
    """Every expected series is present, and none has gaps.

    completeness.span (config):
      all          (default) every series must cover every period from the earliest to the
                   latest period in the data (Census, Fed: everything is published together)
      each_series  only gaps inside each series' own first..last period count. For sources
                   where items report on different dates (company filings), a series that
                   simply hasn't reported its latest period yet is not "missing"
    """
    rules = cfg["completeness"]
    date_col = cfg["date_column"]
    frequency = cfg.get("frequency", "monthly")
    periods = sorted(df[date_col].unique())
    missing_values = {col: sorted(set(values) - set(df[col]))
                      for col, values in rules.get("expected", {}).items()}
    missing_values = {col: vals for col, vals in missing_values.items() if vals}
    problems = []

    if rules.get("span", "all") == "each_series":
        gaps_by_series, latest = {}, {}
        for name, group in df.groupby(rules["series"]):
            have = sorted(group[date_col].unique())
            gaps = sorted(set(all_periods(have[0], have[-1], frequency)) - set(have))
            label = " / ".join(name) if isinstance(name, tuple) else str(name)
            latest[label] = have[-1]
            if gaps:
                gaps_by_series[label] = gaps
        if gaps_by_series:
            problems.append(f"gaps inside series: {gaps_by_series}")
        detail_ok = (f"no gaps inside any of the {len(latest)} {' x '.join(rules['series'])} "
                     f"series; latest period varies by series (not filed yet is not missing)")
        extra = {"latest_period_by_series": latest}
    else:
        expected = all_periods(periods[0], periods[-1], frequency)
        gaps = sorted(set(expected) - set(periods))
        series = df.groupby(rules["series"])[date_col].nunique()
        short = series[series < len(expected)]
        if gaps:
            problems.append(f"periods missing entirely: {gaps}")
        if len(short):
            problems.append(f"series missing periods: {short.to_dict()}")
        detail_ok = (f"all {len(series)} {' x '.join(rules['series'])} "
                     f"series cover {len(expected)} periods")
        extra = {}

    for col, vals in missing_values.items():
        problems.append(f"no data for {col}: {vals}")
    return result("complete_coverage", "fail" if problems else "pass",
                  "; ".join(problems) or detail_ok,
                  first_period=periods[0], latest_period=periods[-1], **extra)


def check_no_missing_values(df: pd.DataFrame, cfg: dict) -> dict:
    """Columns listed in required_values must never be empty."""
    columns = cfg.get("required_values", [])
    missing = {c: int(df[c].isna().sum()) for c in columns}
    bad = {c: n for c, n in missing.items() if n}
    detail = (f"{sum(bad.values())} empty values in {bad}" if bad
              else f"0 empty values in {columns}")
    return result("no_missing_values", "fail" if bad else "pass", detail)


def check_values_in_range(df: pd.DataFrame, cfg: dict) -> dict:
    """Values must fall inside the ranges in the config (e.g. a percentage between 0 and 100).
    These are impossible values, not unusual ones, so any breach fails."""
    problems, checked = [], 0
    for rule in cfg.get("ranges", []):
        rows = df[rows_where(df, rule.get("where", {}))]
        values = rows[rule["column"]].dropna()
        checked += len(values)
        too_low = int((values < rule["min"]).sum()) if "min" in rule else 0
        too_high = int((values > rule["max"]).sum()) if "max" in rule else 0
        if too_low or too_high:
            problems.append(f"{rule.get('where', {})}: {too_low} below {rule.get('min')}, "
                            f"{too_high} above {rule.get('max')}")
    detail = "; ".join(problems) or f"all {checked:,} values inside their allowed ranges"
    return result("values_in_range", "fail" if problems else "pass", detail)


# ---------- Cleaning steps ----------

def fill_missing_periods(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Give every series a row for every period, if the config says gaps mean zero.

    missing_periods: zero         a missing row means nothing happened (e.g. no trade)
    missing_periods: leave_empty  a missing row means unknown (e.g. a filing not found)
    Filled rows are marked is_filled=True so they can always be told apart.
    """
    if cfg["missing_periods"] != "zero":
        return df.assign(is_filled=False)

    date_col = cfg["date_column"]
    series_key = [c for c in key_columns(df, cfg) if c != date_col]
    periods = all_periods(df[date_col].min(), df[date_col].max(), cfg.get("frequency", "monthly"))

    series = df[series_key].drop_duplicates()
    grid = series.merge(pd.DataFrame({date_col: periods}), how="cross")
    filled = grid.merge(df, on=series_key + [date_col], how="left", indicator=True)
    filled["is_filled"] = filled.pop("_merge") == "left_only"

    value_cols = [c for c in cfg["value_columns"] if c in filled.columns]
    filled[value_cols] = filled[value_cols].fillna(0)

    # Carry descriptive text (names, labels) onto the filled rows
    for col in cfg.get("carry_columns", []):
        if col in filled.columns:
            filled[col] = filled.groupby(series_key)[col].transform("first")
    return filled


def report_filled(df: pd.DataFrame) -> dict:
    filled = int(df["is_filled"].sum())
    return result("missing_months_filled", "pass",
                  f"{filled:,} rows had no record and were filled with zero")


# Universal checks that run on the labeled table before filtering, by config name
CHECKS = {
    "no_duplicate_records": check_duplicates,
    "countries_add_up_to_total": check_reconciliation,
    "complete_coverage": check_completeness,
    "no_missing_values": check_no_missing_values,
    "values_in_range": check_values_in_range,
}
