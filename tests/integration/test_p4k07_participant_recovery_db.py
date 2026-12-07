"""Recovery of the real participant route with controlled provider responses."""

import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import auth_service, m5_scenario_runtime, routes
from Api import product_cycle_preparation_queue as preparation
from Api import web_session_service as sessions
from Api.llm import deepseek_gateway
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from tests.integration.test_m10_product_path_db import _resolve_interim_for_finish
from tests.integration.test_m5_battery_scenario_db import TurnGateway, matched
from tests.integration.test_m5_spec02_v010_product_db import (
    candidate_program, confirm_profile, create_assignment, release_db,  # noqa: F401
)
from tests.integration.test_specialist_short_route_db import ShortRouteGateway
from tests.integration.test_task6_processing_status_db import payload


class TransientGateway(ShortRouteGateway):
    def __init__(self):
        super().__init__()
        self.fail_at = set()
        self.generations = []

    def chat_with_trace(self, messages, **kwargs):
        routing = kwargs["routing_key"]
        if ":context-case:" in routing:
            return SimpleNamespace(content='{"findings":[]}', sent={"messages": messages, "model": "p4k07-controlled"},
                                   provider={"finish_reason": "stop"})
        operation, marker, _ = routing.partition(":generation:")
        if marker:
            self.generations.append(operation)
            if operation in self.fail_at:
                self.fail_at.remove(operation)
                raise TimeoutError("p4k07_controlled_generation_timeout")
        return super().chat_with_trace(messages, **kwargs)


def _saved_route(factory, assignment):
    with factory() as conn:
        cycles = conn.execute("""
            SELECT cycle_id::text AS cycle_id, status FROM m5_cycles WHERE assignment_id=%s ORDER BY id
        """, (assignment,)).fetchall()
        situations = conn.execute("""
            SELECT a.assessment_situation_id::text AS situation_id, cv.case_id, cv.case_version,
                   a.status, a.snapshot_checksum, a.snapshot_json, a.execution_payload_json,
                   p.position_no AS position
            FROM m5_assessment_situations a JOIN m5_cycles c ON c.id=a.cycle_db_id
            JOIN m5_case_versions cv ON cv.id=a.case_version_id
            LEFT JOIN m7_route_positions p ON p.current_as_db_id=a.id
            WHERE c.assignment_id=%s ORDER BY p.position_no,a.id
        """, (assignment,)).fetchall()
    for row in situations:
        snapshot, execution = row.pop("snapshot_json"), row.pop("execution_payload_json")
        assert m5_scenario_runtime.checksum(snapshot) == row["snapshot_checksum"]
        assert m5_scenario_runtime.checksum(execution) == snapshot["execution_payload_ref"]["checksum"]
        row["execution_checksum"] = snapshot["execution_payload_ref"]["checksum"]
        row["rules"] = execution["ai_operations"]
    return cycles, situations


def _dialogue_snapshot(factory, situation):
    with factory() as conn:
        trace = m5_scenario_runtime.trace(conn, situation)
        statistics = conn.execute("""
            SELECT (SELECT count(*) FROM m5_turn_operations WHERE assessment_situation_db_id=s.id) AS operations,
                   (SELECT count(*) FROM m5_c45_handoffs WHERE assessment_situation_db_id=s.id) AS handoffs,
                   (SELECT count(*) FROM m7_completion_commands WHERE cycle_db_id=s.cycle_db_id) AS completions
            FROM m5_assessment_situations s WHERE assessment_situation_id=%s
        """, (situation,)).fetchone()
    return trace, statistics


