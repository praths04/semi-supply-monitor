"""
Onboarding assistant, step 3: a person reviews Claude's proposed data rules, one by one.

For each rule the reviewer sees Claude's proposal (value, confidence, reason) next to
evidence Python computes from the real data. The evidence is shown only to the reviewer and
never sent to Claude. The reviewer approves, edits (with a reason) or rejects (with a reason).
Then every check runs with the approved rules on the real data (a trial run) and the
reviewer saves or cancels.

Where approved rules go:
  - a source with no data rules yet (SEC): written into sources/<source>.yaml, each rule
    with an "AI-proposed, approved/edited by reviewer" comment
  - a source whose rules we wrote by hand (Census, Fed, concordance): those configs are the
    answer key for grading the assistant, so they are never touched; the approved rules go
    to data/assistant_runs/<source>/approved_<time>.yaml
Every review adds an entry to docs/decision_log.md and a full record (decisions, evidence,
trial run) to data/assistant_runs/<source>/review_<time>.json. Step 4 grades Claude's
ORIGINAL proposal, not the reviewed one, so the reviewer's fixes don't inflate its score.

Usage:
    python src/assistant.py review <source>
"""

import copy
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import yaml

from clean import clean
from config import PROJECT_ROOT, SOURCES_DIR, list_snapshots, load_source
from profiler import RUNS_DIR, shape, table_to_profile

REVIEWER = "reviewer"          # the name in approvals and the public decision log
DECISION_LOG = PROJECT_ROOT / "docs" / "decision_log.md"

RULES = ["key", "date_column", "frequency", "value_columns", "missing_periods",
         "completeness_series", "required_values", "ranges", "checks",
         "metric_mapping", "ignore_labels"]
NEEDED = {"key", "date_column", "frequency", "value_columns", "missing_periods"}
LIST_RULES = {"key", "value_columns", "completeness_series", "required_values"}
CHOICES = {"frequency": ["monthly", "quarterly", "reference"],
           "missing_periods": ["zero", "leave_empty"]}
# Config settings the proposal replaces. Everything else in a config (where to get the
# data, products, row types, tolerances, ...) is decided by a person and kept as is.
RULE_SETTINGS = ["key", "date_column", "frequency", "value_columns", "missing_periods",
                 "required_values", "ranges", "checks", "metrics", "ignore_labels"]
EDIT_HINTS = {
    "list": "column names separated by commas, e.g.  series_id, month",
    "date_column": "a column name, or  none  for a lookup table",
    "ranges": "one rule per  ;  as  column min max [where column=value]  with  -  for no "
              "bound, e.g.  value 0 100 where metric=utilization_pct; value 0 -",
    "checks": "check names separated by commas",
    "metric_mapping": 'JSON, e.g.  [{"metric": "inventory", "kind": "instant", '
                      '"labels_in_order": ["InventoryNet"]}]',
    "ignore_labels": "field names separated by commas",
}


# ---------- Reading the proposal ----------

def latest_proposal(source: str, stage: str = "rules") -> tuple[dict, Path]:
    """The newest proposal for this round (runs before Dec 24 have no round: "rules")."""
    files = [f for f in sorted((RUNS_DIR / source).glob("proposal_*.json"))
             if json.loads(f.read_text()).get("round", "rules") == stage]
    if not files:
        raise SystemExit(f"No {stage} proposal for {source} yet. "
                         f"Run: python src/assistant.py propose {source}")
    return json.loads(files[-1].read_text()), files[-1]


def field_names(cfg: dict, df: pd.DataFrame) -> set[str]:
    cols = cfg.get("profile", {}).get("field_name_columns", [])
    return {str(v) for c in cols if c in df.columns for v in df[c].dropna().unique()}


# ---------- Turning approved values into config settings ----------

def range_to_config(r: dict) -> dict:
    out = {}
    if r["only_where_column"]:
        out["where"] = {r["only_where_column"]: r["only_where_value"]}
    out["column"] = r["column"]
    if r["has_min"]:
        out["min"] = r["min"]
    if r["has_max"]:
        out["max"] = r["max"]
    return out


