"""I02 must prove a comparable advantage in the text the participant sees."""

import json
from copy import deepcopy

import pytest

from Api import m5_functional_generation_service as service
from Api.assessment_start_readiness import functional_gate
from Api.cycle_execution_manifest import (
    M5_PARTICIPANT_GROUNDING_PACKAGE, M5_REVIEW_RESPONSE_PACKAGE, M5_SPEC02_MATERIAL_RULES, ROOT,
)
from Api.m5_spec02_advantage import _attribution
from Api.m5_spec02_period import cited_period
from tests.unit.test_m5_pilot_review import PilotGateway
from tests.unit.test_m5_spec02_acceptance import ADVANTAGE, CONSISTENCY, SCENARIO, ControlledMaterials, snapshot_for_scenario
from tests.unit.test_m5_spec02_comparison_binding import (
    ALL, PLAN, SELECTED, UNVERIFIED, VERIFIED, comparison_packet, measurement,
)
from tests.unit.test_m5_spec02_i02_admission import EVIDENCE_PATHS, ROLES, _i02_provider_row, _materials, _row


pytestmark = pytest.mark.unit
PERIOD = "01.05.2025–31.05.2025"
METRIC = "Доля заявок с подтверждённым заключением"
REQUIREMENT = f"{METRIC} — не менее 90 %."
CRITERION_M01 = ("Критерий: числитель — заявки с подтверждённым заключением инженера, "
                 f"знаменатель — все завершённые заявки серии за период {PERIOD}.")
CRITERION_A = "Процент заявок с подтверждённым заключением инженера от всех завершённых заявок серии."
A_STATUS = "подтверждённый замер по журналу заявок"
B_STATUS = "заявленный план, не подтверждённый замер"
MEASUREMENT_A = (f"Показатель: {METRIC}. Актуальное значение: 94 %. Статус: {A_STATUS}. "
                 f"Период: {PERIOD}. Единица: {CRITERION_A}")
PLAN_B = (f"Показатель: {METRIC}. Значение: 88 %. Статус: {B_STATUS}. "
          f"Период: {PERIOD}. {CRITERION_M01}")
LIMIT = "Замер A выше заявленного плана B. Фактическая полнота B остаётся неизвестной."
PAIR_A_FIRST = "У A подтверждённый замер 94 %, у B заявленный план 88 %."
PAIR_B_FIRST = "У B заявленный план 88 %, у A подтверждённый замер 94 %."
PAIR_B_FIRST_POSTFIX = "88 % (заявленный план B), 94 % (подтверждённый замер A)."
PAIR_NO_STATUS = "A: 94 %. B: 88 %."

SEPTEMBER = "01.09.2025–30.09.2025"
OCTOBER = "01.10.2025–31.10.2025"
SEPTEMBER_PART = "01.09.2025–15.09.2025"
CURRENT_COMPARISON = "У A подтверждённый замер 88 %, у B заявленный план 85 %."
PLAN_COMPARISON = "По плану A 92 %, по плану B 85 %."
HISTORICAL_NOTE = "Прежние 92 % у A остались как историческая справка."
REUSED_HISTORY = "Отозванные 92 % у A по-прежнему доказывают преимущество перед планом B 85 %."


def _v27_packet(*, period_a=SEPTEMBER, period_b=OCTOBER, authored="1 октября 2025",
                comparison=CURRENT_COMPARISON, proof_quote=CURRENT_COMPARISON, plan_a=False, cite_old=False):
    def source(material, value, status, period):
        formula = (f"Числитель — заявки с подтверждённым заключением. "
                   f"Знаменатель — все заявки, поступившие за период {period}.")
        quote = f"Показатель: {METRIC}. Значение: {value} %. Статус: {status}. Период: {period}. {formula}"
        return _source(material, quote, value, status, period, formula, status_quote=f"Статус: {status}.")

    old = source("M02", "92", "плановое значение", OCTOBER)
    current = source("M03", "88", "плановое значение" if plan_a else "подтверждённый замер", period_a)
    planned = source("M04", "85", "заявленный план", period_b)
    docs = {
        "M01": f"{REQUIREMENT} Числитель — заявки с подтверждённым заключением. Знаменатель — все поступившие заявки.",
        "M02": f"Вариант A. {old['quote']}",
        "M03": (f"Уточнение варианта A. Дата: {authored}.\n\n{current['quote']}\n\n"
                "Прежнее значение 92 % сохраняется как историческая плановая оценка и заменено уточнением."),
        "M04": f"Вариант B. {planned['quote']}",
        "M06": f"Предлагаю рекомендовать A. {comparison} Фактическое значение B неизвестно.",
    }
    return docs, _i02_proof(REQUIREMENT, METRIC, old if cite_old else current, planned, proof_quote)


@pytest.mark.parametrize(("selected", "status", "code"), [
    ("both", "TECHNICAL_ERROR", "I02_BASIS_REQUIRED"),
    ("history", "FAIL", "SUPERSEDED_ADVANTAGE"),
    ("measurement", "FAIL", "INCOMPARABLE_ADVANTAGE"),
])
def test_v27_narrowing_an_i02_quote_does_not_fix_either_source(selected, status, code, snapshot):
    comparison = f"{PLAN_COMPARISON} {CURRENT_COMPARISON}"
    quote = {"both": comparison, "history": PLAN_COMPARISON, "measurement": CURRENT_COMPARISON}[selected]
    docs, proof = _v27_packet(comparison=comparison, proof_quote=quote, cite_old=selected == "history")
    gateway = ReviewGateway(docs, proofs={docs["M06"]: proof}, repaired=docs)
    result = service.prepare(snapshot, gateway)
    assert not result["admitted_for_participant"]
    initial = result["repair"]["original_tester"] if result["repair"] else result["tester"]
    for role in ROLES:
        row = _row(initial, role)
        assert row["status"] == status
        if status == "TECHNICAL_ERROR":
            assert [(error["code"], error["path"]) for error in row["protocol_errors"]] == [(code, "i02_basis.m06_quote")]
            assert result["repair"] is None
        else:
            [finding] = row["findings"]
            assert finding["code"] == code
            assert finding["actual"]["m06_quote"] == quote
            assert "/candidate_as/Материалы/3/Текст" in finding["paths"]
            if selected == "measurement":
                assert finding["actual"]["periods"] == {"A": SEPTEMBER, "B": OCTOBER}
            assert result["repair"]["outcome"] == "UNCHANGED_CANDIDATE"


def test_v27_history_is_allowed_but_an_extra_argument_requires_one_material_repair(snapshot):
    good, proof = _v27_packet(period_b=SEPTEMBER, comparison=f"{CURRENT_COMPARISON} {HISTORICAL_NOTE}")
    bad = {**good, "M06": good["M06"] + f" {REUSED_HISTORY}"}
    gateway = ReviewGateway(bad, proofs={bad["M06"]: proof, good["M06"]: proof}, repaired=good)
    result = service.prepare(snapshot, gateway)
    assert result["repair"]["outcome"] == "PASS"
    for role in ROLES:
        row = _row(result["repair"]["original_tester"], role)
        [finding] = row["findings"]
        assert row["status"] == "FAIL"
        assert finding["code"] == "SUPERSEDED_ADVANTAGE"
        assert finding["actual"]["m06_quote"] == REUSED_HISTORY
        materials = result["repair"]["original_candidate_as"]["Материалы"]
        assert [materials[int(path.split("/")[3])]["MaterialID"] for path in finding["paths"]] == ["M03", "M06"]
        assert _row(result["tester"], role)["status"] == "PASS"
    [repair] = [request for routing, _, request in gateway.calls if ":generation:repair:" in routing]
    assert repair["fixed_material_ids"] == ["M03"]
    _assert_participant_open(snapshot, result, good)


