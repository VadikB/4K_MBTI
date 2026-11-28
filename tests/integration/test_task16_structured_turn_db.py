"""HTTP-повтор синтетического хода №39 на закреплённой батарее 1.8.4."""

import json
from pathlib import Path
from uuid import uuid4

import pytest

from Api import m5_scenario_runtime as runtime
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from tests.integration.test_m5_battery_scenario_db import TurnGateway, matched, submit
from tests.integration.test_m10_product_path_db import _resolve_interim_for_finish
from tests.integration.test_spec03_dialogue_handoff import present_next
from tests.integration.test_specialist_pilot_release_db import opened_specialist_pilot, release_db


pytestmark = pytest.mark.integration
ARCHIVE = json.loads((Path(__file__).parents[1] / "fixtures/m5/spec03_assignment_39.json").read_text())
REPLY = "Сверю первую часть по актуальной вводной в своём рабочем окне."


class ReplayGateway(TurnGateway):
    def __init__(self):
        super().__init__({"E03_REPLY": matched(speaker_ids=["C1"])}, control="CONTINUE", responses={"C1": REPLY})
        self.archived_responses = dict(ARCHIVE["provider_responses"])
        self.marked = False
        self.call_count = 0

    def chat(self, messages, **kwargs):
        self.call_count += 1
        request = json.loads(messages[-1]["content"])
        if request.get("message") == ARCHIVE["command"]["content"]:
            condition = request["condition"]
            if isinstance(condition, str):
                return self.archived_responses["SCENARIO_AUDIENCE"]
            if "finish" in condition:
                return self.archived_responses["SCENARIO_CONTROL"]
        raw = super().chat(messages, **kwargs)
        if self.marked and "response_contract" in request:
            return json.dumps({"type": "json_object", **json.loads(raw)}, ensure_ascii=False)
        return raw


@pytest.fixture
def spec03_replay(release_db, opened_specialist_pilot, monkeypatch):
    pilot = opened_specialist_pilot
    first = pilot.first["assessment_situation_id"]
    submit(release_db, first, "Сдаю итоговую рекомендацию.", {}, control="FINAL")
    with release_db() as db:
        _resolve_interim_for_finish(db, release_db, first, user_id=pilot.participant_id)
    as_id = present_next(pilot, first)
    with release_db() as db:
        assert runtime._as_row(db, as_id)["snapshot_json"]["case_ref"]["id"] == "CASE.SPEC.03"

    gateway = ReplayGateway()
    monkeypatch.setattr(runtime, "DeepSeekSemanticAdapter", lambda **kw: DeepSeekSemanticAdapter(gateway, **kw))
    monkeypatch.setattr(runtime, "DeepSeekCharacterAdapter", lambda **kw: DeepSeekCharacterAdapter(gateway, **kw))
    return as_id, f"/users/assessment/m5/situations/{as_id}/turns", gateway


def _command(text):
    return {"request_id": str(uuid4()), "turn_id": str(uuid4()), "content": text}


def _send(http, path, command):
    response = http.post(path, json=command)
    assert response.status_code == 200, response.text
    return response.json()


def _trace(release_db, as_id):
    with release_db() as db:
        return runtime.trace(db, as_id)


@pytest.mark.parametrize("with_marker", [True, False], ids=["archive", "canonical"])
def test_archived_spec03_turn_has_the_same_private_reply(
    release_db, opened_specialist_pilot, spec03_replay, with_marker,
):
    as_id, path, gateway = spec03_replay
    http = opened_specialist_pilot.client
    command = ARCHIVE["command"]
    if not with_marker:
        audience = json.loads(gateway.archived_responses["SCENARIO_AUDIENCE"])
        del audience["type"]
        gateway.archived_responses["SCENARIO_AUDIENCE"] = json.dumps(audience, ensure_ascii=False)

    applied = _send(http, path, command)
    reply, = applied["events"]
    assert reply["event_type"] == "character_response"
    assert reply["payload_json"]["scenario_event_id"] == "E03_REPLY"
    assert reply["payload_json"]["speaker_id"] == "C1"
    assert reply["payload_json"]["response"] == REPLY
    assert reply["payload_json"]["recipient_ids"] == ["assessee"]
    call, = gateway.character_calls
    assert call["character"]["character_id"] == "C1"
    assert call["assessee_turn"] == {"turn_id": command["turn_id"], "content": "Коллега 1"}

    saved = _trace(release_db, as_id)
    audits = [row for row in saved["ai_attempts"] if row["action_type"] == "semantic_decision"]
    assert [row["validation_json"]["rule_id"] for row in audits[:2]] == ["SCENARIO_CONTROL", "SCENARIO_AUDIENCE"]
    for row in audits:
        validation = row["validation_json"]
        assert validation["rule_version"] == "1.8.4"
        assert validation["turn_id"] == command["turn_id"] and validation["request_id"] == command["request_id"]
        if validation["rule_id"] in gateway.archived_responses:
            assert row["response_json"]["content"] == gateway.archived_responses[validation["rule_id"]]
    assert sum(str(turn["turn_id"]) == command["turn_id"] for turn in saved["turns"]) == 1
    assert not any(event["material_id"] == "M04" for event in saved["events"])
    call_count = gateway.call_count
    assert _send(http, path, command) == {**applied, "idempotent": True}
    assert gateway.call_count == call_count and _trace(release_db, as_id) == saved

    gateway.recipients = ["C3"]
    gateway.rules = {"E03_REPLY": matched(speaker_ids=["C3"])}
    _send(http, path, _command("Коллега 3, назовите своё время проверки."))
    observer = gateway.character_calls[-1]
    assert observer["character"]["character_id"] == "C3"
    private_ids = {command["turn_id"], reply["cause_json"]["character_turn_id"]}
    assert not private_ids.intersection(turn["turn_id"] for turn in observer["context"]["dialogue_history"])


