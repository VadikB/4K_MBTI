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
AUDIENCE_COMPLETION = "SCENARIO_AUDIENCE_COMPLETION"
AUDIENCE_CLARIFICATION = (
    "Не удалось определить, кому адресован вопрос. Отправьте его отдельным сообщением и начните с имени адресата."
)
SPLIT_QUESTIONS = {
    "C1": "Коллега 1, сможете сверить журнал с 10:00 до 12:00? Какие данные вам нужны?",
    "C3": "Коллега 3, сможете проверить итоговый свод? В какую папку загрузить результат?",
}


class ReplayGateway(TurnGateway):
    def __init__(self):
        super().__init__({"E03_REPLY": matched(speaker_ids=["C1"])}, control="CONTINUE", responses={"C1": REPLY})
        self.archived_responses = dict(ARCHIVE["provider_responses"])
        self.completion_fragments = None
        self.completion_raw = None
        self.marked = False
        self.call_count = 0

    def chat(self, messages, **kwargs):
        self.call_count += 1
        request = json.loads(messages[-1]["content"])
        condition = request.get("condition")
        if request.get("message") == ARCHIVE["command"]["content"]:
            if isinstance(condition, str):
                return self.archived_responses["SCENARIO_AUDIENCE"]
            if isinstance(condition, dict) and "finish" in condition:
                return self.archived_responses["SCENARIO_CONTROL"]
        if isinstance(condition, dict) and "audience_completion" in condition:
            if self.completion_raw is not None:
                return self.completion_raw
            assert self.completion_fragments is not None
            raw = json.dumps({"basis": "Синтетические полные границы адресованных фрагментов",
                              **matched(fragments=self.completion_fragments)}, ensure_ascii=False)
        else:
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


def _sent(attempt):
    return json.loads(attempt["sent_json"]["messages"][-1]["content"])


def _assert_audience_clarification(event, rule_id=AUDIENCE_COMPLETION):
    assert event["event_type"] == "character_response"
    payload = event["payload_json"]
    assert payload["speaker_id"] == "FACILITATOR" and payload["recipient_ids"] == ["assessee"]
    assert payload["scenario_event_id"] == rule_id and payload["scenario_event_ids"] == []
    assert payload["response"] == AUDIENCE_CLARIFICATION


@pytest.mark.parametrize("with_marker", [True, False], ids=["archive", "canonical"])
def test_archived_spec03_turn_routes_the_full_private_question(
    release_db, opened_specialist_pilot, spec03_replay, with_marker,
):
    as_id, path, gateway = spec03_replay
    http = opened_specialist_pilot.client
    command = ARCHIVE["command"]
    gateway.marked = with_marker
    gateway.completion_fragments = [{"text": command["content"], "recipient_ids": ["C1"]}]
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
    assert call["assessee_turn"] == {"turn_id": command["turn_id"], "content": command["content"]}

    saved = _trace(release_db, as_id)
    audits = [row for row in saved["ai_attempts"] if row["action_type"] == "semantic_decision"]
    rules = [row["validation_json"]["rule_id"] for row in audits]
    assert rules[:3] == ["SCENARIO_CONTROL", "SCENARIO_AUDIENCE", AUDIENCE_COMPLETION]
    assert all(rules.count(rule) == 1 for rule in rules[:3])
    assert _sent(audits[1])["message"] == command["content"]
    completion = _sent(audits[2])
    assert completion["message"] == command["content"]
    assert completion["condition"]["audience_completion"] == [{"text": "Коллега 1", "recipient_ids": ["C1"]}]
    completion_response = json.loads(audits[2]["response_json"]["content"])
    assert completion_response["details"]["fragments"] == gateway.completion_fragments
    assert ("type" in completion_response) is with_marker
    character_attempt, = (row for row in saved["ai_attempts"] if row["action_type"] == "character_response")
    assert _sent(character_attempt) == call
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
    observer_command = _command("Коллега 3, назовите своё время проверки.")
    _send(http, path, observer_command)
    observer = gateway.character_calls[-1]
    assert observer["character"]["character_id"] == "C3"
    assert observer["assessee_turn"] == {"turn_id": observer_command["turn_id"], "content": observer_command["content"]}
    observer_attempt = [row for row in _trace(release_db, as_id)["ai_attempts"]
                        if row["action_type"] == "character_response"][-1]
    assert _sent(observer_attempt) == observer
    private_ids = {command["turn_id"], reply["cause_json"]["character_turn_id"]}
    assert not private_ids.intersection(turn["turn_id"] for turn in observer["context"]["dialogue_history"])