def to_config(values: dict) -> dict:
    """The approved values in the config's own format."""
    out = {"key": values["key"],
           "date_column": None if values["date_column"] == "none" else values["date_column"],
           "frequency": values["frequency"],
           "value_columns": values["value_columns"],
           "missing_periods": values["missing_periods"]}
    if values["completeness_series"]:
        out["completeness"] = {"series": values["completeness_series"]}
    out["required_values"] = values["required_values"]
    out["ranges"] = [range_to_config(r) for r in values["ranges"]]
    out["checks"] = values["checks"]
    if values["metric_mapping"]:
        out["metrics"] = {m["metric"]: {"kind": m["kind"], "labels": m["labels_in_order"]}
                          for m in values["metric_mapping"]}
        out["ignore_labels"] = values["ignore_labels"]
    return out


def trial_config(cfg: dict, values: dict) -> dict:
    """The source's config with its data rules replaced by the approved ones."""
    replaced = [k for k in RULE_SETTINGS
                if values.get("metric_mapping") or k not in ("metrics", "ignore_labels")]
    trial = {k: v for k, v in copy.deepcopy(cfg).items() if k not in replaced}
    rules = to_config(values)
    completeness = trial.pop("completeness", {})
    if "completeness" in rules:
        trial["completeness"] = {**completeness, **rules.pop("completeness")}
        if "completeness_span" in trial:
            trial["completeness"].setdefault("span", trial["completeness_span"])
    trial.update(rules)
    return trial


def trial_run(cfg: dict, values: dict, raw: pd.DataFrame) -> list[dict]:
    """Run every approved check on the real data. Nothing is written. A check that can't run
    for this source is reported as failed and the others still run."""
    import checks as universal
    from adapters import load_adapter
    adapter = load_adapter(cfg["adapter"])
    available = (set(universal.CHECKS) | set(getattr(adapter, "CHECKS", {}))
                 | set(getattr(adapter, "POST_CHECKS", {})) | {"missing_months_filled"})
    cant_run = [c for c in values["checks"] if c not in available]
    runnable = {**values, "checks": [c for c in values["checks"] if c in available]}
    skipped = [{"check": c, "status": "fail", "detail": "can't run for this source (skipped)"}
               for c in cant_run]
    try:
        _, results = clean(raw, trial_config(cfg, runnable))
        return results + skipped
    except (Exception, SystemExit) as e:          # a rule the pipeline can't use
        return [{"check": "trial run", "status": "fail",
                 "detail": f"the pipeline couldn't run with these rules: {e}"}] + skipped


# ---------- Evidence (computed here, shown only to the reviewer) ----------

def series_counts(df: pd.DataFrame, group: list[str], date: str) -> tuple[int, int, int]:
    """(groups, periods, missing group-periods) over the whole span of the data."""
    groups = df[group].drop_duplicates().shape[0] if group else 1
    periods = df[date].nunique()
    present = df[group + [date]].drop_duplicates().shape[0]
    return groups, periods, groups * periods - present


