"""Bind a specialist task to verified profile fragments and review its meaning."""

import json

from Api import cycle_review_capture as capture
from Api.m5_case_runtime import checksum
from Api.m5_profile_references import ProfileReferenceError, resolve


REVIEW_ERROR = "M5_BATTERY_WORK_TASK_REVIEW_INVALID"
EVIDENCE_FIELDS = {"object": "work", "authority": "authority"}
STATES = {"supported", "unspecified", "contradicted"}


def _available(fit: dict, profile: dict) -> dict:
    options = {field: {} for field in EVIDENCE_FIELDS}
    for identifier, entry in fit["profile_evidence"].items():
        if not entry["verified"] or entry["component"] == "contradiction":
            continue
        for field, criterion in EVIDENCE_FIELDS.items():
            if entry["criterion"] == criterion and (field != "object" or entry["component"] == "object"):
                reference = entry["reference"]
                options[field][identifier] = {"path": reference["fragment"]["field"][1:],
                    "quote": resolve(profile, reference, fit["profile_evidence_scope"]), "reference": reference,
                    "component": entry["component"]}
    return options


def _selection(value, task_fields):
    if not isinstance(value, dict) or value.keys() != {"status", "task"}:
        raise ValueError(REVIEW_ERROR)
    status, task = value["status"], value["task"]
    if status == "clarification_required" and task is None:
        return value
    if (status != "selected" or not isinstance(task, dict) or task.keys() != task_fields | {"evidence"}
            or not all(isinstance(task[key], str) and task[key].strip() for key in task_fields)
            or not isinstance(task["evidence"], dict) or task["evidence"].keys() != EVIDENCE_FIELDS.keys()):
        raise ValueError(REVIEW_ERROR)
    return value


def _invalid(identifiers: dict, available: dict) -> list[str]:
    return [field for field, identifier in identifiers.items()
            if not isinstance(identifier, str) or identifier not in available[field]]


def _semantic_input(subject, fit, selection, profile, context, protocol):
    options = _available(fit, profile)
    identifiers = selection["task"]["evidence"]
    if _invalid(identifiers, options):
        raise ProfileReferenceError()
    task = {**selection["task"], "evidence": {
        field: {"id": identifier, **{key: value for key, value in options[field][identifier].items()
                                      if key != "component"}}
        for field, identifier in identifiers.items()
    }}
    confirmed = [
        {"id": identifier, **entry, "quote": resolve(profile, entry["reference"], fit["profile_evidence_scope"])}
        for identifier, entry in sorted(fit["profile_evidence"].items()) if entry["verified"]
    ]
    return {"task": task, "passport_ref": subject["work_task"]["passport_ref"],
            "requirement": subject["work_task"]["requirement"], "criteria": protocol["criteria"],
            "verified_fragments": confirmed, "source_context": context,
            "same_example_review": fit["semantic_review"]["same_example"]}


def _verdict(value, criteria):
    if (not isinstance(value, dict) or value.keys() != {"checks"} or not isinstance(value["checks"], dict)
            or value["checks"].keys() != criteria.keys()
            or any(not isinstance(state, str) or state not in STATES for state in value["checks"].values())):
        raise ValueError(REVIEW_ERROR)
    return value["checks"]


def _receipt(fit, selection, payload, semantic, policy):
    stage = {"stage": "18/work_task", "work_task_reference_selection": selection}
    if selection["task"] is None:
        verdict = "clarification_required"
        checks = {"same_example": "unspecified"}
        if semantic is not None:
            raise ValueError(REVIEW_ERROR)
    else:
        if not isinstance(semantic, dict) or semantic.get("input_checksum") != checksum(payload):
            raise ValueError(REVIEW_ERROR)
        checks = _verdict({"checks": semantic.get("checks")}, payload["criteria"])
        verdict = ("incompatible" if "contradicted" in checks.values() else
                   "clarification_required" if "unspecified" in checks.values() else "applicable")
        stage["work_task_semantic_review"] = {"input_checksum": checksum(payload), "checks": checks}
    if verdict == "applicable":
        return {**fit, **stage, "work_task_review": {"status": "selected", "task": payload["task"]}}
    label = policy["profile_fit"]["work_task_label"]
    return {**fit, **stage, "status": verdict, "criterion": "work_task", "message": label,
            "work_task_review": {"status": verdict, "task": None}, "issues": [
                {"criterion": "work_task", "component": key, "status": state, "label": label}
                for key, state in checks.items() if state != "supported"]}


