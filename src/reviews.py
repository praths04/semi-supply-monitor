"""
Changes a person must review before the pipeline trusts them.

Any adapter can report a change it can't judge on its own (e.g. the Fed's units label no
longer matches the config). pull.py records it here as an *open review*. It stays open,
and is shown on every pull and clean, until a person resolves it with:

    python src/review_changes.py <source>

Every decision is appended to docs/decision_log.md, never overwritten.

Files:
    data/reviews/open.json      open and resolved reviews
    data/reviews/<item>_<date>.csv / .md    evidence, written when someone picks Investigate
"""

import json
import re
from datetime import datetime, timezone

import pandas as pd

from config import PROJECT_ROOT, SOURCES_DIR, list_snapshots

REVIEW_DIR = PROJECT_ROOT / "data" / "reviews"
DECISION_LOG = PROJECT_ROOT / "docs" / "decision_log.md"


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ---------- Open reviews ----------

def load_reviews() -> list[dict]:
    path = REVIEW_DIR / "open.json"
    return json.loads(path.read_text()) if path.exists() else []


def save_reviews(reviews: list[dict]) -> None:
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    (REVIEW_DIR / "open.json").write_text(json.dumps(reviews, indent=2))


def open_reviews(source: str) -> list[dict]:
    return [r for r in load_reviews() if r["source"] == source and r["status"] == "open"]


def register(source: str, run_id: str, changes: list[dict]) -> list[dict]:
    """Record changes an adapter reported. A change that is already open isn't added twice."""
    reviews = load_reviews()
    added = []
    for change in changes:
        review_id = f"{source}:{change['item']}:{change['kind']}:{change['source_value']}"
        if any(r["id"] == review_id and r["status"] == "open" for r in reviews):
            continue
        review = {"id": review_id, "source": source, "status": "open",
                  "first_seen_run": run_id, "first_seen_at": now(), "history": [], **change}
        reviews.append(review)
        added.append(review)
    save_reviews(reviews)
    return added


def print_open_reviews(source: str) -> None:
    items = open_reviews(source)
    if items:
        print(f"\n  {len(items)} open review(s) for {source}:")
        for r in items:
            print(f"    - {r['item']} {r['kind']}: config '{r['config_value']}', source now "
                  f"'{r['source_value']}' (since {r['first_seen_at'][:10]})")
        print(f"  Resolve with: python src/review_changes.py {source}")


# ---------- Evidence ----------

def compare_values(old: pd.DataFrame, new: pd.DataFrame, key: list[str], value: str) -> dict:
    """Compare the periods both pulls share, and describe the pattern in plain words.
    The pattern is a hint for the person, not a decision."""
    both = old[key + [value]].merge(new[key + [value]], on=key, suffixes=("_old", "_new"))
    if both.empty:
        return {"shared": 0, "table": both,
                "pattern": "No earlier pull shares any months with this one, so values "
                           "can't be compared."}
    both["difference"] = both[f"{value}_new"] - both[f"{value}_old"]
    both["ratio"] = both[f"{value}_new"] / both[f"{value}_old"]
    unchanged = int((both["difference"].abs() < 1e-9).sum())
    lo, hi = both["ratio"].min(), both["ratio"].max()
    if unchanged == len(both):
        pattern = "No values changed. This matches a reworded label, but you decide."
    elif abs(hi - lo) <= 0.001 * abs(lo):
        pattern = (f"Every shared month changed by the same factor (x{lo:.4f}). This matches "
                   f"a re-scale to a new base year, but you decide.")
    else:
        pattern = (f"Values changed by different amounts (x{lo:.4f} to x{hi:.4f}). Something "
                   f"other than a re-scale changed; worth investigating.")
    return {"shared": len(both), "unchanged": unchanged, "changed": len(both) - unchanged,
            "ratio_min": float(lo), "ratio_max": float(hi), "pattern": pattern, "table": both}


def gather_evidence(review: dict, cfg: dict) -> dict:
    """Compare the pull that first showed the change with the pull before it."""
    snapshots = list_snapshots(review["source"])
    names = [s.name for s in snapshots]
    if review["first_seen_run"] not in names:
        return {"shared": 0, "pattern": "The pull that showed this change is no longer saved."}
    i = names.index(review["first_seen_run"])
    new_snap = snapshots[i]
    old_snap = snapshots[i - 1] if i > 0 else None

    def rows(snap):
        df = pd.read_parquet(snap / "data.parquet")
        for column, value in review.get("where", {}).items():
            df = df[df[column] == value]
        return df

    def title(snap):
        if snap is None:
            return None
        info = json.loads((snap / "manifest.json").read_text()).get("series_info", {})
        return info.get(review["item"], {}).get("title")

    if old_snap is None:
        evidence = {"shared": 0, "pattern": "This is the first pull of this source, so there "
                                            "is no earlier pull to compare with."}
    else:
        evidence = compare_values(rows(old_snap), rows(new_snap), cfg["key"], cfg["value_columns"][0])
    evidence.update(old_run=old_snap.name if old_snap else None, new_run=new_snap.name,
                    old_title=title(old_snap), new_title=title(new_snap))
    return evidence