def evidence(rule: str, values: dict, df: pd.DataFrame, cfg: dict) -> list[str]:
    v, date = values[rule], values["date_column"]
    has_date = date != "none" and date in df.columns
    if rule == "key":
        dup = int(df.duplicated(v).sum())
        lines = [f"{len(df):,} rows; {dup:,} duplicates on {' + '.join(v)}"]
        if dup == 0 and len(v) > 1:
            # A column the key doesn't need: the others are unique without it
            for col in v:
                rest = [c for c in v if c != col]
                if not df.duplicated(rest).any():
                    lines.append(f"{col} isn't needed: {' + '.join(rest)} is already unique")
            if len(lines) > 2:
                lines.append("(each on its own: drop one, then check again)")
        return lines
    if rule == "date_column":
        if not has_date:
            return [f"no date column: the {len(df):,} rows are treated as one lookup table"]
        periods = sorted(df[date].dropna().astype(str).unique())
        return [f"{len(periods)} periods, from {periods[0]} to {periods[-1]}; "
                f"{df[date].isna().mean():.1%} empty"]
    if rule == "frequency":
        if not has_date:
            return ["no date column"]
        shapes = pd.Series([shape(str(p)) for p in df[date].dropna().unique()]).value_counts()
        return ["periods look like " + ", ".join(f"{s} ({n})" for s, n in shapes.head(3).items())]
    if rule in ("value_columns", "required_values"):
        lines = []
        for c in v:
            empty = int(df[c].isna().sum())
            if pd.api.types.is_numeric_dtype(df[c]):
                lines.append(f"{c}: {empty:,} empty; lowest {df[c].min():,.4g}, highest {df[c].max():,.4g}")
            else:
                lines.append(f"{c}: {empty:,} empty; not a number column")
        return lines or ["(none)"]
    if rule == "missing_periods":
        if not has_date:
            return ["no date column, so no missing periods"]
        record = [c for c in values["key"] if c != date]
        groups, periods, missing = series_counts(df, record, date)
        return [f"{groups:,} records x {periods} periods: {missing:,} record-periods have no row",
                "zero: those become 0 in the clean table; leave_empty: they stay missing"]
    if rule == "completeness_series":
        if not has_date or not v:
            return ["(not used)"]
        groups, periods, missing = series_counts(df, v, date)
        return [f"{groups:,} series x {periods} periods: {missing:,} series-periods missing"]
    if rule == "ranges":
        lines = []
        for r in v:
            rows = df[df[r["only_where_column"]] == r["only_where_value"]] if r["only_where_column"] else df
            vals = rows[r["column"]].dropna()
            low = int((vals < r["min"]).sum()) if r["has_min"] else 0
            high = int((vals > r["max"]).sum()) if r["has_max"] else 0
            where = f" where {r['only_where_column']}={r['only_where_value']}" if r["only_where_column"] else ""
            lines.append(f"{r['column']}{where}: {len(vals):,} values, actual {vals.min():,.4g} to "
                         f"{vals.max():,.4g}; {low} below the minimum, {high} above the maximum")
        # Actual spread by each label column, so the reviewer can set narrower rules
        for col in cfg.get("profile", {}).get("field_name_columns", []):
            if col in df.columns and df[col].nunique() <= 12:
                range_cols = list(dict.fromkeys(r["column"] for r in v)) or values["value_columns"][:1]
                for c in [c for c in range_cols if pd.api.types.is_numeric_dtype(df[c])]:
                    spread = df.groupby(col)[c].agg(["min", "max"])
                    lines += [f"  {c} where {col}={k}: actual {row['min']:,.4g} to {row['max']:,.4g}"
                              for k, row in spread.iterrows()]
        return lines or ["(no ranges)"]
    if rule == "checks":
        return ["each proposed check is run on the real data at the trial run, after the last rule"]
    if rule in ("metric_mapping", "ignore_labels"):
        names = field_names(cfg, df)
        mapped = {label for m in values["metric_mapping"] for label in m["labels_in_order"]}
        ignored = set(values["ignore_labels"])
        return [f"{len(names)} field names: {len(mapped & names)} mapped, {len(ignored & names)} "
                f"ignored, {len(names - mapped - ignored)} neither"]
    return []


# ---------- Edits typed by the reviewer ----------

