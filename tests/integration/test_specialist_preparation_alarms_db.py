"""Устойчивые записи и чтение той же очереди суперадминистратора."""
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import preparation_alarms, preparation_observation, routes, support_preparation
from tests.integration.test_specialist_pilot_release_db import release_db, seed_baseline  # noqa: F401


pytestmark = pytest.mark.integration
SUPPORT = "/users/admin/support/preparation"


def test_alarms_keep_reference_and_count_through_preparation_and_start(release_db, monkeypatch):
    with release_db() as connection:
        admin, participant, organization, _, cycle = seed_baseline(connection)
        assignment = connection.execute("""
            INSERT INTO organization_assessment_assignments
                (organization_id, recipient_user_id, assignment_ref, created_by_user_id, operation_id, request_fingerprint)
            VALUES (%s, %s, 'specialist-alarm-fixture', %s, 'assign-alarm-fixture', 'synthetic') RETURNING id
        """, (organization, participant, admin)).fetchone()["id"]
        connection.execute("UPDATE m5_cycles SET assignment_id=%s, started_at=NULL WHERE cycle_id=%s",
                           (assignment, cycle))
        request = {"assignment_id": assignment, "organization_id": organization,
                   "specialist_preparation_policy_ref": {"version": "synthetic"}}
        connection.execute("""
            INSERT INTO product_cycle_preparation_operations
                (operation_id, user_id, request_json, request_checksum, status)
            VALUES ('first-alarm', %s, %s::jsonb, 'synthetic', 'running')
        """, (participant, json.dumps(request)))
        decision = uuid4()
        common = dict(cycle_id=cycle, operation_id="first-alarm", questionnaire_revision_id=71,
                      versions={"rules": {"version": "synthetic", "checksum": "fixture-checksum"}})
        deficit = dict(case_id="CASE.SPEC.02", case_version="synthetic", decision_id=decision)
        coverage = {
            "alarm_required": True, "available_target_count": 30, "minimum_target_count": 39,
            "minimum_target_count_met": False, "required_target_count": 39,
            "available_required_target_count": 30, "missing_required_target_ids": ["K4.I17"],
            "required_target_ids_met": False,
            "excluded_cases": [{"case_id": "CASE.SPEC.09", "reason_code": "case_profile_data_insufficient",
                                "status": "excluded", "raw_profile": "PRIVATE-ANSWER"}],
        }
        gap = {"key": "horizon", "label": "Горизонт расчёта стоимости", "material_id": "M01",
               "reason": "Горизонт расчёта стоимости не задан", "supplement": "Сравнить затраты за 9 месяцев",
               "source": {"kind": "situation_condition", "label": "Условие ситуации", "raw_text": "PRIVATE-ANSWER"},
               "basis": {"stage": "18/work_task", "receipt": "task-fixture", "quote": "PRIVATE-ANSWER"},
               "applied": False}
        route_ref = preparation_alarms.record_route(connection, coverage=coverage, **common)
        deficit_ref = preparation_alarms.record_deficit(connection, gaps=[gap], **common, **deficit)

    app = FastAPI()
    app.include_router(routes.router)
    monkeypatch.setattr(routes, "get_connection", release_db)
    monkeypatch.setattr(routes.web_session_service, "get_user_by_token", {
        "support": SimpleNamespace(id=admin, email=routes.ADMIN_EMAIL),
        "participant": SimpleNamespace(id=participant, email="participant@example.test"),
    }.get)
    with TestClient(app) as client:
        assert client.get(SUPPORT).status_code == 401
        client.cookies.set(routes.SESSION_COOKIE_NAME, "participant")
        assert client.get(SUPPORT).status_code == 403
        assert client.get(f"{SUPPORT}/{deficit_ref}").status_code == 403
        client.cookies.set(routes.SESSION_COOKIE_NAME, "support")
        items = client.get(SUPPORT).json()["items"]
        assert {item["reference"] for item in items} == {route_ref, deficit_ref}
        assert {item["status"] for item in items} == {"alarm"}
        assert {item["outcome"] for item in items} == {"pending"}
        assert client.get(SUPPORT, params={"organization_id": organization + 1}).json()["items"] == []
        assert client.get(SUPPORT, params={"organization_id": organization}).json()["items"] == items
        pending = client.get(f"{SUPPORT}/{deficit_ref}")
        assert pending.headers["Cache-Control"] == "no-store"
        assert pending.json()["route_alarm_reference"] == route_ref
        assert pending.json()["gaps"][0]["applied"] is False
        assert "PRIVATE-ANSWER" not in pending.text

        situation = str(uuid4())
        with release_db() as connection:
            accepted = {**gap, "supplement": "Сравнить затраты за 12 месяцев", "applied": True}
            assert preparation_alarms.record_deficit(connection, gaps=[accepted], outcome="completed",
                                                     situation_id=situation, position=1, **common, **deficit) == deficit_ref
            assert preparation_alarms.record_deficit(connection, gaps=[gap], **common, **deficit) == deficit_ref
            assert preparation_alarms.record_route(connection, coverage=coverage, **common) == route_ref
            connection.execute("UPDATE product_cycle_preparation_operations SET status='completed', completed_at=NOW()")
            connection.execute("UPDATE m5_cycles SET started_at=NOW() WHERE cycle_id=%s", (cycle,))

        saved = client.get(f"{SUPPORT}/{deficit_ref}").json()
        assert saved["outcome"] == "completed" and saved["operation_status"] == "completed"
        assert saved["situation_id"] == situation and saved["position"] == 1
        assert saved["gaps"][0]["supplement"] == "Сравнить затраты за 12 месяцев"
        assert saved["gaps"][0]["applied"] is True
        route = client.get(f"{SUPPORT}/{route_ref}").json()
        assert route["outcome"] == "started"
        assert route["coverage"]["missing_required_target_ids"] == ["K4.I17"]
        assert len(client.get(SUPPORT).json()["items"]) == 2

        with release_db() as connection:
            failed_operation = "next-alarm"
            connection.execute("""
                INSERT INTO product_cycle_preparation_operations
                    (operation_id, user_id, request_json, request_checksum, status, error_message)
                VALUES (%s, %s, %s::jsonb, 'synthetic', 'failed', 'provider failure')
            """, (failed_operation, participant, json.dumps({"kind": "next", "cycle_id": cycle})))
            late_ref = preparation_alarms.record_deficit(connection, gaps=[gap], case_id="CASE.SPEC.02",
                case_version="synthetic", position=2, decision_id=uuid4(),
                **{**common, "operation_id": failed_operation})
        assert late_ref != deficit_ref
        assert client.get(f"{SUPPORT}/{late_ref}").json()["outcome"] == "failed"
        assert client.get(f"{SUPPORT}/{late_ref}").json()["gaps"][0]["applied"] is False
        assert len(client.get(SUPPORT).json()["items"]) == 4
        monkeypatch.setattr(support_preparation, "_PAGE_SIZE", 2)
        first = client.get(SUPPORT).json()
        second = client.get(SUPPORT, params={"before": first["next_before"]}).json()
        assert len({row["reference"] for row in first["items"] + second["items"]}) == 4
        assert second["next_before"] is None
        assert client.get(f"{SUPPORT}/{preparation_observation.reference('cycle', failed_operation)}").json()[
            "operation_status"] == "failed"

        with release_db() as connection:
            connection.execute("""
                INSERT INTO product_cycle_preparation_operations
                    (operation_id, user_id, request_json, request_checksum, status, result_json, error_message)
                VALUES ('first-technical-failure', %s, %s::jsonb, 'synthetic', 'failed',
                        '{"stage":"18/work_task","private":"PRIVATE-ANSWER"}', 'provider failure')
            """, (participant, json.dumps(request)))
        first_failure_ref = preparation_observation.reference("cycle", "first-technical-failure")
        first_failure = client.get(f"{SUPPORT}/{first_failure_ref}")
        assert first_failure.json()["preparation_kind"] == "assessment"
        assert first_failure.json()["stage_label"] == "18/work_task · Выбор рабочей задачи"
        assert first_failure.json()["assignment_id"] == assignment
        assert "PRIVATE-ANSWER" not in first_failure.text

        with release_db() as connection:
            preparation_alarms.record_deficit(connection, gaps=[], outcome="completed", **common, **deficit)
            preparation_alarms.record_deficit(connection, gaps=[gap], **common, **deficit)
            stored = connection.execute("""
                SELECT status, scope_json FROM preparation_observations
                WHERE source = 'alarm' AND scope_json->>'decision_id' = %s
            """, (str(decision),)).fetchone()
            assert stored["status"] == "resolved"
            assert stored["scope_json"]["gaps"][0]["supplement"] == accepted["supplement"]
            assert stored["scope_json"]["situation_id"] == situation
        monkeypatch.setattr(support_preparation, "_PAGE_SIZE", 50)
        assert client.get(f"{SUPPORT}/{deficit_ref}").status_code == 404
        assert deficit_ref not in {item["reference"] for item in client.get(SUPPORT).json()["items"]}
