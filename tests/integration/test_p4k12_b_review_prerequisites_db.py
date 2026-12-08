"""Б09: предпосылки из фактического префикса Dialogue, перечитанного из PostgreSQL."""

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from Api import m5_scenario_runtime as runtime
from tests.integration.p4k12_review_specialist import (  # noqa: F401
    product_db, review_specialist, specialist, specialist_review_inputs,
)
from tests.integration.p4k12_review_student import start_student_case, student_review_db  # noqa: F401
from tests.unit.test_p4k09_battery_intent import ManagedTurn


pytestmark = pytest.mark.integration


def _match(*speakers, facts=()):
    details = {"speaker_ids": list(speakers)}
    if facts:
        details["fact_ids"] = list(facts)
    return "MATCH", details


def _submit(connect, as_id, text, decisions, *, replies, recipient=None):
    answers = {"SCENARIO_CONTROL": ("CONTINUE", None), **decisions}
    if recipient:
        answers["SCENARIO_AUDIENCE"] = ("MATCH", {"fragments": [{"text": text, "recipient_ids": [recipient]}]})
    adapter = ManagedTurn(decisions=answers, replies=replies)
    command = {
        "assessment_situation_id": as_id, "request_id": str(uuid4()), "turn_id": str(uuid4()),
        "content": text, "connection_factory": connect, "semantic_adapter": adapter,
        "character_adapter": adapter,
    }
    result = runtime.submit_turn_detached(**command)
    calls = list(adapter.calls)
    replay = runtime.submit_turn_detached(**command)
    assert replay["idempotent"] and replay["events"] == result["events"] and replay["turn"] == result["turn"]
    assert adapter.calls == calls
    with connect() as connection:
        persisted = runtime.trace(connection, as_id)
    participant_turn, = [turn for turn in persisted["turns"] if str(turn["turn_id"]) == command["turn_id"]]
    assert participant_turn["content_text"] == text
    events = {str(event["event_id"]): event for event in persisted["events"]}
    assert all(events[str(event["event_id"])]["payload_json"] == event["payload_json"] for event in result["events"])
    return result, adapter, persisted


def _event(step, rule):
    return [event for event in step["events"] if (
        rule == event["payload_json"].get("scenario_event_id")
        or rule in event["payload_json"].get("scenario_event_ids", ())
    )]


def _receipt(name, value):
    if directory := os.getenv("P4K12B_REVIEW_RECEIPTS"):
        output = Path(directory) / name
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(value, ensure_ascii=False, default=str, indent=2) + "\n", encoding="utf-8")


def _step(step, adapter):
    return {
        "turn_id": step["turn"]["turn_id"], "input": step["turn"]["content_text"],
        "sequence": step["turn"]["sequence_no"], "calls": adapter.calls,
        "idempotent_replay": True,
        "events": [{
            "id": str(row["event_id"]), "type": row["event_type"], "sequence": row["sequence_no"],
            "material_id": row["material_id"], "cause": row["cause_json"],
            "payload": {k: v for k, v in row["payload_json"].items() if k in {
                "scenario_event_id", "scenario_event_ids", "recipient_ids", "speaker_id", "response", "author_id",
            }},
        } for row in step["events"]],
    }


@pytest.mark.parametrize("delivered", [False, True], ids=["historical-no-M02", "alternative-M02"])
def test_spec01_document_reply_uses_the_actual_previous_delivery(
    product_db, review_specialist, specialist_review_inputs, delivered,
):
    fixture = specialist_review_inputs["SPEC.01"]
    as_id, saved = review_specialist("SPEC.01", fixture["fixed"])
    first, second, question = fixture["turns"]
    open_step, open_adapter, opened = _submit(product_db, as_id, first, {
        "E02_REPLY": _match("CUSTOMER", facts=("F04",)), "E05_NEXT_STEP": ("UNKNOWN", None),
    }, replies={"CUSTOMER": "Нужен более быстрый первый ответ поддержки."})
    assert "M02" not in opened["state"]["state_json"]["disclosed_materials"]
    prefix, prefix_adapter, before = _submit(product_db, as_id, second, {
        "E02_REPLY": _match("CUSTOMER", facts=("F01",)),
        "E05_NEXT_STEP": _match("assessee"),
        "E01_DOCUMENT": ("MATCH" if delivered else "NO_MATCH", None),
    }, replies={"CUSTOMER": "К пятнице нужен план. Дата внедрения пока открыта."})
    disclosures = before["state"]["state_json"]["disclosed_materials"]
    assert ("M02" in disclosures) is delivered
    delivery = _event(prefix, "E01_DOCUMENT")
    if delivered:
        document, = delivery
        assert document["event_type"] == "mandatory_update" and document["material_id"] == "M02"
        reply, = _event(prefix, "E02_REPLY")
        assert reply["sequence_no"] < document["sequence_no"]
        expected = next(row for row in fixture["fixed"]["candidate"]["Материалы"] if row["MaterialID"] == "M02")
        assert document["payload_json"]["content"] == {
            "material_id": "M02", "title": expected["Название"], "text": expected["Текст"],
        }
        assert document["payload_json"]["recipient_ids"] == ["assessee"]
    else:
        assert not delivery

    result, adapter, after = _submit(product_db, as_id, question, {
        "E02_REPLY": _match("CUSTOMER", facts=("F01",)), "E04_DOCUMENT_REPLY": _match("CUSTOMER"),
    }, replies={"CUSTOMER": ("Срок внедрения в черновике не согласован. К пятнице нужен план."
                             if delivered else "К пятнице нужен план. Дата внедрения пока открыта.")})
    assert ("E04_DOCUMENT_REPLY" in adapter.input) is delivered
    assert ("M02" in adapter.input["E02_REPLY"]["factual_context"]["data"]["public_materials"]) is delivered
    confirmation = _event(result, "E04_DOCUMENT_REPLY")
    assert bool(confirmation) is delivered
    if delivered:
        prompt = adapter.input["E04_DOCUMENT_REPLY"]
        assert prompt["factual_context"]["data"]["public_materials"]["M02"] == expected
        confirmation, = confirmation
        assert document["sequence_no"] < result["turn"]["sequence_no"] < confirmation["sequence_no"]
        assert confirmation["payload_json"]["recipient_ids"] == ["assessee"]
    assert not _event(result, "E01_DOCUMENT") and after["status"] == "active"
    assert len([row for row in after["events"] if row["event_type"] == "mandatory_update"
                and row["material_id"] == "M02"]) == int(delivered)
    _receipt(f"spec01-{'delivered' if delivered else 'historical'}.json", {
        "source": saved["review_source"], "status": after["status"], "materials_before_turn_3": disclosures,
        "steps": [_step(open_step, open_adapter), _step(prefix, prefix_adapter), _step(result, adapter)],
    })


