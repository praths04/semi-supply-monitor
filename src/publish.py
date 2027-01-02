"""
Build the website folder that GitHub Pages publishes:

    <site>/index.html        front page: the latest report, links to every past month and to
                             the decision log and settings
    <site>/latest.html       the latest report
    <site>/<YYYY-MM>.html    every monthly report so far (kept from earlier runs)

Reports come from reports/ (written by src/report.py). Past months already in the site folder
are kept, so the archive grows month by month.

Usage:
    python src/publish.py [site_dir]     default: data/site
"""

import html
import json
import re
import shutil
import sys
from pathlib import Path

import pandas as pd
import yaml

from config import PROJECT_ROOT

REPORT_DIR = PROJECT_ROOT / "reports"
MONTH_FILE = re.compile(r"^\d{4}-\d{2}\.html$")


def build_site(site: Path, reports: Path = REPORT_DIR) -> list[str]:
    """Copy the reports into `site` and write the front page. Returns the months, newest first."""
    site.mkdir(parents=True, exist_ok=True)
    for f in reports.glob("*.html"):
        if MONTH_FILE.match(f.name) or f.name == "latest.html":
            shutil.copy2(f, site / f.name)
    (site / ".nojekyll").write_text("")             # serve files as they are
    months = sorted((f.stem for f in site.glob("*.html") if MONTH_FILE.match(f.name)), reverse=True)
    summary = json.loads((reports / "latest.json").read_text()) if (reports / "latest.json").exists() else {}
    templates = yaml.safe_load((reports / "templates.yaml").read_text()) if (reports / "templates.yaml").exists() else {}
    (site / "index.html").write_text(front_page(months, summary, templates.get("repo_url")))
    return months


def front_page(months: list[str], summary: dict, repo: str | None) -> str:
    name = lambda m: pd.Period(m, "M").strftime("%B %Y")
    latest = (f'<a class="big" href="latest.html">Open the latest report: {html.escape(name(months[0]))}</a>'
              f'<p class="lead">{html.escape(summary.get("headline", ""))}</p>') if months else "<p>No reports yet.</p>"
    archive = "".join(f'<li><a href="{m}.html">{html.escape(name(m))}</a></li>' for m in months)
    blob = (repo or "").rstrip("/") + "/blob/main/"
    docs = [("Decision log", "docs/decision_log.md", "every rule, threshold and design choice, and why"),
            ("Verified checks", "reports/verified.yaml", "warnings planners have checked"),
            ("Warning rules", "kpis/kpis.yaml", "the settings behind the warnings"),
            ("Backtest", "docs/backtest.md", "how the warning rules did on real past disruptions")]
    doc_list = "".join(f'<li><a href="{html.escape(blob + p)}">{html.escape(n)}</a> · {html.escape(d)}</li>'
                       for n, p, d in docs) if repo else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Semiconductor supply risk monitor</title>
<style>body{{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;color:#1a1a1a;background:#f6f6f4;line-height:1.6}}
.wrap{{max-width:760px;margin:0 auto;padding:48px 24px}}h1{{font-size:28px;margin:0 0 8px}}h2{{font-size:18px;margin:40px 0 8px}}
.lead{{color:#555}}a{{color:#185fa5}}.big{{display:inline-block;margin-top:24px;background:#1a1a1a;color:#fff;text-decoration:none;padding:12px 18px;border-radius:10px;font-weight:600}}
ul{{padding-left:20px}}li{{margin:6px 0}}.muted{{color:#777;font-size:13px}}</style></head>
<body><div class="wrap">
<h1>Semiconductor supply risk monitor</h1>
<p class="lead">A monthly report for a chipmaker's supply and demand planning team: where U.S. chip supply is concentrated, and early warnings when a supplier's shipments change. Built automatically from public U.S. Census, Federal Reserve and SEC data.</p>
{latest}
<h2>Past reports</h2><ul>{archive}</ul>
{"<h2>How it decides</h2><ul>" + doc_list + "</ul>" if doc_list else ""}
<p class="muted" style="margin-top:40px">{'<a href="' + html.escape(repo) + '">Source code and documentation</a>' if repo else ""}</p>
</div></body></html>
"""


def main() -> None:
    site = Path(sys.argv[1]) if len(sys.argv) > 1 else PROJECT_ROOT / "data" / "site"
    months = build_site(site)
    print(f"Site built in {site} with {len(months)} report(s).")


if __name__ == "__main__":
    main()
