"""
Onboarding assistant, step 4: grade Claude's proposals against the rules we wrote by hand.

The practice exam: Census, Fed and the concordance all have hand-written data rules (the
answer key). Claude proposes rules for each from a metadata-only profile, 3 times per
source because its answers vary a little between runs. Each proposed rule gets one result:

    match    same as ours
    close    works, but not quite ours (e.g. a key with a column that isn't needed)
    miss     wrong, or missing something important
    beyond   Claude proposed a rule our config doesn't have. Not counted as right or
             wrong: our answer key isn't perfect, so a person judges these

The score is matches out of all graded rules; close and beyond are reported separately
(no half points). Claude's ORIGINAL proposals are graded, never the reviewed versions.

Writes docs/assistant_eval.md (public). Usage:
    python src/assistant.py exam     # 3 new proposals per source (costs cents), then grade
    python src/assistant.py grade    # grade the latest proposals already saved
"""

import json
from collections import Counter
from pathlib import Path

from config import PROJECT_ROOT, SOURCES_DIR, load_source
from profiler import RUNS_DIR

RUNS = 3
EVAL_DOC = PROJECT_ROOT / "docs" / "assistant_eval.md"
RESULTS = ["match", "close", "miss", "beyond"]

# Where our answer key, not Claude, is the odd one out. Explained in the report; the grade
# is NOT changed, so no one can say it was adjusted in Claude's favour.
ANSWER_KEY_NOTES = {
    ("concordance", "value_columns"):
        "we list naics (the industry code) as a value column so that revision tracking watches "
        "it for remapped products. Claude was told value columns are numeric measures, and the "
        "concordance has none, so its answer follows the definition it was given.",
}
# "Beyond" suggestions a person accepted and added to the configs (docs/decision_log.md)
ADOPTED = [
    "census_trade, Dec 23: no trade value or weight can be negative (ranges), and the three "
    "value columns can never be empty (required_values)",
]
GRADED_RULES = ["key", "date_column", "frequency", "value_columns", "missing_periods",
                "completeness_series", "required_values", "ranges", "checks"]


ANSWER_KEY = PROJECT_ROOT / "docs" / "answer_key.json"


def load_answer_key() -> dict:
    """The hand-written rules frozen on Dec 23, 2026 (docs/answer_key.json). The grader reads
    only this file, never the configs, so improving a config can't change the exam."""
    doc = json.loads(ANSWER_KEY.read_text())
    for key in doc["sources"].values():
        for r in key["ranges"]:
            r["where"] = tuple(r["where"]) if r["where"] else None
    return doc


def graded_sources() -> list[str]:
    return sorted(load_answer_key()["sources"])


# ---------- Turning a config's rules into the proposal's format (used to freeze the key) ----------

def answer_key(cfg: dict) -> dict:
    return {"key": cfg["key"],
            "date_column": cfg.get("date_column") or "none",
            "frequency": cfg.get("frequency"),
            "value_columns": cfg.get("value_columns", []),
            "missing_periods": cfg.get("missing_periods"),
            "completeness_series": (cfg.get("completeness") or {}).get("series", []),
            "required_values": cfg.get("required_values") or [],
            "ranges": [{"column": r["column"],
                        "where": tuple(next(iter(r["where"].items()))) if r.get("where") else None,
                        "min": r.get("min"), "max": r.get("max")} for r in cfg.get("ranges") or []],
            "checks": cfg["checks"]}


def proposed_ranges(ranges: list[dict]) -> list[dict]:
    return [{"column": r["column"],
             "where": (r["only_where_column"], r["only_where_value"]) if r["only_where_column"] else None,
             "min": r["min"] if r["has_min"] else None,
             "max": r["max"] if r["has_max"] else None} for r in ranges]


def describe_range(r: dict) -> str:
    where = f" where {r['where'][0]}={r['where'][1]}" if r["where"] else ""
    lo = "-" if r["min"] is None else f"{r['min']:g}"
    hi = "-" if r["max"] is None else f"{r['max']:g}"
    return f"{r['column']}{where} {lo} to {hi}"


