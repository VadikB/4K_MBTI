import json

import pytest

from Api import m8_results
from Api.assessment_start_readiness import plan_gate
from Api.m5_case_runtime import checksum
from Api.m8_report_access import public_projection
from Api.m8_report_package import load_package
from Api.pilot_plan_admission import ROOT, PUBLISHER_CONTRACT, project_plan
from tests.unit.test_assessment_start_readiness import accepted_plan
from tests.unit.test_pilot_plan_admission import inputs, seal, snapshot


pytestmark = pytest.mark.unit
SPEC02, SPEC09 = "CASE.SPEC.02", "CASE.SPEC.09"
BANK = ROOT / "assessment_definitions/cases/competencies_4k/functional-personalization/0.10/case-package.json"
POLICY = {"ref": {"id": "test-specialist-preparation"},
          "route": {"unsatisfied_coverage": "continue_if_nonempty", "selection": "ranked_contribution"}}
FULL_ROUTE = [f"CASE.SPEC.{suffix}" for suffix in ("02", "03", "04", "07", "05", "01", "06", "08")]


def current_design(*, planned_subset=False):
    value = snapshot()
    value.update(contract=PUBLISHER_CONTRACT, owner_decision=None, publisher_release={
        "publisher_user_id": 41, "principal": "synthetic",
        "archive_sha256": "a" * 64, "proposal_content_sha": "b" * 64,
    })
    design = value["review"]["payload"]
    bank = json.loads(BANK.read_bytes())
    design["cases"] = [
        {"case_id": row["case_id"], "version": row["version"], "admitted_checksum": checksum(row),
         "target_ids": [target["indicator_id"] for target in row["indicator_targets"]]}
        for row in bank["cases"]
    ]
    design["observation_occurrences"] = [
        {"case_id": row["case_id"], "case_version": row["version"],
         "indicator_id": target["indicator_id"], "m2_version": target["m2_version"],
         "actual_opportunity": "NOT_RUN", "observation_condition": target["observation_condition"]}
        for row in bank["cases"] for target in row["indicator_targets"]
    ]
    design["catalog_design_occurrences"] = len(design["observation_occurrences"])
    design["proposed_primary_route"] = [
        {**row, "position": position, "pre_generate": False}
        for position, row in enumerate((row for row in design["cases"] if row["case_id"] != SPEC09), 1)
    ]
    design["release_program"] = {**design["program"], "version": "2.2"}
    design["route_requirements"] = {"minimum_target_count": len(design["proposed_target_ids"]),
                                    "required_target_ids": design["proposed_target_ids"]}
    if planned_subset:
        design["route_requirements"]["case_selection"] = "planned_subset"
    value["review"]["proposal_payload_checksum"] = checksum(design)
    return seal(value), bank


def project(excluded, *, policy=POLICY, planned_subset=False):
    value, bank = current_design(planned_subset=planned_subset)
    args = inputs(value)
    for row, source in zip(args["catalog"], bank["cases"], strict=True):
        row.update(contribution_target_ids=row["target_ids"], planned_max_minutes=source["planned_max_minutes"])
        if row["case_id"] in excluded:
            row.update(eligible=False, reasons=["M5_BATTERY_PROFILE_CLARIFICATION_REQUIRED:18/work"],
                       profile_fit={"status": "clarification_required", "stage": "18/profile_fit",
                                    "message": "Нет описания личного действия.", "evidence": "PRIVATE"})
    return project_plan(value, **args, specialist_policy=policy), value, args