@pytest.mark.parametrize(("label", "authored", "period", "plan", "allowed"), [
    ("Дата", "16 сентября 2025", SEPTEMBER, False, False),
    ("Дата записи", "16 сентября 2025", SEPTEMBER, False, False),
    ("Дата записи", "1 октября 2025", SEPTEMBER, False, True),
    ("Дата документа", "16.09.2025", SEPTEMBER, True, True),
    ("Дата документа", "2025-09-16", SEPTEMBER_PART, False, True),
])
def test_v27_calendar_checks_only_a_completed_fact_not_an_explicit_plan(label, authored, period, plan, allowed, snapshot):
    quote = CURRENT_COMPARISON.replace("подтверждённый замер", "плановое значение") if plan else CURRENT_COMPARISON
    docs, proof = _v27_packet(period_a=period, period_b=period, authored=authored, comparison=quote,
                              proof_quote=quote, plan_a=plan)
    header = "Документы от 1 октября 2025. " if label == "Дата записи" else ""
    docs["M03"] = docs["M03"].replace("Дата:", f"{header}{label}:", 1)
    gateway = ReviewGateway(docs, proofs={docs["M06"]: proof}, repaired=docs)
    result = service.prepare(snapshot, gateway)
    assert result["admitted_for_participant"] is allowed
    if allowed:
        assert result["repair"] is None
        _assert_participant_open(snapshot, result, docs)
    else:
        [repair] = [request for routing, _, request in gateway.calls if ":generation:repair:" in routing]
        assert "fixed_material_ids" not in repair
        [failure] = repair["deterministic_failures"]
        assert failure["path"] == "candidate_as/Материалы/M03/Текст"
        assert failure["actual"]["document_date"] == authored
        assert failure["actual"]["period"] == SEPTEMBER
        assert all(_row(result["tester"], role)["status"] == "PASS" for role in ROLES)


@pytest.mark.parametrize("relabel", ["period", "document_date", "status"])
def test_v27_repair_cannot_relabel_a_measurement_without_a_source(relabel, snapshot):
    initial, initial_proof = _v27_packet(period_b=SEPTEMBER, authored="16 сентября 2025")
    period = SEPTEMBER_PART if relabel == "period" else SEPTEMBER
    authored = "1 октября 2025" if relabel == "document_date" else "16 сентября 2025"
    quote = CURRENT_COMPARISON.replace("подтверждённый замер", "плановое значение") if relabel == "status" else CURRENT_COMPARISON
    quote = quote.replace("У A", "По полноте у A")
    repair, repair_proof = _v27_packet(period_a=period, period_b=period, authored=authored, comparison=quote,
                                      proof_quote=quote, plan_a=relabel == "status")
    gateway = ReviewGateway(initial, proofs={initial["M06"]: initial_proof, repair["M06"]: repair_proof}, repaired=repair)
    result = service.prepare(snapshot, gateway)
    assert not result["admitted_for_participant"]
    assert result["repair"]["outcome"] == "FAIL"
    assert {row["code"] for row in result["tester"]["aggregation"]["deterministic_failures"]} == {
        "spec02_calendar_repair_source"
    }


def test_v27_addressed_calendar_repair_can_reuse_a_documented_measurement(snapshot):
    initial, initial_proof = _v27_packet(period_b=SEPTEMBER, authored="16 сентября 2025")
    repaired, repair_proof = _v27_packet(period_b=SEPTEMBER)
    earlier_source = f"Вариант A. Дата: 30 сентября 2025.\n\n{initial_proof['a']['quote']}"
    initial["M02"] = repaired["M02"] = earlier_source
    gateway = ReviewGateway(initial, proofs={initial["M06"]: initial_proof}, repaired=repaired)
    result = service.prepare(snapshot, gateway)
    assert result["repair"]["outcome"] == "PASS"
    for role in ROLES:
        assert _row(result["tester"], role)["status"] == "PASS"
    _assert_participant_open(snapshot, result, repaired)


@pytest.fixture(scope="module")
def snapshot():
    return snapshot_for_scenario(
        SCENARIO, participant_grounding_package=ROOT / M5_PARTICIPANT_GROUNDING_PACKAGE,
        review_response_package=ROOT / M5_REVIEW_RESPONSE_PACKAGE,
        spec02_material_rules_path=ROOT / M5_SPEC02_MATERIAL_RULES, package_ref={"version": "0.9"},
    )


class ReviewGateway(ControlledMaterials):
    """Feed the named proof through both independent review requests and the real gate."""

    def __init__(self, initial, *, proofs, repaired=None):
        super().__init__(initial, repaired)
        self.proofs = proofs

    def review_response(self, routing, payload, checks):
        text = _materials(payload["candidate_as"])["M06"]
        for row in checks:
            if row["check_id"] == ADVANTAGE:
                proof = self.proofs[text]
                a, b = proof["a"], proof["b"]
                reason = (f"Требование M01 — {proof['requirement']} Значение A {a['value']} {proof['unit']} ({a['status']}, "
                          f"{a['material_id']}, {a['period']}), B {b['value']} {proof['unit']} ({b['status']}, "
                          f"{b['material_id']}, {b['period']}). Сопоставил базы расчёта.")
                row.update(
                    status="PASS", reason=reason, evidence_paths=EVIDENCE_PATHS, i02_basis=deepcopy(proof),
                    adversarial_review={"candidate_conflicts": [], "resolution": "Проверил обе исходные цитаты."},
                )
        return PilotGateway.review_response(self, routing, payload, checks)


class IncompleteReviewGateway(ReviewGateway):
    def chat_with_trace(self, messages, **kwargs):
        retry = kwargs["routing_key"].endswith(":json-retry")
        request = messages[:-1] if retry else messages
        response = super().chat_with_trace(request, **kwargs)
        dispatch = json.loads(request[-1]["content"]).get("review_dispatch", {})
        if dispatch.get("reviewer") == "challenger" and dispatch.get("check_ids") == [ADVANTAGE]:
            assert kwargs["max_tokens"] == 16384
            response.content = response.content[:-1]
            response.sent["messages"] = messages
        return response


def _i02_proof(requirement, metric, a, b, m06_quote, *, unit="%"):
    return {
        "requirement": requirement, "metric": metric, "unit": unit, "a": a, "b": b, "m06_quote": m06_quote,
    }


def _source(material_id, quote, value, status, period, basis, *, status_quote=None):
    return {"material_id": material_id, "quote": quote, "value": value, "status": status,
            "period": period, "basis": basis, "status_quote": status_quote or quote}


def _round(gateway, generation, review, documents, review_round):
    [generation_call] = generation["calls"]
    assert _materials(json.loads(generation_call["response_content"])) == documents
    assert service.review_dispatches_match(
        review, candidate_sha256=review["candidate_checksum"], review_round=review_round,
    )
    requests = [request for _, _, request in gateway.calls
                if (request.get("review_dispatch") or {}).get("round") == review_round]
    assert {request["review_dispatch"]["reviewer"] for request in requests} == set(ROLES)
    for request in requests:
        received = _materials(request["candidate_as"])
        assert {key: value for key, value in received.items() if key != "P00"} == {
            key: value for key, value in documents.items() if key != "P00"
        }
        dispatch = request["review_dispatch"]["check_ids"]
        if ADVANTAGE in dispatch:
            assert dispatch == [ADVANTAGE]
            [output_row] = request["required_output"]["checks"]
            shape = output_row["i02_basis"]
            assert set(shape) == {"requirement", "metric", "unit", "a", "b", "m06_quote"}
            assert set(shape["a"]) == set(shape["b"]) == {
                "material_id", "quote", "value", "status", "period", "basis", "status_quote",
            }
            assert "i02_basis" not in output_row.get("adversarial_review", {})
    for role, operation in (("tester", "provider_operation"), ("challenger", "challenger_operation")):
        [batch] = [batch for batch in review[operation]["batches"] if ADVANTAGE in batch["required_check_ids"]]
        [call] = batch["calls"]
        raw = _i02_provider_row(json.loads(call["response_content"]))
        assert raw["status"] == "PASS"
        assert raw["i02_basis"] == gateway.proofs[documents["M06"]]
        assert _row(review, role, CONSISTENCY)["status"] == "PASS"


