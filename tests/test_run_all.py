"""
Unit tests for the one-command pipeline (src/run_all.py) and the website builder
(src/publish.py). No step here calls an API: the steps and checks are stand-ins.

Run:  python -m pytest tests/
"""

import json

import helpers  # noqa: F401  (puts src/ on the path)
import publish
import run_all


# ---------- The plan ----------

def test_the_plan_runs_every_source_then_joins_kpis_and_report_in_order():
    steps = run_all.plan(checks={"census_trade": True, "fed_capacity": True, "sec_filings": True})
    labels = [s[0] for s in steps]
    assert labels[:4] == ["Checking census_trade", "Pulling census_trade",
                          "Comparing census_trade with the last pull", "Cleaning census_trade"]
    assert "Checking concordance" not in labels and "Pulling concordance" in labels   # no health check
    assert labels[-4:] == ["Joining trade_capacity", "Joining company_market",
                           "Computing KPIs and warnings", "Building the monthly report"]


def test_report_only_rebuilds_just_the_report():
    assert run_all.plan(report_only=True) == [("Building the monthly report", ["report.py"])]


# ---------- Is there anything new? ----------

def test_a_newer_published_month_counts_as_new():
    ours = {"census_trade": "2026-10", "fed_capacity": "2026-11"}
    there = {"census_trade": "2026-11", "fed_capacity": "2026-11"}
    assert run_all.whats_new(ours.get, there.get) == {"census_trade": ("2026-10", "2026-11")}


def test_nothing_new_when_we_already_have_the_latest_month():
    same = {"census_trade": "2026-10", "fed_capacity": "2026-11"}
    assert run_all.whats_new(same.get, same.get) == {}


def test_no_data_yet_counts_as_new():
    assert run_all.whats_new(lambda s: None, lambda s: "2026-10") != {}


