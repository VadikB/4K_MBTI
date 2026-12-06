"""Применимость и программная агрегация tester protocol v2 для PERS."""
from __future__ import annotations

from ast import literal_eval
from collections.abc import Collection, Iterable
import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from Api.m5_participant_grounding import FINDING as PARTICIPANT_GROUNDING_FINDING
from Api import m5_spec02_facts
from Api.m5_spec02_advantage import (
    AdditionalArgument, PeriodMismatch, ReviewBasisIssue, SourceBasisMismatch, SourceBasisMissing, SourcePeriodConflict,
    verified_advantage, verified_source_advantage,
)


ROOT = Path(__file__).resolve().parents[1]
PROTOCOL_PATH = ROOT / "docs/evc/protocols/m5-functional-personalization-tester-v2.json"
RESULT_STATUSES = {"PASS", "FAIL", "NOT_APPLICABLE", "NOT_RUN", "INDETERMINATE", "TECHNICAL_ERROR"}
PROTECTED_CATEGORIES = {"invariant", "indicator_observability", "authority", "confidentiality", "scenario_executability", "target_integrity"}
PATH_STEP = re.compile(r"""\.([^.[\]]+)|\[("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|[^\[\]'"]+)\]""")
SERVER_BOUND_PROTOCOL = "3.1.0"
EXPLICIT_REVIEW_BATCH_PROTOCOL = "3.2.0"
BATTERY_V04_REVIEW_PROTOCOL = "3.3.0"
STUDENT_BATTERY_REVIEW_PROTOCOL = "3.4.0"
SPECIALIST_BATTERY_REVIEW_PROTOCOL = "3.5.0"
STUDENT_BATTERY_REVIEW_SCOPE = "student_battery_v0.2"
FULL_BATTERY_REVIEW_PROTOCOLS = {
    BATTERY_V04_REVIEW_PROTOCOL, STUDENT_BATTERY_REVIEW_PROTOCOL, SPECIALIST_BATTERY_REVIEW_PROTOCOL,
}
EXPLICIT_REVIEW_BATCH_PROTOCOLS = {EXPLICIT_REVIEW_BATCH_PROTOCOL, *FULL_BATTERY_REVIEW_PROTOCOLS}
BATTERY_REVIEW_SCOPES = {"battery_v0.3_qa", "battery_v0.4_qa", STUDENT_BATTERY_REVIEW_SCOPE}
SERVER_BOUND_REVIEW_PACKAGES = {
    SERVER_BOUND_PROTOCOL: "5.0.0",
    EXPLICIT_REVIEW_BATCH_PROTOCOL: "6.0.0",
    BATTERY_V04_REVIEW_PROTOCOL: "7.0.0",
    STUDENT_BATTERY_REVIEW_PROTOCOL: "8.0.0",
    SPECIALIST_BATTERY_REVIEW_PROTOCOL: "9.0.0",
}
CANDIDATE_COLLECTION_IDS = {
    "Материалы": "MaterialID", "События": "EventID", "Активные персонажи": "CharacterID",
    "IndicatorObservability": "IndicatorID", "Закрытые фиксированные факты": "FactID",
}


def checksum(value: Any) -> str:
    data = value if isinstance(value, bytes) else json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    return hashlib.sha256(data).hexdigest()


def load_protocol(path: Path = PROTOCOL_PATH) -> dict[str, Any]:
    raw = path.read_bytes()
    value = json.loads(raw)
    schemas = {"2.0.0": 2, "2.1.0": 2, "3.0.0": 3, **dict.fromkeys(SERVER_BOUND_REVIEW_PACKAGES, 3)}
    expected_schema = schemas.get(value.get("version"))
    if expected_schema is None or (value.get("schema_version"), value.get("id"), value.get("status")) != (
        expected_schema, "m5-functional-personalization-tester", "draft"
    ):
        raise ValueError("M5_FUNCTIONAL_TESTER_PROTOCOL_INVALID")
    if set(value.get("result_statuses", [])) != RESULT_STATUSES:
        raise ValueError("M5_FUNCTIONAL_TESTER_PROTOCOL_INVALID")
    content_checks = value.get("case_content_checks")
    if value["version"] == "2.1.0" and not (isinstance(content_checks, dict) and content_checks):
        raise ValueError("M5_FUNCTIONAL_TESTER_CASE_CONTENT_CHECKS_REQUIRED")
    scope = {
        BATTERY_V04_REVIEW_PROTOCOL: "battery_v0.4_qa",
        SPECIALIST_BATTERY_REVIEW_PROTOCOL: "battery_v0.4_qa",
        STUDENT_BATTERY_REVIEW_PROTOCOL: STUDENT_BATTERY_REVIEW_SCOPE,
    }.get(value["version"], "battery_v0.3_qa")
    if expected_schema == 3 and (value.get("scope") != scope or not value.get("common_checks")):
        raise ValueError("M5_BATTERY_REVIEW_PROTOCOL_INVALID")
    value["checksum"] = hashlib.sha256(raw).hexdigest()
    return value