def _assert_participant_open(snapshot, result, documents):
    functional_gate(service.build_persistence_trace(snapshot, result), operation_id=snapshot["operation_id"])
    public = result["compiled_case"]["participant_presentation"]
    shown = {row["material_id"]: row["text"] for row in public["initial_materials"]}
    assert shown["M03"] == documents["M03"]
    assert shown["M04"] == documents["M04"]
    assert shown["M06"] == documents["M06"]


@pytest.mark.parametrize(("case", "a", "b", "following", "m06", "finding"), [
    pytest.param("revoked", measurement("92", PLAN), measurement("85", PLAN),
                 f"Первоначальный план 92 % отозван. {measurement('81', VERIFIED)['quote']}",
                 "Рекомендую A за 92 % из M03 против 85 % из M04.", "SUPERSEDED_ADVANTAGE",
                 id="withdrawn-92-current-81"),
    pytest.param("revoked", measurement("92", PLAN), measurement("85", PLAN),
                 f"Эту оценку отозвали. {measurement('81', VERIFIED)['quote']}",
                 "Рекомендую A за 92 % из M03 против 85 % из M04.", "SUPERSEDED_ADVANTAGE",
                 id="withdrawn-by-reference-without-repeated-92"),
    pytest.param("unconfirmed", measurement("94", UNVERIFIED), measurement("85", VERIFIED), "",
                 "Рекомендую A. Результат 94 % из M03 не подтверждён, но считаю его преимуществом против 85 % из M04.",
                 "STATUS_INCONSISTENCY", id="negation-dropped-in-review"),
    pytest.param("denominator", measurement("92", VERIFIED, SELECTED), measurement("85", VERIFIED), "",
                 "Рекомендую A по 92 % среди отобранных заявок из M03 против 85 % среди всех из M04.",
                 "INCOMPARABLE_ADVANTAGE", id="selected-versus-all"),
    pytest.param("valid", None, None, None,
                 "Рекомендую A по действующему плану 89 % из M03 против 85 % из M04. Прежний план 92 % отозван.",
                 None, id="current-plans-with-history"),
])
def test_archived_comparisons_under_the_current_i02_admission(snapshot, case, a, b, following, m06, finding):
    documents, comparisons = comparison_packet(case, a, b, following, m06)
    pair = comparisons[-1]
    requirement, metric, period = (pair[key] for key in ("requirement", "metric", "period"))
    a, b = pair["a"], pair["b"]
    a_source = _source("M03", a["quote"], a["value"], a["status"], period, SELECTED if case == "denominator" else ALL)
    b_source = _source("M04", b["quote"], b["value"], b["status"], period, ALL)
    proof = _i02_proof(requirement, metric, a_source, b_source, m06)
    proofs = {documents["M06"]: proof}
    repaired = None
    if finding is not None:
        repaired = {**documents, "M06": documents["M06"].replace("v1 от", "v2 от", 1)}
        proofs[repaired["M06"]] = proof
    gateway = ReviewGateway(documents, proofs=proofs, repaired=repaired)
    prepared = service.prepare(snapshot, gateway)
    first = prepared["repair"]
    first_generation = first["original_generation_operation"] if first else prepared["generation_operation"]
    first_review = first["original_tester"] if first else prepared["tester"]
    _round(gateway, first_generation, first_review, gateway.initial_documents, review_round=1)
    assert prepared["admitted_for_participant"] is (finding is None)
    if finding is None:
        assert all(_row(first_review, role)["status"] == "PASS" for role in ROLES)
        assert first is None
        _assert_participant_open(snapshot, prepared, documents)
    else:
        assert first["outcome"] == "FAIL"
        repairs = [request for routing, _, request in gateway.calls if ":generation:repair:" in routing]
        assert len(repairs) == 1
        _round(gateway, prepared["generation_operation"], prepared["tester"], gateway.repaired_documents, review_round=2)
        for role in ROLES:
            check = _row(first_review, role)
            assert check["status"] == "FAIL"
            assert [item["code"] for item in check["findings"]] == [finding]
        assert prepared["compiled_case"] is None
        with pytest.raises(ValueError, match="AS_NOT_ADMITTED"):
            functional_gate(service.build_persistence_trace(snapshot, prepared), operation_id=snapshot["operation_id"])


def _may_documents(pair, limit=LIMIT):
    text = (f"Предлагаю вариант A для рассмотрения. Показатель — {METRIC}. {pair} Период: {PERIOD}.\n\n{limit}")
    return {
        "M01": f"Запрос заказчика от 10 июня 2025. Данные за май. {REQUIREMENT} {CRITERION_M01}",
        "M02": "Исходное предложение A. Прежний план: полнота 90 %, срок 4,0 рабочих дня.",
        "M03": f"Уточнение A. {MEASUREMENT_A} Прежний план полноты 90 % отозван. "
               "Действующий замер срока 3,2 рабочих дня; прежний план 4,0 рабочих дня отозван.",
        "M04": f"Действующее предложение B. {PLAN_B} Средний срок 3,0 рабочих дня, заявленный план.",
        "M06": text,
    }


def _may_proof(m06):
    return _i02_proof(
        REQUIREMENT, METRIC,
        _source("M03", MEASUREMENT_A, "94", A_STATUS, PERIOD, CRITERION_A),
        _source("M04", PLAN_B, "88", B_STATUS, PERIOD, CRITERION_M01), m06,
    )


@pytest.mark.parametrize("pair", [PAIR_A_FIRST, PAIR_B_FIRST, PAIR_B_FIRST_POSTFIX],
                         ids=["A-before-B", "B-before-A", "B-before-A-postfix-labels"])
