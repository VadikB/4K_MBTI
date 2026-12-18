"""No SQL/provider: contract regression of exact design, stage and time gates."""
from copy import deepcopy

import pytest

from Api.assessment_start_readiness import plan_gate
from Api.m5_case_runtime import checksum
from tests.legacy_execution.legacy_json import checksum as candidate_checksum
from Api.pilot_plan_admission import project_plan
from tests.unit.test_pilot_plan_admission import inputs, snapshot

pytestmark = pytest.mark.unit


def accepted_plan():
    s = snapshot()
    args = inputs(s)
    projection = project_plan(s, **args)
    sources = {name: {"kind": "program", "revision_id": "synthetic-timing", "checksum": "a" * 64,
                     "organization_id": 10, "assessment_configuration_id": 11}
               for name in ("time_budget_seconds", "calendar_window_seconds")}
    binding = {"contract": "m7_pilot_plan_binding/1", "admission_snapshot": s,
               "profile_ref": {"id": 101, "checksum": "b" * 64},
               "assignment_scope": {"assignment_id": 41, "organization_id": 10, "recipient_user_id": 99},
               "timing_sources": sources}
    binding["binding_checksum"] = checksum(binding)
    resolution = checksum({"values": projection["timing"], "sources": sources})
    cycle = {"personalized_profile_id": 101, "owner_user_id": 99, "organization_id": 10,
             "assignment_id": 41, "profile_ref_json": {"checksum": "b" * 64},
             "target_set_json": args["targets"], "selected_role_ref_json": args["role_ref"],
             **projection["timing"], "parameter_sources_json": {
                 "time_budget": sources["time_budget_seconds"], "calendar_window": sources["calendar_window_seconds"],
                 "resolution_checksum": resolution}}
    plan = {"status": "LIMITED", "full_target_set": args["targets"],
            "planned_target_set": projection["planned_targets"], "route": projection["route"],
            "catalog": args["catalog"], "catalog_ref": args["catalog_ref"],
            "uncovered_target_ids": projection["outside_plan_target_ids"],
            "outside_plan_target_ids": projection["outside_plan_target_ids"], "uncovered_planned_target_ids": [],
            "parameter_sources": sources, "parameter_resolution_checksum": resolution,
            "pilot_plan_binding": binding, **projection["timing"]}
    return deepcopy(plan), deepcopy(cycle)




def test_exact_accepted_limited_is_design_admissible_without_changing_full_m2():
    plan, cycle = accepted_plan()
    binding = plan_gate(plan, cycle)
    assert binding == plan["pilot_plan_binding"]
    assert len(cycle["target_set_json"]) == 61
    assert len(plan["planned_target_set"]) == 39


@pytest.mark.parametrize("mutate", [
    lambda p, c: p.pop("pilot_plan_binding"),
    lambda p, c: p.update(status="READY"),
    lambda p, c: p.update(status="NO_ROUTE"),
    lambda p, c: p["route"].pop(),
    lambda p, c: p["planned_target_set"].pop(),
    lambda p, c: p["full_target_set"].pop(),
    lambda p, c: p["outside_plan_target_ids"].pop(),
    lambda p, c: p["uncovered_planned_target_ids"].append("synthetic-gap"),
    lambda p, c: p["pilot_plan_binding"]["admission_snapshot"]["owner_decision"]["methodologist"].update(status="PENDING"),
    lambda p, c: c.update(personalized_profile_id=999),
    lambda p, c: c.update(assignment_id=999),
    lambda p, c: c.update(owner_user_id=999),
    lambda p, c: c.update(organization_id=999),
    lambda p, c: c.update(time_budget_seconds=3600),
    lambda p, c: c["parameter_sources_json"].update(resolution_checksum="0" * 64),
])
def test_missing_approval_or_foreign_scope_never_becomes_ready(mutate):
    plan, cycle = accepted_plan()
    mutate(plan, cycle)
    with pytest.raises(ValueError, match="PILOT_PLAN_"):
        plan_gate(plan, cycle)
