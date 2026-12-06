"""One participant-safe start decision; read-only and repeated by start POST.

Coverage status is not admission. PM-03 remains the AS admission authority.
"""
from __future__ import annotations

import json

from Api.m5_case_runtime import checksum
from Api import m5_spec02_facts
from Api import m5_situation_review_policy as review_policy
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


def _strict_supplement_request_matches(source: dict, operation: dict, shape: dict) -> bool:
    from Api.m5_specialist_supplements import rules_for

    if not isinstance(operation, dict):
        return False
    sent = (operation.get("sent") or {}).get("messages") or []
    try:
        request = next(message["content"] for message in reversed(sent) if message.get("role") == "user")
        payload = json.loads(request)
        requirements = payload.get("requirements", {})
    except (AttributeError, KeyError, TypeError, ValueError, StopIteration):
        return False
    return (payload.get("situation_supplement_contract") == rules_for(source)
            and isinstance(requirements, dict) and all(requirements.get(key) == value for key, value in shape.items()))


def _strict_supplement_shape(source: dict, cycle: dict | None) -> dict:
    from Api import m5_battery_contract, m5_passport_generation, m5_specialist_supplements
    from Api.cycle_execution_manifest import ROOT, battery_pilot_review_path, resolve_cycle_dependency

    directory = (resolve_cycle_dependency(cycle, "m5_functional_as") if cycle is not None else
                 ROOT / battery_pilot_review_path(source["refs"]["protocol_package"]))
    contract, _, _ = m5_passport_generation.read_as_package(directory)
    fields = m5_battery_contract.candidate_contract(contract)["fields"]
    return m5_specialist_supplements.response_shape(list(fields))


def _strict_original_supplements_match(supplement_input: dict, repair: dict) -> bool:
    from Api.m5_functional_generation_service import checksum as candidate_checksum
    from Api.m5_specialist_supplements import bind_sources

    candidate = repair.get("original_candidate_as")
    rows = repair.get("original_situation_supplements")
    operation = repair["original_generation_operation"]
    return (isinstance(candidate, dict) and isinstance(rows, list)
            and candidate_checksum(candidate) == repair.get("original_candidate_checksum") == operation.get("candidate_checksum")
            and candidate_checksum(rows) == operation.get("supplement_receipt_checksum")
            and bind_sources(supplement_input, candidate, rows) == rows)


