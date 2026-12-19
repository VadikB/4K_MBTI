"""OR-03.8. Проигрывание выведенных операций на синтетической v2, без переноса и очистки."""
from hashlib import sha256

from psycopg import sql
import pytest

from Api import assessment_assignment_cancellation as cancel, assessment_assignment_operations as commands
from Api import retired_assessment_operations as ledger
from tests.one_reply_stand import install, issue, or_db, organization, user

pytestmark = pytest.mark.integration


def snapshot(c):
    result = {}
    for table in (
        "retired_assessment_operations", "organization_assessment_program_connections",
        "organization_assessment_assignments", "organization_assessment_source_bindings",
        "organization_assessment_assignment_operations", "organization_assessment_assignment_operation_results",
        "organization_assessment_assignment_audit", "organization_assessment_cancellation_operations",
        "assessments", "assessment_situations", "assessment_work", "assessment_problem_outbox",
        "telegram_assessment_subjects",
    ):
        query = sql.SQL("SELECT to_jsonb(t)::text AS row FROM {} t ORDER BY 1").format(sql.Identifier(table))
        result[table] = [sha256(row["row"].encode()).hexdigest() for row in c.execute(query)]
    return result


def test_six_retired_http_outcomes_leave_active_candidate_and_queues_unchanged(or_db, monkeypatch):
    with or_db() as c:
        program = install(c, or_db.publisher)
    with organization(or_db, monkeypatch, program, code="retired") as s:
        active = issue(s, program, s.participant, "active-assignment")
        pid = program["program_id"]
        with or_db() as c:
            second = user(c, s.organization, "unassigned")
            request = commands.command_request(assignment_ref="specialist-pilot", user_ids=[second],
                                               program_definition_id=pid)
            records = [
                ledger.Operation("connection", s.organization, 0, "old-link",
                                 sha256(f"{s.organization}:{pid}".encode()).hexdigest()),
                ledger.Operation("assignment", s.organization, s.administrator, "old-issue",
                                 commands.fingerprint(request)),
                ledger.Operation("cancellation", s.organization, s.administrator, "old-cancel",
                                 cancel._fingerprint(s.organization, active)),
            ]
            for record in records:
                ledger.record(c, record)
            before = snapshot(c)
            assert before["assessments"] and before["retired_assessment_operations"]

        def blocked(response, code):
            assert response.status_code == 409, (code, response.status_code)
            assert response.json()["detail"] == code
            with or_db() as c:
                assert snapshot(c) == before

        for changed in (False, True):
            blocked(s.platform.put(s.path + "/assessment-program", json={
                "operation_id": "old-link", "program_definition_id": pid + int(changed),
            }), "PROGRAM_CONNECTION_IDEMPOTENCY_CONFLICT" if changed else "PROGRAM_CONNECTION_OPERATION_RETIRED")
            blocked(s.admin.post(s.assign_path, json={
                "operation_id": "old-issue", "assignment_ref": "specialist-pilot",
                "user_ids": [s.participant if changed else second], "program_definition_id": pid,
            }), "ASSIGNMENT_OPERATION_SCOPE_MISMATCH" if changed else "ASSIGNMENT_OPERATION_RETIRED")
            blocked(s.admin.post(s.assign_path + f"/{active + int(changed)}/cancel", json={
                "operation_id": "old-cancel",
            }), "ASSIGNMENT_CANCEL_IDEMPOTENCY_CONFLICT" if changed else "ASSIGNMENT_CANCEL_OPERATION_RETIRED")
