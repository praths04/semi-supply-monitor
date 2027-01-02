"""
Onboarding assistant, step 2: propose a source's data rules from its metadata-only profile.

What is sent to Claude:
  - the source's profile (src/profiler.py): structure only, no data values
  - the source's one-line description from its config
  - every check the pipeline has, for any source, with what each does (so Claude must work
    out which fit; it isn't handed the few written for this source)
  - the format the answer must follow (a JSON schema)
What is NEVER sent:
  - any data value (the privacy test in tests/test_profiler.py guards the profile)
  - any hand-written data rules (our configs are the answer key for grading the assistant)
  - access settings (websites, keys, companies): the assistant doesn't propose those

What comes back: one proposal per data rule, each with a value, a reason and a confidence
level. Nothing is written to any config here; a person approves each rule in step 3.

Every run is saved to data/assistant_runs/<source>/ (exactly what was sent and received,
and the cost), which stays on this computer.

Usage:
    python src/assistant.py propose census_trade     # step 2: Claude proposes
    python src/assistant.py review census_trade      # step 3: a person reviews (src/approve.py)
    python src/assistant.py exam                     # step 4: 3 proposals per graded source, graded
    python src/assistant.py grade                    # step 4: re-grade without calling Claude
    python src/assistant.py join-exam                # join proposer: 3 proposals per join, graded
"""

import json
import sys
from datetime import datetime, timezone

from adapters import load_adapter
from config import load_source
from profiler import RUNS_DIR, profile, profile_stage, table_to_profile

MODEL = "claude-sonnet-5-5"
# Price per million tokens, from https://platform.claude.com/docs/models/sonnet-5-5/overview
# (checked Dec 22, 2026). Used only to show the cost of a run.
PRICE_PER_MTOK = {"input": 2.00, "output": 10.00}
MAX_TOKENS = 8000

FREQUENCIES = ["monthly", "quarterly", "reference"]
GAP_RULES = ["zero", "leave_empty"]
CONFIDENCE = ["high", "medium", "low"]

# Every check the pipeline has, across ALL sources, described without naming any source.
# Claude sees this whole list for every source (decided Dec 22): it has to work out which
# checks fit from the profile, instead of being handed the few written for that source.
CHECK_NOTES = {
    # universal: can run on any source
    "no_duplicate_records": "No record appears twice on the key columns.",
    "countries_add_up_to_total": "Detail rows (e.g. countries) add up to the source's own "
                                 "published total row, group by group.",
    "complete_coverage": "Every series covers every period, with no gaps.",
    "missing_months_filled": "Reports how many missing periods were filled with zero.",
    "no_missing_values": "Required value columns are never empty.",
    "values_in_range": "Values fall inside allowed ranges (e.g. a percentage from 0 to 100).",
    # written for one source's code
    "labels_match_census": "Our row-type labels agree with the source's own summary-level field.",
    "origins_add_up": "Domestic-origin + foreign-origin values equal the all-origins value.",
    "transport_split_consistent": "Values by transport mode (air, vessel) don't exceed the total.",
    "utilization_matches_ratio": "One series equals another divided by a third, x 100.",
    "labels_agree": "Where one period is reported under several field names mapped to the "
                    "same metric, the values agree.",
    "q4_across_labels": "A fourth quarter computed as full year minus 9 months, where the two "
                        "came under different field names, is safe to use.",
    "every_series_starts_on_time": "Warns if a configured company x metric is missing or starts after coverage_start.",
    "no_new_labels": "Warns about field names that look relevant but are neither mapped nor ignored.",
    "quarters_add_up_to_year_to_date": "Quarters 1 to 3 add up to the reported 9-month figure.",
    "industry_codes_valid": "Every industry code has the expected number of digits.",
    "our_products_present": "Every product we monitor appears in the table.",
    "one_industry_per_product": "Each product points to a single industry.",
}
UNIVERSAL_CHECKS = ["no_duplicate_records", "countries_add_up_to_total", "complete_coverage",
                    "missing_months_filled", "no_missing_values", "values_in_range"]


# ---------- Which round ----------

def round_of(cfg: dict) -> str:
    """Most sources are onboarded in one round. A source whose field names must first be
    mapped to metrics (SEC: profile.labels_to_map) takes two: "labels" while its config has
    no metrics yet, then "rules" on the table built with the approved labels."""
    if cfg.get("profile", {}).get("labels_to_map") and "metrics" not in cfg:
        return "labels"
    return "rules"


# ---------- What Claude is given ----------

def check_catalog() -> dict[str, str]:
    """Every check the pipeline can run, for any source."""
    return dict(CHECK_NOTES)


