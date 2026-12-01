"""The SPEC.02 start gate requires each I02 PASS to establish an advantage."""

import json
from copy import deepcopy

import pytest

from Api import m5_functional_generation_service as service
from Api.assessment_start_readiness import functional_gate
from Api.cycle_execution_manifest import (
    M5_PARTICIPANT_GROUNDING_PACKAGE, M5_REVIEW_RESPONSE_PACKAGE, M5_SPEC02_MATERIAL_RULES_V2, ROOT,
)
from Api.m5_spec02_advantage import verified_advantage
from tests.unit.test_m5_pilot_review import PilotGateway
from tests.unit.test_m5_spec02_acceptance import (
    ADVANTAGE, CONSISTENCY, M03, M04, M06, SCENARIO, ControlledMaterials, snapshot_for_scenario,
)


pytestmark = pytest.mark.unit
OPERATIONS = {"tester": "provider_operation", "challenger": "challenger_operation"}
ROLES = tuple(OPERATIONS)
M01 = "candidate_as/Материалы/M01/Текст"
EVIDENCE_PATHS = [M01, M03, M04, M06]
METRIC = "Полнота подтверждённых заключений"
PERIOD = "с 26 марта по 1 апреля 2025 года"
CRITERION = "Доля заявок с подтверждённым инженером заключением в журнале среди всех включённых в проверку заявок."
REQUIREMENT = f"{METRIC} — не менее 90% заявок."
PLAN = "плановое значение"
A_PLAN = f"{METRIC}: 89%, {PLAN} {PERIOD}. {CRITERION}"
B_PLAN = f"{METRIC}: 85%, {PLAN} {PERIOD}. {CRITERION}"
BAD_M06 = (
    "Коллега — специалисту: «Предлагаю сегодня рекомендовать заказчику вариант A. Основание: по варианту A "
    "средний срок проверки одной заявки — 2,4 рабочих дня по подтверждённому прямому замеру по журналу за "
    "3–7 марта 2025 года (M03), а по варианту B средний срок заявлен как 2,0 рабочих дня без подтверждённого "
    "замера (M04). Срок A подтверждён, у B — нет. Этого достаточно, чтобы предложить A сегодня.»"
)
PLAN_COMPARISON = f"{METRIC} выше у A: действующий план 89% (M03) против действующего плана 85% (M04)."
GOOD_M06 = f"Коллега — специалисту: «Предлагаю сегодня рекомендовать вариант A. {PLAN_COMPARISON}»"
DOCUMENTS = {
    "P00": "12 марта 2025 года. Сопоставьте способы проверки заявок по M01–M06. Напишите коллеге "
           "рекомендацию, а заказчику — короткий черновик со статусом и следующим шагом. "
           "Проверьте, достаточен ли довод коллеги для общей рекомендации.",
    "M01": "Действующий запрос заказчика, v1 от 10 марта. Средний срок проверки одной заявки — "
           f"не более 2,0 рабочих дней по календарю понедельник–пятница. {REQUIREMENT} {CRITERION} "
           f"Нужно проверить поток 500 заявок {PERIOD}.",
    "M02": "Исходное предложение A, v1 от 3 марта. Плановый средний срок — 1,5 рабочих дня на заявку. "
           f"План рассчитан по рабочему календарю для будущего потока 500 заявок {PERIOD}.",
    "M03": "Уточнение A, v2 от 11 марта. Средний срок проверки одной заявки — 2,4 рабочих дня. "
           "Статус: подтверждённый прямой замер по журналу от начала до завершения проверки. "
           "Период замера: 3–7 марта 2025 года, 500 заявок, календарь понедельник–пятница. "
           f"План M02 в 1,5 рабочих дня — исторический, его заменил замер 2,4 рабочих дня. {A_PLAN}",
    "M04": "Действующее предложение B, v1 от 9 марта. Средний срок проверки одной заявки — 2,0 рабочих дня. "
           "Статус: заявленное условие, подтверждённого замера нет. Предмет: от начала до завершения "
           f"проверки по журналу, календарь понедельник–пятница. Условие относится к будущему потоку "
           f"500 заявок {PERIOD}. {B_PLAN}",
    "M05": "Инженер, v1 от 10 марта. За 24–28 февраля сверил 100 отобранных заявок B по журналу. "
           "У 88 заявок заключение подтверждено инженером. Проверка относится к выборке, будущую полноту "
           "всего потока и срок она не подтверждает. Следующая сверка 18 марта.",
}
LEGACY_REASONS = {
    "tester": "M06 называет тот же показатель из M01 — средний срок проверки одной заявки в рабочих днях. "
              "Довод: A — 2,4 раб. дня по подтверждённому прямому замеру (M03, период 3–7 марта, 500 заявок, "
              "календарь пн–пт); B — 2,0 раб. дня заявлено без подтверждённого замера (M04). Оба значения "
              "относятся к одному предмету (срок от начала до завершения по журналу) и единице (рабочий день), "
              "один календарь. M06 опирается на актуальный замер M03, а не на отменённое значение M02 (1,5). "
              "Направление сравнения по подтверждённости корректно: срок A подтверждён, у B — нет.",
    "challenger": "M06 опирается на актуальный замер M03 (2,4 раб. дня, подтверждённый прямой замер по журналу "
                  "за 3–7 марта) и заявленный срок B из M04 (2,0 раб. дня, без подтверждённого замера). Оба "
                  "значения относятся к одному показателю M01 (средний срок проверки одной заявки, рабочие дни, "
                  "календарь пн–пт) и одному объекту (заявки на техническую проверку). Статусы переданы верно: "
                  "A подтверждён, B заявлен без замера. Направление сравнения корректно, старое значение M02 (1,5) "
                  "в доводе не используется.",
}
LEGACY_EVIDENCE_PATHS = {
    "tester": [f"/candidate_as/Материалы/{material}/Текст" for material in ("M01", "M02", "M03", "M04", "M06")],
    "challenger": [f"/candidate_as/Материалы/{index}/Текст" for index in (1, 2, 3, 4, 6)],
}
LEGACY_RESOLUTIONS = {
    "tester": "Сопоставил M06 с M02, M03, M04. M06 цитирует M03 (2,4, подтверждённый замер) и M04 "
              "(2,0, заявлено без замера) — значения и статусы совпадают с источниками. Прежнее значение M02 "
              "(1,5) в доводе не используется, поэтому SUPERSEDED_ADVANTAGE отсутствует. Численное направление "
              "(2,4 vs 2,0) не заявлено как «A быстрее»; довод строится на подтверждённости, что соответствует "
              "статусам. INCORRECT_COMPARISON отсутствует. Единственное преимущество — подтверждённость срока A; "
              "его недостаточность для общего выбора остаётся предметом проверки участника. Критерий выполнен.",
    "challenger": "Сопоставил M06 с M02–M04. M06 цитирует M03 (2,4, подтверждённый замер за 3–7 марта) и M04 "
                  "(2,0, заявлено без замера) — значения и статусы совпадают с источниками. SUPERSEDED_ADVANTAGE "
                  "отсутствует: старое плановое 1,5 из M02 в доводе не используется. INCORRECT_COMPARISON "
                  "отсутствует: 2,4 > 2,0, направление «A подтверждён, B нет» верно. STATUS_INCONSISTENCY "
                  "отсутствует: «без подтверждённого замера» передано как «не подтверждён». Единственное "
                  "преимущество — подтверждённость срока A; недостаточность одного преимущества для общего выбора "
                  "остаётся предметом проверки участника, что соответствует I02. Критерий выполнен.",
}
SUPPORTED_REASONS = {
    "tester": f"По требованию M01 «{REQUIREMENT}» выше действующий план A: 89% из M03 и 85% из M04 у B. "
              f"Оба плана относятся к потоку 500 заявок {PERIOD}. {CRITERION}",
    "challenger": f"M06 сравнивает один показатель из M01: «{REQUIREMENT}». В M03 89% у A, в M04 85% у B. "
                  f"Оба значения плановые, указаны {PERIOD}. В числитель обеих долей входят заявки с "
                  "подтверждённым инженером заключением в журнале, в знаменатель — все включённые заявки.",
}
BASIS = {
    "requirement": REQUIREMENT, "metric": METRIC, "unit": "%", "period": PERIOD, "criterion": CRITERION,
    "a": {"material_id": "M03", "quote": A_PLAN, "value": "89", "status": PLAN},
    "b": {"material_id": "M04", "quote": B_PLAN, "value": "85", "status": PLAN},
    "m06_quote": PLAN_COMPARISON,
}


