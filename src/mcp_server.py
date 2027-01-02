"""Question server: lets Claude answer questions about this month's report (MCP, stdio).

Design, approved Jan 2, 2027 (docs/decision_log.md):
  - Read-only. It reads reports/latest_data.json (written by src/report.py), kpis/kpis.yaml
    and docs/decision_log.md. It never pulls data, writes files or approves anything.
  - Six specific tools, not free-form queries, so every number comes from the same tested
    code as the dashboard.
  - Numbers: only what the public report already shows (this month's cards, 24 months per
    warning). Nothing else in data/ is read.
  - Every answer says which data month it is, when Census released it and when we pulled it.
  - Every tool call is logged to stderr, which Claude Desktop keeps in its MCP server log.

Run:   python src/mcp_server.py          (Claude Desktop starts it; see README)
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = ROOT / "reports" / "latest_data.json"
KPI_FILE = ROOT / "kpis" / "kpis.yaml"
DECISION_LOG = ROOT / "docs" / "decision_log.md"

LOG = logging.getLogger("semi-supply-monitor")
MAX_DECISIONS = 5        # entries returned by search_decisions
MAX_ENTRY_CHARS = 1500   # per entry

# The seven warning rules and the kind of signal each belongs to (src/kpis.py KINDS)
RULE_KINDS = {"dollar_decline": "dollars", "dollar_shock": "dollars", "weight_decline": "weight",
              "weight_shock": "weight", "price_jump": "price", "share_drop": "share", "surge": "surge"}


class NotReady(Exception):
    pass


def load(path: Path | None = None) -> dict:
    path = path or DATA_FILE
    if not path.exists():
        raise NotReady("No report yet: run `python src/report.py` first.")
    return json.loads(path.read_text())


def about(data: dict) -> dict:
    """Where the numbers come from; attached to every answer."""
    f = data.get("freshness", {})
    return {"data_month": data["month"], "report_built": data.get("generated") or f.get("report"),
            "census_released": f.get("released"), "pulled": f.get("pulled"),
            "source": "U.S. Census Bureau international trade (imports), via this project's monthly report",
            "note": "Figures are exactly what the published report shows.",
            "not_refreshed": data.get("not_refreshed", [])}


def _guarded(fn):
    """Log every call, and turn a missing report into a plain message instead of an error."""
    def wrapper(*args, **kwargs):
        LOG.info("tool call: %s %s", fn.__name__, [a for a in args if not isinstance(a, Path)])
        try:
            return fn(*args, **kwargs)
        except NotReady as e:
            return {"error": str(e)}
    wrapper.__name__, wrapper.__doc__ = fn.__name__, fn.__doc__
    return wrapper


def _cards(data: dict) -> list[dict]:
    """Shown warnings plus verified (hidden) ones."""
    return ([{**w, "verified": False} for w in data.get("warnings", [])]
            + [{**w, "verified": True} for w in data.get("verified_hidden", [])])


def _find(data: dict, product: str, country: str) -> tuple[dict | None, list[str]]:
    """One card by product (HS6 code, short or full name; any part, any case) and country."""
    p, c = product.strip().lower(), country.strip().lower()
    hits = [w for w in _cards(data)
            if (p == w["hs6"] or p in w["product"].lower() or p in w.get("product_full", "").lower())
            and (c in w["country"].lower() or c in w.get("country_raw", "").lower())]
    if len(hits) == 1:
        return hits[0], []
    pool = hits or _cards(data)
    return None, sorted({f"{w['product']} / {w['country']}" for w in pool})


# ---------- The six tools ----------

@_guarded
def latest_warnings(path: Path | None = None) -> dict:
    """This month's supply warnings: one line per card, biggest share first."""
    data = load(path)
    cards = [{"product": w["product"], "hs6": w["hs6"], "country": w["country"],
              "share_pct": w["share"], "risk_tier": w["tier"], "months_in_a_row": w["months"],
              "new": w["new"], "kinds_agreeing": w["kinds"], "story": w["story"], "sentence": w["sentence"]}
             for w in data.get("warnings", [])]
    return {"about": about(data), "headline": data["headline"], "warnings": cards,
            "cleared_since_last_month": data.get("cleared", []),
            "verified_and_hidden": len(data.get("verified_hidden", []))}


@_guarded
def warning_detail(product: str, country: str, path: Path | None = None) -> dict:
    """One warning card in full: why it fired (evidence), its streak, notes and suggested steps."""
    data = load(path)
    w, options = _find(data, product, country)
    if w is None:
        return {"about": about(data), "error": f"No single warning matches '{product}' / '{country}'.",
                "warnings_this_month": options}
    return {"about": about(data), "product": w["product"], "hs6": w["hs6"], "country": w["country"],
            "share_pct": w["share"], "risk_tier": w["tier"], "months_in_a_row": w["months"],
            "new": w["new"], "kinds_agreeing": w["kinds"], "n_kinds": w["n_kinds"], "story": w["story"],
            "sentence": w["sentence"], "steps": w["steps"], "notes": w["notes"],
            "evidence": [dict(zip(["signal", "this_month", "usual", "change"], e)) for e in w["evidence"]],
            "verified": w["verified"], "verification": w.get("check")}


