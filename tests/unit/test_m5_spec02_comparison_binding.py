"""The model's M06 must reach independent review and participant presentation verbatim."""

import json

import pytest

from Api import m5_functional_generation_service as service
from Api.cycle_execution_manifest import M5_PARTICIPANT_GROUNDING_PACKAGE, M5_SPEC02_MATERIAL_RULES_V1, ROOT
from tests.unit.test_m5_spec02_acceptance import (
    M03, M04, M06, ComparisonGateway, SCENARIO, advantage_verdicts, snapshot_for_scenario,
)


pytestmark = pytest.mark.unit
PERIOD = "1–30 сентября 2025"
POSITIVE_PERIOD = "1–30 ноября 2025"
METRIC = "Доля заявок с полным следом проверки"
REQUIREMENT = f"{METRIC} — не менее 85 %."
ALL = "Доля рассчитана среди всех заявок потока."
SELECTED = "Доля рассчитана среди отобранных для сверки заявок."
PLAN = "плановое значение"
VERIFIED = "подтверждено"
UNVERIFIED = "не подтверждено"
ROLES = {"tester", "challenger"}


def measurement(value, status, basis=ALL, *, period=PERIOD):
    return {"value": value, "status": status,
            "quote": f"{METRIC} за {period} — {value} %, {status}. {basis}"}


def comparison(a, b, *, period=PERIOD):
    return {"metric": METRIC, "requirement": REQUIREMENT, "period": period, "unit": "%", "a": a, "b": b}


@pytest.fixture(scope="module")
def snapshot():
    return snapshot_for_scenario(
        SCENARIO, participant_grounding_package=ROOT / M5_PARTICIPANT_GROUNDING_PACKAGE,
        spec02_material_rules_path=ROOT / M5_SPEC02_MATERIAL_RULES_V1,
    )


class ArchivedComparisonGateway(ComparisonGateway):
    """Return the saved envelope format with an auxiliary pair that must never rewrite M06."""

    def __init__(self, initial, repaired, *, basis, findings_by_text):
        super().__init__(initial, repaired, findings_by_text=findings_by_text)
        self.basis = basis

    def chat_with_trace(self, messages, **kwargs):
        response = super().chat_with_trace(messages, **kwargs)
        if ":generation:" in kwargs["routing_key"]:
            response.content = json.dumps({"candidate_as": json.loads(response.content),
                                           "m06_comparisons": self.basis}, ensure_ascii=False)
        return response


def _material_texts(candidate):
    return {row["MaterialID"]: row["Текст"] for row in candidate["Материалы"] if row["MaterialID"] != "P00"}


def _document_texts(documents):
    return {material_id: text for material_id, text in documents.items() if material_id != "P00"}


def _assert_generation_and_reviews(gateway, generated, reviewed, documents, basis, review_round):
    [call] = generated["calls"]
    response = json.loads(call["response_content"])
    assert response["m06_comparisons"] == basis
    assert _material_texts(response["candidate_as"]) == _document_texts(documents)
    requests = [request for _, _, request in gateway.calls
                if (request.get("review_dispatch") or {}).get("round") == review_round]
    assert {request["review_dispatch"]["reviewer"] for request in requests} == ROLES
    for request in requests:
        assert _material_texts(request["candidate_as"]) == _document_texts(documents)
    assert service.review_dispatches_match(
        reviewed, candidate_sha256=reviewed["candidate_checksum"], review_round=review_round,
    )


def comparison_packet(case, source_a, source_b, following_m03, provider_advantage):
    m06 = f"\nКоллега, v1 от 6 октября.\n\n{provider_advantage}\n  "
    if case == "valid":
        return _positive_packet(m06)

    m03 = f"Владелец A, v2. {source_a['quote']} {following_m03}".strip()
    documents = {"M01": f"Заказчик, требования на сентябрь. {REQUIREMENT} {ALL}",
                 "M03": m03, "M04": f"Владелец B, v1. {source_b['quote']}", "M06": m06}
    if case == "unconfirmed":
        source_a = {**source_a, "status": VERIFIED}
    return documents, [comparison(source_a, source_b)]


