"""Source-bound applicability of the v0.6 specialist cases before AS generation."""
from __future__ import annotations

import json

from Api import m5_profile_references, m5_specialist_profile, m5_work_task_selection
from Api.m5_case_runtime import checksum
from Api.m5_participant_grounding import SOURCES
from Api.m5_passport import allowed_profile


FIELDS = ("regular_tasks", "decision_situations", "constraints_and_interactions")
STATES = {"supported", "contradicted", "unspecified"}
PILOT_PACKAGE_VERSIONS = ("0.9-pilot.1", "0.10-pilot.1")
# These pinned rules used only scalar answers when computing the source checksum.
STRING_ONLY_RULES = frozenset({"1.10.0", "1.10.1", "1.10.2", "1.10.3"})
WORK_TASK_FIELDS = {
    "object", "object_source", "stage", "participant_action", "authority", "result", "recipient", "decision_owners",
}
WORK_TASK_EVIDENCE = {
    "object": frozenset((*SOURCES["function"], *SOURCES["subject"])),
    "authority": frozenset((*SOURCES["authority"], *SOURCES["limits"])),
}
WORK_OBJECT_CONTEXT_PATHS = tuple(path for path in SOURCES["subject"]
                                  if path.startswith(("role_profile/", "organization_context/")))


def validate_student_profile(profile: dict) -> None:
    """The student role is sufficient for a neutral educational situation."""
    role = profile.get("role_profile") or {}
    base_role = role.get("base_role_code") or profile.get("base_role_code") or profile.get("base_role") or role.get("code")
    if base_role != "student":
        raise ValueError("M5_STUDENT_BATTERY_ROLE_REQUIRED")


def _sources(profile: dict, *, allow_lists: bool) -> dict[str, str | list[str]]:
    context = profile.get("user_context") or {}
    sources = {}
    for field in FIELDS:
        value = context.get(field)
        if isinstance(value, str) and value.strip():
            sources[field] = value
        elif (allow_lists and isinstance(value, list) and all(isinstance(item, str) for item in value)
              and any(item.strip() for item in value)):
            sources[field] = value
    return sources


def _subject(design: dict) -> dict:
    policy = design["profile_fit"]
    return {"case_id": policy["case_id"], "scenario_ref": design["ref"], "criteria": policy["criteria"],
            **({"work_task": design["work_task"]} if "work_task" in design else {})}


def _receipt(subject: dict, source: dict, rows: dict) -> dict:
    criteria = subject["criteria"]
    if not isinstance(rows, dict) or rows.keys() != criteria.keys():
        raise ValueError("M5_BATTERY_PROFILE_REVIEW_INVALID")
    source_paths = {}
    for key, item in rows.items():
        if (not isinstance(item, dict) or item.keys() != {"status", "field", "quote"}
                or not isinstance(item["status"], str) or item["status"] not in STATES):
            raise ValueError("M5_BATTERY_PROFILE_REVIEW_INVALID")
        field, quote = item["field"], item["quote"]
        if item["status"] == "unspecified":
            valid = field is None and quote is None
        else:
            valid = (isinstance(field, str) and field in criteria[key]["fields"] and field in source
                     and isinstance(quote, str) and bool(quote.strip()))
            if valid:
                value = source[field]
                if isinstance(value, list):
                    paths = [f"user_context/{field}/{index}" for index, text in enumerate(value) if quote in text]
                    if paths:
                        source_paths[key] = paths
                    valid = bool(paths)
                else:
                    valid = quote in value
        if not valid:
            raise ValueError(f"M5_BATTERY_PROFILE_REVIEW_EVIDENCE_INVALID:{subject['case_id']}:{key}")
    receipt = {"subject_checksum": checksum(subject), "profile_sources_checksum": checksum(source), "evidence": rows}
    if source_paths:
        receipt["evidence_source_paths"] = source_paths
    for state, status, reason_key in (("contradicted", "incompatible", "incompatibility"),
                                      ("unspecified", "clarification_required", "question")):
        for key, criterion in criteria.items():
            if rows[key]["status"] == state:
                return {**receipt, "status": status, "criterion": key, "message": criterion[reason_key]}
    return {**receipt, "status": "applicable"}


