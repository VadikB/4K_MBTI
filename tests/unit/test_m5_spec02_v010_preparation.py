"""Verify the frozen work task reaches generation, both reviewers and repair."""
from copy import deepcopy
import json

import pytest

from Api.assessment_start_readiness import functional_gate
from Api.cycle_execution_manifest import M5_PARTICIPANT_GROUNDING_PACKAGE, M5_REVIEW_RESPONSE_PACKAGE, ROOT
from Api.m5_battery_contract import load_scenario
from Api.m5_battery_profile import review, verified_receipt
from Api.m5_functional_generation_service import build_passport_snapshot, build_persistence_trace, prepare
from Api.m5_functional_tester import normalize_results
from tests.spec02_v010_fixture import ADVANTAGE, CASE_ID, MUTATIONS, PACKETS, PROFILES, TASKS, WorkTaskGateway, task_selection


pytestmark = pytest.mark.unit
BANK = ROOT / "assessment_definitions/cases/competencies_4k/functional-personalization/0.10"
SCENARIO = BANK.parent.with_name("functional-personalization-runtime") / "1.11.1"
REVIEW = ROOT / "assessment_definitions/prompts/m5_functional_passport/v9"


@pytest.fixture(scope="module")
def case_selection():
    package = json.loads((BANK / "case-package.json").read_bytes())
    case = next(row for row in package["cases"] if row["case_id"] == CASE_ID)
    manifest = json.loads((BANK / "manifest.json").read_bytes())
    return case, {"id": manifest["id"], "version": package["version"]}


def snapshot(case_selection, profile, gateway):
    case, bank = case_selection
    design = load_scenario(case, SCENARIO)
    fit = review(profile, [design], gateway, operation_id="spec02-v010")[CASE_ID]
    return build_passport_snapshot(
        case_version=case, profile=profile, operation_id="spec02-v010", synthetic=True, package_ref=bank,
        as_package=REVIEW, review_response_package=ROOT / M5_REVIEW_RESPONSE_PACKAGE,
        participant_grounding_package=ROOT / M5_PARTICIPANT_GROUNDING_PACKAGE,
        battery_scenario_package=SCENARIO, battery_profile_fit=fit,
    )


@pytest.mark.parametrize("name", ["hr", "sales"])
def test_preparation_preserves_task_through_each_provider_stage(case_selection, name):
    gateway = WorkTaskGateway(name)
    source = snapshot(case_selection, PROFILES[name], gateway)
    assert len(gateway.profile_calls) == 2 and not gateway.calls
    task = source["work_task"]
    assert {key: task[key] for key in TASKS[name]} == TASKS[name]
    assert task["evidence"] == task_selection(name)["task"]["evidence"]
    assert task["passport_ref"]["pointer"].endswith("/18 Правила персонализации и ролевой адаптации/Подготовка AS")
    result = prepare(source, gateway)
    assert result["admitted_for_participant"] and result["repair"] is None
    assert all(sent["work_task"] == task for _, _, sent in gateway.calls)
    assert {payload["review_dispatch"]["reviewer"] for _, _, payload in gateway.calls if "review_dispatch" in payload} == {
        "tester", "challenger",
    }
    trace = build_persistence_trace(source, result)
    functional_gate(trace, operation_id=source["operation_id"])
    trace["source_snapshot"]["work_task"]["object"] = "Другой предмет"
    with pytest.raises(ValueError, match="PILOT_PLAN_WORK_TASK_MISMATCH"):
        functional_gate(trace, operation_id=source["operation_id"])
    presentation = result["compiled_case"]["participant_presentation"]
    docs = {row["MaterialID"]: row for row in result["candidate_as"]["Материалы"]}
    assert presentation["introduction"] == docs["P00"]["Текст"]
    assert presentation["introduction"] == PACKETS[name]["P00"]
    assert presentation["number_initial_materials"] is True
    assert [(row["material_id"], row["title"], row["text"]) for row in presentation["initial_materials"]] == [
        (key, docs[key]["Название"], PACKETS[name][key]) for key in ("M01", "M02", "M03", "M04", "M05", "M06")
    ]


def test_equivalent_wording_of_the_bound_task_is_admitted(case_selection, monkeypatch):
    original = PACKETS["hr"]
    paraphrased = {
        **original,
        "P00": original["P00"].replace("первичной проверки анкет отклика на вакансию",
                                       "проверки анкет кандидатов на первом этапе подбора"),
        "M01": original["M01"].replace("Ответ о статусе сегодня до 15:00.",
                                       "До 15:00 сегодня сообщите, на каком этапе работа."),
    }
    monkeypatch.setitem(PACKETS, "hr", paraphrased)
    gateway = WorkTaskGateway("hr")
    source = snapshot(case_selection, PROFILES["hr"], gateway)
    assert source["work_task"]["stage"] == TASKS["hr"]["stage"]
    result = prepare(source, gateway)
    assert result["admitted_for_participant"] and result["repair"] is None
    card = result["compiled_case"]["participant_presentation"]
    assert card["introduction"] == paraphrased["P00"] != original["P00"]
    assert card["initial_materials"][0]["text"] == paraphrased["M01"] != original["M01"]


def test_missing_work_or_authority_stops_before_material_generation(case_selection):
    role_title = {"user_context": {"position_or_status": "HR-партнёр"}}
    gateway = WorkTaskGateway("hr")
    with pytest.raises(ValueError, match="M5_BATTERY_PROFILE_CLARIFICATION_REQUIRED:18/рабочая функция"):
        snapshot(case_selection, role_title, gateway)
    assert gateway.profile_calls == gateway.calls == []

    profile = deepcopy(PROFILES["hr"])
    del profile["user_context"]["constraints_and_interactions"]
    with pytest.raises(ValueError, match="M5_BATTERY_PROFILE_CLARIFICATION_REQUIRED:18/authority"):
        snapshot(case_selection, profile, gateway)
    assert len(gateway.profile_calls) == 1 and not gateway.calls


