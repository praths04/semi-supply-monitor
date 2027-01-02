"""
Record a verification from a GitHub issue (the "Verify a warning" form), so planners don't
have to edit reports/verified.yaml by hand.

Run by .github/workflows/verify.yml when someone opens an issue with the form. It:
  - accepts the check only from the repository's owner, members or collaborators (so a
    stranger can't hide a warning),
  - reads the form's fields safely (the issue text is never run as a command),
  - adds one entry to reports/verified.yaml, with the person's GitHub login and the date,
  - writes a short reply for the issue.

Usage (by the workflow):
    python src/verify_from_issue.py <event.json>     GitHub's description of the issue event
Exit codes: 0 recorded, 3 not accepted (the reply explains why).
"""

import json
import os
import re
import sys
from pathlib import Path

from config import PROJECT_ROOT

VERIFIED = PROJECT_ROOT / "reports" / "verified.yaml"
TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
FIELDS = {"Product code": "product", "Country": "country", "Report month": "data_month",
          "Kinds of signal agreeing": "kinds", "What you checked or found": "note"}


def parse_form(body: str) -> dict:
    """The fields of a GitHub issue form: "### Label" headings, each followed by its answer."""
    out = {}
    for block in re.split(r"^### ", body or "", flags=re.M)[1:]:
        label, _, value = block.partition("\n")
        value = value.strip()
        key = FIELDS.get(label.strip())
        if key:
            out[key] = "" if value == "_No response_" else value
    return out


def problems(fields: dict) -> list[str]:
    out = []
    if not re.fullmatch(r"\d{6}", fields.get("product", "")):
        out.append("Product code must be the 6-digit code from the report, e.g. 854231.")
    if not re.fullmatch(r"[A-Z][A-Z ,.'()-]{1,60}", fields.get("country", "")):
        out.append("Country must be written as in the report's entry, in capitals, e.g. MALAYSIA.")
    if not re.fullmatch(r"\d{4}-\d{2}", fields.get("data_month", "")):
        out.append("Report month must look like 2026-10.")
    if not re.fullmatch(r"[1-5]", fields.get("kinds", "")):
        out.append("Kinds of signal agreeing must be a number from 1 to 5 (shown on the card).")
    if not fields.get("note", "").strip():
        out.append("Please say what you checked or found.")
    return out


def entry_text(fields: dict, login: str, date: str) -> str:
    """One YAML list entry. Strings are written with json.dumps, which is valid YAML and keeps
    quotes or colons in the note from breaking the file."""
    q = json.dumps
    note = " ".join(fields["note"].split())[:500]
    return (f"- product: {q(fields['product'])}\n  country: {q(fields['country'])}\n"
            f"  data_month: {q(fields['data_month'])}\n  kinds: {int(fields['kinds'])}\n"
            f"  verified_by: {q(login)}\n  verified_on: {q(date)}\n  note: {q(note)}\n")


def add_entry(text: str, entry: str) -> str:
    """Add the entry under `verified:`, keeping the file's comments."""
    if re.search(r"^verified:\s*\[\]\s*$", text, flags=re.M):
        return re.sub(r"^verified:\s*\[\]\s*$", "verified:\n" + entry.rstrip("\n"), text, flags=re.M) + (
            "" if text.endswith("\n") else "\n")
    if not re.search(r"^verified:\s*$", text, flags=re.M):
        return text.rstrip("\n") + "\n\nverified:\n" + entry
    return text.rstrip("\n") + "\n" + entry


def handle(event: dict, verified_path: Path = VERIFIED) -> tuple[bool, str]:
    issue = event.get("issue", {})
    login = issue.get("user", {}).get("login", "")
    if issue.get("author_association") not in TRUSTED:
        return False, (f"Thanks, @{login}. Only the repository's owner and collaborators can verify "
                       "warnings, so this check was not recorded.")
    fields = parse_form(issue.get("body", ""))
    issues = problems(fields)
    if issues:
        return False, "This check was not recorded:\n\n" + "\n".join(f"- {p}" for p in issues) + (
            "\n\nEdit the issue to fix it, or open a new one from the report's Verified button.")
    date = (issue.get("created_at") or "")[:10]
    verified_path.write_text(add_entry(verified_path.read_text(), entry_text(fields, login, date)))
    return True, (f"Recorded in `reports/verified.yaml`: {fields['country']} · product {fields['product']} "
                  f"({fields['data_month']}), verified by @{login} on {date}. The report is being rebuilt; "
                  "the warning moves to the Verified tab in a few minutes, and comes back if it gets worse.")


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    ok, reply = handle(json.loads(Path(sys.argv[1]).read_text()))
    out = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "verify_reply.md"
    out.write_text(reply)
    print(reply)
    return 0 if ok else 3


if __name__ == "__main__":
    sys.exit(main())
