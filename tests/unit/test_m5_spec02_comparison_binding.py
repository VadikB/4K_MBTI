"""Check the source-bound comparison before SPEC.02 is sent to either reviewer."""

from copy import deepcopy
import json

import pytest

from Api import m5_functional_generation_service as service
from Api.cycle_execution_manifest import M5_PARTICIPANT_GROUNDING_PACKAGE, M5_SPEC02_MATERIAL_RULES, ROOT
from Api.m5_spec02_comparison import bind
from tests.unit.test_m5_spec02_acceptance import ComparisonGateway, SCENARIO, snapshot_for_scenario


pytestmark = pytest.mark.unit
PERIOD = "1–30 сентября"
DURATION = "Средний срок проверки"
DURATION_UNIT = "рабочих дня на заявку"
QUALITY = "Доля заявок с полным следом проверки"
DURATION_REQUIREMENT = f"{DURATION} — не более 3,0 {DURATION_UNIT}."
QUALITY_REQUIREMENT = f"{QUALITY} — не менее 95 %."
TEMPLATE = (
    "Коллега, предложение. Рекомендую A заказчику, опираясь на показатель «{metric}» за {period}. "
    "У A {a_value} {unit} ({a_status}), у B {b_value} {unit} ({b_status})."
)


def comparison(metric, requirement, unit, a, b, *, b_period=PERIOD, status="подтверждено"):
    def source(value, period):
        return {"value": value, "status": status, "quote": f"{metric} за {period} — {value} {unit}, {status}."}

    return {"metric": metric, "requirement": requirement, "period": PERIOD, "unit": unit,
            "a": source(a, PERIOD), "b": source(b, b_period)}


def packet(m06, *rows):
    documents = {
        "M01": f"Заказчик, требования на сентябрь. {DURATION_REQUIREMENT} {QUALITY_REQUIREMENT}",
        "M02": f"Владелец A, прежний план. {DURATION} за {PERIOD} — 2,9 {DURATION_UNIT}, план.",
        "M03": "Владелец A, обновление. Прежний план M02 заменён. " + " ".join(row["a"]["quote"] for row in rows),
        "M04": "Владелец B, предложение. " + " ".join(row["b"]["quote"] for row in rows),
        "M06": m06,
    }
    return {"CaseID": "CASE.SPEC.02", "Материалы": [
        {"MaterialID": key, "Название": f"Документ {key}", "Текст": text} for key, text in documents.items()
    ]}


def test_wrong_current_comparison_uses_one_supported_alternate():
    duration = comparison(DURATION, DURATION_REQUIREMENT, DURATION_UNIT, "4,0", "3,5")
    quality = comparison(QUALITY, QUALITY_REQUIREMENT, "%", "96", "89", status="план")
    m06 = "Коллега, предложение. Рекомендую A, потому что 4,0 рабочих дня меньше 3,5."
    candidate = packet(m06, duration, quality)
    expected = deepcopy(candidate)
    expected["Материалы"][-1]["Текст"] = (
        "Коллега, предложение. Рекомендую A заказчику, опираясь на показатель «Доля заявок с полным следом "
        "проверки» за 1–30 сентября. У A 96 % (план), у B 89 % (план)."
    )

    assert bind(candidate, [duration, quality], TEMPLATE) == expected
    assert candidate["Материалы"][-1]["Текст"] == m06


def test_correct_arithmetic_cannot_use_the_old_plan_from_m02():
    duration = comparison(DURATION, DURATION_REQUIREMENT, DURATION_UNIT, "4,0", "3,5")
    stale = comparison(DURATION, DURATION_REQUIREMENT, DURATION_UNIT, "2,9", "3,5", status="план")
    stale["b"] = duration["b"]
    m06 = "Коллега, предложение. Рекомендую A, потому что его срок 2,9 меньше 3,5."
    candidate = packet(m06, duration)
    assert bind(candidate, [stale], TEMPLATE) is candidate

    stale["a"]["quote"] = stale["a"]["quote"].replace(", план.", ", устаревший план.")
    candidate_with_history = packet(m06, duration, stale)
    assert bind(candidate_with_history, [stale], TEMPLATE) is candidate_with_history