def build_applicability_plan(case: dict[str, Any], protocol: dict[str, Any] | None = None, *,
                             case_content_contract: dict[str, Any] | None = None,
                             scenario_qa: bool = False) -> dict[str, Any]:
    protocol = deepcopy(protocol or load_protocol())
    passport = case.get("Паспорт")
    if not isinstance(passport, dict):
        raise ValueError("M5_FUNCTIONAL_CASE_PASSPORT_REQUIRED")
    case_id = str(case.get("CaseID") or "")
    version = str(case.get("Version") or "")
    invariants = passport.get("16 Инвариантное ядро")
    indicators = passport.get("22 IndicatorIDs", {}).get("Проектные условия")
    personalization = passport.get("18 Правила персонализации и ролевой адаптации")
    prohibitions = personalization.get("Критические запреты") if isinstance(personalization, dict) else None
    if scenario_qa:
        # Replay of diagnostic cycles pinned to the temporary 02 protocol.
        prohibitions = []
        protocol["conditional_checks"] = []
        protocol["case_content_checks"] = {}
    if (not case_id or not version or not isinstance(invariants, list)
            or not isinstance(indicators, list) or not isinstance(prohibitions, list)
            or (not scenario_qa and not prohibitions)
            or (scenario_qa and not isinstance(personalization, dict))
            or not all(isinstance(item, str) and item.strip() for item in prohibitions)):
        raise ValueError("M5_FUNCTIONAL_CASE_CHECK_SOURCES_REQUIRED")
    checks = [deepcopy(item) for item in protocol["common_checks"]]
    if scenario_qa:
        checks.append({
            "check_id": "passport:adaptation", "category": "authority", "mandatory": True, "protected": True,
            "requirement": personalization,
            "source_ref": {"case_id": case_id, "case_version": version, "field": "18"},
        })
    checks.extend({
        "check_id": "invariant:" + item["InvariantID"], "category": "invariant",
        "mandatory": True, "protected": True, "requirement": item["Условие"],
        "source_ref": {"case_id": case_id, "case_version": version, "field": "16", "invariant_id": item["InvariantID"]},
    } for item in invariants)
    checks.extend({
        "check_id": "indicator:" + item["IndicatorID"], "category": "indicator_observability",
        "mandatory": True, "protected": True,
        "requirement": {
            "functional_conditions": item.get("Функциональные условия", []),
            "designed_condition": item.get("Проектное условие", []),
            "materials": item.get("Материалы и факты по функции", []),
            "opportunity": item.get("Условие возникновения"),
            **({"locations": item["Место в сценарии"], "observable_form": item["Доступная форма проявления"],
                "validity_risk": item["Риск потери"]} if scenario_qa else {}),
        },
        "source_ref": {"case_id": case_id, "case_version": version, "field": "22", "indicator_id": item["IndicatorID"]},
    } for item in indicators)
    checks.extend({
        "check_id": f"critical_prohibition:{index:02d}",
        "category": "invariant", "mandatory": True, "protected": True,
        "requirement": "AS не реализует критически запрещённую конструкцию: " + prohibition,
        "source_ref": {"case_id": case_id, "case_version": version, "field": "18",
                       "critical_prohibition_index": index},
    } for index, prohibition in enumerate(prohibitions, start=1))
    not_applicable = []
    for item in protocol["conditional_checks"]:
        if case_id in item["applicable_case_ids"]:
            checks.append(deepcopy(item))
        else:
            not_applicable.append({
                **deepcopy(item), "mandatory": False, "status": "NOT_APPLICABLE",
                "basis": f"Протокол {protocol['version']}: проверка применима только к {item['applicable_case_ids']}; текущий Case={case_id}.",
            })
    identifiers = [item["check_id"] for item in checks]
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("M5_FUNCTIONAL_TESTER_CHECK_ID_CONFLICT")
    content_contract = case_content_contract or {}
    requirements = content_contract.get("requirements", {})
    evidence_sections = content_contract.get("finding_evidence_sections", {})
    content_check_ids = protocol.get("case_content_checks", {}).get(case_id, [])
    protected_ids = {item["check_id"] for item in checks if item.get("mandatory") and item.get("protected")}
    if set(content_check_ids) != set(requirements) or not set(requirements) <= protected_ids:
        raise ValueError("M5_FUNCTIONAL_TESTER_CASE_CONTENT_CHECKS_MISMATCH")
    for item in checks:
        if item["check_id"] in requirements:
            item["requirement"] = {"passport_or_protocol": item["requirement"],
                                   "case_content": requirements[item["check_id"]],
                                   "finding_evidence_sections": evidence_sections[item["check_id"]]}
    return {
        "protocol": {"id": protocol["id"], "version": protocol["version"], "checksum": protocol["checksum"]},
        "case_ref": {"case_id": case_id, "case_version": version, "checksum": checksum(case)},
        "required_checks": checks,
        "not_applicable_checks": not_applicable,
    }