def test_main_stops_quietly_when_nothing_is_new(monkeypatch, tmp_path):
    out = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(run_all, "whats_new", lambda: {})
    monkeypatch.setattr(run_all, "run_steps", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ran")))
    assert run_all.main(["--if-new"]) == 0
    assert "status=nothing_new" in out.read_text() and "publish=false" in out.read_text()


# ---------- Running and stopping ----------

STEPS = [("Pulling census_trade", ["pull.py", "census_trade"]),
         ("Comparing census_trade with the last pull", ["compare_snapshots.py", "census_trade"]),
         ("Cleaning concordance", ["clean.py", "concordance"]),
         ("Building the monthly report", ["report.py"])]


def test_all_steps_run_in_order_when_each_succeeds():
    ran = []
    status, _ = run_all.run_steps(STEPS, runner=lambda a: ran.append(a[0]) or 0, reviews=lambda: {})
    assert status == "ok" and ran == ["pull.py", "compare_snapshots.py", "clean.py", "report.py"]


def test_a_failed_step_stops_the_run():
    ran = []
    runner = lambda a: ran.append(a[0]) or (1 if a[0] == "clean.py" else 0)
    status, detail = run_all.run_steps(STEPS, runner=runner, reviews=lambda: {})
    assert (status, detail) == ("failed", "Cleaning concordance") and "report.py" not in ran


def test_a_first_pull_with_nothing_to_compare_carries_on():
    runner = lambda a: 1 if a[0] == "compare_snapshots.py" else 0
    assert run_all.run_steps(STEPS, runner=runner, reviews=lambda: {})[0] == "ok"


def test_a_new_change_to_review_stops_before_the_report():
    counts = iter([{"fed_capacity": 0}, {"fed_capacity": 1}])      # before the pulls, after
    ran = []
    status, detail = run_all.run_steps(STEPS, runner=lambda a: ran.append(a[0]) or 0,
                                       reviews=lambda: next(counts))
    assert (status, detail) == ("review", {"fed_capacity": 1}) and "report.py" not in ran


def test_an_old_open_review_does_not_stop_a_new_run():
    counts = iter([{"fed_capacity": 1}, {"fed_capacity": 1}])      # already open before
    assert run_all.run_steps(STEPS, runner=lambda a: 0, reviews=lambda: next(counts))[0] == "ok"


# ---------- Issues ----------

def test_new_warnings_make_an_issue_and_old_ones_dont():
    summary = {"month_name": "October 2026", "warnings": [
        {"country": "Malaysia", "product": "Polysilicon", "share": 49.2, "new": True,
         "sentence": "Imports stopped.", "steps": ["Confirm orders.", "Check backups."]},
        {"country": "Qatar", "product": "Rare gases", "share": 26.4, "new": False, "sentence": "x", "steps": []}]}
    title, body = run_all.warnings_issue(summary)
    assert title == "1 new supply warning: October 2026"
    assert "Malaysia · Polysilicon" in body and "1. Confirm orders." in body and "Qatar" not in body
    summary["warnings"][0]["new"] = False
    assert run_all.warnings_issue(summary) is None


def test_a_review_issue_says_how_to_review():
    title, body = run_all.review_issue({"fed_capacity": 1})
    assert title == "Data change needs review: fed_capacity"
    assert "python src/review_changes.py fed_capacity" in body


# ---------- The website ----------

def test_the_site_keeps_past_months_and_links_the_latest(tmp_path):
    reports, site = tmp_path / "reports", tmp_path / "site"
    reports.mkdir()
    site.mkdir()
    (site / "2026-09.html").write_text("september")                 # published by an earlier run
    (reports / "2026-10.html").write_text("october")
    (reports / "latest.html").write_text("october")
    (reports / "latest.json").write_text(json.dumps({"headline": "7 supply warnings this month, 1 new"}))
    (reports / "templates.yaml").write_text('repo_url: "https://github.com/example/repo"\n')
    months = publish.build_site(site, reports)
    assert months == ["2026-10", "2026-09"]
    page = (site / "index.html").read_text()
    assert "Open the latest report: October 2026" in page and 'href="2026-09.html"' in page
    assert "7 supply warnings this month, 1 new" in page
    assert "https://github.com/example/repo/blob/main/docs/decision_log.md" in page
    assert (site / ".nojekyll").exists()


def test_the_report_links_to_the_decision_files():
    import report
    links = report.links("https://github.com/example/repo")
    assert links["Decision log"] == "https://github.com/example/repo/blob/main/docs/decision_log.md"
    assert links["Ask Claude about this report"] == "https://github.com/example/repo#ask-claude-about-the-report-mcp-server"
    assert report.links(None) == {}


def test_the_workflow_uses_only_secrets_named_in_env_example():
    import re
    from config import PROJECT_ROOT
    workflow = (PROJECT_ROOT / ".github" / "workflows" / "pipeline.yml").read_text()
    example = (PROJECT_ROOT / ".env.example").read_text()
    used = set(re.findall(r"secrets\.(\w+)", workflow))
    assert used == {"CENSUS_API_KEY", "FRED_API_KEY", "SEC_USER_AGENT"}
    assert all(f"{name}=" in example for name in used)


# ---------- SEC fallback: keep the last clean data (decision log, Jan 2, 2027) ----------

SEC_STEPS = [("Checking sec_filings", ["check_source.py", "sec_filings"]),
             ("Pulling sec_filings", ["pull.py", "sec_filings"]),
             ("Comparing sec_filings with the last pull", ["compare_snapshots.py", "sec_filings"]),
             ("Cleaning sec_filings", ["clean.py", "sec_filings"]),
             ("Building the monthly report", ["report.py"])]


def test_a_blocked_sec_pull_keeps_the_last_clean_data_and_carries_on():
    ran, notes = [], {}
    runner = lambda a: ran.append(a[0]) or (1 if a[0] == "check_source.py" else 0)
    status, _ = run_all.run_steps(SEC_STEPS, runner=runner, reviews=lambda: {},
                                  fallback=lambda s: "2026-12-22", notes=notes)
    assert status == "ok" and ran == ["check_source.py", "report.py"]      # SEC's other steps skipped
    assert notes == {"sec_filings": {"step": "Checking sec_filings", "last_pulled": "2026-12-22"}}


def test_no_fallback_without_a_last_clean_table_or_permission():
    runner = lambda a: 1 if a[0] == "pull.py" else 0
    status, detail = run_all.run_steps(SEC_STEPS, runner=runner, reviews=lambda: {}, fallback=lambda s: None)
    assert (status, detail) == ("failed", "Pulling sec_filings")


def test_a_failed_clean_still_stops_the_run():
    """A failed check on the data itself is a real problem, not an unreachable website."""
    runner = lambda a: 1 if a[0] == "clean.py" else 0
    status, detail = run_all.run_steps(SEC_STEPS, runner=runner, reviews=lambda: {},
                                       fallback=lambda s: "2026-12-22")
    assert (status, detail) == ("failed", "Cleaning sec_filings")


def test_only_sec_may_fall_back():
    from config import load_source
    allowed = [s for s in run_all.SOURCES if load_source(s).get("if_unavailable") == "keep_last_clean"]
    assert allowed == ["sec_filings"]          # trade and Fed data are the report itself: they must stop it