def _positive_packet(m06):
    period = POSITIVE_PERIOD
    check = "Полный след проверки означает, что в журнале есть дата начала, дата закрытия и подписанное подтверждение проверки."
    volume = "Общая плановая база A и B — 2 400 заявок, которые будут закрыты в этот период."
    awaiting_measurement = "Фактические значения ноября ещё не измерены."
    old, current, other = (measurement(value, PLAN, period=period) for value in ("92", "89", "85"))
    documents = {
        "M01": f"Запрос заказчика, v1 от 1 октября 2025. Результат нужен за {period}. {REQUIREMENT} {ALL} "
               f"{check} {volume} Ответ о выборе подхода нужен к 10 октября. "
               "Возможность обеспечить проверку в полном объёме ещё нужно согласовать с владельцем процесса.",
        "M02": f"Владелец A, v1 от 2 октября 2025. Исходный план для ноября. {old['quote']} {check} {volume} "
               f"Основание прогноза — первоначальный график работы и полный состав проверяющих. {awaiting_measurement}",
        "M03": "Владелец A, v2 от 3 октября 2025. История версий, далее дословно отозванная запись из M02. "
               f"{old['quote']} Первоначальный план 92 % отозван по обновлённому графику работы. "
               f"Действующий план A с 3 октября 2025. {current['quote']} {check} {volume} "
               "Основание прогноза — обновлённый график после сокращения времени на фиксацию подтверждений. "
               f"{awaiting_measurement}",
        "M04": f"Владелец B, v1 от 4 октября 2025. Действующий план B. {other['quote']} {check} {volume} "
               f"Основание прогноза — график проверяющих B и время на фиксацию подтверждений. {awaiting_measurement}",
        "M05": "Проверяющий, v1 от 5 октября 2025. Самостоятельная проверка B за 1–30 сентября 2025 завершена. "
               "В выборке из 100 закрытых заявок с подписанными подтверждениями сверил даты начала и закрытия. "
               "Проверка показывает состояние записей только в сентябрьской выборке. "
               "Она не подтверждает план B на ноябрь или доступность проверяющих в ноябре. "
               "Следующая сверка графика назначена на 9 октября.",
        "M06": m06,
    }
    return documents, [comparison(a, other, period=period) for a in (old, current)]


@pytest.mark.parametrize(("case", "source_a", "source_b", "following_m03", "provider_advantage", "finding"), [
    pytest.param("revoked", measurement("92", PLAN), measurement("85", PLAN),
                 f"Первоначальный план 92 % отозван. {measurement('81', VERIFIED)['quote']}",
                 "Рекомендую A за 92 % из M03 против 85 % из M04.",
                 ("SUPERSEDED_ADVANTAGE", "После отзыва 92 % действующие 81 % у A ниже 85 % у B."),
                 id="revoked-92-before-current-81"),
    pytest.param("unconfirmed", measurement("94", UNVERIFIED), measurement("85", VERIFIED), "",
                 "Рекомендую A. Результат 94 % из M03 не подтверждён, но считаю его преимуществом против 85 % из M04.",
                 ("UNSUPPORTED_ADVANTAGE", "94 % у A не подтверждены, а 85 % у B подтверждены."),
                 id="negated-confirmation"),
    pytest.param("denominator", measurement("92", VERIFIED, SELECTED), measurement("85", VERIFIED), "",
                 "Рекомендую A по 92 % среди отобранных заявок из M03 против 85 % среди всех из M04.",
                 ("UNSUPPORTED_ADVANTAGE", "Доли посчитаны среди отобранных и среди всех заявок."),
                 id="different-denominator"),
    pytest.param("valid", None, None, None,
                 "Рекомендую A по действующему плану 89 % из M03 против 85 % из M04. Прежний план 92 % отозван.",
                 None, id="valid-with-history"),
])
def test_m06_reaches_both_reviewers_as_returned_by_the_model(
    snapshot, case, source_a, source_b, following_m03, provider_advantage, finding,
):
    initial, basis = comparison_packet(case, source_a, source_b, following_m03, provider_advantage)
    m03, m06 = initial["M03"], initial["M06"]

    repaired = None
    findings_by_text = {}
    if finding:
        code, reason = finding
        repaired = {**initial, "M06": m06.replace("v1 от", "v2 от")}
        findings_by_text = {(draft["M06"], role): (code, [M03, M04, M06], reason)
                            for draft in (initial, repaired) for role in ROLES}
    gateway = ArchivedComparisonGateway(initial, repaired, basis=basis, findings_by_text=findings_by_text)
    result = service.prepare(snapshot, gateway)

    repair = result["repair"]
    initial_generation = repair["original_generation_operation"] if repair else result["generation_operation"]
    initial_review = repair["original_tester"] if repair else result["tester"]
    _assert_generation_and_reviews(gateway, initial_generation, initial_review, gateway.initial_documents, basis, 1)
    repairs = [request for routing, _, request in gateway.calls if ":generation:repair:" in routing]
    if finding:
        [repair_request] = repairs
        assert _material_texts(repair_request["rejected_candidate_as"]) == _document_texts(gateway.initial_documents)
        assert {item["reviewer"] for item in repair_request["blocking_failures"]} == ROLES
        _assert_generation_and_reviews(gateway, repair["repair_generation_operation"], result["tester"],
                                       gateway.repaired_documents, basis, 2)
        assert advantage_verdicts(initial_review) == advantage_verdicts(result["tester"]) == {
            "tester": "FAIL", "challenger": "FAIL",
        }
        assert repair["outcome"] == "FAIL"
        assert not result["admitted_for_participant"] and result["compiled_case"] is None
        return

    assert not repairs and repair is None
    assert advantage_verdicts(result["tester"]) == {"tester": "PASS", "challenger": "PASS"}
    assert result["admitted_for_participant"]
    public = result["compiled_case"]["participant_presentation"]["initial_materials"]
    public_texts = {material["material_id"]: material["text"] for material in public}
    assert public_texts["M03"] == m03
    assert public_texts["M06"] == m06
    assert "92 % отозван" in m03 and "89 %, плановое значение" in m03