def parse_edit(rule: str, text: str, df: pd.DataFrame, cfg: dict, runnable: set[str]):
    """The reviewer's typed value, or ValueError with what's wrong."""
    text = text.strip()
    columns = set(df.columns)

    def names(t):
        return [n.strip() for n in t.split(",") if n.strip()]

    if rule in LIST_RULES:
        value = names(text)
        bad = [n for n in value if n not in columns]
        if bad:
            raise ValueError(f"not columns in this data: {bad}")
        return value
    if rule == "date_column":
        if text != "none" and text not in columns:
            raise ValueError(f"'{text}' is not a column in this data")
        return text
    if rule in CHOICES:
        if text not in CHOICES[rule]:
            raise ValueError(f"choose one of {CHOICES[rule]}")
        return text
    if rule == "checks":
        value = names(text)
        bad = [n for n in value if n not in runnable]
        if bad:
            raise ValueError(f"checks that can't run for this source: {bad}")
        return value
    if rule == "ranges":
        out = []
        for part in [p.strip() for p in text.split(";") if p.strip()]:
            m = re.fullmatch(r"(\S+)\s+(\S+)\s+(\S+)(?:\s+where\s+(\S+?)=(.+))?", part)
            if not m:
                raise ValueError(f"can't read '{part}'")
            col, lo, hi, wcol, wval = m.groups()
            if col not in columns or (wcol and wcol not in columns):
                raise ValueError(f"unknown column in '{part}'")
            try:
                out.append({"column": col, "only_where_column": wcol or "",
                            "only_where_value": (wval or "").strip(),
                            "has_min": lo != "-", "min": float(lo) if lo != "-" else 0,
                            "has_max": hi != "-", "max": float(hi) if hi != "-" else 0})
            except ValueError:
                raise ValueError(f"min and max must be numbers or -, in '{part}'")
        return out
    if rule == "ignore_labels":
        value, known = names(text), field_names(cfg, df)
        bad = [n for n in value if n not in known]
        if bad:
            raise ValueError(f"not field names in this data: {bad}")
        return value
    if rule == "metric_mapping":
        try:
            value = json.loads(text)
            known = field_names(cfg, df)
            for m in value:
                if m["kind"] not in ("instant", "duration"):
                    raise ValueError("kind must be instant or duration")
                bad = [n for n in m["labels_in_order"] if n not in known]
                if bad:
                    raise ValueError(f"not field names in this data: {bad}")
            return value
        except (json.JSONDecodeError, KeyError, TypeError) as e:
            raise ValueError(f"not valid JSON in the format shown ({e})")
    raise ValueError(f"unknown rule {rule}")


# ---------- Saving ----------

def yaml_line(setting: str, value) -> str:
    """Short values on one line (key: [series_id, month]); nested ones as a block."""
    simple = not isinstance(value, (dict, list)) or all(not isinstance(v, (dict, list)) for v in value)
    if simple:
        return f"{setting}: " + yaml.safe_dump(value, default_flow_style=True).strip().removesuffix("\n...").strip()
    return yaml.safe_dump({setting: value}, sort_keys=False, default_flow_style=None).rstrip()


def rules_text(values: dict, decisions: dict, meta: dict) -> str:
    """The approved rules as YAML, each with a comment saying who decided what."""
    head = (f"# ---------- Data rules: proposed by the onboarding assistant ({meta['model']}), "
            f"reviewed by {REVIEWER} on {meta['date']} ----------\n"
            f"# Proposal: {meta['proposal_file']}. Review record: {meta['review_file']}\n")
    config = to_config(values)
    origin = {"completeness": "completeness_series", "metrics": "metric_mapping"}
    lines = [head]
    for setting, value in config.items():
        d = decisions[origin.get(setting, setting)]
        if d["decision"] == "not applicable":
            continue
        note = f"AI-proposed, {d['decision']} by {REVIEWER}"
        if d["decision"] != "approved":
            note += f": {d['reason']}"
        lines.append(f"# {setting}: {note}")
        lines.append(yaml_line(setting, value))
    return "\n".join(lines) + "\n"


def log_entry(source: str, decisions: dict, results: list[dict], meta: dict) -> str:
    counts = {k: sum(d["decision"] == k for d in decisions.values()) for k in ("approved", "edited", "rejected")}
    passed = sum(r["status"] == "pass" for r in results)
    lines = [f"## {meta['date']}: {source} / data rules reviewed (onboarding assistant)", "",
             f"- Proposed by {meta['model']} from a metadata-only profile; reviewed by {REVIEWER}.",
             f"- {counts['approved']} approved, {counts['edited']} edited, {counts['rejected']} rejected."]
    for rule, d in decisions.items():
        if d["decision"] == "edited":
            lines.append(f"  - {rule}: edited. {d['reason']}")
        elif d["decision"] == "rejected":
            lines.append(f"  - {rule}: rejected. {d['reason']}")
        elif d["decision"] == "approved" and d.get("note"):
            lines.append(f"  - {rule}: approved. {d['note']}")
    lines += [f"- Trial run: {passed} of {len(results)} checks passed.",
              f"- Saved to: {meta['saved_to']}", ""]
    return "\n".join(lines)


