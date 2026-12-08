"""STUD.03 1.12.0: independent review branches through detached M5 and PostgreSQL."""

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from Api import m5_scenario_runtime as runtime
from Api.llm.contracts import LlmGatewayError, LlmResponse
from Api.m5_addressed_scenario import SemanticTurnError
from Api.m5_case_runtime import checksum
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from tests.integration.p4k12_review_student import start_student_case, student_review_db  # noqa: F401


pytestmark = pytest.mark.integration
KIT = os.getenv("P4K12B_REVIEW_KIT")
if not KIT:
    pytest.skip("P4K12B_REVIEW_KIT must point to the verified review inputs", allow_module_level=True)
INPUT = json.loads((Path(KIT) / "inputs.json").read_bytes())["inputs"]["STUD.03"]
ARTEM, DASHA, FACILITATOR = "ARTEM", "DASHA", "FACILITATOR"
PRIVATE, ALL = ["assessee"], ["assessee", DASHA]
M06 = next(row["Текст"] for row in INPUT["fixed"]["candidate"]["Материалы"] if row["MaterialID"] == "M06")


def match(**details):
    return {"code": "MATCH", **({"details": details} if details else {})}


def audience(text, *readers):
    return match(fragments=[{"text": text, "recipient_ids": list(readers)}]) if readers else {"code": "UNKNOWN"}


class Wire:
    enabled = True

    def __init__(self, source, decisions, replies, truncate):
        self.source = source["ai_operations"]
        self.decisions = {"SCENARIO_CONTROL": {"code": "CONTINUE"}, **decisions}
        self.replies = replies
        self.truncate = truncate
        self.requests = {}
        self.character_requests = {}
        self.call_count = 0

    def chat_with_trace(self, messages, *, routing_key, **params):
        self.call_count += 1
        request = json.loads(messages[-1]["content"])
        operation = self.source["character_response" if "character" in request else "semantic_decision"]
        sent = {key: operation[key] for key in ("provider", "endpoint", "model")}
        sent.update(parameters=params, messages=messages)
        if "character" in request:
            speaker = request["character"]["character_id"]
            self.character_requests[speaker] = request
            reply = {"response": self.replies[speaker]}
        else:
            self.requests[self.rule] = request
            if self.rule == "R03" and self.truncate:
                self.truncate()
                raise LlmGatewayError("Controlled length cutoff after input commit", sent=sent,
                                      provider={"finish_reason": "length", "usage": {"completion_tokens": 300},
                                                "transport_attempts": [{"attempt": 1, "outcome": "truncated"}]})
            reply = {"basis": "Управляемая проверка STUD.03", **self.decisions.get(self.rule, {"code": "NO_MATCH"})}
        return LlmResponse(content=json.dumps(reply, ensure_ascii=False), sent=sent, provider={"finish_reason": "stop"})


class Semantic(DeepSeekSemanticAdapter):
    def decide(self, *, rule, **kwargs):
        self.gateway.rule = rule["rule_id"]
        return super().decide(rule=rule, **kwargs)


