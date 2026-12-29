"""
Join proposer: Claude proposes how to join tables, graded against the hand-written joins.

What Claude is given, for each join:
  - the join goal and business facts a person wrote (joins/goals.yaml): WHAT, never HOW
  - a metadata-only profile of each table it may use (src/profiler.py; no data values,
    except the label columns the goal names)
  - what the join engine (src/join.py) can do, and the format to answer in
What is never sent: the hand-written joins (joins/*.yaml), which are the answer keys,
frozen in docs/join_answer_key.json.

Grading is by EFFECT first (decision of Dec 27, 2026): Python runs Claude's join on the real
data, with all the join checks, and compares the resulting table to the one the
hand-written join produces. A part-by-part breakdown explains any difference.

    match   the same table: same rows, same values in every column ours adds
    close   the same values, but differently named or with extra columns
    miss    different values, a failed join check, or a join that can't run

Usage (via src/assistant.py):
    python src/assistant.py join-exam      # 3 proposals per join (costs cents), then grade
    python src/assistant.py grade          # re-grades everything, joins included, no API call
"""

import copy
import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import yaml

import join as engine
from config import CLEAN_DIR, PROJECT_ROOT
from profiler import RUNS_DIR, profile

GOALS = PROJECT_ROOT / "joins" / "goals.yaml"
ANSWER_KEY = PROJECT_ROOT / "docs" / "join_answer_key.json"
RUNS = 3

CAPABILITIES = """The join engine keeps every row of a BASE table and only adds columns from
LOOKUPS, applied in order (a later lookup can match on a column an earlier one added). It
checks every join: no lookup gives two answers for one match, rows are not gained or lost,
totals are unchanged, quarters add up to their months.

Write the join as YAML in this format. Every key in <angle brackets> is a placeholder; leave
out any optional part you don't need.

base: <table>                       # every row comes from this table
base_spread:                        # optional: long base (one row per name) -> one row per index
  index: [<column>, ...]
  names: <column>                   # one new column per distinct entry of this column
  values: <column>                  # filled from this column
totals: [<column>, ...]             # base columns whose sum must not change
lookups:
  - name: <name>                    # kind 1: take columns from another table
    from: <table>
    match: {<base column>: <lookup column>, ...}
    take: {<lookup column>: <new column name>, ...}
    spread: {names: <column>, values: <column>, prefix: <text>}   # optional, instead of take:
                                    # a long lookup -> one column per entry of names
    applies_when: {column: <column>, starts_with: "<text>"}       # optional: keep the added
                                    # columns only where this holds; other rows stay empty
    flag: <new column>              # with applies_when: True/False, where it applies
    every_row_must_match: true      # optional: stop if a base row finds nothing
    must_cover_periods: true        # optional: stop if a row where it applies has no values
  - name: <name>                    # kind 2: a fixed list written in the join
    assign:
      from_column: <base column>
      new_column: <new column>
      values: {<value>: "<new value>", ...}
    every_row_must_match: true
  - name: <name>                    # kind 3: add another table's rows up, then match
    from: <table>
    where: {<column>: <value>, ...}             # optional: only rows with these values
    to_quarter: {from: <monthly column YYYY-MM>, new: <quarter column YYYYQn>}
                                    # optional: keeps only quarters with all 3 months
    by: [<column>, ...]             # group by these
    columns:
      <new column>: {sum: <column>, where: {<column>: <value>}}       # where is optional
      <new column>: {mean_of_months: <column>, where: {...}}         # one value per month
    match: {<base column>: <lookup column>, ...}
    flag: <new column>              # with to_quarter: True/False, the quarter is complete
"""

INSTRUCTIONS = """You are helping build a data pipeline that monitors semiconductor supply risk.
Propose how to join the tables below so the result meets the goal. You see metadata-only
profiles: column names, types, % empty, distinct counts and "shapes" (each digit shown as
9, each letter as A or a). You never see data values, except in columns marked as label
columns, whose entries are listed.

Use only tables and columns that appear in the profiles, or columns an earlier lookup adds.
Answer with the join as YAML (recipe_yaml) and, for each part (the base and each lookup by
name), a short reason and your confidence (high, medium or low). A person reviews every
join, and Python runs it with checks before anything is used."""