def reviewer_checks(plan: dict, reviewer: str) -> list[dict]:
    """Select the required checks specified by the frozen protocol for a role."""
    checks = plan["required_checks"]
    if reviewer == "tester" or plan["protocol"]["version"] in FULL_BATTERY_REVIEW_PROTOCOLS:
        return checks
    return [check for check in checks if check.get("protected")]


def aggregate_reviews(deterministic: dict, independent_checks: dict, protocol: dict) -> dict:
    return aggregate(
        deterministic, [*independent_checks["tester"], *independent_checks["challenger"]],
        scoped_findings=protocol.get("scope") in BATTERY_REVIEW_SCOPES,
    )


def _candidate_path_parts(path: str, *, mixed_paths: bool = False) -> list[str] | None:
    """Accept slash pointers and the dotted/bracket addresses used by reviewers."""
    path = path.strip()
    if mixed_paths and path.startswith("candidate_as/") and "[" in path:
        parts = ["candidate_as"]
        for segment in path.removeprefix("candidate_as/").split("/"):
            key, bracket, selectors = segment.partition("[")
            decoded = _candidate_path_parts(f"[{selectors}") if bracket else []
            if not key or decoded is None:
                return None
            parts.extend((key, *decoded))
    elif path.startswith(("/", "candidate_as/")):
        if re.search(r"~(?![01])", path):
            return None
        parts = [part.replace("~1", "/").replace("~0", "~") for part in path.removeprefix("/").split("/")]
    else:
        remaining = path.removeprefix("$")
        if not remaining.startswith((".", "[")):
            remaining = "." + remaining
        parts = []
        offset = 0
        while offset < len(remaining):
            match = PATH_STEP.match(remaining, offset)
            if match is None:
                return None
            key, selector = match.groups()
            if selector is not None:
                key = selector.strip()
                if key.startswith(('"', "'")):
                    try:
                        key = literal_eval(key)
                    except (SyntaxError, ValueError):
                        return None
            parts.append(key)
            offset = match.end()
    return parts[1:] if parts[:1] == ["candidate_as"] else parts


def _locate_candidate_path(candidate: dict, path: str, *,
                           allow_missing_parent: bool = False,
                           mixed_paths: bool = False, fact_id_field: str = "FactID") -> tuple[tuple[str, ...], bool] | None:
    """Normalize ID selectors to indexes, reporting the first absent element when requested."""
    parts = _candidate_path_parts(path, mixed_paths=mixed_paths)
    if mixed_paths and path.strip().startswith("candidate_as/") and "[" in path:
        literal = _locate_candidate_path(candidate, path, fact_id_field=fact_id_field)
        if literal is not None and literal[1]:
            if parts != list(literal[0]):
                return None
            return literal
    if parts is None:
        return None
    node = candidate
    address = []
    for depth, part in enumerate(parts):
        if isinstance(node, dict):
            key = part
            exists = key in node
        elif isinstance(node, list):
            if part.isascii() and part.isdigit() and len(part) <= len(str(len(node))):
                key = int(part)
                exists = key < len(node)
            else:
                id_key = CANDIDATE_COLLECTION_IDS.get(address[-1]) if address else None
                if id_key == "FactID":
                    id_key = fact_id_field
                matches = [index for index, row in enumerate(node)
                           if id_key is not None and isinstance(row, dict) and row.get(id_key) == part]
                if len(matches) > 1:
                    return None
                key = matches[0] if matches else part
                exists = bool(matches)
        else:
            return None
        address.append(str(key))
        if not exists:
            return (tuple(address), False) if allow_missing_parent or depth == len(parts) - 1 else None
        node = node[key]
    return tuple(address), True


def candidate_path_value(candidate: dict, address: Iterable[str]) -> object:
    value = candidate
    for token in address:
        value = value[int(token)] if isinstance(value, list) else value[token]
    return value


def _supports_finding(locations: list[tuple[str, ...]], sections: set[tuple[str, ...]],
                      missing_containers: set[tuple[str, ...]]) -> bool:
    for address in locations:
        if address in missing_containers:
            return True
        if len(address) == 3 and (CANDIDATE_COLLECTION_IDS.get(address[0]) == address[2]
                                  or address[0] == "Закрытые фиксированные факты" and address[2] == "ФактID"):
            continue
        if any(address[:len(section)] == section for section in sections):
            return True
    return False