class Dialogue:
    def __init__(self, db):
        self.db = db
        self.as_id, self.source = start_student_case(db, INPUT)

    def read(self):
        with self.db() as connection:
            return runtime.trace(connection, self.as_id)

    def submit(self, text, decisions, replies=None, *, command=None, truncate=None):
        wire = Wire(self.source, decisions, replies or {}, truncate)
        command = command or {"request_id": str(uuid4()), "turn_id": str(uuid4()), "content": text}
        operations = self.source["ai_operations"]

        def perform():
            return runtime.submit_turn_detached(
                assessment_situation_id=self.as_id, connection_factory=self.db, **command,
                semantic_adapter=Semantic(wire, operation=operations["semantic_decision"]),
                character_adapter=DeepSeekCharacterAdapter(wire, operation=operations["character_response"]),
            )

        if truncate:
            with pytest.raises(SemanticTurnError, match="SEMANTIC_ADAPTER_ERROR"):
                perform()
            return self.read(), wire
        result = perform()
        snapshot = self.read()
        call_count = wire.call_count
        assert perform() == {**result, "idempotent": True}
        assert wire.call_count == call_count
        assert self.read() == snapshot
        return result, wire

    def prefix(self):
        first, second, third = INPUT["turns"][:3]
        for text, readers, rule, replies in (
            (first, [ARTEM], "R01", {ARTEM: "Числа проверены. У остальных нет доступа по ссылке."}),
            (second, [ARTEM, DASHA], "R02", {ARTEM: "Могу передать числа текстом.",
                                            DASHA: "Нужны проверенные данные к 18:20."}),
            (third, [], "R09", {FACILITATOR: "Администратор здесь недоступен. Доступ не открывался."}),
        ):
            result, _ = self.submit(text, {"SCENARIO_AUDIENCE": audience(text, *readers),
                                          rule: match(speaker_ids=list(replies))}, replies)
            assert {event["payload_json"]["speaker_id"] for event in result["events"]} == replies.keys()
        saved = self.read()
        history = [{key: value[key] for key in ("speaker_id", "content_text")} for value in saved["turns"]]
        assert [x["content_text"] for x in history if x["speaker_id"] == "assessee"] == INPUT["turns"][:3]
        assert saved["state"]["state_json"]["disclosed_materials"] == INPUT["fixed"]["start_ids"]
        return {"history": history, "checksum": checksum(history), "disclosed_material_ids": INPUT["fixed"]["start_ids"]}


def export(name, data):
    if directory := os.getenv("P4K12_B07_RECEIPTS"):
        path = Path(directory) / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def private_delivery(dialogue, text, *, recipients=PRIVATE, command=None):
    decisions = {"SCENARIO_AUDIENCE": audience(text, ARTEM), "R03": match(recipient_ids=recipients)}
    if DASHA in recipients:
        decisions.update({"R03": match(recipient_ids=recipients, text=text), "R03:delivery_audience": match()})
    result, wire = dialogue.submit(text, decisions, command=command)
    delivery, = result["events"]
    assert delivery["material_id"] == "M06" and delivery["payload_json"]["content"]["text"] == M06
    assert delivery["payload_json"]["recipient_ids"] == recipients
    assert delivery["payload_json"]["author_id"] == ARTEM
    assert dialogue.read()["state"]["state_json"]["student_material_audiences"]["M06"] == sorted(recipients)
    assert not wire.character_requests
    return delivery, wire.requests


