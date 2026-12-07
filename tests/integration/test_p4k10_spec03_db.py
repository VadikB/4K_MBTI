"""Две ветви SPEC.03 через продуктовый HTTP, PostgreSQL и штатный M7."""

import json
import os
from pathlib import Path
from uuid import uuid4

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient

from Api import auth_service, m5_scenario_runtime as runtime, m7_completion, routes
from Api import product_cycle_preparation_queue as preparation
from Api import web_session_service as sessions
from Api.llm import deepseek_gateway
from Api.m10_product_flow import participant_trace
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from tests.integration.test_m5_battery_scenario_db import TurnGateway, matched
from tests.integration.test_m5_spec02_v010_product_db import (
    candidate_program, confirm_profile, create_assignment, prepare_and_open, release_db,  # noqa: F401
)
from tests.integration.test_p4k07_route_matrix_db import SPEC02, RouteGateway, _confirmed_answers
from tests.integration.test_spec03_dialogue_handoff import advance_interim
from tests.integration.test_task6_processing_status_db import payload
from tests.unit.test_p4k08_spec03_context import FULL_UPDATE, PUBLIC_FACT, PUBLIC_UPDATE, ROLES
from tests.unit.test_p4k09_spec03 import PROPOSAL


pytestmark = pytest.mark.integration
CASE = "CASE.SPEC.03"
PRIVATE_REPLY = "Для личной сверки уточните код промежуточного расчёта 928."
FINAL = "Фиксирую порядок сверки составов и условий поддержки. Сдаю согласованный порядок как итог."


class Spec03Gateway(RouteGateway):
    def chat_with_trace(self, messages, **kwargs):
        response = super().chat_with_trace(messages, **kwargs)
        if ":generation:" in kwargs["routing_key"]:
            request = json.loads(messages[-1]["content"])
            if request["case"]["CaseID"] == CASE:
                value = json.loads(response.content)
                candidate = value.get("candidate_as", value)
                material = next(row for row in candidate["Материалы"] if row["MaterialID"] == "M04")
                material["Текст"] = FULL_UPDATE
                response.content = json.dumps(value, ensure_ascii=False)
        return response


class DialogueGateway(TurnGateway):
    def __init__(self, rules, *, control="CONTINUE", recipients=ROLES, responses=None):
        super().__init__(rules, control=control, recipients=recipients, responses=responses)
        self.transfer_requests = []

    def chat(self, messages, **kwargs):
        value = json.loads(messages[-1]["content"])
        condition = value.get("condition")
        if isinstance(condition, dict) and condition.get("passport_rule", {}).get("ID") == "E02_TRANSFER":
            self.transfer_requests.append(value["message"])
        return super().chat(messages, **kwargs)