# ---------- Grading one rule ----------

def grade_sets(proposed: list, ours: list) -> tuple[str, str]:
    """Same columns: match. All of ours plus extras: close. Anything missing: miss."""
    p, o = set(proposed), set(ours)
    if not o:
        return ("match", "") if not p else ("beyond", f"proposed {sorted(p)}; ours has none")
    if p == o:
        return "match", ""
    extra, missing = sorted(p - o), sorted(o - p)
    if not missing:
        return "close", f"adds {extra}, not in ours"
    return "miss", f"missing {missing}" + (f"; adds {extra}" if extra else "")


def allowed(ranges: list[dict], column: str, group: dict) -> tuple:
    """The range of values a set of range rules allows for one column in one group of rows."""
    lo, hi = None, None
    for r in ranges:
        if r["column"] != column or (r["where"] and group.get(r["where"][0]) != r["where"][1]):
            continue
        if r["min"] is not None:
            lo = r["min"] if lo is None else max(lo, r["min"])
        if r["max"] is not None:
            hi = r["max"] if hi is None else min(hi, r["max"])
    return lo, hi


def show_bounds(b: tuple) -> str:
    return f"{'-' if b[0] is None else f'{b[0]:g}'} to {'-' if b[1] is None else f'{b[1]:g}'}"


def grade_ranges(proposed: list[dict], ours: list[dict], df) -> tuple[str, str]:
    """Compare what the two sets of ranges ALLOW, group of rows by group of rows, not how
    they are written ("0 to 100 for utilization, nothing negative anywhere" = "0 to 100 for
    utilization, production >= 0, capacity >= 0")."""
    p = proposed_ranges(proposed)
    if not ours:
        return ("match", "") if not p else ("beyond", "; ".join(describe_range(r) for r in p))
    where_cols = sorted({r["where"][0] for r in p + ours if r["where"] and r["where"][0] in df.columns})
    groups = df[where_cols].drop_duplicates().to_dict("records") if where_cols else [{}]
    looser, stricter = [], []
    for column in sorted({r["column"] for r in p + ours}):
        for group in groups:
            mine, theirs = allowed(ours, column, group), allowed(p, column, group)
            if mine == theirs:
                continue
            label = column + "".join(f" where {k}={v}" for k, v in group.items())
            text = f"{label}: proposed allows {show_bounds(theirs)}, ours {show_bounds(mine)}"
            lo_looser = mine[0] is not None and (theirs[0] is None or theirs[0] < mine[0])
            hi_looser = mine[1] is not None and (theirs[1] is None or theirs[1] > mine[1])
            (looser if lo_looser or hi_looser else stricter).append(text)
    if not looser and not stricter:
        return "match", "allows exactly what ours allows"
    if looser:
        return "miss", "lets through values ours forbids: " + "; ".join(looser)
    return "close", "stricter than ours: " + "; ".join(stricter)


def grade_rule(rule: str, proposed, ours, df=None, runnable=None) -> tuple[str, str]:
    if rule in ("date_column", "frequency", "missing_periods"):
        return ("match", "") if proposed == ours else ("miss", f"proposed {proposed}; ours {ours}")
    if rule == "key":
        return grade_sets(proposed, ours)
    if rule == "value_columns":
        p, o = set(proposed), set(ours)
        if p == o:
            return "match", ""
        if ours and ours[0] in p:                       # the main measure is there
            missing, extra = sorted(o - p), sorted(p - o)
            parts = ([f"missing {missing}"] if missing else []) + ([f"adds {extra}"] if extra else [])
            return "close", "main measure right; " + "; ".join(parts)
        return "miss", f"proposed {sorted(p)}; ours {ours}"
    if rule in ("completeness_series", "required_values"):
        if not ours:
            return ("match", "") if not proposed else ("beyond", f"proposed {proposed}; ours has none")
        result, detail = grade_sets(proposed, ours)
        if result == "miss" and set(proposed) & set(ours):
            result = "close"
        return result, detail
    if rule == "ranges":
        return grade_ranges(proposed, ours, df)
    if rule == "checks":
        p, o = set(proposed), set(ours)
        picked, missed, extra = p & o, sorted(o - p), sorted(p - o)
        cant_run = sorted(c for c in extra if runnable is not None and c not in runnable)
        detail = f"{len(picked)} of {len(o)} of ours picked"
        detail += (f"; missed {missed}" if missed else "") + (f"; added {extra}" if extra else "")
        detail += f"; can't run for this source: {cant_run}" if cant_run else ""
        if p == o:
            return "match", detail
        return ("miss" if missed or cant_run else "close"), detail
    raise ValueError(rule)


