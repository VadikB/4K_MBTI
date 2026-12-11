"""One participant-safe start decision; read-only and repeated by start POST.

Coverage status is not admission. PM-03 remains the AS admission authority.
"""

from __future__ import annotations

import json

from Api.m5_case_runtime import checksum



from Api.pilot_plan_admission import _require, pairs, project_plan, validate_snapshot

CONTRACT = "m7_start_readiness/1"

def plan_gate(content: dict, cycle: dict) -> dict | None:
    """Validate frozen design and timing; return its opt-in binding, if any."""
    _require(bool(content.get("route")) and content.get("status") in {"READY", "LIMITED"}, "NO_ROUTE")
    full = pairs(content["full_target_set"])
    planned = pairs(content["planned_target_set"])
    _require(pairs(cycle["target_set_json"]) == full and planned <= full, "TARGET_SET_MISMATCH")
    covered = set().union(*(set(row["target_ids"]) for row in content["route"]))
    missing = {indicator for indicator, _ in full} - covered
    _require(set(content["uncovered_target_ids"]) == missing
             and content["status"] == ("LIMITED" if missing else "READY"), "COVERAGE_STATUS_MISMATCH")
    _require(not ({indicator for indicator, _ in planned} - covered), "PLANNED_TARGET_GAP")
    for name in ("time_budget_seconds", "calendar_window_seconds"):
        _require(type(cycle.get(name)) is int and cycle[name] > 0 and content.get(name) == cycle[name],
                 "TIMING_MISMATCH")
    binding = content.get("pilot_plan_binding")
    from Api.cycle_execution_manifest import resolve_specialist_preparation_policy

    specialist_policy = resolve_specialist_preparation_policy(cycle)
    if specialist_policy is not None:
        _require(content.get("specialist_preparation_policy_ref") == specialist_policy["ref"] and binding,
                 "SPECIALIST_ROUTE_POLICY_INVALID")
    else:
        _require(content.get("specialist_preparation_policy_ref") is None, "SPECIALIST_ROUTE_POLICY_INVALID")
    if binding is None:
        _require(content["status"] == "READY" and planned == full, "APPROVED_BINDING_REQUIRED")
        return None
    _require(binding.get("contract") == "m7_pilot_plan_binding/1"
             and checksum({key: value for key, value in binding.items() if key != "binding_checksum"})
             == binding.get("binding_checksum"), "BINDING_CHECKSUM_MISMATCH")
    snapshot = binding["admission_snapshot"]
    design = validate_snapshot(snapshot)
    _require(full == pairs(design["full_m2_matrix"]), "FULL_M2_MISMATCH")
    projected = project_plan(snapshot, targets=content["full_target_set"], catalog=content["catalog"],
                             catalog_ref=content["catalog_ref"], role_ref=cycle["selected_role_ref_json"],
                             specialist_policy=specialist_policy)
    _require(planned == pairs(projected["planned_targets"])
             and set(content.get("outside_plan_target_ids", [])) == set(projected["outside_plan_target_ids"])
             and content.get("uncovered_planned_target_ids") == [], "TARGET_SET_MISMATCH")
    _require(content["route"] == projected["route"] and content.get("route_coverage") == projected.get("route_coverage"),
             "ROUTE_MISMATCH")
    for name in ("time_budget_seconds", "calendar_window_seconds"):
        _require(cycle[name] == projected["timing"][name], "TIMING_MISMATCH")
    _require(binding["profile_ref"] == {"id": cycle["personalized_profile_id"],
             "checksum": cycle["profile_ref_json"]["checksum"]}, "PROFILE_SCOPE_MISMATCH")
    _require(binding["assignment_scope"]["assignment_id"] == cycle.get("assignment_id")
             and binding["assignment_scope"]["recipient_user_id"] == cycle["owner_user_id"]
             and binding["assignment_scope"]["organization_id"] == cycle["organization_id"],
             "ASSIGNMENT_SCOPE_MISMATCH")
    sources = cycle["parameter_sources_json"]
    _require(sources.get("resolution_checksum") == content.get("parameter_resolution_checksum"), "TIMING_MISMATCH")
    _require(checksum({"values": {name: cycle[name] for name in ("time_budget_seconds", "calendar_window_seconds")},
                       "sources": content["parameter_sources"]}) == content["parameter_resolution_checksum"],
             "TIMING_MISMATCH")
    for name, short in (("time_budget_seconds", "time_budget"), ("calendar_window_seconds", "calendar_window")):
        source = binding["timing_sources"][name]
        _require(content["parameter_sources"].get(name) == sources.get(short) == source
                 and source.get("kind") == "program" and bool(source.get("revision_id"))
                 and source.get("organization_id") == cycle["organization_id"]
                 and source.get("assessment_configuration_id") == design["configuration"]["id"],
                 "SCOPED_TIMING_REQUIRED")
    return binding


def read(connection,*,cycle_id,user_id):
    return {'contract':CONTRACT,'cycle_id':str(cycle_id),'can_start':False,
            'reasons':['HISTORICAL_RUNTIME_RETIRED']}