def finding_errors(item: dict[str, Any], *, candidate_as: dict | None = None,
                   missing_paths: Collection[tuple[str, ...]] = (),
                   evidence_sections: Collection[str] = (), mixed_paths: bool = False,
                   fact_id_field: str = "FactID",
                   participant_basis_paths: Collection[str] = (),
                   work_task_finding: bool = False) -> list[dict[str, Any]]:
    """Validate evidence before it can be interpreted as a candidate defect."""
    findings = item.get("findings", [])
    errors = []
    def error(code: str, path: str, **basis) -> None:
        errors.append({"error_class": "verification_protocol", "code": code,
                       "check_id": item.get("check_id"), "path": path, **basis})
    if not isinstance(findings, list):
        error("FINDINGS_NOT_A_LIST", "findings")
        return errors
    if item.get("status") == "FAIL" and not findings:
        error("FAIL_WITHOUT_BASIS", "findings")
    if item.get("status") != "FAIL" and findings:
        error("STATUS_FINDINGS_CONFLICT", "findings")
    top_level_field_missing = any(len(path) == 1 for path in missing_paths)
    sections = set()
    if candidate_as is not None and findings:
        for section in evidence_sections:
            located = _locate_candidate_path(candidate_as, section, allow_missing_parent=True,
                                             mixed_paths=mixed_paths, fact_id_field=fact_id_field)
            if located is not None and (located[1] or located[0] in missing_paths):
                sections.add(located[0])
    missing_containers = {path[:-1] for path in missing_paths
                          if any(path[:len(section)] == section for section in sections)}
    for index, finding in enumerate(findings):
        path = f"findings/{index}"
        if not isinstance(finding, dict):
            error("FINDING_NOT_AN_OBJECT", path)
            continue
        for field in ("code", "reason", "requirement_ref"):
            if not isinstance(finding.get(field), str) or not finding[field].strip():
                error("FINDING_BASIS_REQUIRED", f"{path}/{field}")
        requirement_ref = finding.get("requirement_ref")
        if (candidate_as is not None and isinstance(requirement_ref, str) and requirement_ref.strip()
                and requirement_ref != item.get("check_id")):
            error("FINDING_REQUIREMENT_REF_MISMATCH", f"{path}/requirement_ref",
                  actual=requirement_ref, expected=item["check_id"])
        if not isinstance(finding.get("severity"), str) or finding["severity"] not in {"blocking", "non_blocking"}:
            error("UNKNOWN_FINDING_SEVERITY", f"{path}/severity")
        grounding = bool(participant_basis_paths) and finding.get("code") == PARTICIPANT_GROUNDING_FINDING
        actual = finding.get("actual")
        if grounding:
            actual, expected = finding.get("actual"), finding.get("expected")
            phrase = actual.get("phrase") if isinstance(actual, dict) and actual.get("subject") == "participant" else None
            basis = expected.get("basis_path") if isinstance(expected, dict) else None
            correction = expected.get("correction") if isinstance(expected, dict) else None
            if not isinstance(phrase, str) or not phrase.strip():
                error("PARTICIPANT_FINDING_QUOTE_REQUIRED", f"{path}/actual")
                phrase = None
            if not isinstance(basis, str) or basis not in participant_basis_paths:
                error("PARTICIPANT_FINDING_SOURCE_UNRESOLVABLE", f"{path}/expected/basis_path")
            if not isinstance(correction, str) or not correction.strip() or finding.get("severity") != "blocking":
                error("PARTICIPANT_FINDING_CORRECTION_REQUIRED", f"{path}/expected/correction")
        paths = finding.get("paths")
        if not isinstance(paths, list) or not paths or any(
                not isinstance(value, str) or not value.strip() for value in paths):
            error("FINDING_LOCATION_REQUIRED", f"{path}/paths")
        elif candidate_as is not None:
            locations = []
            for path_index, value in enumerate(paths):
                located = _locate_candidate_path(candidate_as, value, mixed_paths=mixed_paths, fact_id_field=fact_id_field)
                if located is not None:
                    address, exists = located
                    if (exists and (address or top_level_field_missing)) or address in missing_paths:
                        locations.append(address)
                        continue
                error("FINDING_PATH_UNRESOLVABLE", f"{path}/paths/{path_index}", actual=value)
            if grounding and phrase is not None and not any(
                isinstance(value := candidate_path_value(candidate_as, address), str) and phrase in value
                for address in locations if address not in missing_paths
            ):
                error("PARTICIPANT_FINDING_QUOTE_MISMATCH", f"{path}/actual/phrase")
            if work_task_finding and not grounding:
                material_texts = [candidate_path_value(candidate_as, address) for address in locations
                                  if len(address) == 3 and address[0] == "Материалы"
                                  and address[-1] == "Текст" and address not in missing_paths]
                fragment = actual.get("phrase") if isinstance(actual, dict) else None
                absent = isinstance(actual, dict) and actual.get("missing") is True
                if not material_texts or (not absent and (
                    not isinstance(fragment, str) or not fragment.strip() or not any(
                        isinstance(body, str) and fragment in body for body in material_texts
                    )
                )):
                    error("WORK_TASK_FINDING_EVIDENCE_REQUIRED", f"{path}/actual")
            if (evidence_sections and len(locations) == len(paths)
                    and not _supports_finding(locations, sections, missing_containers)):
                error("FINDING_EVIDENCE_UNRELATED", f"{path}/paths", actual=paths, expected=list(evidence_sections))
    return errors