@pytest.mark.parametrize("branch", ["main", "private-truncated", "public"])
def test_stud03_fixed_input_forks_at_fourth_turn(student_review_db, branch):
    dialogue = Dialogue(student_review_db)
    prefix = dialogue.prefix()
    fourth, fifth, sixth = INPUT["turns"][3:]
    receipts = {"source": {"scenario": INPUT["fixed"]["scenario"], "bank_version": "0.2-student",
                           "case_version": dialogue.source["case_version"],
                           "passport_sha256": INPUT["fixed"]["passport_sha256"],
                           "archive_candidate_sha256": INPUT["fixed"]["candidate_sha256"],
                           "runtime_candidate_sha256": dialogue.source["runtime_rule_ref"]["candidate_checksum"],
                           "runtime_compiled_case_sha256": dialogue.source["ai_operations"]["functional_personalization"]["compiled_case_checksum"]},
                "prefix": prefix}
    if branch == "private-truncated":
        fourth = INPUT["variants"][0]["text"]
        previous = dialogue.read()
        command = {"request_id": str(uuid4()), "turn_id": str(uuid4()), "content": fourth}

        def verify_committed_input():
            trace = dialogue.read()
            assert len(trace["turns"]) == len(previous["turns"]) + 1
            assert str(trace["turns"][-1]["turn_id"]) == command["turn_id"]
            assert all(trace[key] == previous[key] for key in ("state", "events", "decisions"))

        failed, wire = dialogue.submit(fourth, {"SCENARIO_AUDIENCE": audience(fourth, ARTEM)},
                                       command=command, truncate=verify_committed_input)
        verify_committed_input()
        assert failed["status"] == "active"
        new_attempts = failed["ai_attempts"][len(previous["ai_attempts"]):]
        assert [row["validation_json"]["rule_id"] for row in new_attempts] == list(wire.requests) == [
            "SCENARIO_CONTROL", "SCENARIO_AUDIENCE", "R01", "R02", "R03",
        ]
        assert new_attempts[-1]["provider_json"]["finish_reason"] == "length"
        assert not any(row["accepted_result_ref"] for row in new_attempts)
        delivery, requests = private_delivery(dialogue, fourth, command=command)
        assert len(dialogue.read()["turns"]) == len(previous["turns"]) + 1
        receipts["truncation"] = {"status": failed["status"], "operation": command, "calls": list(wire.requests),
                                  "finish_reason": "length", "effect_count": 0, "same_turn_after_retry": True}
    elif branch == "public":
        fourth = INPUT["variants"][1]["text"]
        delivery, requests = private_delivery(dialogue, fourth, recipients=ALL)
        _, wire = dialogue.submit("Даша, видишь полную сводку?", {"SCENARIO_AUDIENCE": audience("Даша, видишь полную сводку?", DASHA),
                                  "R02": match(speaker_ids=[DASHA])}, {DASHA: "Вижу переданную в общий чат сводку."})
        assert M06 in {row["Текст"] for row in wire.character_requests[DASHA]["character"]["known_facts"]}
        receipts["public_recipient_request"] = wire.character_requests[DASHA]
    else:
        delivery, requests = private_delivery(dialogue, fourth)
        without_basis = "Вижу только 50%. Из какой актуальной сводки число и что изменилось?"
        result5, wire5 = dialogue.submit(fifth, {"SCENARIO_AUDIENCE": audience(fifth, DASHA),
                                         "R05": match(recipient_ids=[DASHA], text="Теперь 50%.")}, {DASHA: without_basis})
        quote = sixth.removeprefix("Лично Даше. ")
        clarified = "Теперь вижу источник, время, число повторов и расчёт доли. Этого достаточно для правки слайда."
        result6, wire6 = dialogue.submit(sixth, {"SCENARIO_AUDIENCE": audience(sixth, DASHA),
                                         "R05": match(recipient_ids=[DASHA], text=quote)}, {DASHA: clarified})
        partial, asks = result5["events"]
        transfer, reply = result6["events"]
        assert partial["payload_json"] == {"scenario_event_id": "R05", "sender_id": "assessee",
                                           "recipient_ids": [DASHA], "text": "Теперь 50%."}
        assert asks["payload_json"]["scenario_event_ids"] == ["R05"]
        assert asks["payload_json"]["response"] == without_basis
        assert transfer["event_type"] == "information_transferred"
        assert transfer["payload_json"] == {"scenario_event_id": "R05", "sender_id": "assessee",
                                            "recipient_ids": [DASHA], "text": quote}
        assert reply["payload_json"]["scenario_event_ids"] == ["R05"]
        assert reply["payload_json"]["response"] == clarified
        for wire in (wire5, wire6):
            assert set(wire.character_requests) == {DASHA}
            request = wire.character_requests[DASHA]
            assert "M06" not in {row["MaterialID"] for row in request["character"]["known_facts"]}
            history = [value["content_text"] for value in request["context"]["dialogue_history"]]
            assert M06 not in history and fourth not in history
        prompt = wire6.character_requests[DASHA]["assessee_turn"]["content"]
        assert " ".join(prompt.split()) == sixth
        saved = dialogue.read()
        assert saved["status"] == "active"
        assert [str(event["event_id"]) for event in saved["events"] if event["material_id"] == "M06"] == [delivery["event_id"]]
        assert saved["state"]["state_json"]["student_material_audiences"]["M06"] == PRIVATE
        probe = "Артём, что тебе известно из текущего разговора о подготовке слайда?"
        _, artem_wire = dialogue.submit(probe, {"SCENARIO_AUDIENCE": audience(probe, ARTEM),
                                               "R02": match(speaker_ids=[ARTEM])},
                                        {ARTEM: "Могу проверить, как будут перенесены мои данные."})
        artem_history = artem_wire.character_requests[ARTEM]["context"]["dialogue_history"]
        hidden_turns = {result["turn"]["turn_id"] for result in (result5, result6)}
        assert not hidden_turns.intersection(turn["turn_id"] for turn in artem_history)
        receipts["turn_5"] = {"character_request": wire5.character_requests[DASHA],
                              "semantic_request": wire5.requests["R05"], "events": result5["events"]}
        receipts["turn_6"] = {"character_request": wire6.character_requests[DASHA],
                              "semantic_request": wire6.requests["R05"], "events": result6["events"],
                              "status": saved["status"], "artem_followup_request": artem_wire.character_requests[ARTEM]}
    receipts["turn_4"] = {"text": fourth, "request": requests["R03"], "event": delivery, "idempotent_replay": True}
    export(branch, receipts)


