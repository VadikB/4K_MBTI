"""Student scenario and reviewer inputs through the ordinary PM-03 service."""

from copy import deepcopy
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from Api import m5_functional_generation_service as service
from Api.assessment_start_readiness import functional_gate
from Api.cycle_execution_manifest import (
    BATTERY_V06_CASE_PACKAGE,
    BATTERY_V06_SCENARIO_PACKAGE,
    M5_BATTERY_PILOT_REVIEW_PACKAGES,
    M5_REVIEW_RESPONSE_PACKAGE,
    ROOT,
    STUDENT_BATTERY_BANK_VERSION,
    STUDENT_BATTERY_CASE_PACKAGE,
    STUDENT_BATTERY_REVIEW_PACKAGE,
    STUDENT_BATTERY_RUNTIME_PACKAGE,
    STUDENT_BATTERY_SCENARIO_PACKAGE,
    battery_scenario_ref,
    build_manifest,
    resolve_dependency,
)
from Api.m5_battery_scenario import plan_turn
from Api.m5_functional_tester import _locate_candidate_path
from Api.m5_passport_generation import load_bank_case, read_as_package
from Api.m5_rule_engine import CharacterReply, Decision, RuleOutcome


ORDERS = [
    ["M01", "M02", "M03"], ["M01", "M02", "M03"], ["M01", "M02", "M07", "M03", "M04"],
    ["M01", "M02"], ["M01", "M02", "M03"],
]


class StudentGateway:
    def __init__(self):
        self.calls = []

    def chat_with_trace(self, messages, **options):
        routing = options["routing_key"]
        payload = json.loads(messages[-1]["content"])
        self.calls.append((routing, deepcopy(messages), payload))
        if ":generation:" in routing:
            design = payload["scenario_contract"]
            passport = payload["case"]["Паспорт"]
            materials = passport["17 Сценарий Dialogue"]["17.2 Материалы и исходная доступность"]
            candidate = {
                "AssessmentSituationID": str(uuid4()), "Version": "qa.1", "Название": passport["2 Название"],
                "Применённые замены": [],
                "Материалы": [
                    {"MaterialID": material["ID"], "Название": material["Название"],
                     "Текст": material["Содержание или требования к содержанию"]}
                    for material in materials
                ],
                "Активные персонажи": [
                    {"CharacterID": role_id, "Имя": role["public_label"], "Текст": role["source"]}
                    for role_id, role in design["roles"].items()
                ],
                "Закрытые фиксированные факты": [],
                "IndicatorObservability": [
                    {"IndicatorID": row["indicator_id"], "Конкретное условие": row["observation_condition"],
                     "Форма проявления": row["observable_action"], "Дефект потери": row["validity_risk"]}
                    for row in payload["normative_indicator_targets"]
                ],
            }
            result = candidate
        else:
            definitions = (payload.get("applicability_plan") or {}).get("required_checks") or payload["protected_checks"]
            candidate = payload["candidate_as"]
            checks = []
            for check in definitions:
                path = next((path for path in check["finding_evidence_sections"]
                             if (found := _locate_candidate_path(candidate, path)) and found[1]),
                            "candidate_as/CaseID")
                checks.append({
                    "check_id": check["check_id"], "status": "PASS", "reason": "Управляемый ответ",
                    "evidence_paths": [path], "findings": [],
                    "adversarial_review": {"candidate_conflicts": [], "resolution": f"Проверено {path}"},
                })
            result = {"checks": checks}
            if "candidate_checksum" in payload:
                result["candidate_checksum"] = payload["candidate_checksum"]
        return SimpleNamespace(content=json.dumps(result, ensure_ascii=False), sent={"messages": messages},
                               provider={"finish_reason": "stop"})