# ---------- What Claude is given ----------

def load_goals() -> dict:
    return yaml.safe_load(GOALS.read_text())


def load_table(name: str, folder: str) -> pd.DataFrame:
    base = CLEAN_DIR if folder == "clean" else engine.JOINED_DIR
    return pd.read_parquet(base / f"{name}.parquet")


def table_profiles(goal: dict, tables: dict[str, pd.DataFrame]) -> list[dict]:
    out = []
    for name, settings in goal["tables"].items():
        cfg = {"name": name, "description": "",
               "profile": {"field_name_columns": settings.get("label_columns", [])}}
        p = profile(tables[name], cfg, find_keys=False)
        for c in p["columns"]:
            if "field_names_note" in c:
                c["field_names_note"] = "a label column: its entries are listed"
        out.append(p)
    return out


def answer_schema() -> dict:
    """Small on purpose: a detailed form for every part of a join was too large for the API
    (Dec 27: "the compiled grammar is too large"), so the recipe comes as YAML text, in the
    engine's own format, and Python reads and checks it."""
    part = {"type": "object",
            "properties": {"part": {"type": "string"}, "reason": {"type": "string"},
                           "confidence": {"type": "string", "enum": ["high", "medium", "low"]}},
            "required": ["part", "reason", "confidence"], "additionalProperties": False}
    return {"type": "object",
            "properties": {"recipe_yaml": {"type": "string"},
                           "parts": {"type": "array", "items": part}},
            "required": ["recipe_yaml", "parts"], "additionalProperties": False}


def build_request(name: str, goal: dict, profiles: list[dict]) -> dict:
    from assistant import MAX_TOKENS, MODEL
    facts = "\n".join(f"- {f}" for f in goal.get("facts", []))
    user = (f"{INSTRUCTIONS}\n\nWhat the join engine can do:\n{CAPABILITIES}\n\n"
            f"Join: {name}\nGoal: {goal['goal'].strip()}\nFacts:\n{facts}\n\n"
            f"Tables (metadata-only profiles, JSON):\n{json.dumps(profiles, indent=1)}")
    return {"model": MODEL, "max_tokens": MAX_TOKENS,
            "messages": [{"role": "user", "content": user}],
            "output_config": {"format": {"type": "json_schema", "schema": answer_schema()}}}


# ---------- Claude's answer -> a join config the engine runs ----------

class Unreadable(ValueError):
    pass


def to_config(proposal: dict, name: str, goal: dict) -> dict:
    """Claude's YAML recipe, read and completed (name, output, where each table lives)."""
    try:
        cfg = yaml.safe_load(proposal["recipe_yaml"])
    except yaml.YAMLError as e:
        raise Unreadable(f"the recipe isn't valid YAML: {e}")
    if not isinstance(cfg, dict) or "base" not in cfg or not isinstance(cfg.get("lookups"), list):
        raise Unreadable("the recipe has no base or no list of lookups")
    unknown = [t for t in [cfg["base"]] + [lk.get("from") for lk in cfg["lookups"] if isinstance(lk, dict)]
               if t is not None and t not in goal["tables"]]
    if unknown:
        raise Unreadable(f"tables not offered for this join: {unknown}")
    cfg.update({"name": f"{name} (proposed)", "description": goal["goal"],
                "output": f"{name}_proposed"})
    cfg.setdefault("totals", [])
    for lk in cfg["lookups"]:
        if "from" in lk:
            lk.setdefault("folder", goal["tables"][lk["from"]].get("folder", "clean"))
        if "assign" in lk:
            lk["assign"]["values"] = {str(k): str(v) for k, v in lk["assign"].get("values", {}).items()}
    return cfg


def run_join(cfg: dict, tables: dict[str, pd.DataFrame]):
    """Run a join; (table, check results), or (None, [a failed result]) if it can't run."""
    try:
        return engine.join(tables[cfg["base"]], cfg, tables)
    except Exception as e:                            # a join the engine can't run
        return None, [{"check": "join runs", "status": "fail", "detail": f"{type(e).__name__}: {e}"}]