def save(source: str, cfg: dict, proposal_file: Path, model: str, values: dict, decisions: dict,
         shown: dict, results: list[dict], now: datetime) -> dict:
    stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = RUNS_DIR / source
    out_dir.mkdir(parents=True, exist_ok=True)
    review_file = out_dir / f"review_{stamp}.json"
    has_answer_key = "checks" in cfg
    target = out_dir / f"approved_{stamp}.yaml" if has_answer_key else SOURCES_DIR / f"{source}.yaml"
    meta = {"model": model, "date": now.strftime("%Y-%m-%d"),
            "proposal_file": proposal_file.name, "review_file": review_file.name,
            "saved_to": str(target.relative_to(PROJECT_ROOT))}
    text = rules_text(values, decisions, meta)
    if has_answer_key:
        target.write_text(text)
    else:
        with target.open("a") as f:
            f.write("\n" + text)
    record = {"source": source, "reviewer": REVIEWER, "at": now.isoformat(timespec="seconds"),
              "proposal_file": proposal_file.name, "decisions": decisions,
              "approved_values": values, "evidence_shown": shown, "trial_run": results,
              "saved_to": meta["saved_to"]}
    review_file.write_text(json.dumps(record, indent=2, default=str))
    with DECISION_LOG.open("a") as f:
        f.write("\n" + log_entry(source, decisions, results, meta))
    return record


# ---------- The review session ----------

def show_value(v) -> str:
    if isinstance(v, list) and v and isinstance(v[0], dict):
        return "; ".join(json.dumps(x) for x in v)
    return json.dumps(v)


def review(source: str, runnable: set[str], ask=input, say=print, now=None) -> dict | None:
    cfg = load_source(source)
    from assistant import round_of
    if round_of(cfg) == "labels":
        return review_labels(source, cfg, ask, say, now)
    run, proposal_file = latest_proposal(source)
    proposal = run["proposal"]
    df, _ = table_to_profile(cfg)
    raw = pd.read_parquet(list_snapshots(source)[-1] / "data.parquet")
    values = {r: copy.deepcopy(proposal[r]["value"]) for r in RULES}
    decisions, shown = {}, {}
    maps_labels = False          # a label mapping is reviewed in its own round (review_labels)

    say(f"Reviewing Claude's proposed data rules for {source} ({proposal_file.name}).")
    say("The evidence is computed from the real data and shown only to you.\n")
    if run.get("problems"):
        say("Problems Python found in the proposal:")
        say("\n".join(f"  - {p}" for p in run["problems"]) + "\n")

    def decide(rule: str) -> None:
        p = proposal[rule]
        flag = "   <- low confidence: look closely" if p["confidence"] == "low" else ""
        say(f"--- {rule} ---")
        say(f"  Claude:   {show_value(values[rule])}")
        say(f"            confidence {p['confidence']}{flag}. {p['reason']}")
        lines = evidence(rule, values, df, cfg)
        shown[rule] = lines
        say("  Evidence: " + "\n            ".join(lines))
        if rule == "checks":
            other = sorted(runnable - set(values[rule]))
            say(f"            also available for this source, not proposed: {other or 'none'}")
        while True:
            choice = ask("  [a]pprove  [e]dit  [r]eject > ").strip().lower()
            if choice == "a":
                decisions[rule] = {"decision": "approved", "note": ask("  Note (optional, Enter to skip): ").strip()}
                return
            if choice == "e":
                hint = EDIT_HINTS["list"] if rule in LIST_RULES else EDIT_HINTS.get(rule, " / ".join(CHOICES.get(rule, [])))
                try:
                    new = parse_edit(rule, ask(f"  New value ({hint}): "), df, cfg, runnable)
                except ValueError as e:
                    say(f"  Not saved: {e}")
                    continue
                reason = ""
                while not reason:
                    reason = ask("  Reason for the change (required): ").strip()
                values[rule] = new
                decisions[rule] = {"decision": "edited", "reason": reason,
                                   "claude_value": proposal[rule]["value"]}
                say("  Evidence for your value: " + "\n            ".join(evidence(rule, values, df, cfg)))
                return
            if choice == "r":
                if rule in NEEDED:
                    say("  This rule is needed for the pipeline to run; edit it instead.")
                    continue
                reason = ""
                while not reason:
                    reason = ask("  Reason for rejecting (required): ").strip()
                values[rule] = [] if isinstance(values[rule], list) else ""
                decisions[rule] = {"decision": "rejected", "reason": reason,
                                   "claude_value": proposal[rule]["value"]}
                return

    for rule in RULES:
        if rule in ("metric_mapping", "ignore_labels") and not maps_labels:
            decisions[rule] = {"decision": "not applicable", "note": "no labels to map in this round"}
            continue
        decide(rule)
        say("")

    rerun = True
    while True:
        if rerun:
            results = trial_run(cfg, values, raw)
            say("--- Trial run: every approved check on the real data (nothing written yet) ---")
            for r in results:
                say(f"  [{r['status'].upper()}] {r['check']}: {r['detail']}")
            rerun = False
        choice = ask("\n  [s]ave  [e]dit a rule again  [c]ancel > ").strip().lower()
        if choice not in ("s", "e", "c"):
            say("  Type s, e or c.")
            continue
        if choice == "c":
            say("Cancelled. Nothing was saved.")
            return None
        if choice == "e":
            rule = ask(f"  Which rule? ({', '.join(RULES)}) ").strip()
            if rule in RULES:
                decide(rule)
                rerun = True
            else:
                say(f"  '{rule}' is not one of the rules.")
            continue
        if choice == "s":
            record = save(source, cfg, proposal_file, run["model"], values, decisions, shown,
                          results, now or datetime.now().astimezone())
            say(f"\nSaved to {record['saved_to']}. Decision log updated.")
            return record