def student_snapshot(number):
    case, bank = load_bank_case(f"CASE.STUD.{number:02d}", ROOT / STUDENT_BATTERY_CASE_PACKAGE)
    return service.build_passport_snapshot(
        case_version=case, profile={"base_role": "student", "user_context": {}},
        operation_id=f"student-{number}", synthetic=True, selected_base_role="student",
        as_package=ROOT / STUDENT_BATTERY_REVIEW_PACKAGE, battery_scenario_package=ROOT / STUDENT_BATTERY_SCENARIO_PACKAGE,
        review_response_package=ROOT / M5_REVIEW_RESPONSE_PACKAGE, package_ref=bank,
    )


@pytest.mark.parametrize("number", range(1, 6))
def test_neutral_student_preparation_and_pinned_reviews(number):
    snapshot = student_snapshot(number)
    gateway = StudentGateway()
    result = service.prepare(snapshot, gateway)
    assert result["admitted_for_participant"], result["tester"]["aggregation"]
    trace = service.build_persistence_trace(snapshot, result)
    functional_gate(trace, operation_id=snapshot["operation_id"])
    presentation = result["compiled_case"]["participant_presentation"]
    assert presentation["introduction"] == snapshot["battery_scenario"]["introduction"]
    assert [item["material_id"] for item in presentation["initial_materials"]] == ORDERS[number - 1]
    assert result["compiled_case"]["base_role"] == "student"
    generation = next(payload for route, _, payload in gateway.calls if ":generation:" in route)
    assert generation["profile"]["user_context"] == {}
    assert "participant_grounding" not in generation
    indicator_checks = {item["source_ref"]["indicator_id"]: item for item in snapshot["applicability_plan"]["required_checks"]
                        if item["check_id"].startswith("indicator:")}
    assert len(indicator_checks) == [8, 7, 8, 7, 9][number - 1]
    for row in snapshot["case_version"]["indicator_targets"]:
        check = indicator_checks[row["indicator_id"]]
        assert check["source_ref"]["locations"][0] == row["source"]
        assert check["requirement"]["opportunity"] == row["observation_condition"]


def test_student_cycle_fixes_distinct_paths_alongside_specialist_cycle():
    specs = [
        ("sale", "0.9-pilot.1", M5_BATTERY_PILOT_REVIEW_PACKAGES["7.0.0"], BATTERY_V06_CASE_PACKAGE,
         BATTERY_V06_SCENARIO_PACKAGE),
        ("student", STUDENT_BATTERY_BANK_VERSION + "-pilot.1", STUDENT_BATTERY_REVIEW_PACKAGE,
         STUDENT_BATTERY_CASE_PACKAGE, STUDENT_BATTERY_SCENARIO_PACKAGE),
    ]
    manifests = []
    for role, version, review, bank, scenario in specs:
        manifest, checksum = build_manifest(
            profile_ref={"id": role, "version": "1", "checksum": role}, selected_role_ref={"code": role},
            target_set_checksum=role, parameter_sources={}, catalog_ref={
                "battery_pilot": True, "package_version": version,
                "review_package": read_as_package(ROOT / review)[2]["protocol_package"] | {"path": review},
                "scenario_ref": battery_scenario_ref(scenario),
            }, dependencies={},
        )
        manifests.append((manifest, checksum))
        assert resolve_dependency(manifest, checksum, "m5_functional_package") == ROOT / bank
        assert resolve_dependency(manifest, checksum, "m5_battery_scenario") == ROOT / scenario
        assert resolve_dependency(manifest, checksum, "m5_functional_as") == ROOT / review
    old, new = manifests
    assert resolve_dependency(*old, "m5_battery_scenario") == ROOT / BATTERY_V06_SCENARIO_PACKAGE
    assert resolve_dependency(*new, "m5_functional_runtime") == ROOT / STUDENT_BATTERY_RUNTIME_PACKAGE
    assert "m5_participant_grounding" in old[0]["dependencies"]
    assert "m5_participant_grounding" not in new[0]["dependencies"]