@pytest.mark.parametrize("status", ["clarification_required", "incompatible"])
def test_work_task_preflight_can_stop_after_applicability_review(case_selection, status):
    gateway = WorkTaskGateway("hr", selection={"status": status, "task": None})
    with pytest.raises(ValueError, match=f"M5_BATTERY_PROFILE_{status.upper()}:18/work_task"):
        snapshot(case_selection, PROFILES["hr"], gateway)
    assert len(gateway.profile_calls) == 2 and not gateway.calls


def test_malformed_binding_cannot_generate_and_receipt_detects_profile_change(case_selection):
    selection = task_selection("hr")
    selection["task"]["evidence"]["object"]["path"] = "user_context/regular_tasks/0"
    gateway = WorkTaskGateway("hr", selection=selection)
    with pytest.raises(ValueError, match="M5_BATTERY_WORK_TASK_EVIDENCE_INVALID"):
        snapshot(case_selection, PROFILES["hr"], gateway)
    assert not gateway.calls

    case, _ = case_selection
    design = load_scenario(case, SCENARIO)
    receipt = review(PROFILES["hr"], [design], WorkTaskGateway("hr"), operation_id="spec02-v010-receipt")[CASE_ID]
    altered = deepcopy(PROFILES["hr"])
    altered["user_context"]["regular_tasks"].reverse()
    with pytest.raises(ValueError, match="M5_BATTERY_WORK_TASK_EVIDENCE_INVALID"):
        verified_receipt(altered, design, receipt)


def test_selected_owners_list_keeps_their_responsibilities(case_selection):
    selection = task_selection("hr")
    owners = ["Руководитель подбора — сроки", "Владелец HR-процесса — правила проверки"]
    selection["task"]["decision_owners"] = owners
    prepared = snapshot(case_selection, PROFILES["hr"], WorkTaskGateway("hr", selection=selection))
    assert prepared["work_task"]["decision_owners"] == "; ".join(owners)


@pytest.mark.parametrize("mutation", MUTATIONS)
def test_semantic_review_cites_real_document_and_repair_rechecks_same_task(case_selection, mutation):
    gateway = WorkTaskGateway("hr", mutation=mutation)
    source = snapshot(case_selection, PROFILES["hr"], gateway)
    result = prepare(source, gateway)
    assert result["admitted_for_participant"] and result["repair"]["outcome"] == "PASS"
    check_id, material_id, _, fragment = MUTATIONS[mutation]
    rejected = result["repair"]["original_candidate_as"]
    material_index = next(index for index, row in enumerate(rejected["Материалы"]) if row["MaterialID"] == material_id)
    for role, checks in result["repair"]["original_tester"]["independent_checks"].items():
        check = next(row for row in checks if row["check_id"] == check_id)
        assert check["status"] == "FAIL" and check["source_ref"]["passport"]["sha256"]
        assert check["source_ref"]["supplemental_locations"]
        assert check["source_ref"]["work_task"] == source["work_task"]["passport_ref"]
        finding, = check["findings"]
        assert finding["actual"]["phrase"] == fragment
        assert finding["paths"] == [f"/candidate_as/Материалы/{material_index}/Текст"]
        assert finding["requirement_ref"] == check_id and check["reviewer"] == role
    assert {payload["review_dispatch"]["round"] for _, _, payload in gateway.calls if "review_dispatch" in payload} == {1, 2}
    assert all(sent["work_task"] == source["work_task"] for _, _, sent in gateway.calls)
    functional_gate(build_persistence_trace(source, result), operation_id=source["operation_id"])


def test_semantic_finding_with_invented_quote_is_protocol_error(case_selection):
    mutation = "object"
    gateway = WorkTaskGateway("hr", mutation=mutation, review_quote="Фраза отсутствует в источнике")
    source = snapshot(case_selection, PROFILES["hr"], gateway)
    tested = prepare(source, gateway)["tester"]
    check = next(row for row in tested["independent_checks"]["tester"] if row["check_id"] == MUTATIONS[mutation][0])
    assert check["status"] == "TECHNICAL_ERROR"
    assert "WORK_TASK_FINDING_EVIDENCE_REQUIRED" in {error["code"] for error in check["protocol_errors"]}


def test_i02_sources_exclude_timing_only_in_p00_and_m05(case_selection):
    source = snapshot(case_selection, PROFILES["hr"], WorkTaskGateway("hr"))
    plan = source["applicability_plan"]
    check = next(check for check in plan["required_checks"] if check["check_id"] == ADVANTAGE)
    assert set(check["finding_evidence_sections"]) == {f"candidate_as/Материалы/{key}" for key in ("M01", "M02", "M03", "M04", "M06")}
    plan = {**plan, "required_checks": [check]}
    candidate = {"Материалы": [{"MaterialID": key, "Текст": text} for key, text in PACKETS["hr"].items()]}
    paths = ["candidate_as/Материалы/P00/Текст", "candidate_as/Материалы/M05/Текст"]
    spurious = {"check_id": ADVANTAGE, "status": "FAIL", "reason": "В M05 упомянуто 12:00.",
                "findings": [{"code": "WRONG_ADVANTAGE", "severity": "blocking", "paths": paths,
                              "reason": "Срок возможной проверки указан в M05.", "requirement_ref": ADVANTAGE}]}
    result, = normalize_results(plan, [spurious], candidate_as=candidate)
    assert result["status"] == "TECHNICAL_ERROR"
    assert {row["code"] for row in result["protocol_errors"]} == {"FINDING_EVIDENCE_UNRELATED"}