# A failed check in the trial run points at the rule it tests
CHECK_RULE = {"no_duplicate_records": "key", "complete_coverage": "completeness_series",
              "no_missing_values": "required_values", "values_in_range": "ranges"}


def shorten(text: str, limit: int = 160) -> str:
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " ..."


def grade_proposal(proposal: dict, key: dict, df=None, runnable=None, trial=None) -> dict:
    """Grade every rule. If a trial run is given, a rule that differs from ours AND makes its
    check fail on the real data becomes a miss: judged by its effect, not its wording."""
    grades = {rule: dict(zip(("result", "detail"),
                             grade_rule(rule, proposal[rule]["value"], key[rule], df, runnable)))
              for rule in GRADED_RULES}
    for check in trial or []:
        rule = CHECK_RULE.get(check["check"])
        if check["status"] == "fail" and rule and grades[rule]["result"] in ("close", "beyond"):
            grades[rule] = {"result": "miss",
                            "detail": f"{grades[rule]['detail']}; with this rule the "
                                      f"{check['check']} check FAILS on the real data: "
                                      f"{shorten(check['detail'])}"}
    return grades


# ---------- Which proposals ----------

def profile_stage(run: dict, cfg: dict) -> str:
    """Runs from Dec 23 on record their profile stage. For earlier ones, read it from the
    profile that was sent: a prepared profile has the label columns prepare adds."""
    if "profile_stage" in run:
        return run["profile_stage"]
    sent = run["request"]["messages"][0]["content"].split("Profile (JSON):\n", 1)[1]
    columns = {c["name"] for c in json.loads(sent)["columns"]}
    labels = set(cfg.get("profile", {}).get("field_name_columns", []))
    prepared = cfg.get("profile", {}).get("stage") == "prepared" and labels and labels <= columns
    return "prepared" if prepared else "raw"


def load_runs(source: str) -> list[dict]:
    cfg = load_source(source)
    runs = []
    for f in sorted((RUNS_DIR / source).glob("proposal_*.json")):
        run = json.loads(f.read_text())
        run["file"] = f.name
        run["profile_stage"] = profile_stage(run, cfg)
        runs.append(run)
    return runs


def exam_runs(source: str, stage: str) -> list[dict]:
    """The latest RUNS proposals made on the profile stage the config uses now."""
    return [r for r in load_runs(source) if r["profile_stage"] == stage][-RUNS:]


# ---------- The report ----------

def load_data(cfg: dict):
    """The table the rules act on (prepared) and the raw snapshot the trial run cleans."""
    from config import list_snapshots
    import pandas as pd
    from adapters import hook, load_adapter
    snapshot = list_snapshots(cfg["name"])[-1]
    raw = pd.read_parquet(snapshot / "data.parquet")
    return hook(load_adapter(cfg["adapter"]), "prepare")(raw, cfg), raw, snapshot.name


