"""Доставка сохранённой реплики SPEC.03 при обрыве JSON DeepSeek."""

import json
from collections import deque

import pytest

from Api import m5_battery_scenario, m5_scenario_runtime as runtime
from Api.llm.deepseek_gateway import LlmGatewayError, LlmResponse
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from tests.integration.test_m5_battery_scenario_db import TurnGateway, matched, submit
from tests.integration.test_m10_product_path_db import _resolve_interim_for_finish
from tests.integration.test_spec03_dialogue_handoff import present_next
from tests.integration.test_specialist_pilot_release_db import opened_specialist_pilot, release_db
from tests.integration.test_task16_structured_turn_db import SPLIT_QUESTIONS, _command, _send, _trace


pytestmark = [pytest.mark.integration,
              pytest.mark.parametrize("opened_specialist_pilot", ["2.1"], indirect=True)]
TEXT = (
    "Коллега 2, предлагаю пока не отправлять свод версии 3. В первом разделе подтверждена устаревшая вводная, "
    "во втором ещё нет проверки владельца, хотя свод выдаёт обе части за готовые. Уточните, пожалуйста, "
    "какой свежий запрос заказчика у нас есть по срокам, этапам и составу интеграционных сценариев и можете ли "
    "вы собрать его для коллег. Какой формат ответа к пятнице, 17:00, заказчик примет, если оба подтверждения "
    "не успеют поступить?"
)
REPLY = "Приму запрос на уточнение состава работ и сообщу допустимый предварительный формат."
AUDIENCE = "SCENARIO_AUDIENCE"
RECOVERY = "SCENARIO_AUDIENCE_RETRY"


class AudienceGateway(TurnGateway):
    def __init__(self):
        super().__init__({"E03_REPLY": matched(speaker_ids=["C2"])},
                         control="CONTINUE", recipients=["C2"], responses={"C2": REPLY})
        self.outcomes = deque()
        self.calls = []

    def chat_with_trace(self, messages, *, routing_key, **params):
        request = json.loads(messages[-1]["content"])
        self.calls.append(request)
        sent = {"provider": "deepseek", "model": "deepseek-flash", "parameters": params,
                "endpoint": "https://api.deepseek.com/chat/completions", "messages": messages}
        condition = request.get("condition")
        if isinstance(condition, str) and self.outcomes:
            outcome = self.outcomes.popleft()
            if outcome == "length":
                raise LlmGatewayError("DeepSeek response was truncated", sent=sent,
                                      provider={"finish_reason": "length", "usage": {"completion_tokens": 300},
                                                "transport_attempts": [{"attempt": 1, "outcome": "truncated"}]})
            snippets = {
                "bounds": [{"text": "Коллега 2, предлагаю", "end_text": "не успеют поступить?", "recipient_ids": ["C2"]}],
                "partial": [{"text": "Коллега 2, предлагаю пока не отправлять свод версии 3.", "recipient_ids": ["C2"]}],
                "foreign": [{"text": TEXT, "recipient_ids": ["C3"]}],
                "full": [{"text": TEXT, "recipient_ids": ["C2"]}],
            }
            raw = json.dumps({"basis": "Адресовано C2", **matched(fragments=snippets[outcome])}, ensure_ascii=False)
        else:
            raw = self.chat(messages)
        return LlmResponse(content=raw, sent=sent,
                           provider={"model": "deepseek-flash", "finish_reason": "stop",
                                     "transport_attempts": [{"attempt": 1, "outcome": "completed"}]})


@pytest.fixture
def spec03_audience(release_db, opened_specialist_pilot, monkeypatch):
    pilot = opened_specialist_pilot
    first = pilot.first["assessment_situation_id"]
    submit(release_db, first, "Сдаю итоговую рекомендацию.", {}, control="FINAL")
    with release_db() as db:
        _resolve_interim_for_finish(db, release_db, first, user_id=pilot.participant_id)
    as_id = present_next(pilot, first)
    gateway = AudienceGateway()
    monkeypatch.setattr(runtime, "DeepSeekSemanticAdapter", lambda **kw: DeepSeekSemanticAdapter(gateway, **kw))
    monkeypatch.setattr(runtime, "DeepSeekCharacterAdapter", lambda **kw: DeepSeekCharacterAdapter(gateway, **kw))
    root = f"/users/assessment/m5/situations/{as_id}"
    return pilot.client, as_id, root, gateway