def test_marked_reaction_delivery_and_transfer_keep_scope_and_idempotency(
    release_db, opened_specialist_pilot, spec03_replay,
):
    as_id, path, gateway = spec03_replay
    http = opened_specialist_pilot.client
    gateway.marked = True
    recipients = ["C1", "C2", "C3"]
    gateway.recipients = recipients
    gateway.rules = {"E03_REPLY": matched(speaker_ids=recipients), "E01_UPDATE": matched(speaker_ids=recipients)}
    group = _command("Коллеги, сверьте свои части до обновления общего свода.")
    applied = _send(http, path, group)
    replies = [event["payload_json"]["speaker_id"] for event in applied["events"] if event["event_type"] == "character_response"]
    assert replies == recipients
    delivery, = [event for event in applied["events"] if event["event_type"] == "mandatory_update"]
    assert delivery["material_id"] == "M04" and delivery["payload_json"]["recipient_ids"] == ["assessee"]
    after_delivery = _trace(release_db, as_id)
    assert sum(str(turn["turn_id"]) == group["turn_id"] for turn in after_delivery["turns"]) == 1
    call_count = gateway.call_count
    assert _send(http, path, group) == {**applied, "idempotent": True}
    assert gateway.call_count == call_count and _trace(release_db, as_id) == after_delivery

    quote = delivery["payload_json"]["content"]["text"].split("\n\n", 1)[-1].split(". ", 1)[0].lstrip("«")
    text = f"Коллега 3, передаю уточнение заказчика: {quote}"
    gateway.recipients = ["C3"]
    gateway.rules = {"E02_TRANSFER": matched(recipient_ids=["C2"], text=quote)}
    assert not _send(http, path, _command(text))["events"]
    gateway.rules = {"E02_TRANSFER": matched(recipient_ids=["C3"], text=quote)}
    transferred = _command(text)
    result = _send(http, path, transferred)
    transfer, = result["events"]
    assert transfer["event_type"] == "information_transferred"
    assert transfer["payload_json"] == {
        "scenario_event_id": "E02_TRANSFER", "sender_id": "assessee", "recipient_ids": ["C3"], "text": quote,
    }
    saved = _trace(release_db, as_id)
    assert _send(http, path, transferred) == {**result, "idempotent": True}
    assert _trace(release_db, as_id) == saved
    assert sum(str(turn["turn_id"]) == transferred["turn_id"] for turn in saved["turns"]) == 1
    assert sum(event["event_type"] == "mandatory_update" and event["material_id"] == "M04"
               for event in saved["events"]) == 1


def test_invalid_audience_marker_fields_and_recipient_do_not_route_a_reply(
    opened_specialist_pilot, spec03_replay,
):
    _, path, gateway = spec03_replay
    http = opened_specialist_pilot.client
    archive = json.loads(ARCHIVE["provider_responses"]["SCENARIO_AUDIENCE"])
    for invalid in ({**archive, "type": "MATCH"}, {**archive, "speaker_id": "C1"}):
        gateway.archived_responses["SCENARIO_AUDIENCE"] = json.dumps(invalid, ensure_ascii=False)
        response = http.post(path, json={**ARCHIVE["command"], "request_id": str(uuid4()), "turn_id": str(uuid4())})
        assert response.status_code == 502 and response.json()["detail"] == "SEMANTIC_OUTPUT_INVALID"

    invalid = {**archive, "details": {"fragments": [{"text": "Коллега 1", "recipient_ids": ["OUTSIDE_AS"]}]}}
    gateway.archived_responses["SCENARIO_AUDIENCE"] = json.dumps(invalid, ensure_ascii=False)
    command = {**ARCHIVE["command"], "request_id": str(uuid4()), "turn_id": str(uuid4())}
    assert not _send(http, path, command)["events"]
    assert not gateway.character_calls