def grade_all(loader=load_data) -> dict:
    from approve import trial_run
    from assistant import runnable_checks
    frozen = load_answer_key()
    out = {}
    for source in graded_sources():
        cfg = load_source(source)
        key = frozen["sources"][source]
        stage = cfg.get("profile", {}).get("stage", "raw")
        df, raw, snapshot = loader(cfg)
        runnable = runnable_checks(cfg)

        def graded(run):
            trial = trial_run(cfg, {r: v["value"] for r, v in run["proposal"].items()}, raw)
            return {"file": run["file"], "cost": run["cost"]["usd"], "trial": trial,
                    "grades": grade_proposal(run["proposal"], key, df, runnable, trial)}

        out[source] = {"stage": stage, "key": key, "snapshot": snapshot,
                       "runs": [graded(r) for r in exam_runs(source, stage)],
                       "earlier_raw": [graded(r) for r in load_runs(source)
                                       if r["profile_stage"] == "raw" and stage != "raw"]}
    return out


def totals(graded: dict) -> Counter:
    return Counter(g["result"] for s in graded.values() for run in s["runs"] for g in run["grades"].values())


def report(graded: dict) -> str:
    t = totals(graded)
    judged = t["match"] + t["close"] + t["miss"]
    cost = sum(run["cost"] for s in graded.values() for run in s["runs"])
    n_runs = sum(len(s["runs"]) for s in graded.values())
    lines = [
        "# Onboarding assistant: practice exam results",
        "",
        "Generated by `python src/assistant.py grade` (src/grade.py). Do not edit by hand.",
        "",
        "## What was tested",
        "",
        "Can Claude work out a data source's rules from a metadata-only profile (column names,",
        "types, % empty, shapes such as 9999-99, readable label names), without seeing any data",
        "values or our rules? We wrote the rules for these sources by hand before the assistant",
        f"existed; they are the answer key, frozen on {load_answer_key()['frozen_on']} in "
        "`docs/answer_key.json` so later config",
        "improvements can't change the exam. `tests/test_assistant.py` proves the answer key never",
        "reaches Claude. Each source was proposed "
        f"{RUNS} times, because Claude's answers vary a little between runs.",
        "",
        "How rules are compared: column lists as sets (order doesn't matter); ranges by what they",
        "allow for each group of rows, not by how they are written; checks by which of ours were",
        "picked, and a check that can't run for the source counts as a miss. Every proposal is also",
        "trial-run on the real data: a rule that differs from ours and makes its check fail",
        "becomes a miss (judged by its effect).",
        "",
        "| Result | Meaning |",
        "|---|---|",
        "| match | Same as ours |",
        "| close | Works, but not quite ours |",
        "| miss | Wrong, or missing something important |",
        "| beyond | A rule our config doesn't have; not right or wrong, a person judges it |",
        "",
        "## Headline",
        "",
        f"- **{t['match']} of {judged} graded rules matched our hand-written rules** "
        f"({t['match'] / judged:.0%})." if judged else "- No runs graded yet.",
        f"- {t['close']} close, {t['miss']} miss; {t['beyond']} beyond the answer key "
        "(listed at the end, for a person to judge).",
        f"- {n_runs} proposals, model claude-sonnet-5-5, total cost ${cost:.2f}.",
        "",
    ]
    for source, s in graded.items():
        lines += [f"## {source}", "", f"Profile: {s['stage']} data. Snapshot: {s['snapshot']}. Runs: " +
                  ", ".join(f"`{r['file']}`" for r in s["runs"]), ""]
        lines += ["| Rule | " + " | ".join(f"Run {i + 1}" for i in range(len(s["runs"]))) + " |",
                  "|---|" + "---|" * len(s["runs"])]
        for rule in GRADED_RULES:
            lines.append(f"| {rule} | " + " | ".join(r["grades"][rule]["result"] for r in s["runs"]) + " |")
        notes = {}
        for i, r in enumerate(s["runs"]):
            for rule, g in r["grades"].items():
                if g["detail"] and g["result"] != "match":
                    notes.setdefault((rule, g["result"], g["detail"]), []).append(str(i + 1))
        lines += ["", "Trial run of each proposal (its checks on the real data):", ""]
        for i, r in enumerate(s["runs"]):
            failed = [c["check"] for c in r["trial"] if c["status"] == "fail"]
            passed = sum(c["status"] == "pass" for c in r["trial"])
            lines.append(f"- Run {i + 1}: {passed} of {len(r['trial'])} pass"
                         + (f"; failed: {', '.join(failed)}" if failed else ""))
        if notes:
            lines += ["", "What differed:", ""]
            lines += [f"- **{rule}** ({result}, run {', '.join(runs)}): {detail}"
                      for (rule, result, detail), runs in notes.items()]
        for (src, rule), note in ANSWER_KEY_NOTES.items():
            if src == source:
                lines += ["", f"Note on the answer key ({rule}): {note}"]
        for r in s["earlier_raw"]:
            g = r["grades"]
            changed = [rule for rule in GRADED_RULES if s["runs"] and g[rule]["result"] != s["runs"][-1]["grades"][rule]["result"]]
            lines += ["", f"Earlier run on **raw** data (`{r['file']}`, before labels were shown):",
                      ""] + [f"- {rule}: {g[rule]['result']} on raw data"
                             + (f" ({g[rule]['detail']})" if g[rule]["detail"] else "")
                             for rule in changed] + (["- same results as the latest labelled run"] if not changed else [])
        lines.append("")
    beyond = sorted({(source, rule, g["detail"]) for source, s in graded.items() for run in s["runs"]
                     for rule, g in run["grades"].items() if g["result"] == "beyond"})
    lines += ["## Beyond the answer key (for a person to judge)", ""]
    lines += [f"- **{source} / {rule}**: {detail}" for source, rule, detail in beyond] or ["- none"]
    lines += ["", "Adopted into the configs (the answer key is unchanged):", ""]
    lines += [f"- {a}" for a in ADOPTED] or ["- none"]
    lines += [""]
    lines += join_section()
    lines += [
        "## Caveats",
        "",
        "- Small sample: three sources, three runs each. A sign of what the assistant can do, not",
        "  a measured accuracy.",
        "- We wrote the answer key ourselves, so it reflects our choices; a \"miss\" can be a",
        "  defensible alternative, and \"beyond\" rules may be improvements.",
        "- Some check names hint at their source (e.g. `labels_match_census`), which makes",
        "  choosing checks easier than the other rules.",
        "- Readable labels (e.g. the Fed's metric names) are shown to Claude; they come from the",
        "  source's setup, not from the answer key (docs/decision_log.md, Dec 23).",
        "- Rules a person decides (products, companies, Census row types) are not graded.",
        "",
    ]
    return "\n".join(lines)


