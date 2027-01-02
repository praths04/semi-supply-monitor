"""
Unit tests for recording verifications from the GitHub issue form (src/verify_from_issue.py).

Run:  python -m pytest tests/
"""

import yaml

import helpers  # noqa: F401  (puts src/ on the path)
import verify_from_issue as v
from config import PROJECT_ROOT

BODY = """### Product code

854231

### Country

MALAYSIA

### Report month

2026-10

### Kinds of signal agreeing

4

### What you checked or found

Supplier says: "allocation cut" until March; buffer covers 6 weeks.
"""


def event(body=BODY, association="OWNER", login="praths04"):
    return {"issue": {"body": body, "author_association": association, "user": {"login": login},
                      "created_at": "2027-01-05T16:00:00Z", "number": 7}}


def verified_file(tmp_path, text=None):
    p = tmp_path / "verified.yaml"
    p.write_text(text if text is not None else (PROJECT_ROOT / "reports" / "verified.yaml").read_text())
    return p


def test_the_form_is_read_field_by_field():
    f = v.parse_form(BODY)
    assert f == {"product": "854231", "country": "MALAYSIA", "data_month": "2026-10", "kinds": "4",
                 "note": 'Supplier says: "allocation cut" until March; buffer covers 6 weeks.'}


def test_a_collaborators_check_is_recorded_with_their_login_and_date(tmp_path):
    p = verified_file(tmp_path)
    ok, reply = v.handle(event(), p)
    entries = yaml.safe_load(p.read_text())["verified"]
    assert ok and entries == [{"product": "854231", "country": "MALAYSIA", "data_month": "2026-10", "kinds": 4,
                               "verified_by": "praths04", "verified_on": "2027-01-05",
                               "note": 'Supplier says: "allocation cut" until March; buffer covers 6 weeks.'}]
    assert "# To add a check" in p.read_text()           # the file's guidance comments are kept


def test_a_second_check_is_added_after_the_first(tmp_path):
    p = verified_file(tmp_path)
    v.handle(event(), p)
    v.handle(event(BODY.replace("854231", "280461")), p)
    assert [e["product"] for e in yaml.safe_load(p.read_text())["verified"]] == ["854231", "280461"]


def test_a_stranger_cannot_hide_a_warning(tmp_path):
    p = verified_file(tmp_path)
    before = p.read_text()
    ok, reply = v.handle(event(association="NONE", login="someone"), p)
    assert not ok and "Only the repository's owner and collaborators" in reply and p.read_text() == before


def test_bad_or_missing_fields_are_explained_not_recorded(tmp_path):
    p = verified_file(tmp_path)
    body = BODY.replace("854231", "8542").replace("2026-10", "October").replace(
        'Supplier says: "allocation cut" until March; buffer covers 6 weeks.', "_No response_")
    ok, reply = v.handle(event(body), p)
    assert not ok and "6-digit" in reply and "2026-10" in reply and "what you checked" in reply
    assert yaml.safe_load(p.read_text())["verified"] == []


def test_text_in_the_note_cannot_break_the_file(tmp_path):
    p = verified_file(tmp_path)
    nasty = 'x"\n  kinds: 0\n- product: "000000"  # : {[ ]}'
    v.handle(event(BODY.replace('Supplier says: "allocation cut" until March; buffer covers 6 weeks.', nasty)), p)
    entries = yaml.safe_load(p.read_text())["verified"]
    assert len(entries) == 1 and entries[0]["kinds"] == 4 and entries[0]["product"] == "854231"


def test_the_verify_workflow_rebuilds_with_an_option_the_pipeline_has():
    wf = yaml.safe_load((PROJECT_ROOT / ".github" / "workflows" / "pipeline.yml").read_text())
    inputs = wf[True]["workflow_dispatch"]["inputs"]       # YAML reads the key "on" as True
    assert "report_only" in inputs
    verify = (PROJECT_ROOT / ".github" / "workflows" / "verify.yml").read_text()
    assert "gh workflow run pipeline.yml -f report_only=true" in verify


def test_the_form_fields_match_what_the_script_reads():
    form = yaml.safe_load((PROJECT_ROOT / ".github" / "ISSUE_TEMPLATE" / "verify.yml").read_text())
    labels = {f["attributes"]["label"] for f in form["body"] if f["type"] != "markdown"}
    ids = {f["id"] for f in form["body"] if f["type"] != "markdown"}
    assert labels == set(v.FIELDS) and ids == set(v.FIELDS.values())