@pytest.mark.parametrize("with_marker", [True, False], ids=["marked", "canonical"])
@pytest.mark.parametrize("opening_quotes", [False, True], ids=["full-fragments", "opening-quotes"])
def test_spec03_routes_each_colleague_only_their_own_questions(
    release_db, opened_specialist_pilot, spec03_replay, with_marker, opening_quotes,
):
    as_id, path, gateway = spec03_replay
    http = opened_specialist_pilot.client
    gateway.marked = with_marker
    gateway.fragments = [
        {"text": question.split(",", 1)[0] if opening_quotes else question, "recipient_ids": [speaker]}
        for speaker, question in SPLIT_QUESTIONS.items()
    ]
    gateway.completion_fragments = [
        {"text": question, "recipient_ids": [speaker]} for speaker, question in SPLIT_QUESTIONS.items()
    ]
    gateway.rules = {"E03_REPLY": matched(speaker_ids=list(SPLIT_QUESTIONS))}
    command = _command("\n\n".join(SPLIT_QUESTIONS.values()))

    applied = _send(http, path, command)
    replies = {event["payload_json"]["speaker_id"]: event for event in applied["events"]}
    assert len(applied["events"]) == 2 and replies.keys() == SPLIT_QUESTIONS.keys()
    assert all(reply["payload_json"]["recipient_ids"] == ["assessee"] for reply in replies.values())
    saved = _trace(release_db, as_id)
    sent = [_sent(row) for row in saved["ai_attempts"] if row["action_type"] == "character_response"]
    assert len(sent) == 2
    assert {call["character"]["character_id"]: call["assessee_turn"] for call in sent} == {
        speaker: {"turn_id": command["turn_id"], "content": question} for speaker, question in SPLIT_QUESTIONS.items()
    }
    audience_attempt, = (row for row in saved["ai_attempts"]
                          if row["validation_json"].get("rule_id") == "SCENARIO_AUDIENCE")
    assert ("type" in json.loads(audience_attempt["response_json"]["content"])) is with_marker
    completion_attempts = [row for row in saved["ai_attempts"]
                           if row["validation_json"].get("rule_id") == AUDIENCE_COMPLETION]
    if opening_quotes:
        completion, = completion_attempts
        assert _sent(completion)["condition"]["audience_completion"] == gateway.fragments
    else:
        assert not completion_attempts

    calls = gateway.call_count
    assert _send(http, path, command) == {**applied, "idempotent": True}
    assert gateway.call_count == calls and _trace(release_db, as_id) == saved

    for speaker, colleague in (("C1", "Коллега 1"), ("C3", "Коллега 3")):
        gateway.fragments = None
        gateway.recipients = [speaker]
        gateway.rules = {"E03_REPLY": matched(speaker_ids=[speaker])}
        _send(http, path, _command(f"{colleague}, остались ли вопросы?"))
        observer = gateway.character_calls[-1]
        assert observer["character"]["character_id"] == speaker
        history = {turn["turn_id"]: turn["content_text"] for turn in observer["context"]["dialogue_history"]}
        assert history[command["turn_id"]] == SPLIT_QUESTIONS[speaker]
        for other, reply in replies.items():
            assert (reply["cause_json"]["character_turn_id"] in history) is (other == speaker)


def test_spec03_recovery_stops_before_an_unclassified_addressee(
    release_db, opened_specialist_pilot, spec03_replay,
):
    as_id, path, gateway = spec03_replay
    gateway.fragments = [{"text": "Коллега 1", "recipient_ids": ["C1"]}]
    gateway.completion_fragments = [{"text": SPLIT_QUESTIONS["C1"], "recipient_ids": ["C1"]}]
    command = _command(" ".join(SPLIT_QUESTIONS.values()))

    applied = _send(opened_specialist_pilot.client, path, command)
    reply, = applied["events"]
    assert reply["payload_json"]["speaker_id"] == "C1"
    saved = _trace(release_db, as_id)
    attempt, = (row for row in saved["ai_attempts"] if row["action_type"] == "character_response")
    sent = _sent(attempt)
    assert sent["character"]["character_id"] == "C1"
    assert sent["assessee_turn"] == {"turn_id": command["turn_id"], "content": SPLIT_QUESTIONS["C1"]}


