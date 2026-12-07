"""№10: saved replies and the distinction between candidate and occurred rules."""

import json
from uuid import uuid4

import pytest

from Api.m10_product_flow import participant_trace
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from Api.m5_scenario_runtime import build_c45, submit_turn_detached, trace
from tests.integration.test_m10_product_path_db import product_db  # noqa: F401
from tests.integration.test_m5_battery_scenario_db import (
    TurnGateway, matched, prepare_and_start, specialist, submit,  # noqa: F401
)
from tests.integration.test_m5_battery_v04_db import V04Gateway, start_case, v04  # noqa: F401


pytestmark = pytest.mark.integration
FRAGMENTS = {
    "C1": "C1, берёте подготовку к 09:00?",
    "C2": "C2, кого можете выделить?",
    "C3": "C3, что можете проверить?",
}
QUESTION = " ".join(FRAGMENTS.values())
REPLY = "К 09:00 подготовку не беру. Пробу пока не проводили."


class PartialReplyGateway(TurnGateway):
    c2_raw = json.dumps({"response": {"C1": "Обязуюсь выполнить работу вместо C2"}}, ensure_ascii=False)

    def chat(self, messages, **kwargs):
        data = json.loads(messages[-1]["content"])
        speaker = data.get("character", {}).get("character_id")
        if speaker == "C2":
            self.character_calls.append(data)
            return self.c2_raw
        if speaker == "C3":
            self.character_calls.append(data)
            raise TimeoutError("controlled character response timeout")
        return super().chat(messages, **kwargs)


def _partial_turn(product_db, v04):
    cycle, session = start_case(product_db, v04[0][0], 6)
    as_id, saved = prepare_and_start(product_db, cycle, session, V04Gateway())
    gateway = PartialReplyGateway({
        "E01_ACCEPT": matched(speaker_ids=["C1"]),
        "E01_DISCUSS": matched(speaker_ids=["C2", "C3"]),
    }, control="CONTINUE", responses={"C1": REPLY}, fragments=[
        {"text": text, "recipient_ids": [speaker]} for speaker, text in FRAGMENTS.items()
    ])
    operations = saved["execution_payload"]["ai_operations"]
    command = dict(
        assessment_situation_id=as_id, request_id="group-partial", turn_id=str(uuid4()), content=QUESTION,
        connection_factory=product_db,
        semantic_adapter=DeepSeekSemanticAdapter(gateway, operation=operations["semantic_decision"]),
        character_adapter=DeepSeekCharacterAdapter(gateway, operation=operations["character_response"]),
    )
    result = submit_turn_detached(**command)
    assert {row["character"]["character_id"] for row in gateway.character_calls} == {"C1", "C2", "C3"}
    return command, result, gateway


def test_partial_group_survives_timeout_and_retry_without_attributed_reply(product_db, v04, record_property):
    _assert_only_valid_reply(product_db, v04, record_property)


@pytest.mark.parametrize("raw_reply", [
    pytest.param('{"response":"Не согласен.","response":"Согласен."}', id="duplicate-field"),
    pytest.param(json.dumps({"response": "\x00"}), id="null-character"),
    pytest.param(json.dumps({"response": "\ud800"}), id="lone-surrogate"),
    pytest.param(json.dumps({"response": "\u200b"}), id="invisible"),
    pytest.param(json.dumps({"response": ["Согласен"]}), id="non-text-array"),
    pytest.param(json.dumps({"response": "   \t\n"}), id="empty-whitespace"),
    pytest.param(json.dumps({"response": "Согласен.", "speaker_id": "C1"}), id="wrong-speaker"),
])
def test_invalid_c2_keeps_c1_and_original_turn(product_db, v04, record_property, monkeypatch, raw_reply):
    monkeypatch.setattr(PartialReplyGateway, "c2_raw", raw_reply)
    _assert_only_valid_reply(product_db, v04, record_property)


def _assert_only_valid_reply(product_db, v04, record_property):
    command, result, gateway = _partial_turn(product_db, v04)
    as_id = command["assessment_situation_id"]
    with product_db() as connection:
        before = trace(connection, as_id)
    replay = submit_turn_detached(**command)
    assert replay["idempotent"] and replay["events"] == result["events"]
    assert len(gateway.character_calls) == 3
    with product_db() as connection:
        saved = trace(connection, as_id)
    assert saved == before
    assert saved["status"] == "active"
    participant, = [turn for turn in saved["turns"] if turn["speaker_type"] == "assessee"]
    assert (str(participant["turn_id"]), participant["content_text"]) == (command["turn_id"], QUESTION)
    replies = [item for item in saved["events"] if item["event_type"] == "character_response"]
    record_property("receipt", json.dumps({
        "as_id": as_id, "turn_id": command["turn_id"], "state": saved["status"],
        "participant_turn_count": 1, "saved_replies": [
            {"event_id": str(item["event_id"]), "sequence_no": item["sequence_no"],
             "cause": item["cause_json"], "speaker_id": item["payload_json"]["speaker_id"],
             "response": item["payload_json"]["response"],
             "scenario_event_ids": item["payload_json"].get("scenario_event_ids")} for item in replies
        ], "reread_equals_initial": True, "idempotent_replay": replay["idempotent"],
    }, ensure_ascii=False))
    assert [item["payload_json"]["speaker_id"] for item in replies] == ["C1"]
    reply, = replies
    assert reply["cause_json"]["trigger_turn_id"] == command["turn_id"]
    assert reply["payload_json"]["speaker_id"] == "C1"
    assert reply["payload_json"]["response"] == REPLY
    assert reply["payload_json"]["scenario_event_id"] == "E01_ACCEPT"
    assert reply["payload_json"]["scenario_event_ids"] == []
    assert [turn["content_text"] for turn in participant_trace(saved)["turns"]] == [QUESTION, REPLY]


@pytest.mark.parametrize("legacy", [False, True], ids=["explicit-empty", "legacy-omitted"])
def test_c45_respects_empty_occurrences_and_legacy_omission(product_db, v04, legacy, record_property):
    cycle, session = start_case(product_db, v04[0][0], 6)
    as_id, _ = prepare_and_start(product_db, cycle, session, V04Gateway())
    events, _ = submit(product_db, as_id, "C1, берёте подготовку к 09:00?", {
        "E01_ACCEPT": matched(speaker_ids=["C1"]),
    }, recipients=("C1",), responses={"C1": REPLY})
    reply, = events
    assert reply["payload_json"]["scenario_event_ids"] == []
    if legacy:
        # Emulate an event persisted before the plural field was introduced.
        with product_db() as connection:
            connection.execute("""
                UPDATE m5_scenario_events SET payload_json=payload_json - 'scenario_event_ids' WHERE id=%s
            """, (reply["id"],))
            connection.commit()
    submit(product_db, as_id, "Подвожу итог. Договорённости о подготовке нет.", {}, control="FINAL")
    with product_db() as connection:
        envelope = build_c45(connection, as_id, mode="interim")["envelope_json"]
    persisted, = [event for event in envelope["dialogue"]["events"] if event["event_type"] == "character_response"]
    assert ("scenario_event_ids" in persisted["payload"]) is not legacy
    targets = [target for target in envelope["conditional_opportunities"] if "E01_ACCEPT" in target["event_refs"]]
    assert targets and all(("E01_ACCEPT" in target["occurred_event_refs"]) is legacy for target in targets)
    record_property("receipt", json.dumps({
        "as_id": as_id, "state": envelope["assessment_situation_status"], "mode": envelope["mode"],
        "reply_event": persisted, "targets": targets,
    }, ensure_ascii=False))