def test_assignment_route_can_start_with_seven_cases_and_explains_each_missing_goal(monkeypatch):
    result, source, args = project({SPEC02, SPEC09})
    route, coverage = result["route"], result["route_coverage"]
    assert len(coverage["battery_cases"]) == 9
    assert sum(len(row["target_ids"]) for row in coverage["battery_cases"]) == 55
    assert len(coverage["program_target_ids"]) == 39
    assert len(route) == 7 and len(result["planned_targets"]) == 30
    assert coverage["alarm_required"] is True
    assert coverage["minimum_target_count_met"] is coverage["required_target_ids_met"] is False
    assert len(coverage["missing_required_target_ids"]) == 9
    assert {row["indicator_id"] for row in coverage["target_gaps"]} == set(coverage["missing_required_target_ids"])
    assert all(row["case_ids"] for row in coverage["target_gaps"])
    assert {row["case_id"] for row in coverage["excluded_cases"]} == {SPEC02, SPEC09}
    assert "PRIVATE" not in repr(coverage)
    with pytest.raises(ValueError, match="PILOT_PLAN_PROGRAM_COVERAGE_UNAVAILABLE"):
        project({SPEC02, SPEC09}, policy=None)

    plan, cycle = accepted_plan()
    binding = plan["pilot_plan_binding"]
    binding["admission_snapshot"] = source
    binding["binding_checksum"] = checksum({key: value for key, value in binding.items() if key != "binding_checksum"})
    plan.update(route=route, planned_target_set=result["planned_targets"], route_coverage=coverage,
                catalog=args["catalog"], specialist_preparation_policy_ref=POLICY["ref"],
                uncovered_target_ids=result["outside_plan_target_ids"],
                outside_plan_target_ids=result["outside_plan_target_ids"])
    monkeypatch.setattr("Api.cycle_execution_manifest.resolve_specialist_preparation_policy", lambda _cycle: POLICY)
    assert plan_gate(plan, cycle) == binding
    plan["route_coverage"]["minimum_target_count_met"] = True
    with pytest.raises(ValueError, match="PILOT_PLAN_ROUTE_MISMATCH"):
        plan_gate(plan, cycle)


def test_program_subset_remains_explicit():
    explicit, *_ = project(set(), planned_subset=True)
    coverage = explicit["route_coverage"]
    assert coverage["available_required_target_count"] == 39
    assert coverage["selected_case_ids"] == FULL_ROUTE
    assert coverage["excluded_cases"][0]["reason_code"] == "not_selected_by_program"
    assert coverage["alarm_required"] is False


@pytest.mark.parametrize(("excluded", "expected_ids", "count", "alarm", "reason"), [
    (set(), set(FULL_ROUTE), 39, False, "targets_already_covered"),
    ({SPEC09}, set(FULL_ROUTE), 39, True, "case_profile_data_insufficient"),
    ({SPEC02}, set(FULL_ROUTE) - {SPEC02} | {SPEC09}, 32, True, "case_profile_data_insufficient"),
    ({SPEC02, SPEC09}, set(FULL_ROUTE) - {SPEC02}, 30, True, "case_profile_data_insufficient"),
])
def test_ranked_route_under_unmodified_program_requirements(excluded, expected_ids, count, alarm, reason):
    result, source, _ = project(excluded)
    assert "case_selection" not in source["review"]["payload"]["route_requirements"]
    coverage = result["route_coverage"]
    assert set(coverage["selected_case_ids"]) == expected_ids
    assert coverage["available_required_target_count"] == count
    assert coverage["alarm_required"] is alarm
    if count == 39:
        assert coverage["selected_case_ids"] == FULL_ROUTE
        assert coverage["required_target_ids_met"] and coverage["minimum_target_count_met"]
    expected_omissions = excluded or {SPEC09}
    assert {row["case_id"]: row["reason_code"] for row in coverage["excluded_cases"]} == dict.fromkeys(
        expected_omissions, reason,
    )


def test_archived_policy_replays_previously_appended_eligible_case():
    archived = {"route": {"unsatisfied_coverage": "continue_if_nonempty"}}
    result, *_ = project(set(), policy=archived)
    coverage = result["route_coverage"]
    assert coverage["selected_case_ids"] == [*FULL_ROUTE, SPEC09]
    assert coverage["excluded_cases"] == []


def test_required_ids_are_checked_even_when_minimum_count_is_met():
    _, value, args = project({SPEC02, SPEC09})
    design = value["review"]["payload"]
    design["route_requirements"]["minimum_target_count"] = 30
    value["review"]["proposal_payload_checksum"] = checksum(design)
    result = project_plan(seal(value), **args, specialist_policy=POLICY)["route_coverage"]
    assert result["minimum_target_count_met"] is True
    assert result["required_target_ids_met"] is False
    assert result["alarm_required"] is True


def test_case_target_plan_deviation_alarms_even_when_another_case_preserves_the_goal():
    _, value, args = project(set())
    case = next(row for row in args["catalog"] if row["case_id"] == SPEC02)
    case["contribution_target_ids"] = [indicator for indicator in case["target_ids"] if indicator != "K4.I12"]
    result = project_plan(value, **args, specialist_policy=POLICY)["route_coverage"]
    assert result["available_required_target_count"] == 39
    assert result["case_discrepancies"] == [{
        "case_id": SPEC02, "case_version": case["case_version"], "reason_code": "case_target_plan_mismatch",
        "expected_target_count": 9, "planned_target_count": 8, "missing_target_ids": ["K4.I12"],
        "unexpected_target_ids": [],
    }]
    assert result["alarm_required"] is True