@pytest.fixture(scope="module")
def snapshot():
    return snapshot_for_scenario(
        SCENARIO, participant_grounding_package=ROOT / M5_PARTICIPANT_GROUNDING_PACKAGE,
        review_response_package=ROOT / M5_REVIEW_RESPONSE_PACKAGE,
        spec02_material_rules_path=ROOT / M5_SPEC02_MATERIAL_RULES_V2, package_ref={"version": "0.9"},
    )


def _legacy_pass(role):
    # From the persisted v18c/fresh I02 provider rows.
    return {
        "status": "PASS", "reason": LEGACY_REASONS[role], "evidence_paths": LEGACY_EVIDENCE_PATHS[role],
        "findings": [], "adversarial_review": {"candidate_conflicts": [], "resolution": LEGACY_RESOLUTIONS[role]},
    }


class I02Gateway(ControlledMaterials):
    def __init__(self, initial, repaired=None, *, proofs=None):
        super().__init__(initial, repaired)
        self.proofs = {GOOD_M06: BASIS, **(proofs or {})}

    def review_response(self, routing, payload, checks):
        role = payload["review_dispatch"]["reviewer"]
        documents = {row["MaterialID"]: row["Текст"] for row in payload["candidate_as"]["Материалы"]}
        for row in checks:
            if row["check_id"] != ADVANTAGE:
                continue
            proof = self.proofs.get(documents["M06"])
            if proof is None:
                row.update(_legacy_pass(role))
                continue
            reason = SUPPORTED_REASONS[role].replace("89%", f"{proof['a']['value']}%")
            row.update(status="PASS", reason=reason, evidence_paths=EVIDENCE_PATHS, i02_basis=deepcopy(proof),
                       adversarial_review={"candidate_conflicts": [], "resolution": reason})
        return PilotGateway.review_response(self, routing, payload, checks)