def join_section() -> list[str]:
    """The joins exam (src/join_assistant.py), if any join proposals exist."""
    import join_assistant
    if not (RUNS_DIR / "joins").exists():
        return []
    return join_assistant.report_section(join_assistant.grade_all())


def main() -> None:
    graded = grade_all()
    for source, s in graded.items():
        if len(s["runs"]) < RUNS:
            print(f"Note: {source} has {len(s['runs'])} of {RUNS} runs on {s['stage']} data. "
                  f"Run: python src/assistant.py exam")
    EVAL_DOC.write_text(report(graded))
    t = totals(graded)
    judged = t["match"] + t["close"] + t["miss"]
    print(f"\n{t['match']} of {judged} graded rules matched; {t['close']} close, {t['miss']} miss, "
          f"{t['beyond']} beyond the answer key.")
    for source, s in graded.items():
        for i, r in enumerate(s["runs"]):
            off = [f"{rule} {g['result']}" for rule, g in r["grades"].items() if g["result"] != "match"]
            print(f"  {source} run {i + 1}: " + (", ".join(off) or "all match"))
    import join_assistant
    if (RUNS_DIR / "joins").exists():
        print("\nJoins (each proposed join run on the real data, compared with ours):")
        for name, runs in join_assistant.grade_all().items():
            for i, r in enumerate(runs, 1):
                print(f"  {name} run {i}: {r['result']}" + (f" ({'; '.join(r['notes'])})" if r["notes"] else ""))
    print(f"\nWritten to {EVAL_DOC}")