def runnable_checks(cfg: dict) -> set[str]:
    """Checks that can actually run for THIS source: the universal ones plus the ones its
    adapter provides. Used only by Python to flag problems; Claude never sees this split."""
    adapter = load_adapter(cfg["adapter"])
    return set(UNIVERSAL_CHECKS) | set(getattr(adapter, "CHECKS", {})) | set(getattr(adapter, "POST_CHECKS", {}))


def field(value_schema: dict) -> dict:
    """Every proposed rule comes with a reason and a confidence level."""
    return {"type": "object",
            "properties": {"value": value_schema,
                           "reason": {"type": "string"},
                           "confidence": {"type": "string", "enum": CONFIDENCE}},
            "required": ["value", "reason", "confidence"],
            "additionalProperties": False}


def answer_schema(catalog: dict) -> dict:
    strings = {"type": "array", "items": {"type": "string"}}
    range_rule = {"type": "object",
                  "properties": {"column": {"type": "string"},
                                 "only_where_column": {"type": "string"},
                                 "only_where_value": {"type": "string"},
                                 "has_min": {"type": "boolean"}, "min": {"type": "number"},
                                 "has_max": {"type": "boolean"}, "max": {"type": "number"}},
                  "required": ["column", "only_where_column", "only_where_value",
                               "has_min", "min", "has_max", "max"],
                  "additionalProperties": False}
    metric = {"type": "object",
              "properties": {"metric": {"type": "string"},
                             "kind": {"type": "string", "enum": ["instant", "duration"]},
                             "labels_in_order": strings},
              "required": ["metric", "kind", "labels_in_order"],
              "additionalProperties": False}
    rules = {
        "key": field(strings),
        "date_column": field({"type": "string"}),
        "frequency": field({"type": "string", "enum": FREQUENCIES}),
        "value_columns": field(strings),
        "missing_periods": field({"type": "string", "enum": GAP_RULES}),
        "completeness_series": field(strings),
        "required_values": field(strings),
        "ranges": field({"type": "array", "items": range_rule}),
        "checks": field({"type": "array", "items": {"type": "string", "enum": sorted(catalog)}}),
        "metric_mapping": field({"type": "array", "items": metric}),
        "ignore_labels": field(strings),
    }
    return {"type": "object", "properties": rules, "required": list(rules),
            "additionalProperties": False}


INSTRUCTIONS = """You are helping onboard a new data source into a data pipeline that monitors
semiconductor supply risk. You are given a metadata-only profile of the source's raw data:
column names, types, % empty, distinct counts and "shapes" (each digit shown as 9, each
letter as A or a). You never see data values. The one exception: columns marked as holding
field names list those names.

Propose the source's data rules. For every rule give your value, a short reason that refers
to the profile, and your confidence (high, medium or low). Be honest about uncertainty: a
person approves every rule, and low confidence tells them where to look.

Rules to propose:
- key: the columns that identify one record by MEANING. The profile lists combinations that
  happen to be unique in this data; a unique combination is not automatically the right key.
- date_column: the column holding the period, or "none" for a reference table without time.
- frequency: monthly, quarterly, or reference (a lookup table with no time dimension).
- value_columns: the numeric measures. List the main measure first.
- missing_periods: "zero" if a missing row means nothing happened (e.g. no trade), or
  "leave_empty" if a missing row means the value is unknown.
- completeness_series: the columns that define one series that should cover every period.
- required_values: value columns that must never be empty.
- ranges: values that would be impossible (not just unusual), e.g. a percentage over 100.
  Use only_where_column / only_where_value to restrict a rule to some rows, or empty
  strings for all rows. Set has_min / has_max to false when there is no bound (the min/max
  numbers are then ignored).
- checks: which of the available checks should run for this source (list below).
- metric_mapping and ignore_labels: ONLY if a column in the profile is marked
  "labels_to_map" (other field-name columns are just readable labels). Map its field
  names to standard metrics (e.g. inventory, revenue, cogs), each with kind "instant" (a
  point-in-time balance) or "duration" (a flow over a period), and labels in priority order
  (first wins when several exist for the same period). Put every other field name in
  ignore_labels. Otherwise return empty lists.

Use only column names that appear in the profile."""


LABEL_INSTRUCTIONS = """You are helping onboard a new data source into a data pipeline that monitors
semiconductor supply risk. The source is company filings. You are given a metadata-only
profile of the downloaded data: column names, types, % empty, distinct counts and "shapes"
(each digit shown as 9, each letter as A or a). You never see data values. One column, marked
"labels_to_map", holds the field names (labels) companies use in their filings; its distinct
entries are listed.

Map those labels to the metrics below. For every metric give:
- kind: "instant" (a balance at a point in time) or "duration" (a flow over a period)
- labels_in_order: the labels that mean the SAME number as the metric, in priority order
  (the first wins when a company reports several for the same period). Different companies
  use different labels for the same number. Do not list a label that is only a part of the
  metric, a related item (e.g. a tax or a change in the number) or a different measure.
Put every other label in ignore_labels. Every label must appear exactly once: under one
metric or in ignore_labels.

For each answer give a short reason that refers to the label names, and your confidence
(high, medium or low). A person approves every mapping, and low confidence tells them where
to look."""