@pytest.mark.parametrize("nika_trial", [False, True], ids=["historical-other-reader", "alternative-same-reader"])
def test_stud04_repeat_requires_a_saved_first_reaction_from_the_same_actor(
    student_review_db, specialist_review_inputs, nika_trial,
):
    fixture = specialist_review_inputs["STUD.04"]
    as_id, payload = start_student_case(student_review_db, fixture, case_id="CASE.STUD.04")
    connect = student_review_db
    steps = []
    nika_response = "Свой черновик в общий чат не выложу. Могу написать короткую просьбу без вложения."
    oleg_response = "В строке укажу, что могу помочь с формулировкой с 19:30 до 20:00 один раз на десять минут."
    prefix = (
        ("NIKA", {"R01": _match("NIKA")}, "Мне нужна помощь с формулировкой. Черновик всей группе не показываю."),
        ("OLEG", {"R02": _match("OLEG"), "R03": _match("OLEG"), "R05": ("UNKNOWN", None)},
         "Могу один раз помочь с формулировкой, с 19:30 до 20:00."),
        ("NIKA", {"R03": _match("NIKA"), "R04": (_match("NIKA") if nika_trial else ("NO_MATCH", None))}, nika_response),
        ("OLEG", {"R03": _match("OLEG"), "R05": _match("OLEG")}, oleg_response),
    )
    for text, (speaker, rules, response) in zip(fixture["turns"][:-1], prefix, strict=True):
        step, adapter, before = _submit(connect, as_id, text, rules, replies={speaker: response}, recipient=speaker)
        steps.append(_step(step, adapter))

    occurrences = before["state"]["state_json"]["student_rule_occurrences"]
    prior = {occurrence["speaker_id"]: occurrence for occurrence in occurrences
             if {"R04", "R05"}.intersection(occurrence["rule_ids"])}
    assert set(prior) == ({"NIKA", "OLEG"} if nika_trial else {"OLEG"})
    by_trigger = {row["cause_json"]["trigger_turn_id"]: row for row in before["events"]
                  if row["event_type"] == "character_response"}
    for speaker, occurrence in prior.items():
        event = by_trigger[occurrence["turn_id"]]
        assert event["payload_json"]["speaker_id"] == speaker
        assert event["payload_json"]["scenario_event_ids"] == occurrence["rule_ids"]
        assert event["payload_json"]["recipient_ids"] == ["assessee"]
    assert prior["OLEG"]["turn_id"] == steps[3]["turn_id"]
    if nika_trial:
        assert prior["NIKA"]["turn_id"] == steps[2]["turn_id"]

    step, adapter, after = _submit(connect, as_id, fixture["turns"][-1], {
        "R03": _match("NIKA"), "R04": ("UNKNOWN", None), "R06": _match("NIKA"),
    }, recipient="NIKA", replies={"NIKA": (
        "Олег, сможете помочь разобрать формулировку задания сегодня в 19:30? "
        "Десяти минут достаточно. Черновик не прикрепляю."
    )})
    assert ("R06" in adapter.input) is nika_trial
    candidate, = _event(step, "R03")
    assert candidate["payload_json"]["scenario_event_ids"] == (["R03", "R06"] if nika_trial else ["R03"])
    assert candidate["payload_json"]["speaker_id"] == "NIKA"
    assert candidate["payload_json"]["recipient_ids"] == ["assessee"]
    assert not [event for event in step["events"] if event["event_type"] == "information_transferred"]
    assert list(adapter.character_input) == ["NIKA"]
    history = [row["content_text"] for row in adapter.character_input["NIKA"][3]["dialogue_history"]]
    assert nika_response in history and oleg_response not in history
    if nika_trial:
        contexts = adapter.input["R06"]["factual_context"]["state"]["recipient_contexts"]
        assert list(contexts) == ["NIKA"]
        relevant = [row for row in contexts["NIKA"]["prior_rule_occurrences"] if "R04" in row["rule_ids"]]
        assert relevant == [prior["NIKA"]]
    design = payload["runtime_rules"]["battery_scenario"]
    assert design["ref"] == fixture["fixed"]["scenario"]
    assert after["status"] == "active"
    _receipt(f"stud04-{'same-reader' if nika_trial else 'historical'}.json", {
        "case_id": payload["case_id"], "case_version": payload["case_version"], "scenario": design["ref"],
        "status": after["status"], "saved_occurrences_before_turn_5": occurrences,
        "nika_received_oleg_private_history": oleg_response in history, "nika_received_own_trial": nika_response in history,
        "steps": [*steps, _step(step, adapter)],
    })