@pytest.mark.integration
def test_participant_reopens_and_retries_without_advancing_twice(release_db, candidate_program, monkeypatch):
    organization, admin = candidate_program
    with release_db() as conn:
        participant = conn.execute("""
            INSERT INTO users(email,full_name) VALUES('route-retry@example.test','Синтетический участник')
            RETURNING id
        """).fetchone()["id"]
        conn.execute("""
            INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
            VALUES(%s,%s,'member','admin_add')
        """, (organization, participant))
    for module in (routes, preparation, sessions, auth_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    gateway = TransientGateway()
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)
    worker = preparation.product_cycle_preparation_queue
    app = FastAPI()
    app.include_router(routes.router)

    jobs = {}
    def process(operation):
        claimed = worker._claim()
        assert claimed and claimed["operation_id"] == operation
        worker._process(claimed)
        jobs[operation] = claimed

    with TestClient(app) as organizer, TestClient(app) as client:
        for http, user in ((organizer, admin), (client, participant)):
            http.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(user))
        assignment = create_assignment(organizer, organization, participant)
        acquaintance = confirm_profile(client, participant, {
            "answer_1": "Переношу готовые итоги проверки заявок в журнал и сверяю комплектность.",
            "answer_2": "В итоговой карточке отмечаю, поступили ли все обязательные документы.",
            "answer_3": "Владелец процесса принимает решение и подтверждает его заказчику.",
        })

        def operation_status(key):
            return payload(client.get(f"/users/assessment/cycles/preparation/{key}"))

        def enqueue_first(key):
            return payload(client.post("/users/assessment/cycles/prepare", json={
                "idempotency_key": key, "selected_skills": ["K1", "K2", "K3", "K4"],
            }), 202)

        def failed(key):
            status = operation_status(key)
            assert status["status"] == "failed" and status["retry_allowed"] is True
            assert status["error"]["code"] == "ASSESSMENT_CYCLE_PREPARATION_TECHNICAL_FAILURE"
            assert status["preparation"]["allowed_actions"] == ["retry"]
            with release_db() as conn:
                saved = conn.execute("""
                    SELECT error_code, attempts, result_json->>'stage' AS stage
                    FROM product_cycle_preparation_operations WHERE operation_id=%s
                """, (key,)).fetchone()
            assert saved == {"error_code": "TimeoutError", "attempts": 1, "stage": "functional_materials"}
            return {"operation_id": key, "HTTP_error": status["error"]["code"], **saved}

        first_key, retry_first = "p4k07-first", "p4k07-first-retry"
        gateway.fail_at.add(first_key)
        assert enqueue_first(first_key)["status"] == "queued"
        assert enqueue_first(first_key)["operation_id"] == first_key
        process(first_key)
        first_failure = failed(first_key)
        cycles_before_first, no_as = _saved_route(release_db, assignment)
        assert not no_as
        assert enqueue_first(first_key)["status"] == "failed"
        assert worker._claim() is None
        assert enqueue_first(retry_first)["status"] == "queued"
        process(retry_first)
        assert enqueue_first(first_key)["status"] == "failed"
        assert enqueue_first(retry_first)["status"] == "completed"
        assert worker._claim() is None
        assert jobs[retry_first]["request_json"]["preparation_key"] == first_key
        plan = payload(client.get(acquaintance))["prepared_plan"]
        cycle = plan["cycle_id"]
        if cycles_before_first:
            assert [row["cycle_id"] for row in cycles_before_first] == [cycle]
        runtime_path = f"/users/assessment/cycles/{cycle}/runtime"
        m7 = f"/users/assessment/m7/cycles/{cycle}"
        start = {"cycle_id": cycle, "idempotency_key": "p4k07-start"}
        runtime = payload(client.post("/users/assessment/cycles/start", json=start), 201)["runtime"]
        current = runtime["current_situation"]
        assert payload(client.post("/users/assessment/cycles/start", json=start), 201)["runtime"]["current_situation"] == current
        first = current["assessment_situation_id"]
        _, initial_as = _saved_route(release_db, assignment)
        [first_as] = initial_as
        assert (first_as["situation_id"], first_as["case_id"], first_as["position"]) == (first, "CASE.SPEC.03", 1)

        def enqueue_next(key, after=None):
            command = {"idempotency_key": key}
            if after:
                command["after_assessment_situation_id"] = after
            return payload(client.post(m7 + "/next", json=command), 201)

        waiting_key = "p4k07-next-while-open"
        assert enqueue_next(waiting_key)["status"] == "queued"
        process(waiting_key)
        waiting = enqueue_next(waiting_key)
        assert waiting["result"]["decision"]["status"] == "WAITING_CURRENT_AS"
        assert waiting["result"]["decision"]["explanation_json"] == {
            "code": "M7_CURRENT_AS_UNFINISHED", "assessment_situation_id": first, "status": "active",
        }
        reopened = payload(client.get(runtime_path))
        assert reopened["current_situation"] == current
        assert reopened["route"] == runtime["route"]
        assert reopened["trace"] == runtime["trace"]
        assert gateway.generations == [first_key, retry_first]

        submit = m5_scenario_runtime.submit_turn_detached
        dispatched_turns = []
        colleagues = ["C1", "C2", "C3"]
        clarification = TurnGateway({"E01_UPDATE": matched(speaker_ids=colleagues),
                                     "E03_REPLY": matched(speaker_ids=colleagues)},
                                    control="CONTINUE", recipients=colleagues, responses={
            "C1": "Сверяю версию первой части.", "C2": "Ожидаю обе части.", "C3": "Уточняю свой вклад.",
        })

        def controlled_turn(**command):
            dispatched_turns.append(command["request_id"])
            transport = clarification if command["request_id"] == "p4k07-lost-response" else TurnGateway({}, control="FINAL")
            return submit(**{**command, "semantic_adapter": DeepSeekSemanticAdapter(
                transport, operation=first_as["rules"]["semantic_decision"]),
                "character_adapter": DeepSeekCharacterAdapter(transport, operation=first_as["rules"]["character_response"])})

        monkeypatch.setattr(m5_scenario_runtime, "submit_turn_detached", controlled_turn)
        turn_path = f"/users/assessment/m5/situations/{first}"
        turn_command = {"request_id": "p4k07-lost-response", "turn_id": str(uuid4()),
                        "content": "Коллеги, сможете сверить свои части и затем обновить общий свод?"}

        def lose_response(response):
            assert response.status_code == 200, response.text
            raise httpx2.ReadError("p4k07_controlled_response_loss", request=response.request)

        client.event_hooks["response"].append(lose_response)
        try:
            with pytest.raises(httpx2.ReadError, match="p4k07_controlled_response_loss"):
                client.post(turn_path + "/turns", json=turn_command)
        finally:
            client.event_hooks["response"].remove(lose_response)
        saved, counters = _dialogue_snapshot(release_db, first)
        assert counters == {"operations": 1, "handoffs": 0, "completions": 0}
        [answer] = [row for row in saved["turns"] if row["speaker_type"] == "assessee"]
        assert (str(answer["turn_id"]), answer["content_text"]) == (turn_command["turn_id"], turn_command["content"])
        assert saved["status"] == "active"
        assert not any(event["event_type"] == "scenario_completed" for event in saved["events"])
        [update] = [event for event in saved["events"] if event["material_id"] == "M04"
                    and event["event_type"] == "mandatory_update"]
        answer_identity = {key: turn_command[key] for key in ("request_id", "turn_id")}
        applied = payload(client.get(turn_path + "/answer-status", params=answer_identity))
        assert (applied["status"], applied["processing_status"]) == ("accepted", "applied")
        assert applied["turn"]["content_text"] == turn_command["content"]
        assert applied["cycle_id"] == cycle
        replay = payload(client.post(turn_path + "/turns", json=turn_command))
        assert replay["idempotent"] is True
        after_answer = payload(client.get(runtime_path))
        assert after_answer["current_situation"] == current
        assert after_answer["participant_progress"] == reopened["participant_progress"]
        assert any(row["turn_id"] == turn_command["turn_id"] for row in after_answer["trace"]["turns"])
        assert any(event["event_id"] == str(update["event_id"]) for event in after_answer["trace"]["events"])
        assert dispatched_turns == [turn_command["request_id"]]
        assert _dialogue_snapshot(release_db, first) == (saved, counters)

        final_turn = payload(client.post(turn_path + "/turns", json={
            "request_id": "p4k07-final-answer", "turn_id": str(uuid4()),
            "content": "Уточню актуальность у владельца процесса и сдам эту запись как итог.",
        }))
        assert any(event["event_type"] == "scenario_completed" for event in final_turn["events"])
        with release_db() as conn:
            _resolve_interim_for_finish(conn, release_db, first, user_id=participant)
        finish = {"idempotency_key": "p4k07-finish-first"}
        finished = payload(client.post(m7 + "/finish-situation", json=finish))
        assert finished["assessment_situation_id"] == first
        next_key, retry_next = f"next:{first}", "p4k07-next-retry"
        gateway.fail_at.add(next_key)
        process(next_key)
        next_failure = failed(next_key)
        assert payload(client.post(m7 + "/finish-situation", json=finish))["idempotent"] is True
        assert enqueue_next(next_key, first)["status"] == "failed"
        assert worker._claim() is None
        between = payload(client.get(runtime_path))
        assert between["between_situations"] is True
        assert between["current_situation"] is None and between["next_presentation"] is None
        assert between["participant_progress"]["last_completed_position_no"] == 1
        closed_dialogue = _dialogue_snapshot(release_db, first)
        _, [closed_first] = _saved_route(release_db, assignment)
        assert closed_first == {**first_as, "status": "closed"}
        assert enqueue_next(retry_next, first)["status"] == "queued"
        assert enqueue_next(retry_next, first)["operation_id"] == retry_next
        process(retry_next)
        assert operation_status(retry_next)["status"] == "completed"
        assert jobs[retry_next]["request_json"]["preparation_key"] == next_key
        assert jobs[retry_next]["request_json"]["next_preparation_scope"] == jobs[next_key]["request_json"]["next_preparation_scope"]
        prepared = payload(client.get(runtime_path))
        presentation = prepared["next_presentation"]
        second = presentation["assessment_situation_id"]
        assert second != first and prepared["current_situation"] is None
        opened = payload(client.post(m7 + "/present-next", json=presentation), 201)["runtime"]
        replayed = payload(client.post(m7 + "/present-next", json=presentation), 201)["runtime"]
        assert opened["current_situation"] == replayed["current_situation"] == payload(client.get(runtime_path))["current_situation"]
        assert opened["current_situation"]["assessment_situation_id"] == second
        assert opened["route"] == replayed["route"]
        assert opened["participant_progress"] == replayed["participant_progress"]
        assert payload(client.post(m7 + "/finish-situation", json=finish))["assessment_situation_id"] == first
        assert payload(client.get(turn_path + "/answer-status", params=answer_identity)) == applied
        assert _dialogue_snapshot(release_db, first) == closed_dialogue
        cycles, rows = _saved_route(release_db, assignment)
        assert [row["cycle_id"] for row in cycles] == [cycle]
        assert rows[0] == closed_first
        assert [(row["position"], row["situation_id"], row["case_id"], row["status"]) for row in rows] == [
            (1, first, "CASE.SPEC.03", "closed"), (2, second, "CASE.SPEC.04", "active"),
        ]
        assert gateway.generations == [first_key, retry_first, next_key, retry_next]
        assert worker._claim() is None

    if directory := os.getenv("P4K07_RECOVERY_EVIDENCE"):
        path = Path(directory) / "participant-recovery.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "scope": "LOCAL_CONTROLLED", "assignment_id": assignment, "cycle_id": cycle,
            "operations": [{
                "operation_id": operation, "attempt": job["attempts"], "request_checksum": job["request_checksum"],
                "preparation_key": job["request_json"]["preparation_key"],
                "next_scope": job["request_json"].get("next_preparation_scope"),
            } for operation, job in jobs.items()],
            "failures": [first_failure, next_failure], "waiting": waiting["result"]["decision"]["status"],
            "lost_response": {"receipt": applied, "counters": counters, "event_types": [event["event_type"]
                for event in saved["events"]], "saved_update_event_id": str(update["event_id"]),
                "identity_unchanged_after_replay": True},
            "situations": [{key: value for key, value in row.items() if key != "rules"} for row in rows],
            "progress_after_first_failure": {"cycles": cycles_before_first, "situations": len(no_as)},
            "progress_before_second": between["participant_progress"],
            "progress_after_second": opened["participant_progress"], "generator_dispatches": gateway.generations,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
