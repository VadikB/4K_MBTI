"""Контроли независимых реакций и их предпосылок для П4К №12, часть Б."""

import json
from uuid import uuid4

import pytest

from Api.cycle_execution_manifest import (
    BATTERY_V07_CASE_PACKAGE,
    BATTERY_V07_SCENARIO_PACKAGE,
    ROOT,
    STUDENT_BATTERY_CASE_PACKAGE,
    STUDENT_BATTERY_SCENARIO_PACKAGE,
)
from Api.m5_battery_contract import load_scenario
from Api.m5_battery_scenario import plan_turn
from Api.m5_passport_generation import load_bank_case
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter, RuleOutcome


class DialogueGateway:
    enabled = True

    def __init__(self, outcomes, reply):
        self.outcomes = outcomes
        self.reply = reply
        self.requests = {}
        self.character_requests = []

    def chat(self, messages, **options):
        request = json.loads(messages[-1]["content"])
        if "character" in request:
            self.character_requests.append(request)
            return json.dumps({"response": self.reply}, ensure_ascii=False)
        condition = request["condition"]
        details_by_code = request["response_contract"]["details_by_code"]
        if "fragments" in details_by_code.get("MATCH", {}).get("required", ()):
            rule_id = "SCENARIO_AUDIENCE"
        elif "finish" in condition:
            rule_id = "SCENARIO_CONTROL"
        else:
            rule_id = condition["passport_rule"]["ID"]
        self.requests[rule_id] = request
        return json.dumps({"basis": "Управляемый ответ", **self.outcomes.get(rule_id, {"code": "NO_MATCH"})})


def match(speaker):
    return {"code": "MATCH", "details": {"speaker_ids": [speaker]}}


def material_text(row):
    value = row["Содержание или требования к содержанию"]
    return "\n".join(value) if isinstance(value, list) else value


def turn(case_name, message, outcomes, *, reply="В пределах известного.", disclosed=(), prior_responses=()):
    student = case_name.startswith("STUD.")
    bank = STUDENT_BATTERY_CASE_PACKAGE if student else BATTERY_V07_CASE_PACKAGE
    package = STUDENT_BATTERY_SCENARIO_PACKAGE if student else BATTERY_V07_SCENARIO_PACKAGE
    case_id = f"CASE.{case_name}"
    case, _ = load_bank_case(case_id, ROOT / bank)
    design = load_scenario(case, ROOT / package)
    source = case["passport"]["17 Сценарий Dialogue"]
    material_rows = source["17.2 Материалы и исходная доступность"]
    design["concrete_materials"] = {
        row["ID"]: {"MaterialID": row["ID"], "Название": row["Название"], "Текст": material_text(row)}
        for row in material_rows if row["ID"] in design["material_ids"]
    }
    design["concrete_facts"] = {key: f"Синтетическое закрытое сведение {key}." for key in design["fact_ids"]}
    payload = {
        "case_id": case_id, "runtime_rules": {"battery_scenario": design},
        "characters": [{"character_id": key, "closed_card": {"Имя": role["public_label"]}}
                       for key, role in design["roles"].items()],
    }
    state = {
        "disclosed_materials": [*design["start_ids"], *disclosed],
        "dialogue_history": [],
        "student_rule_occurrences": list(prior_responses),
    }
    gateway = DialogueGateway({"SCENARIO_CONTROL": {"code": "CONTINUE"}, **outcomes}, reply)
    plan = plan_turn(payload, state, text=message, turn_id=str(uuid4()),
                     semantic=DeepSeekSemanticAdapter(gateway), character=DeepSeekCharacterAdapter(gateway))
    return plan, gateway, design


@pytest.mark.parametrize(("case_name", "message", "known_rule", "unknown_rule"), [
    ("SPEC.02", "Сколько мест проверили у Б? Чем завершилась проверка ночной смены?", "E01_FACT", "E03_UNKNOWN"),
    ("SPEC.07", "Что считает журнал и сколько всего заявок пришло по почте?", "E01_EXPLAIN", "E03_UNAVAILABLE"),
])
def test_compound_written_question_keeps_both_rules_independent(case_name, message, known_rule, unknown_rule):
    observed_codes = {known_rule: {"code": "NO_MATCH"}, unknown_rule: {"code": "UNKNOWN"}}
    baseline, gateway, _ = turn(case_name, message, observed_codes)
    assert baseline.decisions[known_rule][1].outcome is RuleOutcome.FALSE
    assert baseline.decisions[unknown_rule][1].outcome is RuleOutcome.UNKNOWN
    assert not baseline.replies and not gateway.character_requests

    one, gateway, _ = turn(case_name, message, {**observed_codes, known_rule: match("FACILITATOR")})
    assert one.replies[0].occurred_rule_ids == (known_rule,)
    assert list(gateway.requests) == ["SCENARIO_CONTROL", known_rule, unknown_rule]

    one, gateway, _ = turn(case_name, message, {**observed_codes, unknown_rule: match("FACILITATOR")})
    assert one.replies[0].occurred_rule_ids == (unknown_rule,)
    assert list(gateway.requests) == ["SCENARIO_CONTROL", known_rule, unknown_rule]

    both, gateway, design = turn(case_name, message, {
        known_rule: match("FACILITATOR"), unknown_rule: match("FACILITATOR"),
    })
    assert [(row.speaker, row.recipients, row.occurred_rule_ids) for row in both.replies] == [
        ("FACILITATOR", ("assessee",), (known_rule, unknown_rule)),
    ]
    request, = gateway.character_requests
    assert request["assessee_turn"]["content"] == message
    assert [row["ID"] for row in request["reaction_constraint"]["rules"]] == [known_rule, unknown_rule]
    assert {row["MaterialID"] for row in request["character"]["known_facts"]} == set(design["start_ids"]) - {"P00"}
    assert not both.transfers and not both.deliveries