def describe(review: dict, evidence: dict) -> str:
    lines = [f"{review['item']} {review['kind']} differ.",
             f"  Config:  {review['config_value']}",
             f"  Source:  {review['source_value']}"]
    if evidence.get("old_title") or evidence.get("new_title"):
        same = evidence.get("old_title") == evidence.get("new_title")
        lines += [f"  Title, earlier pull: {evidence.get('old_title')}",
                  f"  Title, this pull:    {evidence.get('new_title')}"
                  f"   ({'same' if same else 'CHANGED'})"]
    if evidence.get("shared"):
        lines += [f"  Months both pulls share: {evidence['shared']}  "
                  f"(unchanged {evidence['unchanged']}, changed {evidence['changed']})",
                  f"  new / old ranges from x{evidence['ratio_min']:.4f} to x{evidence['ratio_max']:.4f}"]
    lines.append(f"  Pattern: {evidence['pattern']}")
    return "\n".join(lines)


# ---------- Decisions ----------

CHOICES = {
    "1": "Label reworded, nothing changed: accept new label",
    "2": "Re-scaled to a new base year: accept new units",
    "3": "What the series measures changed: accept new units (note required)",
    "4": "Investigate: export the evidence, keep the review open",
    "5": "Skip for now: change nothing, keep the review open",
}


def update_config_value(source: str, path: list[str], new_value: str) -> None:
    """Change one value in sources/<source>.yaml, keeping every comment and line as is.
    path is e.g. ["series", "IPG3344S", "units"]: the line for IPG3344S, field units."""
    from config import load_source
    file = SOURCES_DIR / f"{source}.yaml"
    parent, field = path[-2], path[-1]
    lines = file.read_text().split("\n")
    pattern = re.compile(rf'^(\s*{re.escape(parent)}:.*\b{re.escape(field)}:\s*)"[^"]*"')
    hits = [i for i, line in enumerate(lines) if pattern.search(line)]
    if len(hits) != 1:
        raise SystemExit(f"Couldn't find exactly one '{field}' line for {parent} in {file}. "
                         f"Edit it by hand, then run this again.")
    lines[hits[0]] = pattern.sub(lambda m: f'{m.group(1)}"{new_value}"', lines[hits[0]])
    file.write_text("\n".join(lines))

    value = load_source(source)
    for p in path:
        value = value[p]
    if value != new_value:
        raise SystemExit(f"Config edit didn't take effect for {parent}.{field}; check {file}.")


def write_evidence_files(review: dict, evidence: dict, fred_link: str | None = None) -> list[str]:
    REVIEW_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    base = REVIEW_DIR / f"{review['item']}_{stamp}"
    written = []
    if "table" in evidence:
        evidence["table"].to_csv(f"{base}.csv", index=False)
        written.append(f"{base}.csv")
    md = [f"# Review: {review['item']} {review['kind']}", "", "```", describe(review, evidence),
          "```", "", f"Earlier pull: {evidence.get('old_run')}", f"This pull: {evidence.get('new_run')}"]
    if fred_link:
        md += ["", f"Series page: {fred_link}",
               f"Every past version of the series: {fred_link.replace('fred.', 'alfred.')}"]
    if "table" in evidence:
        md += ["", f"Every shared month, old and new values: {base.name}.csv"]
    open(f"{base}.md", "w").write("\n".join(md) + "\n")
    written.append(f"{base}.md")
    return written


def log_decision(review: dict, choice: str, note: str, evidence: dict) -> None:
    DECISION_LOG.parent.mkdir(parents=True, exist_ok=True)
    if not DECISION_LOG.exists():
        DECISION_LOG.write_text(
            "# Decision log\n\nEvery decision a person made about a change the pipeline "
            "couldn't judge on its own. Appended by src/review_changes.py; never edited.\n")
    entry = [
        "", f"## {now()}: {review['source']} / {review['item']} {review['kind']}", "",
        f"- Config value: {review['config_value']}",
        f"- Source value: {review['source_value']}",
        f"- Evidence: {evidence.get('pattern')}",
        f"- Decision: {choice}. {CHOICES[choice]}",
        f"- Note: {note or '(none)'}",
    ]
    with DECISION_LOG.open("a") as f:
        f.write("\n".join(entry) + "\n")


def decide(review: dict, choice: str, note: str, evidence: dict,
           fred_link: str | None = None) -> dict:
    """Apply a person's decision. Returns what happened."""
    if choice not in CHOICES:
        raise ValueError(f"Choice must be one of {list(CHOICES)}")
    if choice == "3" and not note.strip():
        raise ValueError("Choice 3 needs a note saying what changed.")

    outcome = {"choice": choice, "closed": False, "files": []}
    if choice in ("1", "2", "3"):
        update_config_value(review["source"], review["config_path"], review["source_value"])
        outcome["closed"] = True
    elif choice == "4":
        outcome["files"] = write_evidence_files(review, evidence, fred_link)

    reviews = load_reviews()
    for r in reviews:
        if r["id"] == review["id"]:
            r["history"].append({"at": now(), "choice": choice, "note": note})
            if outcome["closed"]:
                r["status"] = "resolved"
    save_reviews(reviews)
    log_decision(review, choice, note, evidence)
    return outcome