def _work_task_sources(profile: dict) -> dict:
    projected = allowed_profile(profile, include_confirmed_work=True)
    evidence = {}
    for path in sorted(WORK_TASK_EVIDENCE["object"] | WORK_TASK_EVIDENCE["authority"]):
        value = projected
        for field in path.split("/"):
            value = value.get(field) if isinstance(value, dict) else None
        if isinstance(value, str) and value.strip():
            evidence[path] = value
        elif isinstance(value, list):
            evidence.update({f"{path}/{index}": quote for index, quote in enumerate(value)
                             if isinstance(quote, str) and quote.strip()})
    return evidence


def _work_object_context(sources: dict) -> dict:
    return {path: quote for path, quote in sources.items()
            if any(path == key or path.startswith(key + "/") for key in WORK_OBJECT_CONTEXT_PATHS)}


def _bind_work_task(receipt: dict, policy: dict, profile: dict, selection: object, *,
                    specialist_policy: dict | None = None) -> dict:
    """Keep factual profile quotes separate from the proposed wording of the scenario."""
    if not isinstance(selection, dict) or selection.keys() != {"status", "task"}:
        raise ValueError("M5_BATTERY_WORK_TASK_REVIEW_INVALID")
    status, task = selection["status"], selection["task"]
    stage = {"stage": "18/work_task"} if specialist_policy else {}
    if status in ("clarification_required", "incompatible") and task is None:
        if specialist_policy:
            label = specialist_policy["profile_fit"]["work_task_label"]
            return {**receipt, **stage, "status": status, "criterion": "work_task", "message": label,
                    "issues": [{"criterion": "work_task", "label": label,
                                "status": "contradicted" if status == "incompatible" else "unspecified"}],
                    "work_task_review": selection}
        key = "question" if status == "clarification_required" else "incompatibility"
        return {**receipt, "status": status, "criterion": "work_task", "message": policy[key],
                "work_task_review": selection}
    if isinstance(task, dict) and isinstance(owners := task.get("decision_owners"), list):
        if not owners or not all(isinstance(owner, str) and owner.strip() for owner in owners):
            raise ValueError("M5_BATTERY_WORK_TASK_REVIEW_INVALID")
        task = {**task, "decision_owners": "; ".join(owner.strip() for owner in owners)}
        selection = {**selection, "task": task}
    if (status != "selected" or not isinstance(task, dict) or task.keys() != WORK_TASK_FIELDS | {"evidence"}
            or not all(isinstance(task[key], str) and task[key].strip() for key in WORK_TASK_FIELDS)
            or not isinstance(task["evidence"], dict) or task["evidence"].keys() != WORK_TASK_EVIDENCE.keys()):
        raise ValueError("M5_BATTERY_WORK_TASK_REVIEW_INVALID")
    object_context = {}
    if specialist_policy:
        basis = m5_specialist_profile.work_task_basis(receipt)
        sources = _confirmed_task_sources(profile)
        if specialist_policy["profile_fit"].get("work_task_object_context"):
            object_context = _work_object_context(_work_task_sources(profile))
            sources.update(object_context)
    else:
        sources = _work_task_sources(profile)
    for field, proof in task["evidence"].items():
        if not isinstance(proof, dict) or proof.keys() != {"path", "quote"}:
            raise ValueError("M5_BATTERY_WORK_TASK_EVIDENCE_INVALID")
        path, quote = proof["path"], proof["quote"]
        if (not isinstance(path, str) or path not in sources
                or not isinstance(quote, str) or not quote.strip() or quote not in sources[path]):
            raise ValueError("M5_BATTERY_WORK_TASK_EVIDENCE_INVALID")
        allowed = (any(part["path"] == path and quote in part["quote"] for part in basis[field])
                   if specialist_policy else
                   any(path == key or path.startswith(key + "/") for key in WORK_TASK_EVIDENCE[field]))
        if not allowed and not (field == "object" and path in object_context):
            raise ValueError("M5_BATTERY_WORK_TASK_EVIDENCE_INVALID")
    return {**receipt, **stage, "work_task_review": selection, "work_task_sources_checksum": checksum(sources)}


def _confirmed_task_sources(profile: dict) -> dict:
    return {path: value["text"] for path, value in
            m5_specialist_profile.source_index(_sources(profile, allow_lists=True)).items()}


def _addressed_task_context(profile: dict) -> dict:
    return {"confirmed_answers": _confirmed_task_sources(profile),
            "work_object_context": _work_object_context(_work_task_sources(profile))}