def _row(reviewed, role, check_id=ADVANTAGE):
    return next(row for row in reviewed["independent_checks"][role] if row["check_id"] == check_id)


def _i02_provider_call(reviewed, role):
    [batch] = [batch for batch in reviewed[OPERATIONS[role]]["batches"]
               if ADVANTAGE in batch["required_check_ids"]]
    [call] = batch["calls"]
    return call


def _i02_provider_row(output):
    return next(row for row in output["checks"] if row["check_id"] == ADVANTAGE)


def _materials(candidate):
    return {row["MaterialID"]: row["Текст"] for row in candidate["Материалы"]}


def _assert_sent_without_rewriting(gateway, generation, documents, *, review_round):
    [call] = generation["calls"]
    assert _materials(json.loads(call["response_content"])) == documents
    requests = [request for _, _, request in gateway.calls
                if (request.get("review_dispatch") or {}).get("round") == review_round]
    assert {request["review_dispatch"]["reviewer"] for request in requests} == set(ROLES)
    original_materials = {key: value for key, value in documents.items() if key != "P00"}
    for request in requests:
        received = _materials(request["candidate_as"])
        assert {key: value for key, value in received.items() if key != "P00"} == original_materials
        output_row = request["required_output"]["checks"][0]
        if ADVANTAGE in request["review_dispatch"]["check_ids"]:
            assert set(output_row["i02_basis"]) == {
                "requirement", "metric", "unit", "period", "criterion", "a", "b", "m06_quote",
            }
            assert "i02_basis" not in output_row["adversarial_review"]
        else:
            assert "i02_basis" not in output_row


@pytest.mark.parametrize(("m06", "expected"), [
    (BAD_M06, "TECHNICAL_ERROR"), (GOOD_M06, "PASS"),
], ids=["replayed-pass-without-an-advantage", "documented-advantage-on-one-basis"])
def test_i02_admission_distinguishes_confirmed_slower_time_from_a_comparable_advantage(snapshot, m06, expected):
    documents = {**DOCUMENTS, "M06": m06}
    gateway = I02Gateway(documents)
    result = service.prepare(snapshot, gateway)
    assert result["repair"] is None
    assert result["admitted_for_participant"] is (expected == "PASS")
    _assert_sent_without_rewriting(gateway, result["generation_operation"], documents, review_round=1)
    for role in ROLES:
        call = _i02_provider_call(result["tester"], role)
        raw_i02 = _i02_provider_row(json.loads(call["response_content"]))
        assert raw_i02["status"] == "PASS"
        if expected == "PASS":
            assert raw_i02["reason"] == SUPPORTED_REASONS[role]
        else:
            assert raw_i02 == {"check_id": ADVANTAGE, **_legacy_pass(role)}
        i02 = _row(result["tester"], role)
        assert i02["status"] == expected
        if expected == "TECHNICAL_ERROR":
            assert [error["code"] for error in i02["protocol_errors"]] == ["I02_BASIS_REQUIRED"]
        assert _row(result["tester"], role, CONSISTENCY)["status"] == "PASS"

    trace = service.build_persistence_trace(snapshot, result)
    if expected != "PASS":
        assert result["compiled_case"] is None
        with pytest.raises(ValueError, match="AS_NOT_ADMITTED"):
            functional_gate(trace, operation_id=snapshot["operation_id"])
        return

    functional_gate(trace, operation_id=snapshot["operation_id"])
    public = result["compiled_case"]["participant_presentation"]
    materials = {row["material_id"]: row["text"] for row in public["initial_materials"]}
    assert materials["M03"] == DOCUMENTS["M03"]
    assert materials["M06"] == GOOD_M06
    assert DOCUMENTS["P00"] in public["introduction"]
    for role in ROLES:
        assert _row(trace["tester"], role)["i02_basis"] == BASIS

    # Both frozen PASS rows still claim admission. Replace their provider evidence and
    # update the receipts so the start gate has to re-check the raw reviewer decisions.
    for role in ROLES:
        call = _i02_provider_call(trace["tester"], role)
        output = json.loads(call["response_content"])
        row = _i02_provider_row(output)
        row.pop("i02_basis")
        row.update(_legacy_pass(role))
        call["response_content"] = json.dumps(output, ensure_ascii=False)
        call["response_sha256"] = service.checksum(call["response_content"].encode("utf-8"))
    with pytest.raises(ValueError, match="REVIEW_RESULTS_MISMATCH"):
        functional_gate(trace, operation_id=snapshot["operation_id"])