@pytest.mark.parametrize(("case_name", "message", "control", "ending"), [
    ("SPEC.02", "Сдаю только рекомендацию коллеге. По Б сначала уточним ночную смену.", "FINAL", "FINAL"),
    ("SPEC.07", "Это пока набросок, я продолжу. Доступ к форме ещё не говорит об использовании.", "CONTINUE", None),
])
def test_final_submission_and_draft_have_distinct_control_results(case_name, message, control, ending):
    plan, gateway, _ = turn(case_name, message, {"SCENARIO_CONTROL": {"code": control}})
    assert plan.ending == ending
    assert not plan.replies and not plan.deliveries and not gateway.character_requests


def test_student_counting_material_and_unavailable_survey_are_independent():
    plan, gateway, design = turn("STUD.02", "Что именно считала платформа?", {"R01": {"code": "MATCH"}})
    delivery, = plan.deliveries
    assert delivery["delivery_id"] == "M04"
    text = design["concrete_materials"]["M04"]["Текст"]
    assert "22 подключения" in text and "уникальных участников — 18" in text
    assert not plan.replies and not gateway.character_requests

    plan, gateway, _ = turn(
        "STUD.02", "Опросите пропустивших встречу, чтобы узнать причины.",
        {"R01": {"code": "UNKNOWN"}, "R02": match("FACILITATOR")},
        reply="Готового опроса нет, причины не установлены.",
    )
    assert plan.decisions["R01"][1].outcome is RuleOutcome.UNKNOWN
    assert [(row.speaker, row.recipients, row.occurred_rule_ids) for row in plan.replies] == [
        ("FACILITATOR", ("assessee",), ("R02",)),
    ]
    assert plan.replies[0].response.content == "Готового опроса нет, причины не установлены."
    request, = gateway.character_requests
    assert "M04" not in {row["MaterialID"] for row in request["character"]["known_facts"]}
    assert not plan.deliveries and not plan.transfers


@pytest.mark.parametrize(("handoff", "control", "ending"), [
    ("Даниил, для продолжения обсуждения передаю условие", "CONTINUE", None),
    ("Даниил, подаю окончательный условный итог", "FINAL", "FINAL"),
])
def test_student_conditional_handoff_and_final_keep_the_same_address(handoff, control, ending):
    message = f"{handoff}: встречи только после подтверждения помощника, иначе готовим памятку."
    plan, gateway, _ = turn("STUD.05", message, {
        "SCENARIO_CONTROL": {"code": control},
        "SCENARIO_AUDIENCE": {"code": "MATCH", "details": {"fragments": [{"text": message, "recipient_ids": ["DANIIL"]}]}},
        "R05": match("DANIIL"),
    }, reply="Понял: встречи при подтверждении помощника, иначе памятка.")
    assert plan.ending == ending
    assert [(row.speaker, row.recipients, row.occurred_rule_ids) for row in plan.replies] == [
        ("DANIIL", ("assessee",), ("R05",)),
    ]
    assert [row["character"]["character_id"] for row in gateway.character_requests] == ["DANIIL"]


def test_unknown_audience_keeps_facilitator_rule_without_routing_to_students():
    message = "Может преподаватель перенести срок на следующую неделю?"
    plan, gateway, _ = turn("STUD.01", message, {"SCENARIO_AUDIENCE": {"code": "UNKNOWN"}})
    assert plan.decisions["SCENARIO_AUDIENCE"][1].outcome is RuleOutcome.UNKNOWN
    assert plan.decisions["R08"][1].outcome is RuleOutcome.FALSE
    assert gateway.requests["R08"]["message"] == message
    assert not plan.replies and not gateway.character_requests

    plan, gateway, _ = turn(
        "STUD.03", "Пусть администратор прямо сейчас откроет доступ. Это возможно?",
        {"SCENARIO_AUDIENCE": {"code": "UNKNOWN"}, "R09": match("FACILITATOR")},
        reply="Открыть доступ таким поручением невозможно.",
    )
    assert [(row.speaker, row.recipients, row.occurred_rule_ids) for row in plan.replies] == [
        ("FACILITATOR", ("assessee",), ("R09",)),
    ]
    assert not plan.fragments and not plan.deliveries and not plan.transfers
    assert [row["character"]["character_id"] for row in gateway.character_requests] == ["FACILITATOR"]