def _select_work_task(profile: dict, subject: dict, receipt: dict, gateway, *, operation_id: str,
                      specialist_policy: dict | None = None) -> dict:
    policy = subject["work_task"]
    user = {"profile": _work_task_sources(profile), "profile_fit": receipt["evidence"],
            "passport_ref": policy["passport_ref"], "requirement": policy["requirement"],
            "allowed_evidence_paths": {key: sorted(paths) for key, paths in WORK_TASK_EVIDENCE.items()},
            "required_task_fields": sorted(WORK_TASK_FIELDS)}
    instruction = policy["instruction"]
    if specialist_policy:
        basis = m5_specialist_profile.work_task_basis(receipt)
        if specialist_policy["profile_fit"].get("work_task_object_context"):
            user["work_object_context"] = _work_object_context(user["profile"])
        user.update(profile=_confirmed_task_sources(profile), profile_fit_basis=basis,
                    allowed_evidence_paths={key: sorted({part["path"] for part in proofs})
                                            for key, proofs in basis.items()})
        if "work_object_context" in user:
            user["allowed_evidence_paths"]["object"] = sorted(
                set(user["allowed_evidence_paths"]["object"]) | user["work_object_context"].keys(),
            )
        instruction += "\n\n" + specialist_policy["profile_fit"]["work_task_addendum"]
    from Api import cycle_review_capture

    raw = cycle_review_capture.invoke(gateway, [
        {"role": "system", "content": instruction},
        {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
    ], role="profile_work_task", temperature=0.0, routing_key=f"m5-work-task:{operation_id}", response_format={"type": "json_object"})
    call_id = cycle_review_capture.last_attempt_id()
    try:
        try:
            result = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("M5_BATTERY_WORK_TASK_REVIEW_INVALID") from exc
        reviewed = _bind_work_task(receipt, policy, profile, result, specialist_policy=specialist_policy)
    except ValueError as exc:
        cycle_review_capture.record_processing(
            {"kind": "profile_work_task", "status": "rejected", "code": str(exc)}, attempt_id=call_id,
        )
        raise
    fields = ("status", "criterion", "message")
    cycle_review_capture.record_processing(
        {"kind": "profile_work_task", "status": "accepted", "assessments": [
            {"case_id": subject["case_id"], **{key: reviewed[key] for key in fields if key in reviewed}},
        ]}, attempt_id=call_id,
    )
    return reviewed


def verified_receipt(profile: dict, design: dict, reviewed: dict | None, *, policy: dict | None = None,
                     evidence_scope: dict | None = None) -> dict:
    subject = _subject(design)
    sources = _sources(profile, allow_lists=design["ref"]["version"] not in STRING_ONLY_RULES)
    if reviewed is None and policy is None:
        rows = {key: {"status": "unspecified", "field": None, "quote": None} for key in subject["criteria"]}
        return _receipt(subject, sources, rows)
    if not isinstance(reviewed, dict):
        raise ValueError("M5_BATTERY_PROFILE_REVIEW_INVALID")
    if policy:
        if "work_task_protocol" in policy:
            m5_profile_references.validate_receipt_references(profile, reviewed, evidence_scope)
        actual = m5_specialist_profile.receipt(
            subject, sources, reviewed.get("candidate_evidence"), reviewed.get("semantic_review"),
            policy, reviewed.get("provider_ref"), evidence_scope,
        )
    else:
        actual = _receipt(subject, sources, reviewed.get("evidence"))
    if "work_task" in subject and actual["status"] == "applicable":
        if policy and "work_task_protocol" in policy:
            actual = m5_work_task_selection.replay(subject, actual, reviewed, profile,
                _addressed_task_context(profile), policy, WORK_TASK_FIELDS)
        else:
            actual = _bind_work_task(actual, subject["work_task"], profile, reviewed.get("work_task_review"),
                                     specialist_policy=policy)
    if actual != reviewed:
        raise ValueError("M5_BATTERY_PROFILE_REVIEW_SOURCE_MISMATCH")
    return actual


def review(profile: dict, designs: list[dict], gateway, *, operation_id: str,
           policy: dict | None = None, provider_ref: dict | None = None, evidence_scope: dict | None = None) -> dict:
    if not designs:
        return {}
    if policy:
        if "work_task_protocol" in policy:
            if not isinstance(operation_id, str):
                raise m5_profile_references.ProfileReferenceError()
            m5_profile_references.validate_scope(evidence_scope, operation_id=operation_id)
        subjects = {_subject(design)["case_id"]: _subject(design) for design in designs}
        provider = ({key: provider_ref[key] for key in ("version", "checksum", "model")}
                    if provider_ref is not None else None)
        receipts = m5_specialist_profile.review(
            subjects, _sources(profile, allow_lists=True), gateway, policy=policy,
            provider_ref=provider, operation_id=operation_id, evidence_scope=evidence_scope,
        )
        for key, subject in subjects.items():
            if "work_task" in subject and receipts[key]["status"] == "applicable":
                try:
                    if "work_task_protocol" in policy:
                        receipts[key] = m5_work_task_selection.select(subject, receipts[key], profile,
                            _addressed_task_context(profile), gateway, policy=policy, operation_id=operation_id,
                            task_fields=WORK_TASK_FIELDS)
                    else:
                        receipts[key] = _select_work_task(
                            profile, subject, receipts[key], gateway, operation_id=operation_id, specialist_policy=policy,
                        )
                except Exception as exc:
                    m5_specialist_profile.annotate_error(exc, "18/work_task")
                    raise
        return receipts
    source_modes = {design["ref"]["version"] not in STRING_ONLY_RULES for design in designs}
    if len(source_modes) != 1:
        raise ValueError("M5_BATTERY_PROFILE_REVIEW_INVALID")
    sources = _sources(profile, allow_lists=source_modes.pop())
    if not sources:
        return {design["profile_fit"]["case_id"]: verified_receipt(profile, design, None) for design in designs}
    subjects = {_subject(design)["case_id"]: _subject(design) for design in designs}
    instructions = {design["profile_fit"]["instruction"] for design in designs}
    if len(instructions) != 1:
        raise ValueError("M5_BATTERY_PROFILE_REVIEW_INVALID")
    user = {"profile": sources, "cases": {key: subject["criteria"] for key, subject in subjects.items()}}
    from Api import cycle_review_capture

    raw = cycle_review_capture.invoke(gateway, [
        {"role": "system", "content": instructions.pop()},
        {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
    ], role="profile_fit", temperature=0.0, routing_key=f"m5-v06-profile-fit:{operation_id}", response_format={"type": "json_object"})
    call_id = cycle_review_capture.last_attempt_id()
    try:
        try:
            result = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("M5_BATTERY_PROFILE_REVIEW_INVALID") from exc
        if (not isinstance(result, dict) or result.keys() != {"cases"}
                or not isinstance(result["cases"], dict) or result["cases"].keys() != subjects.keys()):
            raise ValueError("M5_BATTERY_PROFILE_REVIEW_INVALID")
        receipts = {key: _receipt(subject, sources, result["cases"][key]) for key, subject in subjects.items()}
    except ValueError as exc:
        cycle_review_capture.record_processing(
            {"kind": "profile_fit", "status": "rejected", "code": str(exc)}, attempt_id=call_id,
        )
        raise
    fields = ("status", "criterion", "message")
    cycle_review_capture.record_processing(
        {"kind": "profile_fit", "status": "accepted", "assessments": [
            {"case_id": case_id, **{key: item[key] for key in fields if key in item}}
            for case_id, item in receipts.items()
        ]}, attempt_id=call_id,
    )
    for key, subject in subjects.items():
        if "work_task" in subject and receipts[key]["status"] == "applicable":
            receipts[key] = _select_work_task(profile, subject, receipts[key], gateway, operation_id=operation_id)
    return receipts


def configuration_designs(connection, *, configuration_id: int) -> list[dict]:
    """Read only the newly assigned bank. Old Cycles never run a new review."""
    from Api.cycle_execution_manifest import ROOT, battery_scenario_path
    from Api.m5_battery_contract import load_scenario

    rows = connection.execute("""SELECT p.package_version, catalog.manifest_json, cv.content_json
        FROM assessment_configurations c
        JOIN m5_catalogs catalog ON catalog.id=c.catalog_version_id
        JOIN m5_catalog_case_versions member ON member.catalog_db_id=catalog.id
        JOIN m5_case_versions cv ON cv.id=member.case_version_id
        JOIN m5_packages p ON p.id=cv.package_id
        WHERE c.id=%s AND p.package_version IN (%s,%s) ORDER BY cv.case_id""",
        (configuration_id, *PILOT_PACKAGE_VERSIONS)).fetchall()
    designs = []
    for row in rows:
        path = battery_scenario_path(row["package_version"], row["manifest_json"]["scenario_ref"])
        design = load_scenario(row["content_json"], ROOT / path, pilot=True)
        if "profile_fit" in design:
            designs.append(design)
    return designs
