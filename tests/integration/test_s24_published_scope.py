"""A nonassignable publication can still be visible in the platform checks."""
import json

import pytest

from Api import assessment_program_retirement as service, platform_checks
from Api.assessment import one_reply
from scripts.release_specialist_test import publish_test_one_reply
from tests.integration.test_assessment_program_assignment_http_db import (
    assignment_context, assessment_programs, release_db, pytestmark,
    publish_test_release, load_test_release,
)
from tests.integration.test_s3_students import publish_earlier_student


@pytest.mark.parametrize("assignment_context", ["educational"], indirect=True)
def test_nonassignable_published_specialist_requires_an_explicit_decision(
    release_db, assignment_context, monkeypatch,
):
    ctx = assignment_context

    def simulated_test(connection):
        assert connection.info.dbname.startswith("specialist_release_pytest_")
        assert connection.info.server_version // 10000 == 16 and connection.info.port != 55432
        return "shared_test"

    with release_db() as c:
        publish_test_release(c, load_test_release(), publisher=ctx.publisher, principal="synthetic-test")
    monkeypatch.setattr(one_reply, "admission", lambda: "shared_test")
    monkeypatch.setattr(one_reply, "require_environment", simulated_test)
    with release_db() as c:
        publish_test_one_reply(c, publisher=ctx.publisher, principal="synthetic-test")
        rows, _ = service._inventory(c)
        actions = {("specialist_pilot", "2.3-edu"): "keep_specialist_edu",
                   ("specialist_pilot", "2.4.1"): "keep_specialist",
                   ("student_pilot", "1.0"): "keep_student",
                   ("specialist_pilot", "2.3"): "retire_pre_24_specialist"}
        scope = [{**service._identity(r), "action": actions[r["code"], r["version"]], "basis": "Synthetic test"}
                 for r in rows.values() if (r["code"], r["version"]) in actions]
        approved = {i["action"]: service._approved_identity(rows[i["id"]])
                    for i in scope if i["action"].startswith("keep_")}
        omitted, = [r for r in rows.values() if r["code"] == "specialist_pilot" and r["version"] == "1.2"]
        assert omitted["status"] == "published" and not assessment_programs.assignable(omitted)
        assert omitted["id"] not in {r["id"] for r in assessment_programs.list_assignable(c)}
        assert omitted["id"] in {
            r["id"] for r in platform_checks.program_choices(None, assessment_programs.list_published(c))
        }
        review = service.preview(c, scope=scope, approved=approved)
        assert review["blockers"] == [{"id": omitted["id"], "reason": "UNCLASSIFIED_LEGACY_PUBLICATION"}]
        with pytest.raises(ValueError, match="PROGRAM_RETIREMENT_BLOCKED"):
            service.apply(c, reviewed={**review, "blockers": []}, approved=approved, actor_user_id=ctx.publisher)
        assert service._inventory(c)[0][omitted["id"]]["status"] == "published"
        scope.append({**service._identity(omitted), "action": "retire_pre_24_specialist", "basis": "Approved example"})
        review = service.preview(c, scope=scope, approved=approved)
        assert not review["blockers"] and not review["deferred"]
        reviewed = json.loads(json.dumps(review))
        student = rows[approved["keep_student"]["id"]]

    with release_db() as c:
        role_id, = approved["keep_student"]["role_version_ids"]
        late = publish_earlier_student(c, student, role_id=role_id, publisher=ctx.publisher)
        assert assessment_programs.assignable(late)
    with release_db() as c:
        statuses = "SELECT id,status FROM assessment_program_definitions ORDER BY id"
        audit = "SELECT count(*) AS total FROM assessment_definition_audit_log"
        before_statuses = c.execute(statuses).fetchall()
        before_audit = c.execute(audit).fetchone()
        with pytest.raises(ValueError, match="PROGRAM_RETIREMENT_BLOCKED"):
            service.apply(c, reviewed=reviewed, approved=approved, actor_user_id=ctx.publisher)
        assert c.execute(statuses).fetchall() == before_statuses
        assert c.execute(audit).fetchone() == before_audit
        assert service.preview(c, scope=scope, approved=approved)["blockers"] == [
            {"id": late["id"], "reason": "UNCLASSIFIED_ASSIGNABLE_PROGRAM"},
        ]
        scope.append({**service._identity(late), "action": "retire_older_student", "basis": "Approved example"})
        review = service.preview(c, scope=scope, approved=approved)
        assert not review["blockers"] and not review["deferred"]
        reviewed = json.loads(json.dumps(review))
    with release_db() as c:
        result = service.apply(c, reviewed=reviewed, approved=approved, actor_user_id=ctx.publisher)
        assert set(result["changed"]) == {i["id"] for i in scope if i["action"].startswith("retire_")}
    with release_db() as c:
        assert not service.apply(c, reviewed=reviewed, approved=approved, actor_user_id=ctx.publisher)["changed"]
        options = assessment_programs.list_assignable(c)
        checks = platform_checks.program_choices(None, assessment_programs.list_published(c))
        published = c.execute(
            "SELECT id, code, version FROM assessment_program_definitions WHERE status='published'").fetchall()
        expected = {(entry["id"], entry["code"], entry["version"]) for entry in approved.values()}
        assert {(code, version) for _, code, version in expected} == {
            ("student_pilot", "1.0"), ("specialist_pilot", "2.3-edu"), ("specialist_pilot", "2.4.1"),
        }
        for listing in (options, checks, published):
            assert {(r["id"], r["code"], r["version"]) for r in listing} == expected