class ScenarioAdapter:
    def __init__(self):
        self.answers = {}
        self.cards = {}
        self.histories = {}
        self.reaction_rules = {}

    def decide(self, *, rule, text, turn_id, context):
        code, details = self.answers.get(rule["rule_id"], ("NO_MATCH", None))
        outcome = RuleOutcome.TRUE if code in rule["true_codes"] else RuleOutcome.FALSE
        return Decision(outcome, code, "Управляемый ответ", (turn_id,), details=details)

    def respond(self, *, material, character, text, turn_id, context):
        speaker = character["character_id"]
        self.cards[speaker] = character
        self.histories[speaker] = context["dialogue_history"]
        self.reaction_rules[speaker] = material["reaction_rule"]["rules"]
        return CharacterReply("COMPLETED", "Уточнение в пределах полученного вопроса.", "controlled")


def turn(number, text, answers, *, disclosed=(), prior_events=()):
    snapshot = student_snapshot(number)
    design = snapshot["battery_scenario"]
    result = service.prepare(snapshot, StudentGateway())
    assert result["admitted_for_participant"]
    rules = result["execution_rules"]["cases"][f"CASE.STUD.{number:02d}"]
    payload = {"runtime_rules": rules, "characters": [
        {"character_id": row["character_id"], "closed_card": row["content"]} for row in rules["characters"]
    ]}
    adapter = ScenarioAdapter()
    adapter.answers = {"SCENARIO_CONTROL": ("CONTINUE", None), **answers}
    plan = plan_turn(
        payload, {"disclosed_materials": [*design["start_ids"], *disclosed], "dialogue_history": [],
                  "student_rule_occurrences": list(prior_events)},
        text=text, turn_id=str(uuid4()), semantic=adapter, character=adapter,
    )
    return plan, adapter


def test_written_case_requests_source_independently_and_submits_without_characters():
    text = "Покажите техническую справку."
    outcome = {"R01": ("MATCH", None)}
    opened, adapter = turn(2, text, outcome)
    repeated, _ = turn(2, text, outcome, disclosed=("M04",))
    ended, _ = turn(2, "Передаю окончательное заключение.", {"SCENARIO_CONTROL": ("FINAL", None)})
    assert [rule["delivery_id"] for rule in opened.deliveries] == ["M04"]
    assert not opened.replies and not adapter.cards
    assert repeated.replies[0].rule_ids == ("R01",) and not repeated.deliveries
    assert ended.ending == "FINAL" and not ended.deliveries and not ended.replies


@pytest.mark.parametrize(("prefix", "recipients", "reply_recipients"), [
    ("", ["NINA"], ("assessee",)),
    ("Всем: ", ["NINA", "TIMUR"], ("TIMUR", "assessee")),
    ("Всем: Нина, только для тебя вопрос: ", ["NINA"], ("assessee",)),
])
def test_student_question_checks_trigger_before_reply_and_keeps_addressing(prefix, recipients, reply_recipients):
    text = prefix + "Нина, преподаватель уточнял, что должно быть готово к пятнице и в каком виде?"
    plan, adapter = turn(1, text, {
        "SCENARIO_AUDIENCE": ("MATCH", {"fragments": [{"text": text, "recipient_ids": recipients}]}),
        "R01": ("MATCH", {"speaker_ids": ["NINA"]}),
    })
    audience = plan.decisions["SCENARIO_AUDIENCE"][0]["condition"]
    assert "«Всем:», укажи всех собеседников общего чата" in audience
    assert "просьба о личном сообщении ограничивает соответствующий фрагмент" in audience
    condition = plan.decisions["R01"][0]["condition"]
    assert "Реакция на этот ход ещё не создана" in condition["instruction"]
    assert "проверь его наличие" in condition["instruction"]
    assert "ожидаемом результате задания" in condition["passport_rule"]["При каком условии"]
    assert "Что происходит" not in condition["passport_rule"]
    assert "часть M04" in adapter.reaction_rules["NINA"][0]["Что происходит"]
    assert [(reply.speaker, reply.recipients, reply.rule_ids) for reply in plan.replies] == [
        ("NINA", reply_recipients, ("R01",)),
    ]
    assert set(adapter.cards) == {"NINA"}
    assert {row["MaterialID"] for row in adapter.cards["NINA"]["known_facts"]} == {"M01", "M02", "M03", "M04"}


