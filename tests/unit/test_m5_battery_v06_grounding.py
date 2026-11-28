"""Check the v0.6 candidate with the grounded profile and addressing rules from #312."""

import json
from uuid import NAMESPACE_URL, uuid5

import pytest

from Api.assessment_start_readiness import functional_gate
from Api.cycle_execution_manifest import (
    BATTERY_V06_SCENARIO_PACKAGE, M5_BATTERY_PILOT_REVIEW_PACKAGES,
    M5_PARTICIPANT_GROUNDING_PACKAGE, M5_REVIEW_RESPONSE_PACKAGE, ROOT,
)
from Api.m5_battery_contract import load_scenario
from Api.m5_battery_profile import review
from Api.m5_functional_generation_service import build_passport_snapshot, build_persistence_trace, prepare
from Api.m5_functional_tester import checksum
from Api.m5_participant_grounding import FINDING
from Api.m5_runtime_rules import load_runtime_rule_package
from scripts.plan_specialist_program_release import BATTERY_V06_PACKAGE, BATTERY_V06_RUNTIME, build_release_artifacts
from tests.integration.test_m5_battery_v06_scenarios_db import ControlledV06Gateway
from tests.unit.test_m5_battery_v06_profile_fit import SPEC02, FitGateway, evidence
from tests.unit.test_m5_participant_grounding import PROFESSIONAL, WORK, WORK_DIVISION, document


pytestmark = pytest.mark.unit
SELLING_TASK = "Сравниваю цены и условия предложений для заказчиков."
SELLING_DECISION = "После сравнения предложений рекомендую коллеге подходящий вариант и готовлю черновик для заказчика."
SELLING_LIMIT = "Могу рекомендовать вариант. Техническую пригодность подтверждает инженер, срок утверждает коллега."
P00 = "Сравните предложения для заказчика по проверке заявок. Изучите M01–M06."
ENGINEER_LETTER = "Приложено письмо.\nКому: инженеру из команды внедрения.\n«Вы — эксперт по внедрению.»"
ENGINEER_SUBSTITUTION = "Вы — инженер по внедрению и сами подтверждаете техническую пригодность."
P00_PATH = "candidate_as/Материалы/P00/Текст"


class SellerGateway(ControlledV06Gateway):
    def __init__(self, passage):
        super().__init__()
        self.passage = passage

    def chat_with_trace(self, messages, **kwargs):
        response = super().chat_with_trace(messages, **kwargs)
        routing = kwargs["routing_key"]
        if ":generation:" in routing:
            candidate = json.loads(response.content)
            candidate["AssessmentSituationID"] = str(uuid5(NAMESPACE_URL, "m5-v06-grounding:" + self.passage))
            opening = next(row for row in candidate["Материалы"] if row["MaterialID"] == "P00")
            opening["Текст"] = P00 if ":repair:" in routing else P00 + "\n\n" + self.passage
            response.content = json.dumps(candidate, ensure_ascii=False)
        return response

    def review_response(self, routing, payload, checks):
        for row in checks:
            if row["check_id"] == PROFESSIONAL and ENGINEER_SUBSTITUTION in document(payload["candidate_as"], "P00"):
                row.update(status="FAIL", findings=[{
                    "code": FINDING, "severity": "blocking", "requirement_ref": PROFESSIONAL,
                    "paths": [P00_PATH], "reason": "В P00 участнику приписаны функции инженера.",
                    "actual": {"phrase": ENGINEER_SUBSTITUTION, "subject": "participant"},
                    "expected": {"basis_path": WORK, "correction": "Поставьте задачу сравнить предложения."},
                }])
        return super().review_response(routing, payload, checks)


@pytest.fixture(scope="module")
def published_case():
    package = json.loads((BATTERY_V06_PACKAGE / "case-package.json").read_bytes())
    runtime = load_runtime_rule_package(
        BATTERY_V06_RUNTIME, package["cases"], expected_case_package_version=package["version"],
    )
    bank, _ = build_release_artifacts(package, runtime, usage_scope="assessment", package_dir=BATTERY_V06_PACKAGE)
    case = next(item for item in package["cases"] if item["case_id"] == SPEC02)
    return case, {"id": bank["id"], "version": bank["version"]}


@pytest.mark.parametrize("tasks", [SELLING_TASK, [SELLING_TASK]], ids=["text", "list"])
@pytest.mark.parametrize("passage", [WORK_DIVISION, ENGINEER_LETTER, ENGINEER_SUBSTITUTION],
                         ids=["work-division", "letter-to-engineer", "role-substitution"])
