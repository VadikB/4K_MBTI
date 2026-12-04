"""First and next Specialist preparations survive a failed support write."""
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import auth_service, m5_scenario_runtime, org_access, preparation_alarms, preparation_observation, routes
from Api import product_cycle_preparation_queue as preparation
from Api import web_session_service as sessions
from Api.llm import deepseek_gateway
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from tests.integration.test_m10_product_path_db import _resolve_interim_for_finish
from tests.integration.test_m5_battery_scenario_db import TurnGateway
from tests.integration.test_m5_spec02_v010_product_db import (
    candidate_program, confirm_profile, create_assignment, prepare_and_open, release_db,  # noqa: F401
)
from tests.integration.test_specialist_short_route_db import ShortRouteGateway
from tests.integration.test_task6_processing_status_db import payload


SUPPORT = "/users/admin/support/preparation"
SUPPLEMENT = "В учебном примере учтите расходы за полтора года."


class RecoveryGateway(ShortRouteGateway):
    def chat_with_trace(self, messages, **kwargs):
        response = super().chat_with_trace(messages, **kwargs)
        if ":generation:" in kwargs["routing_key"] and kwargs["routing_key"].startswith("next:"):
            result = json.loads(response.content)
            document = next(row for row in result["candidate_as"]["Материалы"] if row["MaterialID"] == "M01")
            document["Текст"] += " " + SUPPLEMENT
            result["supplements"] = [{
                "key": "educational_horizon",
                "label": "Период учёта расходов",
                "material_id": "M01",
                "quote": SUPPLEMENT,
                "source": {"kind": "training_condition"},
            }]
            response.content = json.dumps(result, ensure_ascii=False)
        return response