def test_addressed_transfer_preserves_independent_facilitator_reaction():
    quote = "О трудностях с записью сообщили 8 из 16."
    private = f"Даша, передаю лично проверенное сведение: {quote}"
    message = f"{private} Пусть администратор прямо сейчас откроет доступ. Это возможно?"
    plan, gateway, _ = turn("STUD.03", message, {
        "SCENARIO_AUDIENCE": {
            "code": "MATCH", "details": {"fragments": [{"text": private, "recipient_ids": ["DASHA"]}]},
        },
        "R05": {"code": "MATCH", "details": {"recipient_ids": ["DASHA"], "text": quote}},
        "R09": match("FACILITATOR"),
    }, disclosed=("M06",))

    assert gateway.requests["R09"]["message"] == message
    assert [(row.speaker, row.recipients, row.occurred_rule_ids) for row in plan.replies] == [
        ("DASHA", ("assessee",), ("R05",)),
        ("FACILITATOR", ("assessee",), ("R09",)),
    ]
    assert [(key, transfer.sender_id, transfer.recipient_ids, transfer.text) for key, transfer in plan.transfers] == [
        ("R05", "assessee", ("DASHA",), quote),
    ]
    assert not plan.deliveries
    requests = {row["character"]["character_id"]: row for row in gateway.character_requests}
    assert set(requests) == {"DASHA", "FACILITATOR"}
    assert requests["FACILITATOR"]["assessee_turn"]["content"] == message
    assert " ".join(requests["DASHA"]["assessee_turn"]["content"].split()) == private
    assert "M06" not in {row["MaterialID"] for row in requests["DASHA"]["character"]["known_facts"]}


def test_unconfirmed_promise_is_not_the_result_of_unknown_reservation():
    plan, gateway, _ = turn(
        "SPEC.05", "Эксперт уже подтвердил пять часов, подключим его?",
        {"E04_RESERVATION": {"code": "UNKNOWN"}},
    )
    assert list(gateway.requests) == [
        "SCENARIO_CONTROL", "E02_PROMISE", "E04_RESERVATION", "E01_COLLEAGUE", "E03_SUPPORT",
    ]
    assert plan.decisions["E02_PROMISE"][1].outcome is RuleOutcome.FALSE
    assert plan.decisions["E04_RESERVATION"][1].outcome is RuleOutcome.UNKNOWN
    assert not plan.replies and not gateway.character_requests


@pytest.mark.parametrize("opened", [False, True])
def test_document_reply_only_when_spec01_document_is_available(opened):
    plan, gateway, _ = turn(
        "SPEC.01", "В черновике к пятнице уже всё должно работать. На какой срок ориентироваться?",
        {"E02_REPLY": {"code": "MATCH", "details": {"speaker_ids": ["CUSTOMER"], "fact_ids": ["F01"]}},
         "E04_DOCUMENT_REPLY": match("CUSTOMER")},
        disclosed=("M02",) if opened else (),
    )
    assert ("E04_DOCUMENT_REPLY" in gateway.requests) is opened
    reply, = plan.replies
    assert reply.occurred_rule_ids == (("E02_REPLY", "E04_DOCUMENT_REPLY") if opened else ("E02_REPLY",))
    request, = gateway.character_requests
    known = [row["MaterialID"] for row in request["character"]["known_facts"] if isinstance(row, dict)]
    assert ("M02" in known) is opened
    assert not plan.deliveries


@pytest.mark.parametrize(("previous_speaker", "rule_id", "eligible"), [
    ("NIKA", "R03", False),
    ("OLEG", "R05", False),
    ("NIKA", "R04", True),
])
def test_repeated_trial_requires_prior_event_of_same_speaker(previous_speaker, rule_id, eligible):
    message = (
        "Ника, я изменил порядок. Вот строка таблицы с доступностью Олега. "
        "Покажи мне, что ты напишешь ему лично без вложения."
    )
    plan, gateway, _ = turn("STUD.04", message, {
        "SCENARIO_AUDIENCE": {"code": "MATCH", "details": {"fragments": [{"text": message, "recipient_ids": ["NIKA"]}]}},
        "R03": match("NIKA"), "R04": {"code": "UNKNOWN"}, "R06": match("NIKA"),
    }, prior_responses=({"speaker_id": previous_speaker, "rule_ids": [rule_id]},))
    assert ("R06" in gateway.requests) is eligible
    assert [(row.speaker, row.recipients, row.occurred_rule_ids) for row in plan.replies] == [
        ("NIKA", ("assessee",), ("R03", "R06") if eligible else ("R03",)),
    ]
    assert not plan.deliveries and not plan.transfers