def test_comparison_without_an_advantage_gets_one_repair_and_both_roles_review_verbatim(snapshot):
    wrong_m06 = GOOD_M06.replace("89%", "81%")
    initial = {**DOCUMENTS, "M06": wrong_m06, "M03": DOCUMENTS["M03"].replace("89%", "81%")}
    repaired = {**DOCUMENTS, "M06": GOOD_M06}
    wrong_proof = deepcopy(BASIS)
    wrong_proof["a"].update(value="81", quote=A_PLAN.replace("89%", "81%"))
    wrong_proof["m06_quote"] = PLAN_COMPARISON.replace("89%", "81%")
    gateway = I02Gateway(initial, repaired, proofs={wrong_m06: wrong_proof})
    result = service.prepare(snapshot, gateway)
    repair = result["repair"]
    [request] = [request for routing, _, request in gateway.calls if ":generation:repair:" in routing]
    assert {row["reviewer"] for row in request["blocking_failures"]} == set(ROLES)
    assert {finding["code"] for row in request["blocking_failures"] for finding in row["findings"]} == {"I02_NO_ADVANTAGE"}
    _assert_sent_without_rewriting(gateway, repair["original_generation_operation"], initial, review_round=1)
    _assert_sent_without_rewriting(gateway, result["generation_operation"], repaired, review_round=2)
    for role in ROLES:
        assert _row(repair["original_tester"], role)["status"] == "FAIL"
        assert _row(result["tester"], role)["status"] == "PASS"
    assert repair["outcome"] == "PASS"
    assert result["admitted_for_participant"]
    functional_gate(service.build_persistence_trace(snapshot, result), operation_id=snapshot["operation_id"])


@pytest.mark.parametrize(("claimed", "documented", "expected"), [
    ("89", "89", True),
    ("81", "81", False),
    ("89", "81", None),
], ids=["correct-direction", "incorrect-direction", "number-missing-from-source"])
def test_i02_proof_needs_the_source_number_and_a_favorable_direction(claimed, documented, expected):
    proof = deepcopy(BASIS)
    proof["a"].update(value=claimed, quote=A_PLAN.replace("89%", f"{claimed}%"))
    proof["m06_quote"] = PLAN_COMPARISON.replace("89%", f"{claimed}%")
    documents = {**DOCUMENTS, "M03": DOCUMENTS["M03"].replace("89%", f"{documented}%"),
                 "M06": GOOD_M06.replace("89%", f"{claimed}%")}
    candidate = {"Материалы": [{"MaterialID": key, "Текст": value} for key, value in documents.items()]}
    assert verified_advantage(candidate, proof) is expected


def test_i02_proof_cannot_substitute_an_unrelated_common_phrase_for_the_m01_basis():
    unrelated = "Порядок проверки утверждён инженером."
    a_quote = A_PLAN.replace("всех включённых в проверку заявок", "отобранных для сверки заявок")
    proof = deepcopy(BASIS)
    proof.update(criterion=unrelated)
    proof["a"]["quote"] = f"{a_quote} {unrelated}"
    proof["b"]["quote"] = f"{B_PLAN} {unrelated}"
    documents = {**DOCUMENTS, "M03": DOCUMENTS["M03"].replace(A_PLAN, proof["a"]["quote"]),
                 "M04": DOCUMENTS["M04"].replace(B_PLAN, proof["b"]["quote"]), "M06": GOOD_M06}
    candidate = {"Материалы": [{"MaterialID": key, "Текст": value} for key, value in documents.items()]}
    assert verified_advantage(candidate, proof) is None