def functional_gate(trace: dict, *, operation_id: str | None = None,
                    cycle: dict | None = None, case_version: dict | None = None,
                    evidence_scope: dict | None = None) -> None:
    """Recheck the terminal candidate and the decision made under the frozen rule."""
    from Api.m5_participant_grounding import sent_with_basis
    from Api.m5_functional_generation_service import (
        archived_diagnostic_review_matches, bound_review_results_match, checksum as candidate_checksum,
        frozen_battery_review_plan, review_dispatches_match,
    )
    from Api.m5_functional_tester import (
        BATTERY_REVIEW_SCOPES, SERVER_BOUND_REVIEW_PACKAGES, aggregate, aggregate_reviews, reviewer_checks,
    )
    from Api.m5_specialist_supplements import bind_sources, rules_for, strict_contract
    candidate = trace.get("accepted_as")
    _require(isinstance(candidate, dict) and candidate_checksum(candidate) == trace.get("candidate_checksum"),
             "FINAL_CANDIDATE_MISMATCH")
    tester = trace.get("tester") or {}
    _require(trace.get("tester_input_checksum") == (tester.get("provider_operation") or {}).get("input_checksum")
             and bool(trace.get("tester_input_checksum")), "STAGE_INPUT_MISMATCH")
    aggregation = tester.get("aggregation") or {}
    admission = trace.get("admission_decision")
    frozen_rule = (review_policy.cycle_rule(cycle) if cycle is not None else
                   admission["rule"] if admission else review_policy.rule())
    _require(trace.get("admitted_for_participant") is True, "AS_NOT_ADMITTED")
    if not admission:
        _require(frozen_rule["mode"] == "standard"
                 and aggregation.get("admitted_for_participant") is True
                 and aggregation.get("status") in {"PASS", "PASS_WITH_WARNINGS"}, "AS_NOT_ADMITTED")
    else:
        _require(admission.get("rule") == frozen_rule, "AS_NOT_ADMITTED")
        if cycle is not None and (trace.get("cycle_id") is not None or frozen_rule["mode"] == "advisory"):
            _require(trace.get("cycle_id") == str(cycle["cycle_id"]), "AS_SCOPE_MISMATCH")
    generation = trace.get("generation_operation") or {}
    repair = trace.get("repair")
    round_no = review_policy.review_round(repair)
    _require(bool(generation.get("operation_id")) and bool(generation.get("input_checksum"))
             and generation.get("kind") == ("generation_repair" if round_no == 2 else "generation"),
             "GENERATION_STAGE_MISSING")
    if repair:
        if round_no == 2:
            _require((repair.get("repair_generation_operation") or {}).get("operation_id") == generation["operation_id"],
                     "FINAL_REPAIR_MISMATCH")
        else:
            _require(repair.get("original_generation_operation") == generation
                     and repair.get("original_candidate_checksum") == trace["candidate_checksum"]
                     and repair.get("original_tester") == tester, "FINAL_REPAIR_MISMATCH")
    source = trace.get("source_snapshot") or {}
    refs = source.get("refs") or {}
    if supplement_rules := rules_for(source):
        stored = trace.get("situation_supplements")
        _require(isinstance(stored, list) and candidate_checksum(stored) == trace.get("situation_supplements_checksum"),
                 "SITUATION_SUPPLEMENT_RECEIPT_MISMATCH")
        supplement_input = {"refs": refs, "profile": source["grounded_profile"]}
        _require(bind_sources(supplement_input, candidate, stored) == stored, "SITUATION_SUPPLEMENT_RECEIPT_MISMATCH")
        previous = repair.get("original_generation_operation") if repair else generation
        if strict_contract(source):
            shape = _strict_supplement_shape(source, cycle)
            _require(all(_strict_supplement_request_matches(source, item, shape)
                         for item in (previous, generation)), "SITUATION_SUPPLEMENT_DISPATCH_MISMATCH")
            _require(generation.get("candidate_checksum") == trace["candidate_checksum"]
                     and generation.get("supplement_receipt_checksum") == trace["situation_supplements_checksum"],
                     "SITUATION_SUPPLEMENT_RECEIPT_MISMATCH")
            if repair:
                _require(_strict_original_supplements_match(supplement_input, repair)
                         and (round_no != 2 or repair.get("repaired_situation_supplements") == stored),
                         "SITUATION_SUPPLEMENT_RECEIPT_MISMATCH")
        else:
            _require(all(sent_with_basis(((item or {}).get("sent") or {}).get("messages") or [],
                                         {"situation_supplement_contract": supplement_rules})
                         for item in (previous, generation)), "SITUATION_SUPPLEMENT_DISPATCH_MISMATCH")
    package = refs.get("protocol_package") or {}
    protocol = tester.get("protocol") or {}
    battery = (case_version is not None or tester.get("review_source") is not None
               or protocol.get("scope") in BATTERY_REVIEW_SCOPES
               or protocol.get("version") in SERVER_BOUND_REVIEW_PACKAGES
               or package.get("version") in SERVER_BOUND_REVIEW_PACKAGES.values())
    if refs.get("battery_scenario") and not battery:
        _require(archived_diagnostic_review_matches(refs, protocol), "REVIEW_PROTOCOL_MISMATCH")
    plan = None
    deterministic = trace.get("deterministic_validation") or {}
    if battery:
        _require(package and refs.get("battery_scenario"), "REVIEW_SOURCE_MISMATCH")
        plan = frozen_battery_review_plan(source, cycle=cycle, case_version=case_version, evidence_scope=evidence_scope)
        _require(protocol == plan["protocol"], "REVIEW_PROTOCOL_MISMATCH")
        if records := plan.get("spec02_records"):
            original = repair.get("original_generation_operation") if repair else generation
            p00 = plan.get("spec02_p00")
            _require(not m5_spec02_facts.material_findings(candidate, records, p00=p00), "M5_SPEC02_FACT_MATERIAL_MISMATCH")
            _require(all(m5_spec02_facts.sent_with_records(((item or {}).get("sent") or {}).get("messages") or [], records, p00=p00)
                         for item in (original, generation)), "M5_SPEC02_FACT_DISPATCH_MISMATCH")
        if grounding := plan.get("participant_grounding_payload"):
            original = repair.get("original_generation_operation") if repair else generation
            _require(all(sent_with_basis(((item or {}).get("sent") or {}).get("messages") or [], grounding)
                         for item in (original, generation)), "PARTICIPANT_GROUNDING_MISMATCH")
        if work_task_payload := plan.get("work_task_payload"):
            original = repair.get("original_generation_operation") if repair else generation
            _require(all(sent_with_basis(((item or {}).get("sent") or {}).get("messages") or [], work_task_payload)
                         for item in (original, generation)), "WORK_TASK_MISMATCH")
        _require(tester.get("review_source") == {
            "source_ref": plan["case_ref"], "protocol": plan["protocol"], "review_package": package,
            **({"response_contract": refs["review_response"]} if "review_response" in refs else {}),
            "scenario_source": refs["battery_scenario"], "m2_source": refs["m2"],
            "candidate_checksum": trace["candidate_checksum"],
            "assessment_situation_id": candidate["AssessmentSituationID"], "as_version": candidate["Version"],
        } and tester.get("candidate_checksum") == tester.get("reviewed_candidate_checksum") == trace["candidate_checksum"],
                 "REVIEW_CANDIDATE_MISMATCH")
        if round_no == 2:
            _require(repair.get("repair_generation_operation") == generation
                     and repair.get("original_candidate_checksum") != trace["candidate_checksum"]
                     and repair.get("outcome") == aggregation["status"], "FINAL_REPAIR_MISMATCH")
    _require(review_dispatches_match(tester, candidate_sha256=trace["candidate_checksum"],
                                    review_round=round_no, operation_id=operation_id),
             "REVIEW_DISPATCH_MISMATCH")
    batch_ids = [generation["operation_id"]]
    for reviewer, name in (("tester", "provider_operation"), ("challenger", "challenger_operation")):
        operation = tester.get(name) or {}
        batches = operation.get("batches") or []
        _require(bool(batches) and all(batch.get("operation_id") and batch.get("input_checksum")
                 and batch.get("required_check_ids") for batch in batches), "REQUIRED_STAGE_MISSING")
        _require(candidate_checksum([row["input_checksum"] for row in batches]) == operation.get("input_checksum"),
                 "STAGE_INPUT_MISMATCH")
        required = [check for batch in batches for check in batch["required_check_ids"]]
        if plan is not None:
            definitions = reviewer_checks(plan, reviewer)
            expected = {check["check_id"] for check in definitions}
        else:
            # Historical non-battery hand-offs predate the frozen role receipts.
            expected = {check["check_id"] for check in tester["checks"] if check.get("status") != "NOT_APPLICABLE"
                        and (reviewer == "tester" or check.get("protected"))}
        _require(len(required) == len(expected) and set(required) == expected, "REQUIRED_CHECKS_MISSING")
        if plan is not None:
            _require(bound_review_results_match(
                plan, definitions, (tester.get("independent_checks") or {}).get(reviewer) or [], batches,
                reviewer=reviewer, candidate=candidate, candidate_sha256=trace["candidate_checksum"],
                package=package, deterministic=deterministic,
            ), "REVIEW_RESULTS_MISMATCH")
        batch_ids.extend(batch["operation_id"] for batch in batches)
    _require(len(batch_ids) == len(set(batch_ids)), "DUPLICATE_STAGE_OPERATION")
    if operation_id is not None:
        _require(all(item.startswith(operation_id + ":") for item in batch_ids), "OPERATION_SCOPE_MISMATCH")
    recomputed = (aggregate_reviews(deterministic, tester["independent_checks"], protocol)
                  if plan is not None or admission else aggregate(deterministic, tester.get("checks") or []))
    if admission:
        _require(frozen_rule == review_policy.rule(frozen_rule["mode"])
                 and recomputed == aggregation, "REVIEW_RESULTS_MISMATCH")
        schema_version = admission.get("schema_version", 1)
        _require(schema_version in {1, review_policy.DECISION_SCHEMA_VERSION}, "REVIEW_RESULTS_MISMATCH")
        # Older immutable receipts did not record the technical outcome of the standard rule.
        provider_call_unavailable = schema_version != 1 and any(review_policy.unavailable_calls(tester, repair))
        expected = review_policy.decision(
            frozen_rule, recomputed, candidate=candidate, candidate_checksum=trace["candidate_checksum"],
            provider_call_unavailable=provider_call_unavailable,
        )
        if schema_version == 1:
            expected.pop("schema_version")
        _require(admission == expected and expected["actual"]["admitted"], "AS_NOT_ADMITTED")
    else:
        _require(recomputed["admitted_for_participant"] is True and recomputed["status"] == aggregation["status"],
                 "AS_NOT_ADMITTED")