@pytest.mark.parametrize("completion_result", ["unknown", "invalid", "other-address"])
def test_spec03_clarifies_without_sending_an_unresolved_question(
    release_db, opened_specialist_pilot, spec03_replay, completion_result,
):
    as_id, path, gateway = spec03_replay
    http = opened_specialist_pilot.client
    text = "Коллега 1, когда проверишь журнал?"
    if completion_result == "other-address":
        text += " Коллега 3, куда положить свод?"
        gateway.completion_fragments = [{"text": text, "recipient_ids": ["C1"]}]
    else:
        code = "UNKNOWN" if completion_result == "unknown" else "MATCH"
        gateway.completion_raw = json.dumps({"code": code, "basis": "Уточнение не вернуло полный фрагмент"})
    gateway.fragments = [{"text": "Коллега 1", "recipient_ids": ["C1"]}]
    command = _command(text)

    applied = _send(http, path, command)
    clarification, = applied["events"]
    _assert_audience_clarification(clarification)
    assert not gateway.character_calls
    saved = _trace(release_db, as_id)
    assert saved["status"] == "active"
    assert saved["state"]["state_json"]["battery_fragments"][command["turn_id"]] == []
    assert not any(row["action_type"] == "character_response" for row in saved["ai_attempts"])
    completion, = (row for row in saved["ai_attempts"] if row["validation_json"].get("rule_id") == AUDIENCE_COMPLETION)
    if completion_result == "other-address":
        assert json.loads(completion["response_json"]["content"])["details"]["fragments"] == gateway.completion_fragments
    else:
        assert completion["response_json"]["content"] == gateway.completion_raw

    calls = gateway.call_count
    situation_path = path.removesuffix("/turns")
    identity = {key: command[key] for key in ("request_id", "turn_id")}
    readback = http.get(situation_path + "/answer-status", params=identity)
    assert readback.status_code == 200, readback.text
    receipt = readback.json()
    assert receipt["status"] == "accepted" and receipt["processing_status"] == "applied"
    assert receipt["turn"] == {**identity, "speaker_type": "assessee", "content_text": text}
    trace = http.get(situation_path + "/trace")
    assert trace.status_code == 200, trace.text
    turns = {turn["turn_id"]: turn["content_text"] for turn in trace.json()["turns"]}
    assert turns[command["turn_id"]] == text
    assert turns[clarification["cause_json"]["character_turn_id"]] == AUDIENCE_CLARIFICATION
    assert _send(http, path, command) == {**applied, "idempotent": True}
    assert gateway.call_count == calls and _trace(release_db, as_id) == saved


@pytest.mark.parametrize("unsafe_change", ["recipients", "overlap"])
def test_spec03_rejects_unsafe_completion_and_keeps_the_confirmed_question(
    release_db, opened_specialist_pilot, spec03_replay, unsafe_change,
):
    as_id, path, gateway = spec03_replay
    clipped = {"text": "Коллега 1", "recipient_ids": ["C1"]}
    gateway.fragments = [clipped, {"text": SPLIT_QUESTIONS["C3"], "recipient_ids": ["C3"]}]
    gateway.rules = {"E03_REPLY": matched(speaker_ids=["C3"])}
    command = _command("\n\n".join(SPLIT_QUESTIONS.values()))
    if unsafe_change == "recipients":
        gateway.completion_fragments = [{"text": SPLIT_QUESTIONS["C1"], "recipient_ids": ["C1", "C2"]}]
    else:
        gateway.completion_fragments = [{"text": command["content"], "recipient_ids": ["C1"]}]

    applied = _send(opened_specialist_pilot.client, path, command)
    events = {event["payload_json"]["speaker_id"]: event for event in applied["events"]}
    assert len(applied["events"]) == 2 and events.keys() == {"FACILITATOR", "C3"}
    _assert_audience_clarification(events["FACILITATOR"])
    saved = _trace(release_db, as_id)
    confirmed, = saved["state"]["state_json"]["battery_fragments"][command["turn_id"]]
    assert confirmed["recipient_ids"] == ["C3"]
    assert command["content"][confirmed["start"]:confirmed["end"]] == SPLIT_QUESTIONS["C3"]
    completion, = (row for row in saved["ai_attempts"] if row["validation_json"].get("rule_id") == AUDIENCE_COMPLETION)
    assert _sent(completion)["condition"]["audience_completion"] == [clipped]
    attempt, = (row for row in saved["ai_attempts"] if row["action_type"] == "character_response")
    sent = _sent(attempt)
    assert sent["character"]["character_id"] == "C3"
    assert sent["assessee_turn"] == {"turn_id": command["turn_id"], "content": SPLIT_QUESTIONS["C3"]}