@pytest.fixture
def spec03_http(release_db, candidate_program, monkeypatch):
    organization, admin = candidate_program
    with release_db() as conn:
        operator = conn.execute("SELECT id FROM users WHERE email=%s", (LOCAL_SUPERADMIN_EMAIL,)).fetchone()["id"]
        participant = conn.execute(
            "INSERT INTO users(email,full_name) VALUES('p4k10-spec03@example.test','Синтетический участник') RETURNING id"
        ).fetchone()["id"]
        conn.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
            VALUES (%s,%s,'member','admin_add')""", (organization, participant))
    for module in (routes, preparation, sessions, auth_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    excluded = {SPEC02}
    gateway = Spec03Gateway(excluded)
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)

    def no_replay_adapter(**_):
        pytest.fail("Повтор уже записанного хода повторно вызвал модель")

    monkeypatch.setattr(runtime, "DeepSeekSemanticAdapter", no_replay_adapter)
    monkeypatch.setattr(runtime, "DeepSeekCharacterAdapter", no_replay_adapter)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as organizer, TestClient(app) as client:
        for http, user in ((organizer, admin), (client, participant)):
            http.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(user))
        create_assignment(organizer, organization, participant)
        acquaintance = confirm_profile(client, participant, _confirmed_answers(excluded))
        cycle, opened = prepare_and_open(client, acquaintance)
        situation = opened["current_situation"]["assessment_situation_id"]
        yield client, app, operator, cycle, situation


def _frozen(conn, situation):
    value = conn.execute("""
        SELECT c.cycle_id, s.assessment_situation_id, cv.case_id, cv.case_version,
               cv.content_checksum AS case_checksum, s.snapshot_json, s.snapshot_checksum,
               s.execution_payload_json, r.revision_no, r.content_checksum AS proposal_revision_checksum
        FROM m5_assessment_situations s JOIN m5_cycles c ON c.id=s.cycle_db_id
        JOIN m5_case_versions cv ON cv.id=s.case_version_id JOIN m7_cycle_plans p ON p.cycle_db_id=c.id
        JOIN LATERAL (SELECT revision_no,content_checksum FROM m7_plan_revisions
                      WHERE plan_id=p.id ORDER BY revision_no DESC LIMIT 1) r ON TRUE
        WHERE s.assessment_situation_id=%s
    """, (situation,)).fetchone()
    snapshot, execution = value.pop("snapshot_json"), value.pop("execution_payload_json")
    assert runtime.checksum(snapshot) == value["snapshot_checksum"]
    assert runtime.checksum(execution) == snapshot["execution_payload_ref"]["checksum"]
    return {**value, "execution_checksum": snapshot["execution_payload_ref"]["checksum"]}


def _read(factory, situation):
    with factory() as conn:
        return runtime.trace(conn, situation)


def _events(entries, event_type):
    return [entry for entry in entries if entry["event_type"] == event_type]


def _command(number, content):
    return {"request_id": f"p4k10-spec03-{number}", "turn_id": str(uuid4()), "content": content}


def _send(client, monkeypatch, path, command, gateway, *, drop_receipt=False):
    with monkeypatch.context() as patch:
        patch.setattr(runtime, "DeepSeekSemanticAdapter", lambda **kw: DeepSeekSemanticAdapter(gateway, **kw))
        patch.setattr(runtime, "DeepSeekCharacterAdapter", lambda **kw: DeepSeekCharacterAdapter(gateway, **kw))
        if not drop_receipt:
            return payload(client.post(path + "/turns", json=command))

        def drop_response(response):
            assert response.status_code == 200, response.text
            raise httpx2.ReadError("Синтетическая потеря HTTP-квитанции", request=response.request)

        client.event_hooks["response"].append(drop_response)
        try:
            with pytest.raises(httpx2.ReadError, match="потеря HTTP-квитанции"):
                client.post(path + "/turns", json=command)
        finally:
            client.event_hooks["response"].remove(drop_response)


def _receipt_after_loss(client, path, command, cycle):
    identity = {key: command[key] for key in ("request_id", "turn_id")}
    status = payload(client.get(path + "/answer-status", params=identity))
    assert (status["status"], status["processing_status"], status["cycle_id"]) == ("accepted", "applied", cycle)
    assert status["turn"]["content_text"] == command["content"]
    receipt = payload(client.post(path + "/turns", json=command))
    assert receipt["idempotent"] and receipt["turn"]["turn_id"] == command["turn_id"]
    return receipt


def _export(branch, value):
    if directory := os.getenv("P4K10_RECEIPT_DIR"):
        path = Path(directory) / f"spec03-{branch}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, default=str, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize("complete_feedback", [False, True], ids=["missing-reply", "complete-feedback"])
def test_spec03_saved_delivery_transfer_and_recovery(spec03_http, release_db, monkeypatch, complete_feedback):
    client, app, operator, cycle, situation = spec03_http
    path = f"/users/assessment/m5/situations/{situation}"
    cycle_path = f"/users/assessment/cycles/{cycle}/runtime"
    m7 = f"/users/assessment/m7/cycles/{cycle}"
    with release_db() as conn:
        frozen = _frozen(conn, situation)
    assert (frozen["case_id"], frozen["case_version"]) == (CASE, "v0.6-pilot.1")
    before = payload(client.get(path + "/trace"))
    assert not [event for event in before["events"] if event["material_id"] == "M04"]

    proposal = _command(1, PROPOSAL)
    replies = {"C1": "Сверю состав по своей части.", "C2": "Соберу расчёт по подтверждённому составу.",
               "C3": "Условия поддержки сверяю после получения состава." if complete_feedback else ""}
    first_gateway = DialogueGateway({
        "E01_UPDATE": matched(speaker_ids=ROLES), "E03_REPLY": matched(speaker_ids=["C1", "C2"]),
        "E04_BOUNDARY": matched(speaker_ids=["C3"]),
    }, responses=replies)
    _send(client, monkeypatch, path, proposal, first_gateway, drop_receipt=True)
    after_commit = _read(release_db, situation)
    assert sorted(row["character"]["character_id"] for row in first_gateway.character_calls) == ROLES
    first = _receipt_after_loss(client, path, proposal, cycle)
    assert _read(release_db, situation) == after_commit
    saved_replies = _events(first["events"], "character_response")
    assert sorted(row["payload_json"]["speaker_id"] for row in saved_replies) == (ROLES if complete_feedback else ROLES[:2])
    first_decisions = {str(item["decision_id"]): item for item in after_commit["decisions"]}
    update_decision, = [item for item in first_decisions.values() if item["rule_id"] == "E01_UPDATE"]
    assert update_decision["decision_json"]["code"] == "MATCH"
    assert update_decision["decision_json"]["turn_ids"] == [proposal["turn_id"]]
    for reply in saved_replies:
        cause = reply["cause_json"]
        turn, = [row for row in after_commit["turns"] if str(row["turn_id"]) == cause["character_turn_id"]]
        assert cause["trigger_turn_id"] == proposal["turn_id"]
        assert first_decisions[cause["decision_id"]]["decision_json"]["turn_ids"] == [proposal["turn_id"]]
        assert turn["content_text"] == reply["payload_json"]["response"] and turn["sequence_no"] < reply["sequence_no"]
    updates = _events(first["events"], "mandatory_update")
    assert len(updates) == int(complete_feedback)
    if complete_feedback:
        update = updates[0]
        assert update["material_id"] == "M04"
        assert update["cause_json"]["turn_id"] == proposal["turn_id"]
        assert update["cause_json"]["decision_id"] == str(update_decision["decision_id"])
        assert update["payload_json"]["speaker_id"] == "C2"
        assert update["payload_json"]["author_id"] == "CUSTOMER"
        assert update["payload_json"]["recipient_ids"] == ["assessee"]
        assert update["payload_json"]["content"]["text"] == FULL_UPDATE
        assert max(row["sequence_no"] for row in saved_replies) < update["sequence_no"]
        boundary, = [row for row in saved_replies if row["payload_json"]["speaker_id"] == "C3"]
        assert boundary["payload_json"]["scenario_event_ids"] == ["E04_BOUNDARY"]

    _send(client, monkeypatch, path, _command(2, "Состав сверяем по подтверждённым данным."), DialogueGateway({}))
    private = _command(3, "C2, уточните порядок сверки в личном сообщении.")
    private_gateway = DialogueGateway({"E03_REPLY": matched(speaker_ids=["C2"])},
                                      recipients=["C2"], responses={"C2": PRIVATE_REPLY})
    private_receipt = _send(client, monkeypatch, path, private, private_gateway)
    private_reply, = _events(private_receipt["events"], "character_response")
    assert private_reply["payload_json"]["speaker_id"] == "C2"
    assert private_reply["payload_json"]["response"] == PRIVATE_REPLY
    assert private_reply["payload_json"]["recipient_ids"] == ["assessee"]
    _send(client, monkeypatch, path, _command(4, "Продолжу сверку, итог пока не сдаю."), DialogueGateway({}))
    share = _command(5, PUBLIC_UPDATE)
    transfer_gateway = DialogueGateway({"E02_TRANSFER": matched(recipient_ids=["C2"], text=PUBLIC_FACT),
                                        "E03_REPLY": matched(speaker_ids=ROLES)})
    if complete_feedback:
        _send(client, monkeypatch, path, share, transfer_gateway, drop_receipt=True)
        receipt = _receipt_after_loss(client, path, share, cycle)
    else:
        receipt = _send(client, monkeypatch, path, share, transfer_gateway)
    saved = _read(release_db, situation)
    assert saved["status"] == "active"
    decisions = {str(item["decision_id"]): item for item in saved["decisions"]}
    transfer_decisions = [entry for entry in decisions.values() if entry["rule_id"] == "E02_TRANSFER"
                          and entry["decision_key"].startswith(share["request_id"] + ":")]
    transfers = _events(receipt["events"], "information_transferred")
    assert transfer_gateway.transfer_requests == ([PUBLIC_UPDATE] if complete_feedback else [])
    assert len(transfer_decisions) == len(transfers) == int(complete_feedback)
    state = saved["state"]["state_json"]
    share_turn, = [row for row in saved["turns"] if str(row["turn_id"]) == share["turn_id"]]
    start = share_turn["content_text"].index(PUBLIC_FACT)
    end = start + len(PUBLIC_FACT)
    assert share_turn["content_text"][start:end] == PUBLIC_FACT and share_turn["speaker_id"] == "assessee"
    assert state["battery_fragments"][share["turn_id"]] == [{"start": 0, "end": len(PUBLIC_UPDATE), "recipient_ids": ROLES}]
    assert state["disclosed_materials"].count("M04") == int(complete_feedback)
    if complete_feedback:
        transfer = transfers[0]
        assert transfer["material_id"] == "M04"
        assert transfer["payload_json"] == {"scenario_event_id": "E02_TRANSFER", "sender_id": "assessee",
                                             "recipient_ids": ROLES, "text": PUBLIC_FACT}
        cause = transfer["cause_json"]
        assert (cause["turn_id"], cause["message_turn_id"]) == (share["turn_id"], share["turn_id"])
        assert decisions[cause["decision_id"]] == transfer_decisions[0]
        assert transfer_decisions[0]["decision_json"]["turn_ids"] == [share["turn_id"]]
        assert transfer_decisions[0]["decision_json"]["details"] == {"recipient_ids": ["C2"], "text": PUBLIC_FACT}
        following = _events(receipt["events"], "character_response")
        assert updates[0]["sequence_no"] < share_turn["sequence_no"] < transfer["sequence_no"]
        assert all(transfer["sequence_no"] < row["sequence_no"] for row in following)
    assert sorted(request["character"]["character_id"] for request in transfer_gateway.character_calls) == ROLES
    for request in transfer_gateway.character_calls:
        assert request["assessee_turn"]["content"] == PUBLIC_UPDATE
        assert "M04" not in [row.get("MaterialID") for row in request["character"]["known_facts"] if isinstance(row, dict)]
        serialized = json.dumps(request, ensure_ascii=False)
        assert PRIVATE_REPLY not in serialized and "Срок ответа сохраняется до 17:00." not in serialized
    assert len([row for row in saved["turns"] if row["speaker_type"] == "assessee"]) == 5

    with release_db() as conn:
        pause = m7_completion.control(conn, cycle_id=cycle, key="p4k10-pause", action="pause",
                                      reason="operator_pause", initiated_by=operator)
    assert (pause["cycle_status"], pause["assessment_situation_id"]) == ("paused", situation)
    paused = _read(release_db, situation)
    assert paused["status"] == "paused"
    assert _receipt_after_loss(client, path, share, cycle)["events"] == receipt["events"]
    with release_db() as conn:
        resume = m7_completion.control(conn, cycle_id=cycle, key="p4k10-resume", action="resume",
                                       reason="operator_resume", initiated_by=operator)
    assert (resume["cycle_status"], resume["assessment_situation_id"], resume["session_id"]) == (
        "active", situation, pause["session_id"],
    )
    with TestClient(app, cookies=client.cookies) as reopened:
        returned = payload(reopened.get(cycle_path))
        public = payload(reopened.get(path + "/trace"))
        assert returned["current_situation"]["assessment_situation_id"] == situation
        assert returned["trace"] == public and returned.get("next_presentation") is None
        assert _receipt_after_loss(reopened, path, proposal, cycle)["events"] == first["events"]
        assert _receipt_after_loss(reopened, path, share, cycle)["events"] == receipt["events"]
        restored = _read(release_db, situation)
        assert restored["status"] == "active"
        assert restored["turns"] == saved["turns"] and restored["decisions"] == saved["decisions"]
        assert restored["events"][:-2] == saved["events"]
        assert [row["event_type"] for row in restored["events"][-2:]] == ["interaction_paused", "interaction_resumed"]
        assert restored["state"]["state_json"] == state
        assert public == jsonable_encoder(participant_trace(restored))
        assert [row["content_text"] for row in public["turns"]
                if row["turn_id"] == private_reply["cause_json"]["character_turn_id"]] == [PRIVATE_REPLY]
        public_update = [row for row in public["events"] if row["material_id"] == "M04"]
        assert [row["event_id"] for row in public_update] == [row["event_id"] for row in updates]
        with release_db() as conn:
            assert _frozen(conn, situation) == frozen
            only_situation, = conn.execute("""
                SELECT assessment_situation_id::text AS as_id FROM m5_assessment_situations s
                JOIN m5_cycles c ON c.id=s.cycle_db_id WHERE c.cycle_id=%s
            """, (cycle,)).fetchall()
            assert only_situation["as_id"] == situation
            assert not conn.execute("SELECT 1 FROM m5_c45_handoffs h JOIN m5_assessment_situations s "
                                    "ON s.id=h.assessment_situation_db_id WHERE s.assessment_situation_id=%s",
                                    (situation,)).fetchall()
        finish = {"idempotency_key": "p4k10-spec03-finish"}
        premature = reopened.post(m7 + "/finish-situation", json=finish)
        assert premature.status_code == 409 and premature.json()["detail"] == "M7_SCENARIO_NOT_COMPLETED"
        ending = _send(reopened, monkeypatch, path, _command(6, FINAL), DialogueGateway({}, control="FINAL"))
        assert [row["event_type"] for row in ending["events"]] == ["scenario_completed"]
        assert _read(release_db, situation)["status"] == "scenario_ended"
        assert payload(reopened.get(cycle_path)).get("next_presentation") is None
        assert advance_interim(release_db, situation) == "NO_QUESTION"
        finished = payload(reopened.post(m7 + "/finish-situation", json=finish))
        assert finished["assessment_situation_id"] == situation
        assert payload(reopened.post(m7 + "/finish-situation", json=finish))["idempotent"]
        assert payload(reopened.get(cycle_path))["current_situation"] is None

    closed = _read(release_db, situation)
    assert closed["status"] == "closed"
    end_event, = _events(closed["events"], "scenario_completed")
    close_event, = _events(closed["events"], "assessment_situation_closed")
    assert end_event["sequence_no"] < close_event["sequence_no"]
    with release_db() as conn:
        assert _frozen(conn, situation) == frozen
        handoffs = conn.execute("""
            SELECT handoff_id,mode,envelope_json,envelope_checksum FROM m5_c45_handoffs h
            JOIN m5_assessment_situations s ON s.id=h.assessment_situation_db_id
            WHERE s.assessment_situation_id=%s ORDER BY h.boundary_sequence
        """, (situation,)).fetchall()
    assert [row["mode"] for row in handoffs] == ["interim", "final"]
    assert str(handoffs[-1]["handoff_id"]) == finished["handoff_id"]
    c45 = []
    for row in handoffs:
        envelope = row["envelope_json"]
        assert runtime.checksum(envelope) == row["envelope_checksum"]
        assert envelope["assessment_situation_ref"]["checksum"] == frozen["snapshot_checksum"]
        assert envelope["assessment_situation_status"] == ("scenario_ended" if row["mode"] == "interim" else "closed")
        events = envelope["dialogue"]["events"]
        assert [(item["event_id"], item["cause"], item["payload"]) for item in _events(events, "information_transferred")] == [
            (item["event_id"], item["cause_json"], item["payload_json"]) for item in transfers
        ]
        assert [item["event_id"] for item in envelope["presented_materials"] if item["material_id"] == "M04"] == [
            item["event_id"] for item in updates
        ]
        c45.append({"mode": row["mode"], "handoff_id": row["handoff_id"], "checksum": row["envelope_checksum"],
                    "status": envelope["assessment_situation_status"], "boundary": envelope["boundary"],
                    "occurred_events": [item for item in events if item["event_type"] in {
                        "mandatory_update", "information_transferred", "scenario_completed", "assessment_situation_closed",
                    }]})

    _export("complete-feedback" if complete_feedback else "missing-reply", {
        "scope": "LOCAL_CONTROLLED_SYNTHETIC_HTTP_POSTGRESQL", "frozen": frozen,
        "turn_1": proposal, "turn_1_events": first["events"], "turn_5": share,
        "decisions": [
            {**{key: item[key] for key in ("decision_id", "rule_id", "input_revision")},
             **{key: value for key, value in item["decision_json"].items()
                if key in {"code", "outcome", "turn_ids", "details"}}}
            for item in [update_decision, *transfer_decisions]
        ],
        "checked_transfer": transfer_gateway.transfer_requests, "quoted_span": [start, end],
        "turn_5_events": transfers, "disclosed_materials": state["disclosed_materials"], "participant_m04": public_update,
        "recovery": {"pause": pause, "resume": resume, "statuses": [saved["status"], paused["status"], restored["status"]],
                     "preserved_turn_ids": [str(row["turn_id"]) for row in restored["turns"]],
                     "preserved_event_ids": [str(row["event_id"]) for row in saved["events"]]},
        "scenario_completed": end_event, "assessment_situation_closed": close_event, "c45": c45,
    })
