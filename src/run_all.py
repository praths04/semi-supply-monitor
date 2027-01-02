"""
Run the whole pipeline in order, stopping at the first problem:

    check each source -> pull -> compare with the last pull -> clean   (every source)
    -> stop here if a change needs a person to review it
    -> join trade + capacity -> join company + market -> KPIs -> monthly report -> site

Every step is one of the pipeline's own scripts, so any of them can still be run by hand.

Usage:
    python src/run_all.py              run everything
    python src/run_all.py --if-new     first ask Census and the Fed whether there is a newer
                                       month than we have; run everything only if so
    python src/run_all.py --report-only   rebuild the report and site from the data we have
                                       (after someone edits reports/verified.yaml)

Exit codes: 0 done (or nothing new), 1 a step failed, 2 stopped for a person to review a
change (python src/review_changes.py <source>).

When run by GitHub Actions it also writes step outputs (status, publish, save, issue) so
the workflow knows whether to publish the site, save the data, or open an issue.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd

from adapters import load_adapter
from config import CLEAN_DIR, PROJECT_ROOT, load_source
from reviews import open_reviews

SOURCES = ["census_trade", "fed_capacity", "sec_filings", "concordance"]
JOINS = ["trade_capacity", "company_market"]
NEW_DATA_SOURCES = ["census_trade", "fed_capacity"]     # a newer month here triggers a run
SITE_DIR = PROJECT_ROOT / "data" / "site"


# ---------- The plan ----------

def has_check(source: str) -> bool:
    return hasattr(load_adapter(load_source(source)["adapter"]), "check_source")


def source_steps(source: str, checked: bool) -> list[tuple[str, list[str]]]:
    steps = [(f"Checking {source}", ["check_source.py", source])] if checked else []
    return steps + [(f"Pulling {source}", ["pull.py", source]),
                    (f"Comparing {source} with the last pull", ["compare_snapshots.py", source]),
                    (f"Cleaning {source}", ["clean.py", source])]


def build_steps() -> list[tuple[str, list[str]]]:
    return ([(f"Joining {j}", ["join.py", j]) for j in JOINS]
            + [("Computing KPIs and warnings", ["kpis.py"]), ("Building the monthly report", ["report.py"])])


def plan(report_only: bool = False, checks: dict | None = None) -> list[tuple[str, list[str]]]:
    """The steps in order. `checks`: source -> whether it has a health check."""
    if report_only:
        return [("Building the monthly report", ["report.py"])]
    checks = checks if checks is not None else {s: has_check(s) for s in SOURCES}
    return [s for src in SOURCES for s in source_steps(src, checks.get(src, False))] + build_steps()


# ---------- Is there anything new? ----------

def our_latest(source: str) -> str | None:
    path = CLEAN_DIR / f"{source}.parquet"
    if not path.exists():
        return None
    return str(pd.read_parquet(path, columns=["month"])["month"].max())


def published_latest(source: str) -> str | None:
    cfg = load_source(source)
    return load_adapter(cfg["adapter"]).latest_month(cfg)


def whats_new(ours=our_latest, published=published_latest) -> dict:
    """source -> (our latest month, published latest month), for sources with something newer."""
    out = {}
    for s in NEW_DATA_SOURCES:
        have, there = ours(s), published(s)
        if there and (have is None or there > have):
            out[s] = (have, there)
    return out


# ---------- Running ----------

def run_script(args: list[str]) -> int:
    return subprocess.run([sys.executable, str(PROJECT_ROOT / "src" / args[0]), *args[1:]],
                          cwd=PROJECT_ROOT).returncode


def open_review_count() -> dict:
    return {s: len(open_reviews(s)) for s in SOURCES}


def run_steps(steps, runner=run_script, reviews=open_review_count, review_after: str = "Cleaning concordance"):
    """Run the steps in order. Returns ("ok" | "failed" | "review", detail)."""
    before = reviews()
    for i, (label, args) in enumerate(steps, 1):
        print(f"\n=== [{i}/{len(steps)}] {label} ===", flush=True)
        if runner(args) != 0:
            if args[0] == "compare_snapshots.py":      # needs two pulls; fine on a first pull
                print("(No earlier pull to compare with; carrying on.)")
                continue
            return "failed", label
        if label == review_after:
            after = reviews()
            new = {s: after[s] - before.get(s, 0) for s in after if after[s] > before.get(s, 0)}
            if new:
                return "review", new
    return "ok", None


def report_summary() -> dict:
    path = PROJECT_ROOT / "reports" / "latest.json"
    return json.loads(path.read_text()) if path.exists() else {}


def warnings_issue(summary: dict) -> tuple[str, str] | None:
    """An issue for new warnings (None if there are none)."""
    new = [w for w in summary.get("warnings", []) if w.get("new")]
    if not new:
        return None
    title = f"{len(new)} new supply warning{'s' if len(new) > 1 else ''}: {summary['month_name']}"
    lines = [f"The monthly report for **{summary['month_name']}** has {len(new)} new warning(s).", ""]
    for w in new:
        lines += [f"### {w['country']} · {w['product']} ({w['share']}% of U.S. imports)",
                  w["sentence"], ""] + [f"{i}. {s}" for i, s in enumerate(w["steps"], 1)] + [""]
    lines += ["Open the report for the evidence and charts. Once checked, add an entry to "
              "`reports/verified.yaml` (the Verified button on each card shows it)."]
    return title, "\n".join(lines)


def review_issue(new: dict) -> tuple[str, str]:
    names = ", ".join(new)
    body = [f"The pipeline pulled new data and found change(s) it can't judge on its own: **{names}**.",
            "It stopped before publishing, so the report still shows the last reviewed data.", "",
            "To review, on your computer:", "```",
            "cd data && git pull && cd ..        # get the pipeline's latest data",
            *[f"python src/review_changes.py {s}" for s in new],
            "cd data && git add -A && git commit -m \"Review\" && git push && cd ..",
            "git add -A && git commit -m \"Reviewed data changes\" && git push", "```",
            "Then run the workflow again (Actions -> Monthly pipeline -> Run workflow)."]
    return f"Data change needs review: {names}", "\n".join(body)


def github_output(**values) -> None:
    """Step outputs for GitHub Actions (ignored when run by hand)."""
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as f:
            for k, v in values.items():
                f.write(f"{k}={v}\n")


def write_issue(title_body) -> None:
    if not title_body:
        return
    title, body = title_body
    path = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "issue.md"
    path.write_text(body)
    github_output(issue_title=title.replace("\n", " "), issue_file=str(path))


def main(argv=None) -> int:
    args = set(argv if argv is not None else sys.argv[1:])
    unknown = args - {"--if-new", "--report-only"}
    if unknown:
        raise SystemExit(__doc__)
    report_only = "--report-only" in args
    if "--if-new" in args:
        new = whats_new()
        if not new:
            print("Nothing new: Census and the Fed have no newer month than ours.")
            github_output(status="nothing_new", publish="false", save="false")
            return 0
        for s, (have, there) in new.items():
            print(f"New data: {s} has {there} (we have {have or 'nothing yet'}).")

    status, detail = run_steps(plan(report_only))
    if status == "failed":
        print(f"\nStopped: the step \"{detail}\" failed. Nothing was published.")
        github_output(status="failed", publish="false", save="true")
        return 1
    if status == "review":
        print(f"\nStopped for review: {detail}. Nothing was published.")
        print("Review with: " + "; ".join(f"python src/review_changes.py {s}" for s in detail))
        github_output(status="review", publish="false", save="true")
        write_issue(review_issue(detail))
        return 2

    import publish
    publish.build_site(SITE_DIR)
    print(f"\nDone. Report: reports/latest.html; site: {SITE_DIR.relative_to(PROJECT_ROOT)}/")
    github_output(status="ok", publish="true", save="true")
    if not report_only:
        write_issue(warnings_issue(report_summary()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