def read(connection, *, cycle_id: str, user_id: int) -> dict:
    """No schema/bootstrap calls and no PII/raw prompts in the public decision."""
    from Api import m7_planning_repository as repo, participant_profile, pilot_plan_binding
    result = {"contract": CONTRACT, "can_start": False, "reasons": [], "cycle_id": str(cycle_id)}
    try:
        cycle = connection.execute("SELECT * FROM m5_cycles WHERE cycle_id=%s", (cycle_id,)).fetchone()
        _require(cycle is not None and cycle["owner_user_id"] == user_id, "CYCLE_NOT_FOUND")
        cycle = dict(cycle)
        _require(cycle["status"] == "prepared" and cycle.get("started_at") is None, "CYCLE_NOT_PREPARED")
        plan = repo.read_plan(connection, cycle_id)
        _require(plan["profile_ref_json"] == cycle["profile_ref_json"], "PROFILE_SCOPE_MISMATCH")
        result.update(plan_revision_id=str(plan["revision_id"]), plan_checksum=plan["content_checksum"],
                      coverage_status=plan["content_json"].get("status"))
        binding = plan_gate(plan["content_json"], cycle)
        profile = participant_profile.profile_for_start(connection, user_id=user_id,
                                                        profile_id=cycle["personalized_profile_id"])
        _require(profile["checksum"] == cycle["profile_ref_json"]["checksum"], "PROFILE_SCOPE_MISMATCH")
        if cycle.get("assignment_id") is not None:
            from Api import acquaintance
            scope = acquaintance.preparation_scope(connection, user_id=user_id, profile_id=profile["id"])
            _require(scope is not None, "ASSIGNMENT_SCOPE_MISMATCH")
            operations = connection.execute("""SELECT operation_id,status,request_json,result_json
                FROM product_cycle_preparation_operations
                WHERE user_id=%s AND request_json->>'personalized_profile_id'=%s
                  AND request_json->>'assignment_ref'=%s
                  AND (request_json->>'assignment_id'=%s
                       OR (NOT request_json ? 'assignment_id' AND status='completed'
                           AND result_json->'plan'->>'cycle_id'=%s))
                ORDER BY created_at DESC,id DESC LIMIT 1""",
                (user_id, str(profile["id"]), scope["assignment_ref"],
                 str(cycle["assignment_id"]), str(cycle_id))).fetchall()
            _require(len(operations) == 1, "PREPARATION_OPERATION_MISSING")
            op = operations[0]
            legacy = 'assignment_id' not in op['request_json']
            mismatches = [key for key, value in scope.items()
                          if op["request_json"].get(key) != value and not (legacy and key == "assignment_id")]
            if op["status"] != "completed":
                mismatches.append("status")
            elif str((op.get("result_json") or {}).get("plan", {}).get("cycle_id")) != str(cycle_id):
                mismatches.append("result.plan.cycle_id")
            if mismatches:
                result["preparation_mismatch_fields"] = mismatches
            _require(not mismatches, "PREPARATION_SCOPE_MISMATCH")
            result["preparation_operation_id"] = str(op["operation_id"])
        if binding:
            program = pilot_plan_binding.program_for_profile(
                connection, profile, connection_id=binding["program_ref"]["connection_id"],
                **({"assigned_program": binding["program_ref"]}
                   if plan["content_json"].get("specialist_preparation_policy_ref") else {}),
            )
            _require(program is not None and program["id"] == binding["program_ref"]["id"]
                     and program["connection_id"] == binding["program_ref"]["connection_id"]
                     and program["definition_checksum"] == binding["program_ref"]["checksum"], "PROGRAM_SCOPE_MISMATCH")
            snapshot = pilot_plan_binding.validate_published_program(connection, program)
            _require(snapshot == binding["admission_snapshot"], "PROGRAM_SCOPE_MISMATCH")
            actual_scope = pilot_plan_binding.assignment_scope(connection, profile=profile,
                assignment_id=cycle["assignment_id"], assignment_ref=program["assignment_ref"])
            _require(actual_scope == binding["assignment_scope"], "ASSIGNMENT_SCOPE_MISMATCH")
            for source in binding["timing_sources"].values():
                revision = connection.execute("SELECT * FROM m7_parameter_revisions WHERE id=%s", (source["revision_id"],)).fetchone()
                _require(revision is not None and revision["status"] == "published"
                         and revision["organization_id"] == cycle["organization_id"]
                         and revision["assessment_configuration_id"] == profile["assessment_configuration_id"]
                         and revision["source_scope"] == "program"
                         and checksum(revision["values_json"]) == source["checksum"] == revision["values_checksum"],
                         "SCOPED_TIMING_REQUIRED")
            result["pilot_admission"] = {"snapshot_checksum": snapshot["snapshot_checksum"],
                "proposal_checksum": snapshot["review"]["proposal_payload_checksum"],
                "human_decision_id": (snapshot.get("owner_decision") or {}).get("decision_id"),
                "binding_checksum": binding["binding_checksum"], "program_ref": binding["program_ref"]}
        selected = connection.execute("""SELECT s.assessment_situation_id,d.plan_revision_id,d.selected_case_id,
                d.selected_case_version,d.session_db_id,s.cycle_db_id,s.session_db_id AS as_session_db_id
            FROM m7_route_decisions d JOIN m7_route_assignments a ON a.decision_id=d.id
            JOIN m5_assessment_situations s ON s.id=a.assessment_situation_db_id
            JOIN m5_cycle_sessions session ON session.id=s.session_db_id
            WHERE d.cycle_db_id=%s AND d.status='SELECTED' AND s.status='admitted'
              AND session.cycle_db_id=d.cycle_db_id AND session.status='prepared'
            ORDER BY d.created_at DESC LIMIT 1""", (cycle["id"],)).fetchone()
        _require(selected is not None and selected["cycle_db_id"] == cycle["id"]
                 and selected["session_db_id"] == selected["as_session_db_id"]
                 and selected["plan_revision_id"] == plan["revision_id"], "AS_PLAN_REVISION_MISMATCH")
        from Api.m5_scenario_runtime import _as_row
        situation = _as_row(connection, str(selected["assessment_situation_id"]), lock=False)
        _require(situation["snapshot_json"]["admission"].get("admitted") is True, "AS_NOT_ADMITTED")
        _require(situation["personalized_profile_id"] == profile["id"]
                 and situation["snapshot_json"]["case_ref"]["id"] == selected["selected_case_id"]
                 and str(situation["snapshot_json"]["case_ref"]["version"]) == str(selected["selected_case_version"]),
                 "AS_SCOPE_MISMATCH")
        trace = ((situation["execution_payload_json"].get("ai_operations") or {}).get("functional_personalization") or {})
        if binding:
            _require((selected["selected_case_id"], selected["selected_case_version"]) == (
                plan["content_json"]["route"][0]["case_id"], plan["content_json"]["route"][0]["case_version"]),
                "INITIAL_ROUTE_MISMATCH")
        if binding or (trace and review_policy.cycle_rule(cycle)["mode"] == "advisory"):
            source_case = None
            if (cycle["catalog_ref_json"] or {}).get("battery_pilot") is True:
                source_case = connection.execute(
                    """SELECT cv.content_json, cv.content_checksum FROM m5_case_versions cv
                       JOIN m5_catalog_case_versions member ON member.case_version_id=cv.id
                       WHERE member.catalog_db_id=%s AND cv.case_id=%s AND cv.case_version=%s""",
                    (cycle["catalog_ref_json"]["db_id"], selected["selected_case_id"], selected["selected_case_version"]),
                ).fetchone()
                _require(source_case is not None and checksum(source_case["content_json"]) == source_case["content_checksum"],
                         "REVIEW_CASE_MISMATCH")
            fit = plan["content_json"]["route"][0].get("profile_fit")
            evidence_scope = None
            if fit and "profile_evidence_scope" in fit:
                from Api.product_cycle_preparation_queue import profile_evidence_scope_for_cycle

                evidence_scope = profile_evidence_scope_for_cycle(connection, cycle,
                    policy_ref=plan["content_json"]["specialist_preparation_policy_ref"],
                    case_id=selected["selected_case_id"], fit=fit)
            functional_gate(trace, operation_id=result.get("preparation_operation_id"), cycle=cycle,
                            case_version=source_case["content_json"] if source_case else None,
                            evidence_scope=evidence_scope)
            if facts := (trace.get("source_snapshot") or {}).get(m5_spec02_facts.SNAPSHOT_KEY):
                _require(cycle.get("assignment_id") is not None
                         and op["request_json"].get(m5_spec02_facts.SNAPSHOT_KEY) == facts,
                         "M5_SPEC02_FACT_SNAPSHOT_MISMATCH")
                _require(m5_spec02_facts.presentation_matches(trace["accepted_as"], situation["snapshot_json"]["participant_payload"]),
                         "M5_SPEC02_PARTICIPANT_MATERIAL_MISMATCH")
            _require(trace.get("compiled_case_checksum") == situation["snapshot_json"]["case_ref"]["checksum"]
                     and trace["accepted_as"].get("CaseID") == selected["selected_case_id"]
                     and str(trace["accepted_as"].get("CaseVersion")) == str(selected["selected_case_version"])
                     and (trace.get("source_snapshot") or {}).get("profile_checksum") == profile["checksum"],
                     "FINAL_CANDIDATE_SCOPE_MISMATCH")
            if fit:
                _require(trace["source_snapshot"]["refs"].get("battery_profile_fit_checksum") == checksum(fit),
                         "PROFILE_SCOPE_MISMATCH")
        if binding:
            design = validate_snapshot(binding["admission_snapshot"])
            expected_case = next(row for row in design["cases"] if row["case_id"] == selected["selected_case_id"])
            versions = {row["indicator_id"]: row["m2_version"] for row in design["full_m2_matrix"]}
            _require(pairs(situation["snapshot_json"]["indicator_targets"]) == {
                (indicator, versions[indicator]) for indicator in expected_case["target_ids"]}, "AS_TARGET_SET_MISMATCH")
        # Before the first start there must be no running Session/calendar.
        started = connection.execute("SELECT 1 FROM m5_cycle_sessions WHERE cycle_db_id=%s AND started_at IS NOT NULL",
                                     (cycle["id"],)).fetchone()
        _require(started is None and cycle.get("calendar_deadline") is None, "TIME_ALREADY_STARTED")
        answered = connection.execute("""SELECT 1 FROM m5_dialogue_turns turn
            JOIN m5_assessment_situations situation ON situation.id=turn.assessment_situation_db_id
            WHERE situation.cycle_db_id=%s AND turn.speaker_type='assessee' LIMIT 1""", (cycle["id"],)).fetchone()
        _require(answered is None, "ANSWERS_BEFORE_START")
        result.update(can_start=True, assessment_situation_id=str(selected["assessment_situation_id"]),
                      as_snapshot_checksum=situation["snapshot_checksum"],
                      profile_checksum=profile["checksum"])
    except ValueError as exc:
        # Domain codes only; never expose exception text containing profile data.
        code = str(exc).split(":", 1)[0]
        if not code or not all(ch.isupper() or ch.isdigit() or ch == "_" for ch in code):
            code = "START_DEPENDENCY_INVALID"
        result["reasons"] = [code]
    except (KeyError, TypeError, AttributeError):
        result["reasons"] = ["START_SNAPSHOT_INVALID"]
    return result