# ---------- Round 1 for a source with labels to map (SEC) ----------

def label_usage(raw: pd.DataFrame, col: str) -> dict:
    """label -> (companies, first period end, last period end, values)."""
    out = {}
    for label, g in raw.groupby(col):
        out[label] = (sorted(g["ticker"].unique()), str(g["end"].min())[:7],
                      str(g["end"].max())[:7], len(g))
    return out


def metric_evidence(metric: dict, raw: pd.DataFrame, cfg: dict, col: str) -> list[str]:
    """Who reports each label, which companies the metric covers, and whether two labels
    agree where a company reported both (computed here, shown only to the reviewer)."""
    from adapters.sec import label_agreement, latest_versions
    usage = label_usage(raw, col)
    labels = metric["labels_in_order"]
    lines = []
    for i, label in enumerate(labels, 1):
        who, first, last, n = usage.get(label, ([], "-", "-", 0))
        lines.append(f"{i}. {label}: {', '.join(who) or 'no company'} ({first} to {last}, {n} values)")
    covered = sorted({t for label in labels for t in usage.get(label, ([],))[0]})
    missing = sorted(set(cfg["companies"]) - set(covered))
    lines.append(f"covers {len(covered)} of {len(cfg['companies'])} companies"
                 + (f"; NO DATA for {', '.join(missing)}" if missing else ""))
    tolerance = cfg.get("label_agreement_tolerance_pct", 0.5)
    for a_i, a in enumerate(labels):
        for b in labels[a_i + 1:]:
            for ticker, facts in raw[raw[col].isin([a, b])].groupby("ticker"):
                if facts[col].nunique() < 2:
                    continue
                both, agree = label_agreement(latest_versions(facts), a, b, tolerance)
                if both:
                    lines.append(f"{ticker} reported both {a} and {b} for {both} period(s): "
                                 f"they agree within {tolerance}% in {agree}")
    return lines


def parse_metric_edit(text: str, kind: str, known: set[str]) -> dict:
    """'duration: A, B' or just 'A, B' (kind unchanged)."""
    if ":" in text and text.split(":", 1)[0].strip() in ("instant", "duration"):
        kind, text = (t.strip() for t in text.split(":", 1))
    labels = [t.strip() for t in text.split(",") if t.strip()]
    bad = [label for label in labels if label not in known]
    if bad:
        raise ValueError(f"not field names in this data: {bad}")
    if not labels:
        raise ValueError("a metric needs at least one label")
    return {"kind": kind, "labels_in_order": labels}


def label_trial(cfg: dict, metrics: list[dict], ignore: list[str], raw: pd.DataFrame):
    """Build the quarters with these labels and run the label checks. Nothing is written."""
    from adapters import sec
    trial = {**copy.deepcopy(cfg),
             "metrics": {m["metric"]: {"kind": m["kind"], "labels": m["labels_in_order"]}
                         for m in metrics},
             "ignore_labels": ignore}
    try:
        quarters = sec.prepare(raw, trial)
    except (Exception, SystemExit) as e:
        return None, [{"check": "building quarters", "status": "fail", "detail": str(e)}]
    return quarters, [fn(quarters, trial) for fn in sec.CHECKS.values()]