def _status(http, root, command):
    response = http.get(root + "/answer-status", params={key: command[key] for key in ("request_id", "turn_id")})
    assert response.status_code == 200, response.text
    return response.json()


def _runtime_answer(http, release_db, as_id):
    with release_db() as db:
        cycle_id = db.execute("""SELECT c.cycle_id FROM m5_cycles c JOIN m5_assessment_situations s ON s.cycle_db_id=c.id
                              WHERE s.assessment_situation_id=%s""", (as_id,)).fetchone()["cycle_id"]
    response = http.get(f"/users/assessment/cycles/{cycle_id}/runtime")
    assert response.status_code == 200, response.text
    return response.json()["answer_processing"]


def _assert_receipt_only(http, release_db, root, as_id, gateway, command, status):
    before = _trace(release_db, as_id)
    calls = len(gateway.calls)
    receipt = _status(http, root, command)
    assert receipt["status"] == "accepted" and receipt["processing_status"] == status
    assert receipt["turn"]["content_text"] == TEXT
    for _ in range(2):
        assert _status(http, root, command) == receipt
        _runtime_answer(http, release_db, as_id)
    assert len(gateway.calls) == calls and _trace(release_db, as_id) == before
    return before


@pytest.mark.parametrize("responses", [("full",), ("length", "bounds")], ids=["full", "length-then-full"])
def test_private_spec03_audience_reaches_exact_recipient(release_db, spec03_audience, responses):
    http, as_id, root, gateway = spec03_audience
    gateway.outcomes.extend(responses)
    command = _command(TEXT)
    result = _send(http, root + "/turns", command)
    reply, = result["events"]
    assert reply["event_type"] == "character_response" and reply["payload_json"]["speaker_id"] == "C2"
    assert reply["payload_json"]["response"] == REPLY
    assert reply["payload_json"]["recipient_ids"] == ["assessee"]
    call, = gateway.character_calls
    assert call["character"]["character_id"] == "C2"
    assert call["assessee_turn"] == {"turn_id": command["turn_id"], "content": TEXT}
    assert len([item for item in gateway.calls if isinstance(item.get("condition"), str)]) == len(responses)
    assert len(gateway.calls) == 5 + len(responses)
    saved = _assert_receipt_only(http, release_db, root, as_id, gateway, command, "applied")
    assert sum(str(turn["turn_id"]) == command["turn_id"] for turn in saved["turns"]) == 1
    assert not any(event["material_id"] == "M04" for event in saved["events"])
    audience = [row for row in saved["ai_attempts"] if row["validation_json"].get("rule_id") in {AUDIENCE, RECOVERY}]
    assert [row["validation_json"]["rule_id"] for row in audience] == [AUDIENCE, RECOVERY][:len(responses)]
    assert [row["outcome"] for row in audience] == (["technical_failure"] if len(responses) > 1 else []) + ["accepted"]
    assert all(row["sent_json"]["parameters"]["max_tokens"] == 300 for row in audience)
    assert _send(http, root + "/turns", command) == {**result, "idempotent": True}
    assert len(gateway.calls) == 5 + len(responses) and _trace(release_db, as_id) == saved

    for recipient in ("C1", "C3"):
        gateway.recipients = [recipient]
        gateway.rules = {"E03_REPLY": matched(speaker_ids=[recipient])}
        _send(http, root + "/turns", _command(f"Коллега {recipient[-1]}, назовите своё окно проверки."))
        observer = gateway.character_calls[-1]
        assert observer["character"]["character_id"] == recipient
        private_ids = {command["turn_id"], reply["cause_json"]["character_turn_id"]}
        assert not private_ids.intersection(turn["turn_id"] for turn in observer["context"]["dialogue_history"])

    group = _command("Коллеги, предлагаю собрать актуальный вход, перепроверить разделы и только потом свести предложение.")
    recipients = ["C1", "C2", "C3"]
    gateway.recipients = recipients
    gateway.rules = {"E03_REPLY": matched(speaker_ids=recipients), "E01_UPDATE": matched(speaker_ids=recipients)}
    group_result = _send(http, root + "/turns", group)
    delivery, = [event for event in group_result["events"] if event["event_type"] == "mandatory_update"]
    assert delivery["material_id"] == "M04" and delivery["payload_json"]["recipient_ids"] == ["assessee"]
    calls = len(gateway.calls)
    assert _send(http, root + "/turns", group) == {**group_result, "idempotent": True}
    assert len(gateway.calls) == calls
    _send(http, root + "/turns", _command(group["content"]))
    assert sum(event["material_id"] == "M04" for event in _trace(release_db, as_id)["events"]) == 1