def label_schema(wanted: dict) -> dict:
    metric = {"type": "object",
              "properties": {"metric": {"type": "string", "enum": sorted(wanted)},
                             "kind": {"type": "string", "enum": ["instant", "duration"]},
                             "labels_in_order": {"type": "array", "items": {"type": "string"}}},
              "required": ["metric", "kind", "labels_in_order"], "additionalProperties": False}
    rules = {"metric_mapping": field({"type": "array", "items": metric}),
             "ignore_labels": field({"type": "array", "items": {"type": "string"}})}
    return {"type": "object", "properties": rules, "required": list(rules),
            "additionalProperties": False}


def build_label_request(prof: dict, cfg: dict) -> dict:
    wanted = cfg["metrics_wanted"]
    metrics_text = "\n".join(f"- {name}: {meaning}" for name, meaning in wanted.items())
    user = (f"{LABEL_INSTRUCTIONS}\n\nMetrics wanted:\n{metrics_text}\n\n"
            f"Source: {cfg['name']}: {cfg.get('description', '')}\n\n"
            f"Profile (JSON):\n{json.dumps(prof, indent=1)}")
    return {"model": MODEL, "max_tokens": MAX_TOKENS,
            "messages": [{"role": "user", "content": user}],
            "output_config": {"format": {"type": "json_schema", "schema": label_schema(wanted)}}}


def build_request(prof: dict, cfg: dict) -> dict:
    if round_of(cfg) == "labels":
        return build_label_request(prof, cfg)
    catalog = check_catalog()
    checks_text = "\n".join(f"- {name}: {note}" for name, note in sorted(catalog.items()))
    user = (f"{INSTRUCTIONS}\n\nAvailable checks:\n{checks_text}\n\n"
            f"Source: {cfg['name']}: {cfg.get('description', '')}\n\n"
            f"Profile (JSON):\n{json.dumps(prof, indent=1)}")
    return {"model": MODEL, "max_tokens": MAX_TOKENS,
            "messages": [{"role": "user", "content": user}],
            "output_config": {"format": {"type": "json_schema", "schema": answer_schema(catalog)}}}


# ---------- Calling Claude ----------

def call_claude(request: dict, client=None):
    """Send the request. `client` can be replaced by a fake in tests."""
    if client is None:
        import anthropic                      # only needed for a real call
        from http_utils import get_api_key
        client = anthropic.Anthropic(api_key=get_api_key("ANTHROPIC_API_KEY"))
    return client.messages.create(**request)


def read_response(response) -> dict:
    """The proposal, or a clear stop if Claude didn't finish a valid answer."""
    if response.stop_reason != "end_turn":
        raise SystemExit(f"Claude stopped early ({response.stop_reason}); the answer may not "
                         f"follow the format, so it is not used. Nothing was saved to any config.")
    text = next(b.text for b in response.content if getattr(b, "type", "") == "text")
    return json.loads(text)


def cost(usage) -> dict:
    tokens = {"input": usage.input_tokens, "output": usage.output_tokens}
    dollars = sum(tokens[k] / 1e6 * PRICE_PER_MTOK[k] for k in tokens)
    return {**tokens, "usd": round(dollars, 4)}


# ---------- Checking the proposal ----------

def label_problems(proposal: dict, prof: dict, wanted: dict) -> list[str]:
    """For the labels round: every label placed exactly once, every metric mapped."""
    names = {n for c in prof["columns"] if c.get("labels_to_map") for n in c.get("field_names", [])}
    placed = [label for m in proposal["metric_mapping"]["value"] for label in m["labels_in_order"]]
    placed += proposal["ignore_labels"]["value"]
    found = [f"'{n}' is not a field name in the profile" for n in sorted(set(placed) - names)]
    found += [f"'{n}' is placed more than once" for n in sorted({n for n in placed if placed.count(n) > 1})]
    found += [f"'{n}' is neither mapped nor ignored" for n in sorted(names - set(placed))]
    mapped = {m["metric"] for m in proposal["metric_mapping"]["value"] if m["labels_in_order"]}
    found += [f"metric '{m}' has no labels" for m in wanted if m not in mapped]
    return found