def test_seller_without_title_keeps_the_same_fit_and_addressing(published_case, tasks, passage):
    case, bank = published_case
    user_context = {"regular_tasks": tasks, "decision_situations": SELLING_DECISION,
                    "constraints_and_interactions": SELLING_LIMIT}
    profile = {"user_context": user_context}
    scenario_path = ROOT / BATTERY_V06_SCENARIO_PACKAGE
    design = load_scenario(case, scenario_path, pilot=True)
    fit_gateway = FitGateway({SPEC02: {
        "work": evidence("regular_tasks", SELLING_TASK),
        "decision": evidence("decision_situations", SELLING_DECISION),
        "authority": evidence("constraints_and_interactions", SELLING_LIMIT),
    }})
    fit = review(profile, [design], fit_gateway, operation_id="v06-seller-fit")[SPEC02]
    assert len(fit_gateway.calls) == 1 and fit_gateway.calls[0]["profile"] == user_context
    assert fit["status"] == "applicable"
    assert fit["evidence"]["work"]["quote"] == SELLING_TASK
    expected_source_paths = {"work": ["user_context/regular_tasks/0"]} if isinstance(tasks, list) else {}
    assert fit.get("evidence_source_paths", {}) == expected_source_paths

    snapshot = build_passport_snapshot(
        case_version=case, profile=profile, operation_id="v06-seller", synthetic=True, battery_pilot=True,
        package_ref=bank, as_package=ROOT / M5_BATTERY_PILOT_REVIEW_PACKAGES["7.0.0"],
        review_response_package=ROOT / M5_REVIEW_RESPONSE_PACKAGE,
        participant_grounding_package=ROOT / M5_PARTICIPANT_GROUNDING_PACKAGE,
        battery_scenario_package=scenario_path, battery_profile_fit=fit,
    )
    assert snapshot["refs"]["participant_grounding"]["version"] == "2.0.0"
    gateway = SellerGateway(passage)
    result = prepare(snapshot, gateway)
    functional_gate(build_persistence_trace(snapshot, result), operation_id=snapshot["operation_id"])
    assert result["admitted_for_participant"]

    clean_opening = snapshot["participant_grounding"]["p00"]["task_opening"] + "\n\n" + P00
    presentation = result["compiled_case"]["participant_presentation"]
    assert presentation["introduction"] == document(result["candidate_as"], "P00")
    repair = result["repair"]
    if passage == ENGINEER_SUBSTITUTION:
        assert repair["outcome"] == "PASS"
        original = repair["original_tester"]
        assert original["aggregation"]["deterministic_failures"] == []
        rejected = repair["original_candidate_as"]
        assert document(rejected, "P00") == clean_opening + "\n\n" + passage
        index = next(index for index, row in enumerate(rejected["Материалы"]) if row["MaterialID"] == "P00")
        for reviewer in ("tester", "challenger"):
            check = next(item for item in original["independent_checks"][reviewer] if item["check_id"] == PROFESSIONAL)
            finding, = check["findings"]
            assert check["status"] == "FAIL"
            assert finding["code"] == FINDING
            assert finding["paths"] == [f"/candidate_as/Материалы/{index}/Текст"]
            assert finding["actual"] == {"phrase": passage, "subject": "participant"}
            assert finding["expected"]["basis_path"] == WORK
        assert document(result["candidate_as"], "P00") == clean_opening
    else:
        assert repair is None
        assert document(result["candidate_as"], "P00") == clean_opening + "\n\n" + passage

    for _, _, sent in gateway.calls:
        assert sent["profile"]["user_context"] == user_context
        assert sent["participant_grounding"] == snapshot["participant_grounding"]
    review_rounds = [result["tester"]] if repair is None else [repair["original_tester"], result["tester"]]
    for number, tested in enumerate(review_rounds, start=1):
        for reviewer, operation in (("tester", "provider_operation"), ("challenger", "challenger_operation")):
            batches = tested[operation]["batches"]
            assert batches
            for batch in batches:
                messages = batch["sent"]["messages"]
                assert any("поле «Кому»" in message["content"] for message in messages if message["role"] == "system")
                sent = json.loads(messages[-1]["content"])
                assert sent["review_dispatch"]["round"] == number
                assert sent["review_dispatch"]["reviewer"] == reviewer
                assert checksum(sent["candidate_as"]) == tested["reviewed_candidate_checksum"]
                for call in batch["calls"]:
                    assert call["review_binding_matches"]
                    assert call["review_dispatch"]["candidate_sha256"] == tested["reviewed_candidate_checksum"]