# ---------- Grading by effect ----------

def same_values(a: pd.Series, b: pd.Series) -> bool:
    if len(a) != len(b):
        return False
    if pd.api.types.is_numeric_dtype(a) and pd.api.types.is_numeric_dtype(b):
        x, y = a.to_numpy(dtype=float), b.to_numpy(dtype=float)
        return bool(np.all(np.isclose(x, y, rtol=1e-9, atol=1e-6) | (np.isnan(x) & np.isnan(y))))
    return bool((a.astype(str).fillna("") == b.astype(str).fillna("")).all())


def compare_tables(ours: pd.DataFrame, theirs: pd.DataFrame, base_columns: list[str]) -> tuple[str, list[str]]:
    """Compare the columns OUR join adds with Claude's table, row by row (both sorted by the
    base's own columns, which every join keeps unchanged)."""
    if len(ours) != len(theirs):
        return "miss", [f"{len(theirs):,} rows; ours has {len(ours):,}"]
    dropped = [c for c in base_columns if c in ours.columns and c not in theirs.columns]
    key = [c for c in base_columns if c in ours.columns and c in theirs.columns]
    if not key or ours.duplicated(key).any() or theirs.duplicated(key).any():
        return "miss", [f"rows can't be lined up with ours (base columns missing: {dropped})"]
    ours = ours.sort_values(key).reset_index(drop=True)
    theirs = theirs.sort_values(key).reset_index(drop=True)
    added = [c for c in ours.columns if c not in base_columns]
    base_columns = [c for c in base_columns if c not in dropped]
    notes, renamed, wrong = [], [], []
    for col in added:
        if col in theirs.columns and same_values(ours[col], theirs[col]):
            continue
        twin = next((c for c in theirs.columns if c not in base_columns
                     and same_values(ours[col], theirs[c])), None)
        if twin:
            renamed.append(f"{col} (theirs: {twin})")
        else:
            wrong.append(col)
    extra = [c for c in theirs.columns if c not in ours.columns
             and not any(c in r for r in renamed)]
    if dropped:
        notes.append(f"drops the base's column: {', '.join(dropped)}")
    if wrong:
        notes.append(f"different values in: {', '.join(wrong)}")
    if renamed:
        notes.append(f"same values, other name: {', '.join(renamed)}")
    if extra:
        notes.append(f"extra columns: {', '.join(extra)}")
    if wrong:
        return "miss", notes
    return ("close" if notes else "match"), notes


def breakdown(proposed: dict, key: dict) -> list[str]:
    """Part by part: where the recipe differs from ours (explains the result)."""
    lines = []
    if proposed["base"] != key["base"]:
        lines.append(f"base: {proposed['base']} (ours {key['base']})")
    if bool(proposed.get("base_spread")) != bool(key.get("base_spread")):
        lines.append("base_spread: " + ("used" if proposed.get("base_spread") else "not used")
                     + " (ours " + ("used" if key.get("base_spread") else "not used") + ")")
    ours = {lk["name"]: lk for lk in key["lookups"]}
    for lk in proposed["lookups"]:
        twin = next((o for o in key["lookups"] if o.get("from") == lk.get("from")
                     and ("assign" in o) == ("assign" in lk)), None)
        if twin is None:
            lines.append(f"lookup {lk['name']}: no lookup like it in ours")
            continue
        for part in ("match", "where", "applies_when", "to_quarter", "by"):
            if lk.get(part) != twin.get(part):
                lines.append(f"lookup {lk['name']} {part}: {lk.get(part)} (ours {twin.get(part)})")
    used = {(lk.get("from"), "assign" in lk) for lk in proposed["lookups"]}
    for o in key["lookups"]:
        if (o.get("from"), "assign" in o) not in used:
            lines.append(f"missing a lookup like ours: {o['name']}")
    return lines