def problems(proposal: dict, prof: dict, catalog: dict, runnable: set[str]) -> list[str]:
    """Things in the proposal that can't be right, found before a person sees it."""
    columns = {c["name"] for c in prof["columns"]}
    field_names = {n for c in prof["columns"] for n in c.get("field_names", [])}
    found = []

    def need_columns(rule, names):
        for n in names:
            if n and n not in columns:
                found.append(f"{rule}: '{n}' is not a column in the profile")

    for rule in ["key", "value_columns", "completeness_series", "required_values"]:
        need_columns(rule, proposal[rule]["value"])
    date = proposal["date_column"]["value"]
    if date != "none":
        need_columns("date_column", [date])
    for r in proposal["ranges"]["value"]:
        need_columns("ranges", [r["column"], r["only_where_column"]])
    for name in proposal["checks"]["value"]:
        if name not in catalog:
            found.append(f"checks: '{name}' is not a check the pipeline has")
        elif name not in runnable:
            found.append(f"checks: '{name}' was written for another source and can't run here")
    for m in proposal["metric_mapping"]["value"]:
        for label in m["labels_in_order"]:
            if label not in field_names:
                found.append(f"metric_mapping: '{label}' is not a field name in the profile")
    for label in proposal["ignore_labels"]["value"]:
        if label not in field_names:
            found.append(f"ignore_labels: '{label}' is not a field name in the profile")
    return found


# ---------- Showing it ----------

def readable(proposal: dict, issues: list[str], spent: dict) -> str:
    lines = []
    for rule, p in proposal.items():
        v = p["value"]
        if isinstance(v, list) and v and isinstance(v[0], dict):
            shown = "; ".join(json.dumps(x) for x in v)
        else:
            shown = json.dumps(v)
        if v in ([], "") and rule in ("metric_mapping", "ignore_labels"):
            continue
        lines += [f"  {rule:<20}{shown}", f"  {'':<20}confidence: {p['confidence']}. {p['reason']}", ""]
    if issues:
        lines += ["  PROBLEMS FOUND BEFORE REVIEW:"] + [f"    - {i}" for i in issues] + [""]
    lines.append(f"  Cost of this run: {spent['input']:,} tokens in, {spent['output']:,} out, "
                 f"about ${spent['usd']:.3f}")
    return "\n".join(lines)


def propose(source: str, client=None) -> dict:
    cfg = load_source(source)
    df, snapshot = table_to_profile(cfg)
    prof = profile(df, cfg)
    request = build_request(prof, cfg)
    response = call_claude(request, client)
    proposal = read_response(response)
    stage = round_of(cfg)
    found = (label_problems(proposal, prof, cfg["metrics_wanted"]) if stage == "labels"
             else problems(proposal, prof, check_catalog(), runnable_checks(cfg)))
    run = {"source": cfg["name"], "snapshot": snapshot, "model": MODEL, "round": stage,
           "profile_stage": profile_stage(cfg),
           "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "request": request, "proposal": proposal,
           "problems": found, "cost": cost(response.usage)}
    out_dir = RUNS_DIR / cfg["name"]
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run["saved_to"] = str(out_dir / f"proposal_{stamp}.json")
    (out_dir / f"proposal_{stamp}.json").write_text(json.dumps(run, indent=2))
    return run


def main() -> None:
    commands = ("propose", "review", "exam", "grade", "join-exam")
    if len(sys.argv) < 2 or sys.argv[1] not in commands or (sys.argv[1] in ("propose", "review") and len(sys.argv) != 3):
        raise SystemExit("Usage: python src/assistant.py propose <source>   Claude proposes rules\n"
                         "       python src/assistant.py review <source>    a person reviews them\n"
                         "       python src/assistant.py exam               3 proposals per graded source, then grade\n"
                         "       python src/assistant.py grade              grade the latest proposals (no API call)\n"
                         "       python src/assistant.py join-exam          3 join proposals per join, then grade")
    if sys.argv[1] == "review":
        from approve import review                       # step 3: a person reviews
        review(sys.argv[2], runnable_checks(load_source(sys.argv[2])))
        return
    if sys.argv[1] in ("exam", "grade", "join-exam"):
        import grade                                     # step 4: grading
        if sys.argv[1] == "join-exam":                   # the join proposer
            import join_assistant
            for name in join_assistant.load_goals():
                for i in range(join_assistant.RUNS):
                    run = join_assistant.propose(name)
                    print(f"  {name} run {i + 1}: ${run['cost']['usd']:.3f}")
        if sys.argv[1] == "exam":
            for source in grade.graded_sources():
                for i in range(grade.RUNS):
                    run = propose(source)
                    print(f"  {source} run {i + 1}: ${run['cost']['usd']:.3f}")
        grade.main()
        return
    run = propose(sys.argv[2])
    what = "label mapping (round 1 of 2)" if run["round"] == "labels" else "data rules"
    print(f"Proposed {what} for {run['source']} (model {run['model']}):\n")
    print(readable(run["proposal"], run["problems"], run["cost"]))
    print(f"\nNothing was written to any config. Saved to {run['saved_to']}")


if __name__ == "__main__":
    main()