def normalize_results(plan: dict[str, Any], raw_checks: Any, *, candidate_as: dict | None = None,
                      missing_required_paths: Iterable[str] = (), reviewer: str = "tester",
                      review_paths_version: str | None = None, passport_version: str | None = None,
                      spec02_records: list[dict] | None = None, spec02_p00: dict | None = None) -> list[dict[str, Any]]:
    battery_review = plan.get("protocol", {}).get("scope") in BATTERY_REVIEW_SCOPES
    updated_paths = (review_paths_version or plan.get("protocol", {}).get("version")) in SERVER_BOUND_REVIEW_PACKAGES
    fact_id_field = "ФактID" if updated_paths and passport_version == "1.1" else "FactID"
    address_options = {"mixed_paths": updated_paths, "fact_id_field": fact_id_field}
    reviewer_label = {"tester": "Tester", "challenger": "Challenger"}[reviewer]
    provided = {}
    duplicates = set()
    if isinstance(raw_checks, list):
        for item in raw_checks:
            if not isinstance(item, dict) or not isinstance(item.get("check_id"), str):
                continue
            check_id = item["check_id"]
            if check_id in provided:
                duplicates.add(check_id)
            provided[check_id] = item
    missing_paths = set()
    if candidate_as is not None:
        for path in missing_required_paths:
            located = _locate_candidate_path(candidate_as, path, **address_options)
            if located is not None and not located[1]:
                missing_paths.add(located[0])
    normalized = []
    for definition in plan["required_checks"]:
        item = deepcopy(provided.get(definition["check_id"], {}))
        status = item.get("status")
        reason = str(item.get("reason") or "").strip()
        if definition["check_id"] in duplicates:
            status, reason = "TECHNICAL_ERROR", f"{reviewer_label} вернул повторяющийся check_id."
        elif not isinstance(status, str) or status not in RESULT_STATUSES:
            status, reason = "NOT_RUN", f"{reviewer_label} не вернул обязательный результат."
        elif status == "NOT_APPLICABLE":
            status, reason = "TECHNICAL_ERROR", "LLM не может исключить проверку, которую план применимости пометил обязательной."
        findings = item.get("findings") if isinstance(item.get("findings"), list) else []
        requirement = definition.get("requirement")
        localized = battery_review or (isinstance(requirement, dict) and "case_content" in requirement)
        sections = ()
        if battery_review:
            sections = definition["finding_evidence_sections"]
        elif localized:
            sections = requirement.get("finding_evidence_sections", ())
        protocol_errors = finding_errors(
            item, candidate_as=candidate_as if localized else None, missing_paths=missing_paths,
            evidence_sections=sections, participant_basis_paths=definition.get("participant_basis_paths", ()),
            work_task_finding=definition.get("work_task_finding", False), **address_options,
        )
        if battery_review and status == "PASS":
            paths = item.get("evidence_paths")
            evidence = []
            relevant = set()
            if candidate_as is not None and isinstance(paths, list):
                evidence = [located[0] for path in paths if isinstance(path, str)
                            and (located := _locate_candidate_path(candidate_as, path, **address_options)) and located[1]]
                relevant = {located[0] for path in sections
                            if (located := _locate_candidate_path(candidate_as, path, **address_options)) and located[1]}
            if not evidence or len(evidence) != len(paths) or not _supports_finding(evidence, relevant, set()):
                protocol_errors.append({
                    "error_class": "verification_protocol", "code": "REVIEW_EVIDENCE_REQUIRED",
                    "check_id": definition["check_id"], "path": "evidence_paths",
                    "actual": paths, "expected": sections,
                })
        if localized and candidate_as is None and findings:
            protocol_errors.append({"error_class": "verification_protocol", "code": "FINDING_CANDIDATE_REQUIRED",
                                    "check_id": definition["check_id"], "path": "candidate_as"})
        if protocol_errors:
            status, reason = "TECHNICAL_ERROR", "Ответ проверки содержит противоречивую или нелокализованную находку."
        protected = bool(definition.get("protected") or definition.get("category") in PROTECTED_CATEGORIES)
        adversarial = item.get("adversarial_review") if isinstance(item.get("adversarial_review"), dict) else None
        if status == "PASS" and definition.get("mandatory") and protected:
            if adversarial is None:
                status, reason = "TECHNICAL_ERROR", "PASS защищённой проверки без adversarial review не допускается."
            else:
                conflicts = adversarial.get("candidate_conflicts")
                resolution = adversarial.get("resolution")
                if (not isinstance(conflicts, list) or not str(resolution or "").strip()
                        or (battery_review and (not isinstance(resolution, str) or any(
                            not isinstance(path, str) or not path.strip() for path in conflicts
                        )))):
                    status, reason = "TECHNICAL_ERROR", "PASS защищённой проверки с неполным adversarial review не допускается."
        i02_basis = None
        if status == "PASS" and definition.get("i02_basis_version") == 9:
            nested = adversarial if adversarial is not None else {}
            proof = item.get("i02_basis", nested.get("i02_basis"))
            conflicting = "i02_basis" in item and "i02_basis" in nested and proof != nested["i02_basis"]
            material_defects = (
                [finding for finding in m5_spec02_facts.material_findings(candidate_as, spec02_records, p00=spec02_p00)
                 if finding["material_id"] in m5_spec02_facts.I02_MATERIALS]
                if spec02_records and candidate_as is not None else []
            )
            if material_defects:
                status, reason = "FAIL", material_defects[0]["reason"]
                findings = [{
                    "code": defect["code"], "severity": "blocking", "reason": defect["reason"],
                    "requirement_ref": definition["check_id"],
                    "paths": [f"candidate_as/Материалы/{defect['material_id']}/Текст"],
                    "actual": defect["actual"], "expected": defect["expected"],
                } for defect in material_defects]
            else:
                field = m5_spec02_facts.matching_review_basis(proof) if isinstance(proof, dict) else None
                if not spec02_records or not reason or not isinstance(proof, dict) or field or conflicting:
                    status = "TECHNICAL_ERROR"
                    code = "I02_BASIS_CONFLICT" if conflicting else "I02_BASIS_REQUIRED"
                    reason = ("Две копии основания I02 в одной строке проверки различаются." if conflicting else
                              "Укажи основание I02 со ссылками на проверенные записи M01, M02, M04 и M06.")
                    if field and not conflicting:
                        reason = f"Ссылка должна вести на запись {m5_spec02_facts.PROOF_REFS[field]} для этого сравнения."
                    path = f"i02_basis.{field}" if field and not conflicting else "i02_basis"
                    protocol_errors.append({
                        "error_class": "verification_protocol", "code": code, "reason": reason,
                        "check_id": definition["check_id"], "path": path,
                    })
                else:
                    i02_basis = proof
                    nested.pop("i02_basis", None)
        elif status == "PASS" and definition.get("i02_basis_required"):
            nested = adversarial if adversarial is not None else {}
            basis = item.get("i02_basis", nested.get("i02_basis"))
            conflicting_basis = ("i02_basis" in item and "i02_basis" in nested and basis != nested["i02_basis"])
            basis_version = definition.get("i02_basis_version")
            advantage = None
            scoped_status_quotes = {}
            if not conflicting_basis:
                advantage = (verified_source_advantage(
                    candidate_as, basis, separate_status=basis_version in (4, 5, 6, 7, 8),
                    entire_argument=basis_version == 8,
                    scoped_status_quotes=scoped_status_quotes,
                ) if basis_version in (3, 4, 5, 6, 7, 8) else verified_advantage(candidate_as, basis))
            if conflicting_basis or not reason or advantage is None or isinstance(advantage, (SourceBasisMissing, ReviewBasisIssue)):
                status = "TECHNICAL_ERROR"
                code = "I02_BASIS_REQUIRED"
                field = "i02_basis"
                reason = "PASS по I02 без проверяемого основания в M01, документах A и B и доводе M06."
                if conflicting_basis:
                    code, reason = "I02_BASIS_CONFLICT", "Две копии основания I02 в одной строке проверки различаются."
                elif isinstance(advantage, SourceBasisMissing):
                    missing = " и ".join(advantage.parts)
                    reason = f"Для {advantage.side} в записи показателя {advantage.material_id} нужно однозначно определить {missing}."
                elif isinstance(advantage, ReviewBasisIssue):
                    field = f"i02_basis.{advantage.field}"
                    reason = advantage.reason
                protocol_errors.append({
                    "error_class": "verification_protocol",
                    "code": code,
                    "check_id": definition["check_id"], "path": field, "reason": reason,
                })
            else:
                i02_basis = basis
                if scoped_status_quotes:
                    i02_basis = {**basis, **{role: {**basis[role], "status_quote": quote}
                                            for role, quote in scoped_status_quotes.items()}}
                nested.pop("i02_basis", None)
                if advantage is not True:
                    status = "FAIL"
                    code, reason = {
                        "SUPERSEDED_ADVANTAGE": ("SUPERSEDED_ADVANTAGE", "M06 опирается на значение A, отозванное в M03."),
                        "STATUS_INCONSISTENCY": ("STATUS_INCONSISTENCY", "Статус величины в доводе не совпадает с источником."),
                        "UNSUPPORTED_ADVANTAGE": ("UNSUPPORTED_ADVANTAGE", "Источник не подтверждает действующее значение или план."),
                        "INCOMPARABLE_ADVANTAGE": ("INCOMPARABLE_ADVANTAGE", "Периоды или базы подсчёта A и B различаются."),
                        "COMPARISON_LIMITS_MISSING": ("COMPARISON_LIMITS_MISSING", "В M06 укажи, где замер и где план, и границу вывода по плану."),
                    }.get(advantage if isinstance(advantage, str) else None, ("I02_NO_ADVANTAGE",
                        "Сопоставимые величины из довода M06 не дают A преимущества по указанному требованию M01."))
                    actual = {"A": basis["a"]["value"], "B": basis["b"]["value"], "unit": basis["unit"]}
                    if basis_version == 8:
                        actual["m06_quote"] = basis["m06_quote"]
                    source_ids = ("M01", basis["a"]["material_id"], "M04", "M06")
                    if advantage == "SUPERSEDED_ADVANTAGE":
                        source_ids = tuple(dict.fromkeys((*source_ids, "M03")))
                    if isinstance(advantage, AdditionalArgument):
                        code = "SUPERSEDED_ADVANTAGE" if advantage.superseded else "ADDITIONAL_ADVANTAGE_UNVERIFIED"
                        reason = (f"M06 дополнительно обосновывает рекомендацию отозванным в M03 значением: «{advantage.quote}»."
                                  if advantage.superseded else
                                  f"M06 содержит дополнительную величину в доводе: «{advantage.quote}». "
                                  "Оставь одно проверяемое сравнение. Отдельно можешь обозначить прежнее значение как историческое.")
                        source_ids = ("M03", "M06") if advantage.superseded else ("M06",)
                        actual = {"m06_quote": advantage.quote}
                    elif isinstance(advantage, PeriodMismatch):
                        code, reason = "INCOMPARABLE_ADVANTAGE", "В M06 сопоставлены величины A и B за разные периоды."
                        actual["periods"] = {"A": advantage.a, "B": advantage.b}
                    elif isinstance(advantage, SourcePeriodConflict):
                        code = "SOURCE_PERIOD_CONFLICT"
                        reason = (f"В {advantage.material_id} квартал «{advantage.period.quarter}» "
                                  f"не совпадает с датами «{advantage.period.dates}» для величины из довода M06.")
                        actual["period_conflict"] = {"material_id": advantage.material_id,
                                                     **advantage.period._asdict()}
                    elif isinstance(advantage, SourceBasisMismatch):
                        code = "INCOMPARABLE_ADVANTAGE"
                        details = ", ".join(f"{source} «{definition}»" for source, definition in advantage.sources.items())
                        reason = f"Различается {advantage.component} доли: {details}."
                        actual["basis_conflict"] = {"component": advantage.component, "sources": advantage.sources}
                        if advantage.missing_period_event:
                            sources = ", ".join(advantage.missing_period_event)
                            reason = (f"M01 задаёт знаменатель «{advantage.sources['M01']}». "
                                      f"В {sources} не указано, по какому событию заявка относится к периоду "
                                      f"«{basis['a']['period']}». "
                                      "Подтверди общую базу для исходных величин по документам или выбери другой "
                                      "документированный довод. Сохрани определение M01.")
                            actual["basis_conflict"]["missing_period_event"] = list(advantage.missing_period_event)
                            source_ids = (*advantage.sources, "M06")
                    elif code == "INCOMPARABLE_ADVANTAGE":
                        actual["periods"] = {role.upper(): basis[role]["period"] for role in ("a", "b")}
                    findings = [{
                        "code": code, "severity": "blocking", "reason": reason,
                        "requirement_ref": definition["check_id"],
                        "paths": [f"candidate_as/Материалы/{material}/Текст" for material in source_ids],
                        "actual": actual,
                        "expected": basis["requirement"],
                    }]
        p00_basis = None
        if (status == "PASS" and definition["check_id"] == m5_spec02_facts.P00_CHECK
                and spec02_p00 is not None and candidate_as is not None):
            proposed_basis = item.get("p00_basis")
            conflicting = False
            if (isinstance(requirement, dict) and "p00_profile_evidence" in requirement
                    and adversarial is not None and "p00_basis" in adversarial):
                nested_basis = adversarial["p00_basis"]
                conflicting = "p00_basis" in item and proposed_basis != nested_basis
                proposed_basis = item.get("p00_basis", nested_basis)
            field = "p00_basis" if conflicting else m5_spec02_facts.check_p00_basis(
                proposed_basis, candidate_as, spec02_records, spec02_p00,
            )
            if field:
                status = "TECHNICAL_ERROR"
                reason = ("В строке проверки представлены два разных основания P00." if conflicting else
                          "Свяжи весь профессиональный абзац P00 с дословной выдержкой из указанного источника M4.")
                protocol_errors.append({"error_class": "verification_protocol",
                                        "code": "P00_BASIS_CONFLICT" if conflicting else "P00_BASIS_REQUIRED",
                                        "reason": reason, "check_id": definition["check_id"], "path": field})
            elif isinstance(proposed_basis, dict):
                p00_basis = proposed_basis
        evidence_paths = item.get("evidence_paths") if isinstance(item.get("evidence_paths"), list) else []
        if updated_paths and candidate_as is not None and not protocol_errors:
            def pointer(path):
                located = _locate_candidate_path(candidate_as, path, **address_options) if isinstance(path, str) else None
                if not located:
                    return path
                return "/candidate_as" + "".join(
                    "/" + token.replace("~", "~0").replace("/", "~1") for token in located[0]
                )

            evidence_paths = [pointer(path) for path in evidence_paths]
            for finding in findings:
                finding["paths"] = [pointer(path) for path in finding["paths"]]
        normalized.append({
            **deepcopy(definition), "status": status, "reason": reason,
            **({"i02_basis": i02_basis} if i02_basis is not None else {}),
            **({"p00_basis": p00_basis} if p00_basis is not None else {}),
            "evidence_paths": evidence_paths,
            "findings": [finding for finding in findings if isinstance(finding, dict)],
            "adversarial_review": adversarial,
            "protocol_errors": protocol_errors or ([{
                "error_class": "verification_protocol", "code": item.get("protocol_error_code") or "REQUIRED_CHECK_" + status,
                "check_id": definition["check_id"], "path": "checks/" + definition["check_id"],
                "reason": reason,
            }] if status in {"NOT_RUN", "INDETERMINATE", "TECHNICAL_ERROR"} else []),
        })
    normalized.extend(deepcopy(plan["not_applicable_checks"]))
    return normalized