def test_empty_route_has_no_planned_goals_and_case_source_mismatch_fails_before_degradation():
    value, bank = current_design()
    excluded = {row["case_id"] for row in bank["cases"]}
    result, _, args = project(excluded)
    assert result["route"] == result["planned_targets"] == []
    assert result["route_coverage"]["available_target_count"] == 0
    assert result["route_coverage"]["alarm_required"] is True
    args["catalog"][0]["target_ids"] = []
    with pytest.raises(ValueError, match="PILOT_PLAN_CASE_TARGET_SET_MISMATCH"):
        project_plan(value, **args, specialist_policy=POLICY)


def test_report_and_pdf_distinguish_accepted_eligible_route_and_observed_results(monkeypatch):
    projected, _, args = project({SPEC02, SPEC09})
    route_coverage = projected["route_coverage"]
    indicator = route_coverage["missing_required_target_ids"][0]
    c46 = {"payload_json": {"collection": {"reason": "user_completed_scenario"},
                            "plan": {"untraversed_route": projected["route"], "route_coverage": route_coverage}}}
    full_cut = {"numerator": 10, "denominator": 61, "ratio": 10 / 61}
    planned_indicator, other_planned = [row["indicator_id"] for row in projected["planned_targets"][:2]]
    c56 = {"full_target_set": args["targets"], "planned_target_set": projected["planned_targets"],
           "coverage": {"full_m2": {"indicator_assessments": full_cut, "admissible_contributions": {
               "missing_reasons": {indicator: "NO_JUSTIFIED_FINAL_IA", planned_indicator: "NO_INTERPRETABLE_IA",
                                   other_planned: "NO_JUSTIFIED_FINAL_IA"},
           }}, "cycle_plan": {
               "indicator_assessments": {"numerator": 10, "denominator": 30, "ratio": 10 / 30}}},
           "cycle_context": {"assessment_situations": [
               {"status": "closed", "handoff_id": str(i)} for i in range(len(projected["route"]))]}}
    template = load_package()["template"]
    skill = {"skill_id": "S1", "skill_name": "Синтетический навык", "outcome": "no_result",
             "components": [{"required_indicator_ids": [indicator, planned_indicator, other_planned]}]}
    skill["presentation"] = m8_results._skill_presentation(skill, c56, c46, {}, template)
    assert skill["presentation"]["program_route_gaps"][0]["indicator_id"] == indicator
    reason_copy = template["skill_result"]["source_reasons"]["NO_JUSTIFIED_FINAL_IA"]
    assert skill["presentation"]["reasons"][-1] == {"code": "NO_INTERPRETABLE_IA", "message": reason_copy}
    assert not any(reason["code"] == "NO_JUSTIFIED_FINAL_IA" for reason in skill["presentation"]["reasons"])
    assert skill["presentation"]["source_reason_codes"] == ["NO_INTERPRETABLE_IA", "NO_JUSTIFIED_FINAL_IA"]
    context = m8_results._coverage_context(c46, c56)
    report = {"c67": {"template_version": "m8-basic-report/1.5.0", "coverage_context": context,
                      "coverage": c56["coverage"], "skills": [skill], "descriptive": {}, "limitations": [],
                      "partial_result": m8_results._partial_result_projection(
                          c46, c56, {"status": "completed"}, template)}}
    public = public_projection(report)["c67"]
    assert public["coverage_context"]["catalog_possibility"]["numerator"] == 39
    assert public["coverage_context"]["program_plan"]["numerator"] == 30
    assert public["coverage_context"]["program_plan"]["denominator"] == 39
    assert public["coverage"]["cycle_plan"]["indicator_assessments"]["numerator"] == 10
    assert public["coverage"]["cycle_plan"]["indicator_assessments"]["denominator"] == 30
    assert public["coverage"]["full_m2"]["indicator_assessments"]["denominator"] == 61
    assert public["partial_result"]["plan_completed"] is True
    assert public["partial_result"]["progress"]["interrupted"] == 0
    captured = []
    monkeypatch.setattr(m8_results, "render_typst_report", lambda payload, _: captured.append(payload))
    m8_results.render_pdf(report)
    assert [row["rows"][0]["value"] for row in captured[0]["coverage"]] == ["30/39", "10/61", "10/30"]
    assert any(indicator in reason for reason in captured[0]["skills"][0]["reasons"])
    assert reason_copy in captured[0]["skills"][0]["reasons"]
    assert template["skill_result"]["unknown_reason"] not in captured[0]["skills"][0]["reasons"]