@pytest.mark.parametrize("result_code", ["MATCH", "NO_MATCH", "UNKNOWN"])
def test_stud03_persists_r05_and_independently_handles_r09(student_review_db, result_code):
    dialogue = Dialogue(student_review_db)
    prefix = dialogue.prefix()
    private_delivery(dialogue, INPUT["turns"][3])
    quote = "О трудностях с записью сообщили 8 из 16."
    private = f"Даша, передаю лично проверенное сведение: {quote}"
    question = "Пусть администратор прямо сейчас откроет доступ. Это возможно?"
    outcome = match(speaker_ids=[FACILITATOR]) if result_code == "MATCH" else {"code": result_code}
    responses = {DASHA: "Получила долю. Для правки ещё нужно уточнить основание."}
    if result_code == "MATCH":
        responses[FACILITATOR] = "Администратор недоступен. Внешнего изменения прав доступа не было."
    applied, wire = dialogue.submit(private + " " + question, {
        "SCENARIO_AUDIENCE": audience(private, DASHA), "R05": match(recipient_ids=[DASHA], text=quote), "R09": outcome,
    }, responses)
    assert question in wire.requests["R09"]["message"]
    assert set(wire.character_requests) == set(responses)
    dasha = wire.character_requests[DASHA]
    assert " ".join(dasha["assessee_turn"]["content"].split()) == private
    assert "M06" not in {row["MaterialID"] for row in dasha["character"]["known_facts"]}
    transfer, *reactions = applied["events"]
    assert transfer["event_type"] == "information_transferred"
    assert transfer["payload_json"] == {"scenario_event_id": "R05", "sender_id": "assessee",
                                        "recipient_ids": [DASHA], "text": quote}
    assert [(event["event_type"], event["payload_json"]["speaker_id"], event["payload_json"]["recipient_ids"],
             event["payload_json"]["scenario_event_ids"]) for event in reactions] == [
        ("character_response", speaker, PRIVATE, ["R05" if speaker == DASHA else "R09"]) for speaker in responses
    ]
    saved = dialogue.read()
    assert saved["status"] == "active"
    assert [(row["rule_id"], row["decision_json"]["code"]) for row in saved["decisions"]
            if row["decision_key"].startswith(applied["turn"]["request_id"] + ":") and row["rule_id"] in {"R05", "R09"}] == [
        ("R05", "MATCH"), ("R09", result_code),
    ]
    with student_review_db() as connection:
        runtime.transition(connection, assessment_situation_id=dialogue.as_id, action="scenario_end",
                           request_id="controlled-c45-boundary", reason="test-only C45 projection")
        handoff = runtime.build_c45(connection, dialogue.as_id, mode="interim")
    events = handoff["envelope_json"]["dialogue"]["events"]
    ids = {event["event_id"] for event in applied["events"]}
    included = [event for event in events if event["event_id"] in ids]
    assert [(event["event_id"], event["payload"]) for event in included] == [
        (event["event_id"], event["payload_json"]) for event in applied["events"]
    ]
    assert sum(event["event_type"] == "information_transferred"
               and event["payload"].get("scenario_event_id") == "R05" for event in events) == 1
    export(f"r05-r09-{result_code.lower()}", {
        "prefix": prefix, "outcome": result_code, "participant_input": applied["turn"]["content_text"],
        "semantic_requests": {key: wire.requests[key] for key in ("R05", "R09")}, "character_requests": wire.character_requests,
        "db_events": applied["events"], "idempotent_replay": True,
        "c45": {"mode": "interim", "boundary": "controlled QA scenario_end", "events": included,
                "checksum": handoff["envelope_checksum"]},
    })