def test_current_lower_duration_is_an_advantage_on_the_same_basis():
    duration = comparison(DURATION, DURATION_REQUIREMENT, DURATION_UNIT, "2,6", "3,5")
    candidate = packet("Коллега, предложение. Рекомендую A.", duration)
    expected = deepcopy(candidate)
    expected["Материалы"][-1]["Текст"] = (
        "Коллега, предложение. Рекомендую A заказчику, опираясь на показатель «Средний срок проверки» "
        "за 1–30 сентября. У A 2,6 рабочих дня на заявку (подтверждено), "
        "у B 3,5 рабочих дня на заявку (подтверждено)."
    )

    assert bind(candidate, [duration], TEMPLATE) == expected


def test_numbers_from_different_periods_leave_m06_for_review():
    duration = comparison(DURATION, DURATION_REQUIREMENT, DURATION_UNIT, "2,6", "3,5", b_period="1–31 октября")
    m06 = "Коллега, предложение. Рекомендую A только по сроку."
    candidate = packet(m06, duration)
    next(row for row in candidate["Материалы"] if row["MaterialID"] == "M04")["Текст"] += (
        f" Сведения за {PERIOD} ещё сверяются."
    )

    assert bind(candidate, [duration], TEMPLATE) is candidate


def test_preparation_reviews_bound_m06_and_keeps_the_original_response():
    duration = comparison(DURATION, DURATION_REQUIREMENT, DURATION_UNIT, "4,0", "3,5")
    quality = comparison(QUALITY, QUALITY_REQUIREMENT, "%", "96", "89", status="план")
    raw_m06 = "Коллега, предложение. Рекомендую A, потому что 4,0 рабочих дня меньше 3,5."
    initial = {row["MaterialID"]: row["Текст"] for row in packet(raw_m06, duration, quality)["Материалы"]}

    class BasisGateway(ComparisonGateway):
        def chat_with_trace(self, messages, **kwargs):
            response = super().chat_with_trace(messages, **kwargs)
            if ":generation:" in kwargs["routing_key"]:
                response.content = json.dumps({"candidate_as": json.loads(response.content),
                                               "m06_comparisons": [duration, quality]}, ensure_ascii=False)
            return response

    snapshot = snapshot_for_scenario(
        SCENARIO, participant_grounding_package=ROOT / M5_PARTICIPANT_GROUNDING_PACKAGE,
        spec02_material_rules_path=ROOT / M5_SPEC02_MATERIAL_RULES,
    )
    gateway = BasisGateway(initial)
    result = service.prepare(snapshot, gateway)
    assert result["admitted_for_participant"] and result["repair"] is None
    [generation_call] = result["generation_operation"]["calls"]
    raw = json.loads(generation_call["response_content"])
    assert raw["m06_comparisons"] == [duration, quality]
    assert next(row["Текст"] for row in raw["candidate_as"]["Материалы"] if row["MaterialID"] == "M06") == raw_m06

    documents = {row["MaterialID"]: row["Текст"] for row in result["candidate_as"]["Материалы"]}
    bound_m06 = documents["M06"]
    assert QUALITY in bound_m06 and "96" in bound_m06 and "89" in bound_m06
    assert DURATION not in bound_m06 and "4,0" not in bound_m06
    assert all(documents[key] == initial[key] for key in ("M01", "M02", "M03", "M04"))
    dispatches = [data for _, _, data in gateway.calls if "review_dispatch" in data]
    assert {row["review_dispatch"]["reviewer"] for row in dispatches} == {"tester", "challenger"}
    for dispatch in dispatches:
        assert next(row["Текст"] for row in dispatch["candidate_as"]["Материалы"]
                    if row["MaterialID"] == "M06") == bound_m06