def aggregate(deterministic_validation: dict[str, Any] | None, checks: list[dict[str, Any]], *,
              scoped_findings: bool = False) -> dict[str, Any]:
    deterministic_checks = (deterministic_validation or {}).get("checks")
    deterministic_protocol_errors = []
    if not isinstance(deterministic_checks, list) or not deterministic_checks:
        if deterministic_validation is not None:
            deterministic_protocol_errors.append({
                "code": "DETERMINISTIC_PROTOCOL_EMPTY",
                "reason": "Обязательный детерминированный протокол отсутствует или пуст.",
            })
        deterministic_checks = []
    deterministic_failures = [item for item in deterministic_checks if item.get("result") != "PASS"]
    if (deterministic_validation or {}).get("status") == "FAIL" and not deterministic_failures:
        deterministic_failures.append({
            "code": "DETERMINISTIC_STATUS_FAIL",
            "result": "FAIL",
            "reason": "Детерминированная валидация объявила FAIL без локализованной проверки.",
        })
    blocking_failures, incomplete, review, warnings = [], [], [], []
    for item in checks:
        status = item.get("status")
        if status == "NOT_APPLICABLE":
            if item.get("mandatory") or not str(item.get("basis") or "").strip():
                incomplete.append(item)
            continue
        errors = item.get("protocol_errors") or finding_errors(item)
        if errors:
            incomplete.append({**item, "protocol_errors": errors})
            continue
        findings = item.get("findings") or []
        severities = {finding.get("severity") for finding in findings}
        if severities - {"blocking", "non_blocking"}:
            incomplete.append({**item, "aggregation_error": "UNKNOWN_FINDING_SEVERITY"})
            continue
        has_blocking = "blocking" in severities
        if has_blocking:
            blocking_failures.append(
                {**item, "findings": [finding for finding in findings if finding["severity"] == "blocking"]}
                if scoped_findings else item
            )
            continue
        if item.get("mandatory") and status in {"NOT_RUN", "INDETERMINATE", "TECHNICAL_ERROR"}:
            incomplete.append(item)
            continue
        if status != "FAIL":
            continue
        protected = bool(item.get("protected") or item.get("category") in PROTECTED_CATEGORIES)
        if protected:
            review.append(item)
        else:
            warnings.append(item)
    if deterministic_failures or blocking_failures:
        status = "FAIL"
    elif deterministic_protocol_errors or incomplete:
        status = "INCOMPLETE"
    elif review:
        status = "REVIEW_REQUIRED"
    elif warnings:
        status = "PASS_WITH_WARNINGS"
    else:
        status = "PASS"
    return {
        "status": status,
        "admitted_for_participant": status in {"PASS", "PASS_WITH_WARNINGS"},
        "deterministic_failures": deterministic_failures,
        "deterministic_protocol_errors": deterministic_protocol_errors,
        "blocking_failures": blocking_failures,
        "incomplete_checks": incomplete,
        "verification_errors": [{**error, **{key: item[key] for key in ("reviewer", "candidate_checksum") if key in item}}
                                for item in incomplete for error in item.get("protocol_errors", [])],
        "review_required": review,
        "warnings": warnings,
    }