@pytest.mark.integration
def test_committed_first_and_next_recover_after_support_write_failure(release_db, candidate_program, monkeypatch):
    organization, admin = candidate_program
    with release_db() as connection:
        participant = connection.execute(
            "INSERT INTO users(email,full_name) VALUES('recovered-route@example.test','Синтетический участник') RETURNING id"
        ).fetchone()["id"]
        connection.execute("""
            INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
            VALUES(%s,%s,'member','admin_add')
        """, (organization, participant))
        publisher = connection.execute("SELECT id FROM users WHERE email=%s",
                                       (LOCAL_SUPERADMIN_EMAIL,)).fetchone()["id"]
    for module in (routes, preparation, sessions, auth_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    monkeypatch.setattr(org_access, "configured_superadmin_emails", lambda: {LOCAL_SUPERADMIN_EMAIL})
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    gateway = RecoveryGateway()
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)

    failed_operations = {}
    record_route, record_deficit = preparation_alarms.record_route, preparation_alarms.record_deficit

    def fail_once(connection, kind, event):
        if kind in failed_operations:
            return
        operation = event["operation_id"]
        row = connection.execute("""
            SELECT status FROM product_cycle_preparation_operations WHERE operation_id=%s
        """, (operation,)).fetchone()
        # Fail an actual statement in the delivery transaction after preparation has committed.
        assert row["status"] == "completed"
        failed_operations[kind] = operation
        connection.execute("SELECT 1 / 0")

    def route_write(connection, **event):
        fail_once(connection, "route", event)
        return record_route(connection, **event)

    def deficit_write(connection, **event):
        if event["outcome"] == "completed" and event["gaps"] and event["operation_id"].startswith("next:"):
            fail_once(connection, "deficit", event)
        return record_deficit(connection, **event)

    monkeypatch.setattr(preparation_alarms, "record_route", route_write)
    monkeypatch.setattr(preparation_alarms, "record_deficit", deficit_write)

    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as organizer, TestClient(app) as client, TestClient(app) as superadmin:
        for http, user in ((organizer, admin), (client, participant), (superadmin, publisher)):
            http.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(user))
        assignment = create_assignment(organizer, organization, participant)
        acquaintance = confirm_profile(client, participant, {
            "answer_1": "Переношу готовые итоги проверки заявок в журнал и сверяю комплектность.",
            "answer_2": "В итоговой карточке отмечаю, поступили ли все обязательные документы.",
            "answer_3": "Владелец процесса принимает решение и подтверждает его заказчику.",
        })
        cycle, runtime = prepare_and_open(client, acquaintance)
        first = runtime["current_situation"]["assessment_situation_id"]
        m7 = f"/users/assessment/m7/cycles/{cycle}"
        with release_db() as connection:
            assert connection.execute("""
                SELECT 1 FROM product_cycle_preparation_operations
                WHERE operation_id=%s AND specialist_alarm_events_json IS NOT NULL
            """, (failed_operations["route"],)).fetchone()
            assert connection.execute("SELECT 1 FROM preparation_observations WHERE source='alarm'").fetchone() is None

        def verify_support(kind, operation, position):
            listing = payload(superadmin.get(SUPPORT, params={"organization_id": organization}))["items"]
            reference = preparation_observation.reference("cycle", operation)
            matching, = [item for item in listing if item["kind"] == kind and item["assignment_id"] == assignment
                         and item["preparation_reference"] == reference]
            detail = payload(superadmin.get(f"{SUPPORT}/{matching['reference']}"))
            operation_detail = payload(superadmin.get(f"{SUPPORT}/{detail['preparation_reference']}"))
            assert operation_detail["state"] == "result_confirmed"
            assert operation_detail["operation_status"] == "completed"
            assert operation_detail["result_source"] == "m7_route_assignments"
            assert operation_detail["previous_position"] == position
            assert detail["cycle_id"] == cycle
            repeated = payload(superadmin.get(SUPPORT, params={"organization_id": organization}))["items"]
            assert {item["reference"] for item in repeated} == {item["reference"] for item in listing}
            assert len(repeated) == len(listing)
            with release_db() as connection:
                row = connection.execute("""
                    SELECT specialist_alarm_events_json FROM product_cycle_preparation_operations WHERE operation_id=%s
                """, (operation,)).fetchone()
            assert row["specialist_alarm_events_json"] is None
            return {"alarm": detail, "preparation": operation_detail, "count_after_repeat": len(repeated)}

        route = verify_support("route", failed_operations["route"], None)
        assert route["alarm"]["outcome"] == "started"
        assert route["alarm"]["coverage"]["available_required_target_count"] == 30

        with release_db() as connection:
            situation = connection.execute("SELECT execution_payload_json FROM m5_assessment_situations "
                                           "WHERE assessment_situation_id=%s", (first,)).fetchone()
        operations = situation["execution_payload_json"]["ai_operations"]
        submit = m5_scenario_runtime.submit_turn_detached
        turn = TurnGateway({}, control="FINAL")
        monkeypatch.setattr(m5_scenario_runtime, "submit_turn_detached", lambda **command: submit(
            **{**command, "semantic_adapter": DeepSeekSemanticAdapter(turn, operation=operations["semantic_decision"]),
               "character_adapter": DeepSeekCharacterAdapter(turn, operation=operations["character_response"])}))
        completed = payload(client.post(f"/users/assessment/m5/situations/{first}/turns", json={
            "request_id": "recovery-first-answer", "turn_id": str(uuid4()),
            "content": "Проверю актуальную карточку у владельца процесса. Сдаю запись как итог.",
        }))
        assert any(event["event_type"] == "scenario_completed" for event in completed["events"])
        with release_db() as connection:
            _resolve_interim_for_finish(connection, release_db, first, user_id=participant)
        payload(client.post(m7 + "/finish-situation", json={"idempotency_key": "recovery-first-finish"}))
        worker = preparation.product_cycle_preparation_queue
        job = worker._claim()
        assert job["operation_id"] == f"next:{first}"
        worker._process(job)
        pending = payload(client.get(f"/users/assessment/cycles/{cycle}/runtime"))
        presentation = pending["next_presentation"]
        assert presentation
        second = presentation["assessment_situation_id"]
        opened = payload(client.post(m7 + "/present-next", json=presentation), 201)["runtime"]
        assert opened["current_situation"]["assessment_situation_id"] == second
        assert SUPPLEMENT in json.dumps(opened["current_situation"]["participant_payload"], ensure_ascii=False)
        assert failed_operations["deficit"] == job["operation_id"]
        with release_db() as connection:
            assert connection.execute("""
                SELECT 1 FROM product_cycle_preparation_operations
                WHERE operation_id=%s AND specialist_alarm_events_json IS NOT NULL
            """, (job["operation_id"],)).fetchone()
            assert connection.execute("""
                SELECT 1 FROM preparation_observations
                WHERE source='alarm' AND scope_json->>'situation_id'=%s
            """, (second,)).fetchone() is None
        deficit = verify_support("deficit", failed_operations["deficit"], 1)
        assert deficit["alarm"]["situation_id"] == second
        assert deficit["alarm"]["position"] == 2
        assert deficit["alarm"]["gaps"][0]["supplement"] == SUPPLEMENT
        assert deficit["alarm"]["gaps"][0]["applied"] is True
        assert set(failed_operations) == {"route", "deficit"}
        if directory := os.getenv("SPECIALIST_PREPARATION_RECOVERY_EVIDENCE"):
            file = Path(directory) / "alarm-recovery.json"
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(json.dumps({
                "scope": "LOCAL_CONTROLLED", "assignment_id": assignment, "cycle_id": cycle,
                "injected_sql_error": "DivisionByZero", "route": route, "accepted_attachment": deficit,
                "opened_situations": [first, second],
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
