"""Recovery and ordering of committed PM-03 receipts in the support queue."""
from concurrent.futures import ThreadPoolExecutor
import json
from uuid import uuid4

import pytest

from Api import preparation_alarms, support_preparation
from tests.integration.test_specialist_pilot_release_db import release_db, seed_baseline  # noqa: F401


@pytest.mark.integration
def test_context_alarm_replay_and_selection_order(release_db, monkeypatch):
    with release_db() as connection:
        admin, participant, organization, _, cycle = seed_baseline(connection)
        assignment = connection.execute("""
            INSERT INTO organization_assessment_assignments
                (organization_id, recipient_user_id, assignment_ref, created_by_user_id, operation_id, request_fingerprint)
            VALUES (%s, %s, 'context-case', %s, 'context-case-assignment', 'synthetic') RETURNING id
        """, (organization, participant, admin)).fetchone()["id"]
        connection.execute("UPDATE m5_cycles SET assignment_id=%s WHERE cycle_id=%s", (assignment, cycle))
        operation = connection.execute("""
            INSERT INTO product_cycle_preparation_operations
                (operation_id, user_id, request_json, request_checksum, status)
            VALUES ('context-check', %s, '{}', 'synthetic', 'completed') RETURNING id
        """, (participant,)).fetchone()["id"]
        observation_id = connection.execute("""
            INSERT INTO preparation_observations (source, operation_id, attempt_token, kind, stage)
            VALUES ('cycle', 'context-check', 'synthetic', 'assessment', 'checking') RETURNING id
        """).fetchone()["id"]
        # The context outbox lives in the receipt, including on historical schemas.
        connection.execute("ALTER TABLE product_cycle_preparation_operations DROP COLUMN specialist_alarm_events_json")

    def commit_events(connection, *events):
        connection.execute("""
            UPDATE preparation_observations SET scope_json=jsonb_build_object('context_case_events', %s::jsonb)
            WHERE id=%s
        """, (json.dumps(events, ensure_ascii=False), observation_id))

    scope = {
        "cycle_id": str(cycle), "operation_id": "context-check", "questionnaire_revision_id": 42,
        "case_id": "case-fixture", "case_version": "v1", "decision_id": str(uuid4()),
        "versions": {"battery": {"version": "fixture"}, "rules": {"version": "v1"}},
        "at": "2026-12-05T08:30:00+00:00",
    }
    finding = {"key": "mandate", "kind": "contradiction", "premise": "Право согласовать реестр"}
    other = {"key": "resource", "kind": "insufficient_context", "premise": "Доступ к реестру"}
    receipt = {"stage": "materials", "candidate_checksum": "initial", "findings": [finding, other]}

    def event(sequence, **values):
        return {**scope, "order": [operation, 1, sequence], **values}

    restored = str(uuid4())
    repaired = str(uuid4())
    initial_event = event(2, receipt=receipt)
    correction = event(3, selected={"checksum": "repaired", "verified": True, "cause_keys": ["resource"]},
                       situation_id=repaired)

    # Deliver the selection even when the earlier finding was delayed.
    with release_db() as connection:
        commit_events(connection, correction)
        preparation_alarms.reconcile(connection)
        commit_events(connection, initial_event)
    record = preparation_alarms.record_context
    with monkeypatch.context() as patch:
        def failing(connection, **facts):
            record(connection, **facts)
            connection.execute("SELECT 1 / 0")
        patch.setattr(preparation_alarms, "record_context", failing)
        with release_db() as connection:
            assert support_preparation.list_failures(connection)["items"] == []
            assert connection.execute("""
                SELECT scope_json->'context_case_events' AS events FROM preparation_observations WHERE id=%s
            """, (observation_id,)).fetchone()["events"] == [initial_event]

    def read_active(_):
        with release_db() as connection:
            return support_preparation.list_failures(connection)["items"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(read_active, range(2)))
    assert first == second and len(first) == 1
    assert first[0]["summary"] == other["premise"]

    with release_db() as connection:
        archived, = support_preparation.list_failures(connection, history=True)["items"]
        detail = support_preparation.read(connection, archived["reference"])
        assert detail["outcome"] == "corrected" and detail["situation_id"] == repaired
        assert [row["order"][-1] for row in detail["history"]] == [2, 3]
        returned = event(4, selected={"checksum": "initial", "verified": True, "cause_keys": ["mandate", "resource"]},
                         situation_id=restored)
        commit_events(connection, returned, initial_event, correction, returned)
        active = support_preparation.list_failures(connection)["items"]
        assert len(active) == 2 and archived["reference"] in {row["reference"] for row in active}
        detail = support_preparation.read(connection, archived["reference"])
        assert detail["outcome"] == "completed" and detail["situation_id"] == restored
        assert [row["order"][-1] for row in detail["history"]] == [2, 3, 4]
        assert support_preparation.list_failures(connection, history=True)["items"] == []