def quarters_summary(quarters: pd.DataFrame) -> list[str]:
    lines = []
    for (metric, ticker), g in quarters.groupby(["metric", "ticker"]):
        calc = int(g["is_calculated"].sum()) if "is_calculated" in g else 0
        lines.append(f"{metric:<10}{ticker:<6}{len(g):>3} quarters, {g['calendar_quarter'].min()} "
                     f"to {g['calendar_quarter'].max()}" + (f" ({calc} calculated Q4s)" if calc else ""))
    return lines


def label_rules_text(metrics: list[dict], ignore: list[str], decisions: dict, meta: dict) -> str:
    def note(d):
        text = f"AI-proposed, {d['decision']} by {REVIEWER}"
        return text + (f": {d['reason']}" if d["decision"] != "approved" else "")
    lines = [f"# ---------- Data rules, round 1 of 2: label mapping. Proposed by the onboarding "
             f"assistant ({meta['model']}), reviewed by {REVIEWER} on {meta['date']} ----------",
             f"# Proposal: {meta['proposal_file']}. Review record: {meta['review_file']}",
             "metrics:"]
    for m in metrics:
        lines.append(f"  # {m['metric']}: {note(decisions['metric_mapping.' + m['metric']])}")
        lines.append(f"  {m['metric']}: " + yaml.safe_dump(
            {"kind": m["kind"], "labels": m["labels_in_order"]},
            default_flow_style=True, width=1000).strip())
    lines.append(f"# ignore_labels: {note(decisions['ignore_labels'])}")
    lines.append("ignore_labels:")
    lines += [f"  - {label}" for label in ignore]
    return "\n".join(lines) + "\n"