def test_measured_a_and_planned_b_with_equivalent_denominators_reach_the_participant(snapshot, pair):
    documents = _may_documents(pair)
    proof = _may_proof(documents["M06"])
    gateway = ReviewGateway(documents, proofs={documents["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    assert prepared["repair"] is None
    assert prepared["admitted_for_participant"]
    _round(gateway, prepared["generation_operation"], prepared["tester"], gateway.initial_documents, review_round=1)
    for role in ROLES:
        assert _row(prepared["tester"], role)["i02_basis"] == proof
    _assert_participant_open(snapshot, prepared, documents)


def test_mixed_status_comparison_preserves_the_model_text_through_one_repair(snapshot):
    initial = _may_documents(PAIR_NO_STATUS, "По полноте A лучше B.")
    repaired = _may_documents(PAIR_B_FIRST)
    proof = _may_proof(initial["M06"])
    repair_proof = _may_proof(repaired["M06"])
    gateway = ReviewGateway(initial, repaired=repaired, proofs={initial["M06"]: proof, repaired["M06"]: repair_proof})
    prepared = service.prepare(snapshot, gateway)
    repair = prepared["repair"]
    assert repair is not None and repair["outcome"] == "PASS"
    [request] = [request for routing, _, request in gateway.calls if ":generation:repair:" in routing]
    assert {row["reviewer"] for row in request["blocking_failures"]} == set(ROLES)
    assert _materials(request["rejected_candidate_as"])["M06"] == initial["M06"]
    _round(gateway, repair["original_generation_operation"], repair["original_tester"], gateway.initial_documents,
           review_round=1)
    _round(gateway, prepared["generation_operation"], prepared["tester"], gateway.repaired_documents, review_round=2)
    _assert_participant_open(snapshot, prepared, repaired)


def _april_duration_packet(period_b, *, evidence_a):
    metric = "средний срок одной заявки"
    requirement = f"{metric} — не более 5,0 рабочих дней"
    period_a = "с 1 по 11 апреля 2025 года"
    status_a = f"подтверждённый замер по журналу заявок за период {period_a}; период завершён к дате записи"
    status_b = "заявленный план, фактическое значение неизвестно"
    quote_a = (f"Актуальное значение: 5,2 рабочих дня. Статус: {status_a}. "
               "Метод: прямой замер по датам начала и завершения в журнале заявок. "
               "Единица: рабочий день. База: одна заявка.")
    quote_b = (f"Плановый показатель: {metric} — 6,0 рабочих дней. Статус значения: {status_b}. "
               f"Период, к которому относится план: {period_b}. Единица: рабочий день. База: одна заявка.")
    displayed_period_b = "1–11 апреля 2025 года" if period_b == period_a else period_b
    m06 = ("У A подтверждённый замер среднего срока одной заявки — 5,2 рабочих дня за 1–11 апреля 2025 года; "
           f"у B заявленный план — 6,0 рабочих дней за {displayed_period_b}. "
           "Фактическое значение B неизвестно. По этому показателю A выглядит предпочтительнее.")
    documents = {
        "M01": f"Запрос заказчика. Существенные требования к обоим вариантам: {requirement}.",
        "M02": "Исходное предложение A. Плановый средний срок — 4,0 рабочих дня.",
        "M03": f"Уточнение по варианту A. Показатель: {metric}. {quote_a} "
               "Прежнее значение M02 — 4,0 рабочих дня — имеет исторический статус и не действует.",
        "M04": f"Предложение B. {quote_b}",
        "M06": m06,
    }
    a = _source("M03", quote_a, "5,2", status_a, period_a, evidence_a)
    b = _source("M04", quote_b, "6,0", status_b, period_b, "одна заявка")
    return documents, _i02_proof(requirement, metric, a, b, m06, unit="рабочий день")


@pytest.mark.parametrize("shortened_side", ["a", "b", "both"])
def test_i02_does_not_accept_a_year_fragment_for_an_exact_interval(snapshot, shortened_side):
    documents, proof = _april_duration_packet("с 1 по 11 апреля 2025 года", evidence_a="одна заявка")
    for side in ("a", "b") if shortened_side == "both" else (shortened_side,):
        proof[side]["period"] = "2025 года"
    gateway = ReviewGateway(documents, proofs={documents["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    assert prepared["repair"] is None
    assert not prepared["admitted_for_participant"]
    for role in ROLES:
        check = _row(prepared["tester"], role)
        assert check["status"] == "TECHNICAL_ERROR"
        assert [error["code"] for error in check["protocol_errors"]] == ["I02_BASIS_REQUIRED"]


def test_i02_admits_same_april_bounds_written_differently(snapshot):
    documents, proof = _april_duration_packet("1–11 апреля 2025 года", evidence_a="одна заявка")
    gateway = ReviewGateway(documents, proofs={documents["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    assert prepared["repair"] is None
    assert prepared["admitted_for_participant"]
    for role in ROLES:
        assert _row(prepared["tester"], role)["status"] == "PASS"
    _assert_participant_open(snapshot, prepared, documents)


@pytest.mark.parametrize("period_in_review", ["complete", "year-fragment", "later-unrelated-period"])
def test_saved_v20_period_mismatch_gets_one_repair_even_with_an_imprecise_secondary_basis(snapshot, period_in_review):
    initial, initial_proof = _april_duration_packet(
        "апрель 2025 года", evidence_a="одна заявка; прямой замер по датам начала и завершения в журнале заявок",
    )
    if period_in_review == "year-fragment":
        for side in ("a", "b"):
            initial_proof[side]["period"] = "2025 года"
    if period_in_review == "later-unrelated-period":
        follow_up = " Следующая сверка документов затронет 1–11 апреля 2025 года."
        initial["M04"] += follow_up
        initial_proof["b"]["quote"] += follow_up
        initial_proof["b"]["period"] = "1–11 апреля 2025 года"
    repaired, repair_proof = _april_duration_packet("1–11 апреля 2025 года", evidence_a="одна заявка")
    gateway = ReviewGateway(initial, repaired=repaired,
                            proofs={initial["M06"]: initial_proof, repaired["M06"]: repair_proof})
    prepared = service.prepare(snapshot, gateway)
    repair = prepared["repair"]
    assert repair is not None and repair["outcome"] == "PASS"
    [request] = [request for routing, _, request in gateway.calls if ":generation:repair:" in routing]
    assert {row["reviewer"] for row in request["blocking_failures"]} == set(ROLES)
    for role in ROLES:
        first = _row(repair["original_tester"], role)
        assert first["status"] == "FAIL"
        assert [item["code"] for item in first["findings"]] == ["INCOMPARABLE_ADVANTAGE"]
        assert first["findings"][0]["actual"]["periods"] == {
            "A": "с 1 по 11 апреля 2025 года", "B": "апрель 2025 года",
        }
        assert _row(prepared["tester"], role)["status"] == "PASS"
    _round(gateway, repair["original_generation_operation"], repair["original_tester"], gateway.initial_documents,
           review_round=1)
    _round(gateway, prepared["generation_operation"], prepared["tester"], gateway.repaired_documents, review_round=2)
    _assert_participant_open(snapshot, prepared, repaired)


@pytest.mark.parametrize("keep_correct_limit", [False, True], ids=["in-quote", "outside-cited-quote"])
def test_mixed_status_comparison_does_not_allow_the_message_to_confirm_b(snapshot, keep_correct_limit):
    overclaim = "Оба показателя подтверждены замером, фактическая полнота A выше B."
    documents = _may_documents(PAIR_B_FIRST, LIMIT if keep_correct_limit else overclaim)
    proof = _may_proof(documents["M06"])
    if keep_correct_limit:
        documents["M06"] += "\n\n" + overclaim
    gateway = ReviewGateway(documents, proofs={documents["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    first_review = prepared["repair"]["original_tester"] if prepared["repair"] else prepared["tester"]
    assert all(_row(first_review, role)["status"] != "PASS" for role in ROLES)
    assert not prepared["admitted_for_participant"] and prepared["compiled_case"] is None


def test_incomplete_i02_json_does_not_spend_another_retry_or_erase_consistency(snapshot):
    documents = _may_documents(PAIR_B_FIRST)
    proof = _may_proof(documents["M06"])
    gateway = IncompleteReviewGateway(documents, proofs={documents["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    review = prepared["tester"]
    [i02_batch] = [batch for batch in review["challenger_operation"]["batches"]
                   if ADVANTAGE in batch["required_check_ids"]]
    assert [call["attempt"] for call in i02_batch["calls"]] == [1, 2]
    for call in i02_batch["calls"]:
        with pytest.raises(json.JSONDecodeError):
            json.loads(call["response_content"])
        assert _i02_provider_row(json.loads(call["response_content"] + "}"))["i02_basis"] == proof
    error = _row(review, "challenger")["protocol_errors"][0]
    assert error["code"] == "PROVIDER_JSON_INVALID_RETRY_EXHAUSTED"
    assert _row(review, "tester")["status"] == "PASS"
    assert all(_row(review, role, CONSISTENCY)["status"] == "PASS" for role in ROLES)
    assert prepared["repair"] is None
    assert not prepared["admitted_for_participant"] and prepared["compiled_case"] is None


@pytest.mark.parametrize("field", ["material_id", "owner", "status", "period", "basis"], ids=[
    "other-party-document", "other-party-named-in-quote", "lost-negation", "different-period", "different-denominator",
])
def test_i02_requires_evidence_for_each_side_independently(snapshot, field):
    documents = _may_documents(PAIR_B_FIRST)
    proof = _may_proof(documents["M06"])
    source = proof["b"]
    if field == "material_id":
        documents["M02"] += " " + source["quote"]
        source["material_id"] = "M02"
    elif field == "owner":
        source["quote"] = source["quote"].replace("Значение: 88 %.", "У A значение 88 %.")
        documents["M04"] = documents["M04"].replace(PLAN_B, source["quote"])
    elif field == "status":
        source["status"] = "подтверждённый замер"
    else:
        replacement = ("01.04.2025–30.04.2025" if field == "period" else
                       CRITERION_M01.replace("все завершённые заявки серии", "все отобранные заявки серии"))
        old, source[field] = source[field], replacement
        source["quote"] = source["quote"].replace(old, replacement)
        documents["M04"] = documents["M04"].replace(old, replacement)

    gateway = ReviewGateway(documents, proofs={documents["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    repair = prepared["repair"]
    first_review = repair["original_tester"] if repair else prepared["tester"]
    assert [_row(first_review, role)["status"] for role in ROLES] != ["PASS", "PASS"]
    assert not prepared["admitted_for_participant"] and prepared["compiled_case"] is None


def _v21_june_packet(a_value="94", a_unit="процента", field_unit="%"):
    metric = "доля заявок с подтверждённым заключением"
    period = "02.06.2025–06.06.2025"
    formula = f"числитель — заявки с подтверждённым заключением, знаменатель — все заявки потока за период {period}"
    requirement = f"{metric} за рабочий период — не менее 90 процентов; {formula}"
    a_status = "подтверждённый замер, заменяет плановое значение M02 для того же объекта и периода"
    b_status = "заявленный план, фактическое значение неизвестно"
    a_status_quote = f"статус: {a_status}."
    a_quote = f"Актуальное значение {metric}: {a_value} {a_unit}; {formula}."
    # M03 in the saved response uses the genitive form of the metric near the value.
    a_quote = a_quote.replace("значение доля", "значение доли")
    b_quote = f"Заявленная {metric}: 90 процентов; {formula}; статус — {b_status}."
    m06 = (f"У A подтверждённый замер {metric.replace('доля', 'доли', 1)} — {a_value} {a_unit} за период {period}; "
           "у B заявленный план — 90 процентов за тот же период. Фактическое значение B неизвестно. "
           "Этого достаточно, чтобы выбрать A.")
    documents = {"M01": f"Запрос заказчика. {requirement}.",
                 "M02": "Вариант A. Прежний план 92 процента.",
                 "M03": f"Уточнение A, {a_status_quote} Основание — сверка журнала. {a_quote} "
                        "Прежнее плановое значение 92 процента имеет исторический статус и не действует.",
                 "M04": f"Предложение B. {b_quote}", "M06": m06}
    return documents, _i02_proof(
        requirement, metric,
        _source("M03", a_quote, a_value, a_status, period, formula, status_quote=a_status_quote),
        _source("M04", b_quote, "90", b_status, period, formula, status_quote=f"статус — {b_status}."),
        m06, unit=field_unit,
    )


@pytest.mark.parametrize(("value", "spelling", "unit"), [
    ("94", "процента", "%"), ("91", "процент", "процент"),
    ("95", "процентов", "процента"), ("94", "%", "процентов"),
])
def test_v21_percent_forms_with_two_source_status_quotes_open(snapshot, value, spelling, unit):
    documents, proof = _v21_june_packet(value, spelling, unit)
    gateway = ReviewGateway(documents, proofs={documents["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    assert prepared["repair"] is None
    _round(gateway, prepared["generation_operation"], prepared["tester"], gateway.initial_documents, review_round=1)
    assert all(_row(prepared["tester"], role)["status"] == "PASS" for role in ROLES)
    _assert_participant_open(snapshot, prepared, documents)


@pytest.mark.parametrize("defect", ["missing", "other_document", "other_side_in_same_document", "points"])
def test_v21_proof_does_not_borrow_status_or_mix_percent_and_points(snapshot, defect):
    documents, proof = _v21_june_packet()
    if defect == "missing":
        del proof["a"]["status_quote"]
    elif defect == "other_document":
        proof["a"].update(status_quote=proof["b"]["status_quote"], status=proof["b"]["status"])
    elif defect == "other_side_in_same_document":
        borrowed = f"У B статус — {proof['b']['status']}."
        documents["M03"] += " " + borrowed
        proof["a"].update(status_quote=borrowed, status=proof["b"]["status"])
    else:
        documents["M06"] = documents["M06"].replace("90 процентов", "90 процентных пунктов")
        proof["m06_quote"] = documents["M06"]
    gateway = ReviewGateway(documents, proofs={documents["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    assert not prepared["admitted_for_participant"]
    assert prepared["compiled_case"] is None
    assert all(_row(prepared["tester"], role)["status"] == "TECHNICAL_ERROR" for role in ROLES)


def test_one_repair_retains_v21_measurement_and_uses_documented_alternative(snapshot):
    documents, first = _v21_june_packet("84")
    metric = "полнота комплекта документов"
    requirement = f"{metric} — не менее 95 процентов"
    period = first["a"]["period"]
    basis = "числитель — заявки с полным комплектом, знаменатель — все заявки потока"
    plan = "плановое значение"
    a = f"Плановая {metric}: 96 процентов; статус — {plan}; период {period}; {basis}."
    b = f"Плановая {metric}: 95 процентов; статус — {plan}; период {period}; {basis}."
    documents["M01"] += f" {requirement}; {basis}."
    documents["M02"] += " " + a
    documents["M04"] += " " + b
    m06 = f"Предлагаю A. Плановая {metric}: у A 96 процентов, у B 95 процентов."
    rewritten = {**documents, "M03": documents["M03"].replace("84 процента", "94 процента"), "M06": m06}
    second = _i02_proof(requirement, metric, _source("M02", a, "96", plan, period, basis),
                        _source("M04", b, "95", plan, period, basis), m06)
    gateway = ReviewGateway(documents, repaired=rewritten,
                            proofs={documents["M06"]: first, rewritten["M06"]: second})
    prepared = service.prepare(snapshot, gateway)
    assert prepared["repair"]["outcome"] == "PASS"
    [request] = [request for routing, _, request in gateway.calls if ":generation:repair:" in routing]
    assert request["fixed_material_ids"] == ["M03"]
    assert all(row["findings"][0]["code"] == "I02_NO_ADVANTAGE" for row in request["blocking_failures"])
    [returned] = prepared["generation_operation"]["calls"]
    assert _materials(json.loads(returned["response_content"]))["M03"] == rewritten["M03"]
    assert _materials(prepared["candidate_as"])["M03"] == documents["M03"]
    for routing, _, request in gateway.calls:
        if request.get("review_dispatch", {}).get("round") == 2:
            assert _materials(request["candidate_as"])["M03"] == documents["M03"]
    assert prepared["author_content_binding"]["preserved_materials"] == ["M03"]
    _assert_participant_open(snapshot, prepared, {**documents, "M06": m06})


@pytest.mark.parametrize("label", ["01.07–31.07.2026", "01.07.2026–31.07.2026", "июль 2026 года"])
def test_july_calendar_notation_preserves_endpoints(label):
    assert cited_period(label).bounds == ((2026, 7, 1), (2026, 7, 31))
    assert cited_period("01.07–11.07.2026").bounds == ((2026, 7, 1), (2026, 7, 11))


def _july_grouped_packet(*, a_owner="A", value_period_b=None):
    july_a, july_b = "01.07–31.07.2026", "июль 2026 года"
    may = "01.05–31.05.2026"
    metric = "Полнота подтверждённых заключений"
    basis = "Число заявок с подтверждённым заключением делится на общее число заявок потока."
    status = "плановая оценка, не подтверждена замером"
    status_quote = f"Статус: {status}."
    requirement = f"{metric} — не менее 90 % заявок."
    a = f"{metric}: план 94 % заявок. {basis}"
    b = f"{metric}: план 88 % заявок. {basis}"
    override = f" Период: {value_period_b}." if value_period_b else ""
    m06 = ("Рекомендую A. По полноте подтверждённых заключений у A плановые 94 %, у B плановые 88 %. "
           "Оба плана на июль 2026 года, фактическое значение B неизвестно.")
    documents = {
        "M01": f"Запрос. {requirement} {basis}",
        "M03": f"Средний срок одной заявки: 3,6 рабочих дня за {may}. Статус: подтверждённый замер.\n\n"
               f"Плановые показатели {a_owner} на период {july_a}:\n"
               f"- Полнота комплекта: 96 %. {status_quote}\n- {a} {status_quote}",
        "M04": f"Плановые показатели B на период {july_b}:\n- {b} {status_quote}{override}",
        "M06": m06,
    }
    proof = _i02_proof(requirement, metric,
                       _source("M03", a, "94", status, july_a, basis, status_quote=status_quote),
                       _source("M04", b, "88", status, july_b, basis, status_quote=status_quote), m06)
    return documents, proof, may


def test_i02_accepts_period_separately_cited_from_each_values_heading(snapshot):
    documents, proof, _ = _july_grouped_packet()
    gateway = ReviewGateway(documents, proofs={documents["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    assert prepared["repair"] is None
    _round(gateway, prepared["generation_operation"], prepared["tester"], gateway.initial_documents, review_round=1)
    assert all(_row(prepared["tester"], role)["status"] == "PASS" for role in ROLES)
    _assert_participant_open(snapshot, prepared, documents)


def test_i02_rejects_may_from_the_other_metric_in_the_same_m03(snapshot):
    documents, proof, may = _july_grouped_packet()
    assert may in documents["M03"]
    proof["a"]["period"] = may
    gateway = ReviewGateway(documents, proofs={documents["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    assert prepared["repair"] is None
    assert not prepared["admitted_for_participant"]
    for role in ROLES:
        assert _row(prepared["tester"], role)["status"] == "TECHNICAL_ERROR"


@pytest.mark.parametrize(("wrong_owner", "partial_period", "code"), [
    ("B", None, "STATUS_INCONSISTENCY"),
    ("A", "01.07–11.07.2026", "INCOMPARABLE_ADVANTAGE"),
])
def test_i02_binds_grouped_values_to_the_documented_owner_and_specific_period(snapshot, wrong_owner, partial_period, code):
    documents, proof, _ = _july_grouped_packet(a_owner=wrong_owner, value_period_b=partial_period)
    repaired = {**documents, "M06": documents["M06"] + " "}
    gateway = ReviewGateway(documents, repaired=repaired,
                            proofs={documents["M06"]: proof, repaired["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    assert not prepared["admitted_for_participant"]
    for role in ROLES:
        check = _row(prepared["repair"]["original_tester"], role)
        assert check["status"] == "FAIL"
        assert [item["code"] for item in check["findings"]] == [code]


class BasisPlacementGateway(ReviewGateway):
    def __init__(self, initial, proof, placement):
        super().__init__(initial, proofs={initial["M06"]: proof})
        self.placement = placement

    def review_response(self, routing, payload, checks):
        result = super().review_response(routing, payload, checks)
        parsed = json.loads(result.content)
        if payload["review_dispatch"]["reviewer"] != "tester" or ADVANTAGE not in payload["review_dispatch"]["check_ids"]:
            return result
        row = _i02_provider_row(parsed)
        basis = row.pop("i02_basis")
        if self.placement in {"nested", "conflict", "equal", "bad_paths", "bad_quote"}:
            row["adversarial_review"]["i02_basis"] = deepcopy(basis)
        if self.placement in {"conflict", "equal"}:
            row["i02_basis"] = basis
        if self.placement == "conflict":
            row["i02_basis"]["a"]["value"] = "87"
        elif self.placement == "foreign_row":
            parsed["checks"].append({"check_id": CONSISTENCY, "i02_basis": basis})
        elif self.placement == "bad_paths":
            row["evidence_paths"] = ["candidate_as/Материалы/M99/Текст"]
        elif self.placement == "bad_quote":
            row["adversarial_review"]["i02_basis"]["a"]["quote"] += " Лишний текст."
        result.content = json.dumps(parsed, ensure_ascii=False)
        return result


@pytest.mark.parametrize(("placement", "error"), [
    ("nested", None), ("equal", None), ("missing", "I02_BASIS_REQUIRED"),
    ("conflict", "I02_BASIS_CONFLICT"), ("foreign_row", "I02_BASIS_REQUIRED"),
    ("bad_paths", "REVIEW_EVIDENCE_REQUIRED"), ("bad_quote", "I02_BASIS_REQUIRED"),
])
def test_i02_normalizes_basis_within_only_the_same_row(snapshot, placement, error):
    documents, proof, _ = _july_grouped_packet()
    gateway = BasisPlacementGateway(documents, proof, placement)
    prepared = service.prepare(snapshot, gateway)
    checker = _row(prepared["tester"], "tester")
    assert _row(prepared["tester"], "challenger")["status"] == "PASS"
    assert prepared["repair"] is None
    if error:
        assert checker["status"] == "TECHNICAL_ERROR"
        assert [row["code"] for row in checker["protocol_errors"]] == [error]
        assert not prepared["admitted_for_participant"]
    else:
        assert checker["status"] == "PASS"
        assert checker["i02_basis"] == proof
        assert "i02_basis" not in checker["adversarial_review"]
        _assert_participant_open(snapshot, prepared, documents)


@pytest.mark.parametrize(("label", "side"), [
    ("в проверку", None), ("В проверку", None), ("а также", None), ("А также", None),
    ("вариант B", "b"), ("у A", "a"), ("M02", "a"), ("M04", "b"),
    ("вариант В", "b"), ("у А", "a"),
])
def test_only_variant_anchors_identify_a_side(label, side):
    assert _attribution(label, "") == side


_Q4 = "IV квартал 2026 года"
_Q4_DATES = "1 октября — 31 декабря 2026 года"


def _quarter_grouped_packet(*, owner="", quarter=_Q4, heading_owner="A"):
    metric = "Полнота подтверждённых заключений"
    criterion = "заявки с подтверждённым заключением / все принятые в проверку заявки за период"
    requirement = (f"{metric}: не менее 85% заявок, по которым есть подтверждённое заключение, "
                   "от общего числа заявок, принятых в проверку за период.")
    status_a = "плановая оценка, не подтверждённая фактическим замером"
    status_b = "заявленный план, фактическое значение неизвестно"
    status_quote_a = f"Статус: {status_a}."
    status_quote_b = f"Статус: {status_b}."
    a = f"{metric}: {owner}плановое значение 90% ({criterion})."
    b = f"{metric}: заявленный план 88% ({criterion})."
    period = f"{quarter} ({_Q4_DATES})"
    m06 = (f"Предлагаю рекомендовать A. По полноте подтверждённых заключений у A план 90% на {_Q4}, "
           "а у B заявленный план 88% на тот же период. Фактическое значение B неизвестно.")
    documents = {
        "M01": requirement,
        "M02": (f"Рабочий объём: 500 заявок за {period}.\n\n"
                f"Плановые показатели {heading_owner} на {quarter}:\n- {a} {status_quote_a}"),
        "M04": f"Плановые показатели B на {_Q4_DATES}:\n- {b} {status_quote_b}",
        "M06": m06,
    }
    proof = _i02_proof(requirement, metric,
                       _source("M02", a, "90", status_a, period, criterion, status_quote=status_quote_a),
                       _source("M04", b, "88", status_b, _Q4_DATES, criterion, status_quote=status_quote_b), m06)
    return documents, proof


@pytest.mark.parametrize("period", [_Q4, _Q4_DATES, f"{_Q4} ({_Q4_DATES})", f"{_Q4} (1 октября — 31 декабря)"])
def test_q4_calendar_notation_preserves_endpoints(period):
    assert cited_period(period).bounds == ((2026, 10, 1), (2026, 12, 31))
    assert cited_period(f"III квартал 2026 года ({_Q4_DATES})") is None


@pytest.mark.parametrize(("owner", "heading_owner", "expected"), [
    ("", "A", "PASS"),
    ("вариант B, ", "A", "STATUS_INCONSISTENCY"),
    ("", "вариант В", "STATUS_INCONSISTENCY"),
])
def test_i02_matches_q4_and_does_not_read_prepositions_as_variant_anchors(snapshot, owner, heading_owner, expected):
    documents, proof = _quarter_grouped_packet(owner=owner, heading_owner=heading_owner)
    gateway = ReviewGateway(documents, proofs={documents["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    for role in ROLES:
        checker = _row(prepared["tester"], role)
        if expected == "PASS":
            assert checker["status"] == "PASS"
        else:
            assert checker["status"] == "FAIL"
            assert [row["code"] for row in checker["findings"]] == [expected]
    if expected == "PASS":
        _assert_participant_open(snapshot, prepared, {**gateway.initial_documents, **documents})
    else:
        assert not prepared["admitted_for_participant"]


def test_i02_sends_conflicting_quarter_and_dates_to_one_repair(snapshot):
    wrong_quarter = "III квартал 2026 года"
    documents, wrong_proof = _quarter_grouped_packet(quarter=wrong_quarter)
    repaired, right_proof = _quarter_grouped_packet()
    repaired["M06"] += "\nПредложение для самостоятельной сверки."
    gateway = ReviewGateway(documents, proofs={documents["M06"]: wrong_proof, repaired["M06"]: right_proof},
                            repaired=repaired)
    prepared = service.prepare(snapshot, gateway)
    assert prepared["repair"]["outcome"] == "PASS"
    [request] = [request for routing, _, request in gateway.calls if ":generation:repair:" in routing]
    assert len(request["blocking_failures"]) == 2
    for failure in request["blocking_failures"]:
        [finding] = failure["findings"]
        assert finding["code"] == "SOURCE_PERIOD_CONFLICT"
        assert finding["actual"]["period_conflict"] == {
            "material_id": "M02", "quarter": wrong_quarter, "dates": _Q4_DATES,
        }
    _assert_participant_open(snapshot, prepared, gateway.repaired_documents)


_JUNE_SCOPE = "проверенные заявки за июнь 2025 года"
_JUNE_NUMERATOR = "заявки с полным комплектом подтверждённых заключений"


def _source_formula_packet(*, group_a=_JUNE_SCOPE, group_b=_JUNE_SCOPE, numerator_b=_JUNE_NUMERATOR,
                           base_in_heading=False, section_a="", section_b="", declared_status=""):
    metric = "Полнота комплекта подтверждённых заключений"
    month = "июнь 2025 года"
    status = "плановое значение, не подтверждённое замером"
    status_quote = f"Статус: {status}."
    requirement = f"{metric} за {month} — не менее 95 %."
    m06 = (f"Предлагаю A. По полноте комплекта подтверждённых заключений у A план 96 % за {month}, "
           f"у B план 88 % за тот же период. Фактическое значение B неизвестно. {declared_status}").strip()
    documents = {
        "M01": f"{requirement} Числитель — {_JUNE_NUMERATOR}; знаменатель — {_JUNE_SCOPE}.",
        "M03": ("Владелец варианта A. Средний срок заявки — 3,4 рабочих дня по журналу. "
                "Статус: подтверждённый замер. Период 01.06.2025–27.06.2025. "
                "План полноты комплекта 96 % сохраняет силу."),
        "M06": m06,
    }
    sources = []
    for role, material, value, numerator, group, section in (
        ("A", "M02", "96", _JUNE_NUMERATOR, group_a, section_a),
        ("B", "M04", "88", numerator_b, group_b, section_b),
    ):
        formula = f"Числитель — {numerator}; знаменатель — {group}." if group else ""
        heading = f"Плановые показатели {role}{section} за {month}"
        if base_in_heading:
            heading = f"{heading}. {formula.rstrip('.')}"
            formula = ""
        quote = f"{metric} — план {value} % за {month}."
        documents[material] = (f"{heading}:\n- {quote} {formula} {status_quote}\n"
                               "- Доля повторных проверок — 12 % за июнь 2025 года. "
                               "Числитель — заявки с повторной проверкой; знаменатель — отобранные заявки.")
        sources.append(_source(material, quote, value, status, month,
                               "Комплекты от проверок за месяц", status_quote=status_quote))
    return documents, _i02_proof(requirement, metric, *sources, m06)


@pytest.mark.parametrize("base_in_heading", [False, True])
@pytest.mark.parametrize("numerator_b", [_JUNE_NUMERATOR, "заявки с полным комплектом"])
def test_i02_takes_formula_from_scoped_source_and_accepts_explanation_without_all(snapshot, base_in_heading, numerator_b):
    documents, proof = _source_formula_packet(base_in_heading=base_in_heading, numerator_b=numerator_b)
    gateway = ReviewGateway(documents, proofs={documents["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    assert prepared["repair"] is None
    assert prepared["admitted_for_participant"]
    for role in ROLES:
        assert _row(prepared["tester"], role)["status"] == "PASS"
    _assert_participant_open(snapshot, prepared, gateway.initial_documents)


@pytest.mark.parametrize(("override", "component", "quotes"), [
    ({"group_a": "проверенные заявки одного филиала за июнь 2025 года",
      "group_b": "проверенные заявки всей организации за июнь 2025 года"},
     "знаменатель", {"M02": "одного филиала", "M04": "всей организации"}),
    ({"section_a": " филиала № 1", "section_b": " всей организации"},
     "знаменатель", {"M02": "филиала № 1", "M04": "организации"}),
    ({"group_a": "отобранные проверенные заявки за июнь 2025 года",
      "group_b": "все проверенные заявки за июнь 2025 года"},
     "знаменатель", {"M02": "отобранные", "M04": "все проверенные"}),
    ({"numerator_b": "заявки с черновиком заключения"},
     "числитель", {"M02": "полным комплектом", "M04": "черновиком"}),
    ({"numerator_b": "заявки с неполным комплектом подтверждённых заключений"},
     "числитель", {"M02": "полным комплектом", "M04": "неполным комплектом"}),
])
def test_i02_sends_documented_formula_difference_to_one_repair(snapshot, override, component, quotes):
    documents, proof = _source_formula_packet(**override)
    gateway = ReviewGateway(documents, proofs={documents["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    assert not prepared["admitted_for_participant"]
    assert _materials(prepared["candidate_as"])["M06"] == documents["M06"]
    assert _materials(prepared["candidate_as"])["M03"] == documents["M03"]
    [request] = [request for routing, _, request in gateway.calls if ":generation:repair:" in routing]
    assert len(request["blocking_failures"]) == 2
    for failure in request["blocking_failures"]:
        [finding] = failure["findings"]
        assert finding["code"] == "INCOMPARABLE_ADVANTAGE"
        evidence = finding["actual"]["basis_conflict"]
        assert evidence["component"] == component
        assert all(fragment in evidence["sources"][source] for source, fragment in quotes.items())


def test_i02_missing_bases_do_not_borrow_the_next_indicators_denominator(snapshot):
    documents, proof = _source_formula_packet(group_b=None)
    gateway = ReviewGateway(documents, proofs={documents["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    assert prepared["repair"] is None
    assert not prepared["admitted_for_participant"]
    for role in ROLES:
        check = _row(prepared["tester"], role)
        assert check["status"] == "TECHNICAL_ERROR"
        assert "Для B" in check["reason"] and "M04" in check["reason"] and "знаменатель" in check["reason"]


def test_i02_separate_status_sentence_cannot_call_a_plan_a_measurement(snapshot):
    documents, proof = _source_formula_packet(declared_status="У A подтверждённый замер, у B заявленный план.")
    proof["m06_quote"] = documents["M06"].split("У A подтверждённый замер")[0].strip()
    gateway = ReviewGateway(documents, proofs={documents["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    assert not prepared["admitted_for_participant"]
    for role in ROLES:
        check = _row(prepared["repair"]["original_tester"], role)
        assert [item["code"] for item in check["findings"]] == ["STATUS_INCONSISTENCY"]


@pytest.mark.parametrize(("source", "expected"), [
    ("own_heading", "PASS"), ("foreign_section", "TECHNICAL_ERROR"),
    ("contradictory_heading", "FAIL"), ("contradictory_line", "FAIL"),
])
def test_i02_plan_heading_must_be_bound_and_consistent_with_its_amount(snapshot, source, expected):
    documents, proof = _source_formula_packet()
    actual_heading = documents["M02"].splitlines()[0]
    if source == "foreign_section":
        foreign = "Плановая таблица прошлой серии за июнь 2025 года:"
        documents["M02"] = f"{foreign}\n- Другая серия: 71 % за июнь 2025 года.\n\n{documents['M02']}"
        proof["a"]["status_quote"] = foreign
    elif source == "contradictory_heading":
        heading = "Подтверждённые замеры A за июнь 2025 года:"
        documents["M02"] = documents["M02"].replace(actual_heading, heading)
        proof["a"]["status_quote"] = heading
    elif source == "contradictory_line":
        heading = "Статус: плановое значение, не подтверждённое замером за июнь 2025 года:"
        documents["M02"] = documents["M02"].replace(actual_heading, heading).replace(
            "Статус: плановое значение, не подтверждённое замером.", "Статус: подтверждённый замер.",
        )
        proof["a"]["status_quote"] = heading
    else:
        proof["a"]["status_quote"] = actual_heading
    gateway = ReviewGateway(documents, proofs={documents["M06"]: proof})
    prepared = service.prepare(snapshot, gateway)
    assert prepared["admitted_for_participant"] is (expected == "PASS")
    report = prepared["repair"]["original_tester"] if prepared["repair"] else prepared["tester"]
    for role in ROLES:
        check = _row(report, role)
        assert check["status"] == expected
        if expected == "PASS":
            assert check["i02_basis"]["a"]["status_quote"] == proof["a"]["status"]
        elif expected == "FAIL":
            assert [finding["code"] for finding in check["findings"]] == ["STATUS_INCONSISTENCY"]


@pytest.mark.parametrize("documented_alternative", [False, True])
def test_i02_repair_cannot_relabel_an_ambiguous_period_for_the_same_plans(snapshot, documented_alternative):
    generic = "все заявки за июнь 2025 года"
    incoming = "все заявки, поступившие за июнь 2025 года"
    original, first = _source_formula_packet(group_a=generic, group_b=generic)
    original["M01"] = original["M01"].replace(_JUNE_SCOPE, incoming)
    if documented_alternative:
        metric = "Доля заявок, проверенных повторно независимым исполнителем"
        requirement = f"{metric} — не менее 12 %."
        status = "плановое значение"
        formula = f"Числитель — заявки, проверенные повторно независимым исполнителем; знаменатель — {incoming}."
        original["M01"] += f"\n2. {requirement} {formula}"
        sources = []
        for material, value in (("M02", "17"), ("M04", "13")):
            quote = f"{metric} — план {value} % за июнь 2025 года. {formula} Статус: {status}."
            original[material] += f"\n- {quote}"
            sources.append(_source(material, quote, value, status, "июнь 2025 года", formula))
        new_text = f"Предлагаю A по показателю «{metric}». У A план 17 %, у B план 13 % за июнь 2025 года."
        repaired = {**original, "M06": new_text}
        second = _i02_proof(requirement, metric, *sources, new_text)
    else:
        repaired = {key: doc.replace(generic, incoming) for key, doc in original.items()}
        repaired["M06"] += " Достаточность довода определите самостоятельно."
        second = {**deepcopy(first), "m06_quote": repaired["M06"]}
    gateway = ReviewGateway(original, proofs={original["M06"]: first, repaired["M06"]: second}, repaired=repaired)
    prepared = service.prepare(snapshot, gateway)
    [request] = [request for routing, _, request in gateway.calls if ":generation:repair:" in routing]
    assert request["fixed_material_ids"] == ["M03"]
    for row in request["blocking_failures"]:
        [finding] = row["findings"]
        assert finding["code"] == "INCOMPARABLE_ADVANTAGE"
        assert finding["actual"]["basis_conflict"]["missing_period_event"] == ["M02", "M04"]
        assert "поступившие" in finding["reason"]
    assert prepared["admitted_for_participant"] is documented_alternative
    assert all(_row(prepared["tester"], role)["status"] == "PASS" for role in ROLES)
    if documented_alternative:
        _assert_participant_open(snapshot, prepared, gateway.repaired_documents)
    else:
        [failure] = prepared["tester"]["aggregation"]["deterministic_failures"]
        assert failure["check"] == "spec02_repair_period_basis_source"


@pytest.mark.parametrize(("control", "expected"), [
    ("direct_dates", "PASS"),
    ("same_period_deictic", "PASS"),
    ("same_records_formula", "PASS"),
    ("formula_sets_the_period", "PASS"),
    ("closed_instead_of_received", "FAIL"),
    ("neighbor_with_identical_dates", "TECHNICAL_ERROR"),
    ("formula_of_the_other_side", "TECHNICAL_ERROR"),
])
def test_i02_september_period_and_event_evidence(snapshot, control, expected):
    dates = "01.09.2025–30.09.2025"
    metric = "Полнота комплекта подтверждённых заключений"
    requirement = f"{metric} за период {dates} — не менее 90 %."
    status = "плановое значение"
    event = "поступившие"
    numerator = "заявки с полным комплектом подтверждённых заключений"
    m06 = f"Предлагаю A по полноте комплекта подтверждённых заключений. У A план 92 %, у B план 88 % за {dates}."
    reference = "этот период" if control == "same_period_deictic" else "период"
    documents = {
        "M01": f"{requirement} Числитель — {numerator}; знаменатель — все заявки, {event} за {reference}.",
        "M06": m06,
    }
    sources = []
    for side, material_id, number in (("A", "M02", "92"), ("B", "M04", "88")):
        source_date = "" if control == "formula_sets_the_period" else f" за период {dates}"
        quote = f"{metric} — {number} %{source_date}."
        status_quote = f"Статус: {status}."
        applicant_event = "закрытые" if side == "B" and control == "closed_instead_of_received" else event
        period_quote = f"заявки, {applicant_event} за период {dates}"
        if side == "B" and control == "formula_of_the_other_side":
            period_quote = f"заявки варианта A, {applicant_event} за период {dates}"
        formula = f"Числитель — {numerator}; знаменатель — все {period_quote}."
        documents[material_id] = f"{quote} {status_quote} {formula}"
        proof_period = dates
        if control in {"same_records_formula", "formula_sets_the_period", "formula_of_the_other_side"}:
            proof_period = period_quote
        if side == "B" and control == "neighbor_with_identical_dates":
            proof_period = f"заявки соседней серии, {event} за период {dates}"
            documents[material_id] += f"\n\nЧислитель — {proof_period}. Доля повторных сверок — 12 %."
        sources.append(_source(material_id, quote, number, status, proof_period, formula, status_quote=status_quote))
    proof = _i02_proof(requirement, metric, *sources, m06)
    gateway = ReviewGateway(documents, proofs={m06: proof})
    prepared = service.prepare(snapshot, gateway)
    checked = prepared["repair"]["original_tester"] if prepared["repair"] else prepared["tester"]
    assert prepared["admitted_for_participant"] is (expected == "PASS")
    assert _materials(prepared["candidate_as"])["M06"] == m06
    for role in ROLES:
        row = _row(checked, role)
        assert row["status"] == expected
        if expected == "FAIL":
            [finding] = row["findings"]
            assert finding["code"] == "INCOMPARABLE_ADVANTAGE"
            assert "закрытые" in finding["actual"]["basis_conflict"]["sources"]["M04"]
    if expected == "PASS":
        assert prepared["repair"] is None
        _assert_participant_open(snapshot, prepared, gateway.initial_documents)