def test_spec03_shared_readers_cannot_see_a_separate_private_question_or_reply(
    release_db, opened_specialist_pilot, spec03_replay,
):
    as_id, path, gateway = spec03_replay
    http = opened_specialist_pilot.client
    shared = "Коллеги, свод будет обновлён завтра."
    private = "Коллега 1, где лежит личный черновик?"
    private_reply = "Личный черновик лежит в моей папке."
    shared_recipients = ["C1", "C2", "C3"]
    command = _command(f"{shared}\n\n{private}")
    clipped = {"text": "Коллега 1", "recipient_ids": ["C1"]}
    gateway.fragments = [{"text": shared, "recipient_ids": shared_recipients}, clipped]
    gateway.completion_fragments = [{"text": private, "recipient_ids": ["C1"]}]
    gateway.rules = {"E03_REPLY": matched(speaker_ids=["C1", "C3"])}
    gateway.responses = {"C1": private_reply, "C3": "Жду обновления свода."}

    applied = _send(http, path, command)
    events = {event["payload_json"]["speaker_id"]: event for event in applied["events"]}
    assert len(applied["events"]) == 2 and events.keys() == {"C1", "C3"}
    assert events["C1"]["payload_json"]["response"] == private_reply
    assert events["C1"]["payload_json"]["recipient_ids"] == ["assessee"]
    assert events["C3"]["payload_json"]["recipient_ids"] == ["C1", "C2", "assessee"]
    saved = _trace(release_db, as_id)
    completion, = (row for row in saved["ai_attempts"] if row["validation_json"].get("rule_id") == AUDIENCE_COMPLETION)
    assert _sent(completion)["condition"]["audience_completion"] == [clipped]
    sent = [_sent(row) for row in saved["ai_attempts"] if row["action_type"] == "character_response"]
    assert len(sent) == 2
    assert {call["character"]["character_id"]: call["assessee_turn"]["content"] for call in sent} == {
        "C1": f"{shared}\n{private}", "C3": shared,
    }

    calls = gateway.call_count
    assert _send(http, path, command) == {**applied, "idempotent": True}
    assert gateway.call_count == calls and _trace(release_db, as_id) == saved

    gateway.fragments = None
    gateway.recipients = ["C3"]
    gateway.rules = {"E03_REPLY": matched(speaker_ids=["C3"])}
    _send(http, path, _command("Коллега 3, что было сказано про свод?"))
    observer = gateway.character_calls[-1]
    assert observer["character"]["character_id"] == "C3"
    history = {turn["turn_id"]: turn["content_text"] for turn in observer["context"]["dialogue_history"]}
    assert history[command["turn_id"]] == shared
    assert events["C1"]["cause_json"]["character_turn_id"] not in history
    assert events["C3"]["cause_json"]["character_turn_id"] in history

    second_private_question = "Какие права нужны?"
    unsafe_content = f"{command['content']} {second_private_question}"
    for unsafe_quote in (unsafe_content, private.split(", ", 1)[1], second_private_question):
        gateway.fragments = [{"text": unsafe_quote, "recipient_ids": shared_recipients}]
        unsafe_command = _command(unsafe_content)
        character_calls = len(gateway.character_calls)
        applied = _send(http, path, unsafe_command)
        clarification, = applied["events"]
        _assert_audience_clarification(clarification, rule_id="SCENARIO_AUDIENCE")
        assert len(gateway.character_calls) == character_calls
        saved = _trace(release_db, as_id)
        assert saved["state"]["state_json"]["battery_fragments"][unsafe_command["turn_id"]] == []
        assert not any(row["validation_json"].get("rule_id") == AUDIENCE_COMPLETION
                       and row["validation_json"]["turn_id"] == unsafe_command["turn_id"] for row in saved["ai_attempts"])
        calls = gateway.call_count
        assert _send(http, path, unsafe_command) == {**applied, "idempotent": True}
        assert gateway.call_count == calls and _trace(release_db, as_id) == saved


@pytest.mark.parametrize("with_marker", [True, False], ids=["marked", "canonical"])
def test_reaction_delivery_and_transfer_keep_scope_and_idempotency(
    release_db, opened_specialist_pilot, spec03_replay, with_marker,
):
    as_id, path, gateway = spec03_replay
    http = opened_specialist_pilot.client
    gateway.marked = with_marker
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