def review_labels(source: str, cfg: dict, ask=input, say=print, now=None) -> dict | None:
    run, proposal_file = latest_proposal(source, "labels")
    proposal = run["proposal"]
    raw = pd.read_parquet(list_snapshots(source)[-1] / "data.parquet")
    col = cfg["profile"]["labels_to_map"]
    known = set(raw[col].unique())
    metrics = copy.deepcopy(proposal["metric_mapping"]["value"])
    ignore = list(proposal["ignore_labels"]["value"])
    decisions, shown = {}, {}

    say(f"Round 1 of 2 for {source}: which labels mean which metric ({proposal_file.name}).")
    say("The evidence is computed from the real filings and shown only to you.\n")
    if run.get("problems"):
        say("Problems Python found in the proposal:")
        say("\n".join(f"  - {p}" for p in run["problems"]) + "\n")
    say(f"Claude, for the whole mapping: confidence {proposal['metric_mapping']['confidence']}. "
        f"{proposal['metric_mapping']['reason']}\n")

    def need_reason(prompt):
        reason = ""
        while not reason:
            reason = ask(prompt).strip()
        return reason

    def decide_metric(m: dict) -> None:
        key = f"metric_mapping.{m['metric']}"
        say(f"--- {m['metric']} ({cfg['metrics_wanted'][m['metric']]}) ---")
        say(f"  Claude:   kind {m['kind']}; labels in order: {', '.join(m['labels_in_order'])}")
        lines = metric_evidence(m, raw, cfg, col)
        shown[key] = lines
        say("  Evidence: " + "\n            ".join(lines))
        while True:
            choice = ask("  [a]pprove  [e]dit > ").strip().lower()
            if choice == "a":
                decisions[key] = {"decision": "approved",
                                  "note": ask("  Note (optional, Enter to skip): ").strip()}
                return
            if choice == "e":
                try:
                    new = parse_metric_edit(ask("  New labels, in order (e.g.  duration: A, B  "
                                                "or just  A, B ): "), m["kind"], known)
                except ValueError as e:
                    say(f"  Not saved: {e}")
                    continue
                before = {"kind": m["kind"], "labels_in_order": list(m["labels_in_order"])}
                m.update(new)
                decisions[key] = {"decision": "edited", "claude_value": before,
                                  "reason": need_reason("  Reason for the change (required): ")}
                say("  Evidence for your labels: " + "\n            ".join(metric_evidence(m, raw, cfg, col)))
                return
            say("  Type a or e.")

    def decide_ignore() -> None:
        nonlocal ignore
        usage = label_usage(raw, col)
        mapped = {label for m in metrics for label in m["labels_in_order"]}
        say("--- ignore_labels ---")
        say(f"  Claude:   confidence {proposal['ignore_labels']['confidence']}. "
            f"{proposal['ignore_labels']['reason']}")
        lines = [f"{label}: {', '.join(usage.get(label, ([],))[0])}" for label in ignore]
        neither = sorted(known - mapped - set(ignore))
        if neither:
            lines.append(f"NEITHER MAPPED NOR IGNORED: {', '.join(neither)}")
        shown["ignore_labels"] = lines
        say("  Ignored:  " + "\n            ".join(lines))
        while True:
            choice = ask("  [a]pprove  [e]dit > ").strip().lower()
            if choice == "a":
                decisions["ignore_labels"] = {"decision": "approved",
                                              "note": ask("  Note (optional, Enter to skip): ").strip()}
                return
            if choice == "e":
                new = [t.strip() for t in ask("  The full ignore list, separated by commas: ").split(",")
                       if t.strip()]
                bad = [label for label in new if label not in known]
                if bad:
                    say(f"  Not saved: not field names in this data: {bad}")
                    continue
                decisions["ignore_labels"] = {"decision": "edited", "claude_value": list(ignore),
                                              "reason": need_reason("  Reason for the change (required): ")}
                ignore = new
                return
            say("  Type a or e.")

    for m in metrics:
        decide_metric(m)
        say("")
    decide_ignore()
    say("")

    rerun = True
    while True:
        if rerun:
            quarters, results = label_trial(cfg, metrics, ignore, raw)
            say("--- Trial run: quarters built with these labels, and the label checks ---")
            if quarters is not None:
                say("  " + "\n  ".join(quarters_summary(quarters)))
            for r in results:
                say(f"  [{r['status'].upper()}] {r['check']}: {r['detail']}")
            rerun = False
        choice = ask("\n  [s]ave  [e]dit again  [c]ancel > ").strip().lower()
        if choice == "c":
            say("Cancelled. Nothing was saved.")
            return None
        if choice == "e":
            which = ask(f"  Which? ({', '.join(m['metric'] for m in metrics)}, ignore_labels) ").strip()
            target = next((m for m in metrics if m["metric"] == which), None)
            if target:
                decide_metric(target)
                rerun = True
            elif which == "ignore_labels":
                decide_ignore()
                rerun = True
            else:
                say(f"  '{which}' is not one of them.")
            continue
        if choice != "s":
            say("  Type s, e or c.")
            continue
        now = now or datetime.now().astimezone()
        stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_dir = RUNS_DIR / source
        out_dir.mkdir(parents=True, exist_ok=True)
        review_file = out_dir / f"review_{stamp}.json"
        target_file = SOURCES_DIR / f"{source}.yaml"
        meta = {"model": run["model"], "date": now.strftime("%Y-%m-%d"),
                "proposal_file": proposal_file.name, "review_file": review_file.name,
                "saved_to": str(target_file.relative_to(PROJECT_ROOT))}
        with target_file.open("a") as f:
            f.write("\n" + label_rules_text(metrics, ignore, decisions, meta))
        record = {"source": source, "round": "labels", "reviewer": REVIEWER,
                  "at": now.isoformat(timespec="seconds"), "proposal_file": proposal_file.name,
                  "decisions": decisions, "approved_metrics": metrics, "approved_ignore": ignore,
                  "evidence_shown": shown, "trial_run": results, "saved_to": meta["saved_to"]}
        review_file.write_text(json.dumps(record, indent=2, default=str))
        with DECISION_LOG.open("a") as f:
            f.write("\n" + log_entry(f"{source} round 1 (label mapping)", decisions, results, meta))
        say(f"\nSaved to {meta['saved_to']}. Decision log updated.")
        say(f"Next, round 2: python src/assistant.py propose {source}")
        return record