def grade_run(run: dict, name: str, goal: dict, key: dict, tables: dict, ours: pd.DataFrame) -> dict:
    try:
        cfg = to_config(run["proposal"], name, goal)
    except Unreadable as e:
        return {"file": run["file"], "cost": run["cost"]["usd"], "result": "miss",
                "notes": [str(e)], "breakdown": [], "checks": []}
    theirs, checks = run_join(cfg, tables)
    failed = [c for c in checks if c["status"] == "fail"]
    base_cols = list(tables[key["base"]].columns)
    if key.get("base_spread"):
        spec = key["base_spread"]
        base_cols = spec["index"] + sorted(tables[key["base"]][spec["names"]].unique())
    if theirs is None or failed:
        result, notes = "miss", [f"join check failed: {c['check']}: {c['detail']}" for c in failed]
    else:
        result, notes = compare_tables(ours, theirs, base_cols)
    return {"file": run["file"], "cost": run["cost"]["usd"], "result": result, "notes": notes,
            "breakdown": breakdown(cfg, key), "checks": checks}


# ---------- Running the exam ----------

def frozen_keys() -> dict:
    return json.loads(ANSWER_KEY.read_text())


def tables_for(goal: dict) -> dict[str, pd.DataFrame]:
    return {n: load_table(n, s.get("folder", "clean")) for n, s in goal["tables"].items()}


def propose(name: str, client=None) -> dict:
    from assistant import call_claude, cost, read_response
    goal = load_goals()[name]
    tables = tables_for(goal)
    request = build_request(name, goal, table_profiles(goal, tables))
    response = call_claude(request, client)
    run = {"join": name, "model": request["model"],
           "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "request": request, "proposal": read_response(response), "cost": cost(response.usage)}
    out = RUNS_DIR / "joins" / name
    out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    (out / f"proposal_{stamp}.json").write_text(json.dumps(run, indent=2))
    return run


def grade_all() -> dict:
    goals, keys = load_goals(), frozen_keys()["joins"]
    out = {}
    for name, goal in goals.items():
        files = sorted((RUNS_DIR / "joins" / name).glob("proposal_*.json"))[-RUNS:]
        if not files:
            continue
        tables = tables_for(goal)
        key = copy.deepcopy(keys[name])
        ours, _ = run_join(key, tables)
        runs = []
        for f in files:
            run = json.loads(f.read_text())
            run["file"] = f.name
            runs.append(grade_run(run, name, goal, key, tables, ours))
        out[name] = runs
    return out


def report_section(graded: dict) -> list[str]:
    if not graded:
        return []
    all_runs = [r for runs in graded.values() for r in runs]
    count = {k: sum(r["result"] == k for r in all_runs) for k in ("match", "close", "miss")}
    lines = ["## Joins: practice exam", "",
             "Claude proposed each join from metadata-only profiles and a goal a person wrote "
             "(joins/goals.yaml: what the table should answer, plus business facts such as the "
             "Fed's industry; never how to join). Python ran each proposal on the real data with "
             "all the join checks and compared the resulting table with the one our hand-written "
             f"join produces (frozen in `docs/join_answer_key.json`). {RUNS} runs per join.", "",
             f"- **{count['match']} of {len(all_runs)} proposed joins produced exactly our table**; "
             f"{count['close']} close (same values, differently named or extra columns), "
             f"{count['miss']} miss.",
             f"- Cost: ${sum(r['cost'] for r in all_runs):.2f}.", ""]
    for name, runs in graded.items():
        lines += [f"### {name}", "", "| Run | Result | What differed |", "|---|---|---|"]
        for i, r in enumerate(runs, 1):
            lines.append(f"| {i} | {r['result']} | {'; '.join(r['notes']) or '-'} |")
        parts = sorted({b for r in runs for b in r["breakdown"]})
        if parts:
            lines += ["", "Where the recipe differs from ours (part by part):", ""]
            lines += [f"- {p}" for p in parts]
        lines.append("")
    lines += ["Caveats: two joins, three runs each; the goals state business facts a person "
              "knows (which industry the Fed covers, which product each company makes), so what "
              "is tested is how to join, not those facts.", ""]
    return lines