@_guarded
def series(product: str, country: str, path: Path | None = None) -> dict:
    """24 months of dollars, kilos, price per kilo and share for one warned product x country
    (the same numbers as the card's chart)."""
    data = load(path)
    w, options = _find(data, product, country)
    if w is None:
        return {"about": about(data),
                "error": f"No single warning matches '{product}' / '{country}'. Only products and "
                         "countries in this month's report are available.",
                "warnings_this_month": options}
    ch = w["chart"]
    at = lambda key, i: None if ch.get(key) is None else ch[key][i]
    rows = [{"month": m, "dollars": at("value", i), "kilos": at("weight", i),
             "dollars_per_kilo": at("price", i), "share_pct": at("share", i)}
            for i, m in enumerate(ch["months"])]
    return {"about": about(data), "product": w["product"], "country": w["country"], "months": rows,
            "kilos_note": None if ch.get("weight_ok") else
            "Kilos and price are left out: air and vessel carry under 80% of this trade's value, "
            "so the weight figures would be misleading."}


@_guarded
def explain_rule(name: str = "early_warnings") -> dict:
    """What a KPI or warning rule means, in the project's own wording (kpis/kpis.yaml).
    Names: a KPI (e.g. early_warnings, chokepoint_risk, import_concentration) or one of the
    seven warning rules (e.g. dollar_shock, surge)."""
    cfg = yaml.safe_load(KPI_FILE.read_text())
    key = name.strip().lower().replace(" ", "_")
    s = cfg["settings"]
    if key in RULE_KINDS:
        return {"rule": key, "kind": RULE_KINDS[key],
                "definition": cfg["kpis"]["early_warnings"]["definition"].strip(),
                "how_rules_combine": f"A warning needs {s['warning_kinds_needed']} of 5 kinds agreeing, "
                                     f"this month or the {s['warning_lookback_months']} before. "
                                     f"Two rules of the same kind count once.",
                "settings": {k: s[k] for k in ("warning_threshold_pct", "warning_kinds_needed",
                                               "warning_lookback_months", "decline_months",
                                               "min_weight_coverage_pct", "min_share_pct")},
                "chosen_by": "the backtest (docs/backtest.md; decision log, Dec 30, 2026)"}
    if key in cfg["kpis"]:
        k = cfg["kpis"][key]
        return {"kpi": key, "definition": k["definition"].strip(), "unit": k.get("unit"),
                "caveats": cfg.get("caveats", [])}
    return {"error": f"Unknown name '{name}'.", "kpis": sorted(cfg["kpis"]), "warning_rules": sorted(RULE_KINDS)}


@_guarded
def revisions(path: Path | None = None) -> dict:
    """What the latest data pull changed in months we had already published."""
    data = load(path)
    return {"about": about(data), "summary": data.get("revision_line", ""), "by_source": data.get("revisions", [])}


@_guarded
def search_decisions(word: str) -> dict:
    """Decision-log entries mentioning a word (e.g. 'neon', 'threshold', 'SEC'): why things are
    the way they are, with dates."""
    text = DECISION_LOG.read_text()
    entries = ["## " + e for e in text.split("\n## ")[1:]]
    hits = [e for e in entries if word.strip().lower() in e.lower()]
    shown = [{"title": e.splitlines()[0][3:], "text": e[:MAX_ENTRY_CHARS]
              + ("..." if len(e) > MAX_ENTRY_CHARS else "")} for e in hits[-MAX_DECISIONS:][::-1]]
    return {"matches": len(hits), "shown": len(shown), "newest_first": shown,
            "full_log": "docs/decision_log.md"}


TOOLS = [latest_warnings, warning_detail, series, explain_rule, revisions, search_decisions]


def build_server():
    """The MCP server with the six tools. Wrappers hide the tests-only `path` argument."""
    from mcp.server.mcpserver import MCPServer      # mcp 2.x (requirements.txt)
    from mcp.types import ToolAnnotations
    server = MCPServer("semi-supply-monitor", instructions=(
        "Answers questions about the Semiconductor Supply Risk Monitor's latest monthly report. "
        "Numbers are exactly what the published report shows; cite the data month from 'about'. "
        "If a question needs project numbers these tools don't return, say so plainly and name "
        "what the tools do cover; never estimate or fill in project figures from memory."))
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

    def _latest_warnings() -> dict:
        return latest_warnings()

    def _warning_detail(product: str, country: str) -> dict:
        return warning_detail(product, country)

    def _series(product: str, country: str) -> dict:
        return series(product, country)

    def _explain_rule(name: str = "early_warnings") -> dict:
        return explain_rule(name)

    def _revisions() -> dict:
        return revisions()

    def _search_decisions(word: str) -> dict:
        return search_decisions(word)

    for fn, tool in zip([_latest_warnings, _warning_detail, _series, _explain_rule, _revisions,
                         _search_decisions], TOOLS):
        server.tool(name=tool.__name__, description=" ".join(tool.__doc__.split()),
                    annotations=read_only)(fn)
    return server


def main() -> None:
    # Logs go to stderr: Claude Desktop keeps them in its MCP log (the server writes no files).
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(message)s")
    build_server().run()


if __name__ == "__main__":
    main()