@pytest.mark.parametrize("response", ["length", "partial", "foreign"])
def test_unresolved_spec03_audience_returns_a_participant_clarification(release_db, spec03_audience, response):
    http, as_id, root, gateway = spec03_audience
    gateway.outcomes.extend(["length", response])
    command = _command(TEXT)
    result = _send(http, root + "/turns", command)
    reply, = result["events"]
    assert reply["payload_json"]["speaker_id"] == "FACILITATOR"
    assert reply["payload_json"]["recipient_ids"] == ["assessee"]
    assert "Отправьте его отдельным сообщением" in reply["payload_json"]["response"]
    assert not gateway.character_calls and len(gateway.calls) == 3
    trace = _assert_receipt_only(http, release_db, root, as_id, gateway, command, "applied")
    assert len(trace["turns"]) == 2 and not any(event["material_id"] == "M04" for event in trace["events"])
    assert _send(http, root + "/turns", command) == {**result, "idempotent": True}
    assert len(gateway.calls) == 3
    next_command = _command("Коллега 2, уточните, какой формат предварительного ответа устроит заказчика.")
    next_reply, = _send(http, root + "/turns", next_command)["events"]
    assert next_reply["payload_json"]["speaker_id"] == "C2"
    assert not any(item["turn_id"] == command["turn_id"] for item in gateway.character_calls[-1]["context"]["dialogue_history"])


def test_legacy_truncation_exposes_retry_for_the_saved_command(release_db, spec03_audience, monkeypatch):
    http, as_id, root, gateway = spec03_audience
    command = _command(TEXT)
    gateway.outcomes.extend(["length", "full"])
    with monkeypatch.context() as legacy:
        legacy.setattr(m5_battery_scenario, "_audience_response_truncated", lambda _route: False)
        failed = http.post(root + "/turns", json=command)
    assert failed.status_code == 502 and failed.json() == {"detail": "SEMANTIC_ADAPTER_ERROR"}
    before = _assert_receipt_only(http, release_db, root, as_id, gateway, command, "failed")
    assert len(before["turns"]) == 1 and len(gateway.calls) == 2
    assert _runtime_answer(http, release_db, as_id) == {
        "request_id": command["request_id"], "turn_id": command["turn_id"], "status": "failed", "retry_allowed": True,
    }
    conflicting = http.post(root + "/turns", json={**command, "content": "Другой текст"})
    assert conflicting.status_code == 409 and len(gateway.calls) == 2
    result = _send(http, root + "/turns", command)
    assert _runtime_answer(http, release_db, as_id) is None
    assert len(gateway.calls) == 8 and len(gateway.character_calls) == 1
    assert result["turn"]["turn_id"] == command["turn_id"]
    assert _send(http, root + "/turns", command) == {**result, "idempotent": True}
    assert len(gateway.calls) == 8


def test_recovered_mixed_audience_preserves_each_fragment(spec03_audience):
    http, _, root, gateway = spec03_audience
    gateway.outcomes.append("length")
    gateway.fragments = [{"text": text, "recipient_ids": [speaker]} for speaker, text in SPLIT_QUESTIONS.items()]
    gateway.rules = {"E03_REPLY": matched(speaker_ids=list(SPLIT_QUESTIONS))}
    result = _send(http, root + "/turns", _command("\n".join(SPLIT_QUESTIONS.values())))
    assert [event["payload_json"]["speaker_id"] for event in result["events"]] == list(SPLIT_QUESTIONS)
    assert {call["character"]["character_id"]: call["assessee_turn"]["content"]
            for call in gateway.character_calls} == SPLIT_QUESTIONS