def require(connection, *, cycle_id: str, user_id: int) -> dict:
    result = read(connection, cycle_id=cycle_id, user_id=user_id)
    if not result["can_start"]:
        raise ValueError("M7_START_NOT_ADMITTED:" + ",".join(result["reasons"]))
    # Callers already hold the Cycle lock. Keep the existing Cycle -> assignment
    # order; no late user/organization advisory locks that could invert it.
    # The UI read remains entirely read-only; only start holds mutable authority
    # rows until commit and repeats the decision after obtaining these locks.
    cycle = connection.execute("SELECT * FROM m5_cycles WHERE cycle_id=%s", (cycle_id,)).fetchone()
    if cycle.get("assignment_id") is not None:
        connection.execute("SELECT id FROM organization_assessment_assignments WHERE id=%s FOR SHARE",
                           (cycle["assignment_id"],)).fetchone()
        connection.execute("""SELECT operation_id FROM product_cycle_preparation_operations
            WHERE operation_id=%s FOR SHARE""", (result["preparation_operation_id"],)).fetchone()
    if result.get("pilot_admission"):
        from Api.m7_planning_repository import read_plan
        binding = read_plan(connection, cycle_id)["content_json"]["pilot_plan_binding"]
        connection.execute("""SELECT link.id FROM organization_assessment_program_connections link
            JOIN assessment_program_definitions program ON program.id=link.program_definition_id
            WHERE link.organization_id=%s AND (link.id=%s OR link.is_current=TRUE)
            ORDER BY link.id FOR SHARE OF link,program""",
            (cycle["organization_id"], binding["program_ref"]["connection_id"])).fetchall()
        for source in binding["timing_sources"].values():
            connection.execute("SELECT id FROM m7_parameter_revisions WHERE id=%s FOR SHARE",
                               (source["revision_id"],)).fetchone()
    result = read(connection, cycle_id=cycle_id, user_id=user_id)
    if not result["can_start"]:
        raise ValueError("M7_START_NOT_ADMITTED:" + ",".join(result["reasons"]))
    return result