def replay(subject, fit, reviewed, profile, context, policy, task_fields):
    selection = _selection(reviewed.get("work_task_reference_selection"), task_fields)
    payload = (_semantic_input(subject, fit, selection, profile, context, policy["work_task_protocol"])
               if selection["task"] is not None else None)
    return _receipt(fit, selection, payload, reviewed.get("work_task_semantic_review"), policy)


def _ask(gateway, instruction, payload, *, routing_key, role, budget=None, retry_of=None):
    options = {"operation_budget": budget} if budget is not None else {}
    response = capture.invoke(gateway, [
        {"role": "system", "content": instruction},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ], role=role, trace=budget is not None, temperature=0.0,
        capture_refs={"retry_of_attempt_id": retry_of, "call_attempt": 2} if retry_of is not None else None,
        routing_key=routing_key, response_format={"type": "json_object"}, **options)
    try:
        return json.loads(response.content if budget is not None else response)
    except (TypeError, ValueError) as exc:
        raise ValueError(REVIEW_ERROR) from exc


def _record(kind, status, *, attempt_id=None, code=None, reference=None, **details):
    capture.record_processing({"kind": kind, "status": status, **({"code": code} if code else {}), **details},
                              attempt_id=attempt_id, **({"reference": reference} if reference else {}))


def _record_bindings(identifiers, available, attempt_id):
    invalid = _invalid(identifiers, available)
    for field in invalid:
        _record("profile_work_task", "rejected", attempt_id=attempt_id, code="INVALID_EVIDENCE_ID", field=field)
    for field, identifier in identifiers.items():
        if field not in invalid:
            _record("profile_work_task", "accepted", attempt_id=attempt_id,
                    reference=available[field][identifier]["reference"], field=field, evidence_id=identifier)
    return invalid


def _permitted_options(available):
    return {field: {identifier: {"quote": entry["quote"], "component": entry["component"],
                                 "fragment": entry["reference"]["fragment"]}
                    for identifier, entry in options.items()} for field, options in available.items()}


def select(subject, fit, profile, context, gateway, *, policy, operation_id, task_fields):
    protocol = policy["work_task_protocol"]
    available = _available(fit, profile)
    permitted = _permitted_options(available)
    base = f"m5-work-task:{operation_id}"
    budget = gateway.operation_budget(base) if hasattr(gateway, "operation_budget") else None
    role = "profile_work_task"
    try:
        selection = _selection(_ask(gateway, protocol["selection_instruction"], {
            "passport_ref": subject["work_task"]["passport_ref"], "requirement": subject["work_task"]["requirement"],
            "source_context": context, "required_task_fields": sorted(task_fields), "allowed_evidence": permitted,
        }, routing_key=base, role=role, budget=budget), task_fields)
        attempt = capture.last_attempt_id()
        task = selection["task"]
        if task is None:
            _record(role, "accepted", attempt_id=attempt, code="clarification_required")
            return _receipt(fit, selection, None, None, policy)

        if bad := _record_bindings(task["evidence"], available, attempt):
            correction = _ask(gateway, protocol["repair_instruction"], {
                "task": {key: task[key] for key in sorted(task_fields)}, "invalid_evidence_fields": bad,
                "allowed_evidence": {key: permitted[key] for key in bad},
            }, routing_key=base + ":reference-retry", role=role, budget=budget, retry_of=attempt)
            if (not isinstance(correction, dict) or correction.keys() != {"evidence"}
                    or not isinstance(correction["evidence"], dict) or correction["evidence"].keys() != set(bad)):
                raise ProfileReferenceError()
            if _record_bindings(correction["evidence"], available, capture.last_attempt_id()):
                raise ProfileReferenceError()
            selection = {"status": "selected", "task": {**task, "evidence": {**task["evidence"], **correction["evidence"]}}}

        payload = _semantic_input(subject, fit, selection, profile, context, protocol)
        role = "profile_work_task_verification"
        semantic = _ask(gateway, protocol["verify_instruction"], payload,
                        routing_key=f"m5-work-task-verification:{operation_id}", role=role)
        result = _receipt(fit, selection, payload, {"input_checksum": checksum(payload),
            "checks": _verdict(semantic, protocol["criteria"])}, policy)
        _record(role, "accepted", attempt_id=capture.last_attempt_id(), code=result["status"])
        return result
    except ValueError as exc:
        code = str(exc)
        if code not in {REVIEW_ERROR, "M5_BATTERY_WORK_TASK_EVIDENCE_INVALID", "OPERATION_ATTEMPT_LIMIT",
                        "OPERATION_DEADLINE_EXCEEDED"}:
            code = REVIEW_ERROR
        _record(role, "rejected", attempt_id=capture.last_attempt_id(), code=code)
        raise
