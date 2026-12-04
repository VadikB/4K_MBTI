"""Contract of a targeted retry for an invalid M5 review row."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from Api.cycle_execution_manifest import ROOT
from Api import m5_spec02_facts
from Api.m5_functional_tester import (
    PROTECTED_CATEGORIES,
    STUDENT_BATTERY_REVIEW_SCOPE,
    _locate_candidate_path,
    candidate_path_value,
    checksum,
    normalize_results,
)

CLARIFICATION_SUFFIX = ":status-clarification"


def load_response_contract(directory: Path) -> dict:
    raw = (directory / "manifest.json").read_bytes()
    manifest = json.loads(raw)
    prompt = directory / "prompt.md"
    prompt_sha = checksum(prompt.read_bytes())
    if ((manifest.get("id"), manifest.get("version"), manifest.get("schema_version"), manifest.get("status"))
            != ("m5-review-response", "1.0.0", 1, "draft")
            or manifest.get("artifacts") != [{"name": prompt.name, "sha256": prompt_sha}]):
        raise ValueError("M5_REVIEW_RESPONSE_CONTRACT_INVALID")
    return {
        "id": manifest["id"], "version": manifest["version"], "checksum": checksum(raw),
        "instruction": {"path": str(prompt.relative_to(ROOT)), "sha256": prompt_sha},
    }


def response_forms(required_output: dict) -> dict:
    row = required_output["checks"][0]
    return {
        **required_output,
        "checks": [{key: value for key, value in row.items() if key != "findings"}],
        "findings_by_status": {
            "FAIL": row["findings"],
            "PASS|NOT_RUN|INDETERMINATE|TECHNICAL_ERROR": [],
        },
    }


def _review_paths(row: dict) -> list[str]:
    paths = row.get("evidence_paths")
    paths = list(paths) if isinstance(paths, list) else []
    for finding in row.get("findings", []):
        if isinstance(finding, dict) and isinstance(finding.get("paths"), list):
            paths.extend(finding["paths"])
    adversarial = row.get("adversarial_review")
    conflicts = adversarial.get("candidate_conflicts") if isinstance(adversarial, dict) else None
    if isinstance(conflicts, list):
        paths.extend(conflicts)
    return [path for path in paths if isinstance(path, str)]


def _candidate_pointer(address: tuple[str, ...]) -> str:
    return "/candidate_as" + "".join("/" + token.replace("~", "~0").replace("/", "~1") for token in address)


def _review_materials(candidate: dict, paths: list[str]) -> dict:
    materials = {}
    for path in paths:
        located = _locate_candidate_path(candidate, path, mixed_paths=True)
        if not located or not located[0] or not located[1]:
            continue
        materials[_candidate_pointer(located[0])] = candidate_path_value(candidate, located[0])
    return materials


def _unresolved_evidence(candidate: dict, paths: object) -> tuple[list[str], dict]:
    unresolved, nearby = [], {}
    for path in paths if isinstance(paths, list) else ():
        if not isinstance(path, str):
            continue
        located = _locate_candidate_path(candidate, path, allow_missing_parent=True, mixed_paths=True)
        if located and located[0] and located[1]:
            continue
        unresolved.append(path)
        if located and len(located[0]) > 1:
            parent_address = located[0][:-1]
            parent = candidate_path_value(candidate, parent_address)
            if isinstance(parent, dict):
                nearby.update({_candidate_pointer((*parent_address, key)): value for key, value in parent.items()})
    return unresolved, nearby


def clarification_messages(plan: dict, checks: list[dict], *, review_basis: dict, call: dict,
                           initial_messages: list[dict], instruction: str,
                           grounding_review: str | None = None) -> tuple[list[dict], list[dict]]:
    """Build the same scoped second request during preparation and receipt replay."""
    dispatch = call["review_dispatch"]
    candidate = review_basis["candidate_as"]
    normalized = normalize_results(plan, checks, reviewer=dispatch["reviewer"], **review_basis)
    occurrences = Counter(row["check_id"] for row in checks)
    can_recheck_links = (
        dispatch["reviewer"] == "challenger"
        and plan.get("protocol", {}).get("scope") == STUDENT_BATTERY_REVIEW_SCOPE
        and isinstance(candidate, dict)
        and not any(
            row["status"] == "FAIL" and (
                row.get("protected") or row.get("category") in PROTECTED_CATEGORIES
                or any(finding["severity"] == "blocking" for finding in row["findings"])
            )
            for row in normalized
        )
    )
    conflicted, link_corrections = {}, {}
    for row in normalized:
        check_id = row["check_id"]
        if occurrences[check_id] != 1:
            continue
        errors = row["protocol_errors"]
        codes = {error["code"] for error in errors}
        if "STATUS_FINDINGS_CONFLICT" in codes:
            conflicted[check_id] = errors
        elif can_recheck_links and codes == {"REVIEW_EVIDENCE_REQUIRED"}:
            unresolved, nearby = _unresolved_evidence(candidate, row["evidence_paths"])
            if unresolved:
                conflicted[check_id] = errors
                link_corrections[check_id] = (unresolved, nearby)
    definitions = [row for row in plan["required_checks"] if row["check_id"] in conflicted]
    if not definitions:
        return [], []

    previous = {row["check_id"]: row for row in checks if row["check_id"] in conflicted}
    previous_rows = []
    for definition in definitions:
        check_id = definition["check_id"]
        row = previous[check_id]
        materials = _review_materials(candidate, _review_paths(row))
        if not materials or check_id in link_corrections:
            materials.update(_review_materials(candidate, definition["finding_evidence_sections"]))
        context = {
            "original_row": row, "protocol_errors": conflicted[check_id], "related_materials": materials,
        }
        if check_id in link_corrections:
            unresolved, nearby = link_corrections[check_id]
            materials.update(nearby)
            context["evidence_path_correction"] = {
                "unresolved_paths": unresolved,
                "instruction": (
                    "Эти ссылки не разрешаются в той же AS. Перепроверь вывод по фактическим "
                    "материалам и заново выбери точные ссылки на основания своего решения. "
                    "Для PASS каждая ссылка evidence_paths должна существовать, хотя бы одна "
                    "должна относиться к finding_evidence_sections этой проверки. "
                    "Если материалы подтверждают дефект, верни FAIL с локализованными findings."
                ),
            }
        previous_rows.append(context)

    check_ids = [row["check_id"] for row in definitions]
    clarification_id = checksum({"dispatch": dispatch, "response_sha256": call["response_sha256"], "check_ids": check_ids})
    initial_payload = json.loads(initial_messages[-1]["content"])
    required_output = initial_payload["required_output"]
    payload = {
        "review_dispatch": {
            **{key: dispatch[key] for key in ("operation_id", "round", "reviewer", "batch_no", "candidate_sha256", "package")},
            "check_ids": check_ids,
        },
        "clarification_id": clarification_id,
        "previous_rows": previous_rows,
        "applicability_plan": {"required_checks": definitions},
        "required_output": {**required_output, "clarification_id": clarification_id},
        **{key: initial_payload[key] for key in ("spec02_records", "spec02_p00", "work_task")
           if key in initial_payload},
    }
    if m5_spec02_facts.P00_CHECK in check_ids:
        payload.update({key: initial_payload[key] for key in ("p00_paragraph_sources", "p00_profile_evidence_options")
                        if key in initial_payload})
    system_messages = [{"role": "system", "content": instruction}]
    if grounding_review and any(row.get("participant_basis_paths") for row in definitions):
        payload.update({key: initial_payload[key] for key in ("profile", "participant_grounding")})
        system_messages.append({"role": "system", "content": grounding_review})
    return [*system_messages, {"role": "user", "content": json.dumps(
                payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            )}], definitions


def apply_clarification(original: list[dict], clarified: object, messages: list[dict], plan: dict,
                        definitions: list[dict], *, review_basis: dict, reviewer: str) -> tuple[list[dict], list[str]]:
    request = json.loads(messages[-1]["content"])
    if not isinstance(clarified, dict) or clarified.get("clarification_id") != request["clarification_id"]:
        return original, []
    rows = clarified.get("checks")
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not isinstance(row.get("check_id"), str) for row in rows
    ):
        return original, []
    if Counter(row["check_id"] for row in rows) != Counter(row["check_id"] for row in definitions):
        return original, []

    subplan = {**plan, "required_checks": definitions}
    reviewed = normalize_results(subplan, rows, reviewer=reviewer, **review_basis)
    valid = {row["check_id"] for row in reviewed if row["status"] in {"PASS", "FAIL"} and not row["protocol_errors"]}
    accepted = {row["check_id"]: row for row in rows if row["check_id"] in valid
                and isinstance(row.get("reason"), str) and row["reason"].strip()
                and isinstance(row.get("findings"), list)}
    results = [accepted.get(row["check_id"], row) for row in original]
    accepted_ids = [key for key in request["review_dispatch"]["check_ids"] if key in accepted]
    return results, accepted_ids