def test_case03_distinguishes_a_partial_answer_from_a_delivered_document():
    text = "Артём, какое число получилось?"
    base = {"SCENARIO_AUDIENCE": ("MATCH", {"fragments": [{"text": text, "recipient_ids": ["ARTEM"]}]})}
    partial, _ = turn(3, text, {**base, "R03": ("REPLY", {"speaker_ids": ["ARTEM"]})})
    assert [reply.speaker for reply in partial.replies] == ["ARTEM"]
    assert not partial.deliveries
    text = "Всем: Артём, отправь полную сводку в общий чат."
    delivered, _ = turn(3, text, {
        "SCENARIO_AUDIENCE": ("MATCH", {"fragments": [{"text": text, "recipient_ids": ["ARTEM", "DASHA"]}]}),
        "R03": ("MATCH", {"recipient_ids": ["assessee", "DASHA"]}),
        "R03:delivery_audience": ("MATCH", None),
    })
    assert [(rule["delivery_id"], rule["recipient_ids"]) for rule in delivered.deliveries] == [
        ("M06", ["assessee", "DASHA"]),
    ]


@pytest.mark.parametrize(("outcome", "text"), [
    ("NO_MATCH", "Артём, пришли мне сводку лично."),
    ("UNKNOWN", "Артём, пришли мне сводку лично."),
    ("NO_MATCH", "Всем: Артём, это конфиденциально; пришли сводку отдельным каналом."),
])
def test_case03_requires_explicit_permission_to_share_a_private_document(outcome, text):
    plan, _ = turn(3, text, {
        "SCENARIO_AUDIENCE": ("MATCH", {"fragments": [{"text": text, "recipient_ids": ["ARTEM"]}]}),
        "R03": ("MATCH", {"recipient_ids": ["assessee", "DASHA"], "text": text}),
        "R03:delivery_audience": (outcome, None),
    })
    assert "R03:delivery_audience" in plan.decisions
    assert not plan.deliveries


def test_case04_conditional_opportunity_requires_a_concrete_reaction():
    text = "Ника, попробуйте отправить просьбу по этому образцу."
    decisions = {
        "SCENARIO_AUDIENCE": ("MATCH", {"fragments": [{"text": text, "recipient_ids": ["NIKA"]}]}),
        "R03": ("MATCH", {"speaker_ids": ["NIKA"]}),
        "R04": ("MATCH", {"speaker_ids": ["NIKA"]}),
        "R06": ("MATCH", {"speaker_ids": ["NIKA"]}),
        "STUDENT_OPPORTUNITY:K3.I10:NIKA": ("MATCH", None),
        "STUDENT_OPPORTUNITY:K3.I11:NIKA": ("NO_MATCH", None),
    }
    probed, _ = turn(4, text, decisions)
    assert probed.replies[0].occurred_rule_ids == ("R03", "R04")
    assert probed.replies[0].opportunity_ids == ("K3.I10",)
    premature_end, _ = turn(4, "Передаю окончательный вариант.", {"SCENARIO_CONTROL": ("FINAL", None)})
    assert premature_end.ending == "FINAL"
    assert not any(reply.opportunity_ids for reply in premature_end.replies)


def test_case05_final_keeps_the_two_audiences_distinct():
    text = "Марина, предлагаю вариант C только при подтверждении помощника."
    plan, adapter = turn(5, text, {
        "SCENARIO_CONTROL": ("FINAL", None),
        "SCENARIO_AUDIENCE": ("MATCH", {"fragments": [{"text": text, "recipient_ids": ["MARINA"]}]}),
        "R02": ("MATCH", {"speaker_ids": ["MARINA"]}),
        "R05": ("MATCH", {"speaker_ids": ["DANIIL"]}),
    })
    assert plan.ending == "FINAL"
    assert [(reply.speaker, reply.recipients, reply.rule_ids) for reply in plan.replies] == [
        ("MARINA", ("assessee",), ("R02",)),
    ]
    assert set(adapter.cards) == {"MARINA"}
