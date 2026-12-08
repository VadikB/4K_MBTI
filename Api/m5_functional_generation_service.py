"""Shared PM-03 functional AS generation and independent admission service.

The service is pure with respect to persistence: callers build an immutable input
snapshot in a short DB transaction, run this service without a DB connection, and
persist its complete trace atomically only after programmatic admission.
"""
from __future__ import annotations

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from copy import deepcopy
from datetime import datetime, timezone
from functools import partial
from itertools import zip_longest
from pathlib import Path
from time import perf_counter
from typing import Any

from Api import m5_participant_grounding as participant_grounding
from Api import m5_passport_generation as passport_generation
from Api import m5_review_clarification as review_clarification
from Api import m5_spec02_facts
from Api import m5_specialist_supplements
from Api import m5_situation_review_policy as review_policy
from Api.cycle_execution_manifest import (
    M5_SPEC02_FACT_RULE_PATHS, M5_SPEC02_FACT_RULES, M5_SPEC02_FACT_RULES_V9, M5_SPEC02_FACT_RULES_V12,
    M5_SPEC02_M02_SLOT_RULE_PATHS, M5_SPEC02_MATERIAL_RULES,
)
from Api.llm.contracts import LlmGatewayError
from Api.m5_addressed_contract import validate_scenario_contract
from Api.m5_passport import allowed_profile, missing
from Api.m5_functional_personalization import extract_candidate_as
from Api.m5_functional_tester import (
    BATTERY_REVIEW_SCOPES, EXPLICIT_REVIEW_BATCH_PROTOCOLS, SERVER_BOUND_REVIEW_PACKAGES,
    _locate_candidate_path, aggregate, aggregate_reviews, build_applicability_plan, load_protocol,
    normalize_results, reviewer_checks,
)
from Api.m5_case_runtime import checksum as runtime_checksum
from Api.m5_spec02_advantage import (
    I02, has_confirmed_measurement, premature_measurement, same_percentage_values, unsupported_calendar_repair,
    verified_source_advantage,
)
from scripts.build_m5_sales_package import build_execution_rules, compile_case_values
from Api.m5_runtime_rules import load_runtime_rule_package

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "assessment_definitions/cases/competencies_4k/functional-personalization/0.5"
SOURCE = PACKAGE / "sources/functional-v0.2"
REPAIR_PACKAGE = ROOT / "assessment_definitions/prompts/m5_functional_repair/v1"
PROTOCOL_PACKAGE = ROOT / "assessment_definitions/prompts/m5_functional_protocol/v2"
RUNTIME_PACKAGE = ROOT / "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.2.0"

AUTHOR_INDICATOR_FIELDS = (
    "IndicatorID", "SkillID", "ComponentID", "Название", "Версия M2",
    "Нормативный источник", "Материалы и факты", "Конкретное условие",
    "Что сохранить при адаптации", "Дефект потери", "Форма проявления",
    "Проектная возможность", "Фактическое возникновение", "Evidence и IA",
    "Связанные инварианты",
)
INDICATOR_LAYER_FIELD = "IndicatorTargetLayers"
INDICATOR_LAYER_CONTRACT_VERSION = "1.0.0"
ADAPTED_TARGET_FIELDS = (
    "IndicatorID", "Конкретное условие", "Форма проявления", "Дефект потери",
    "Материалы и факты", "Что сохранить при адаптации", "Связанные инварианты",
    "material_refs", "event_refs", "character_refs", "authority_refs", "author_mapping",
)


def canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def checksum(value: Any) -> str:
    return hashlib.sha256(value if isinstance(value, bytes) else canonical(value)).hexdigest()


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _spec02_material_rules_ref(path: Path | None, case_id: str) -> dict[str, str] | None:
    if path is None or case_id != "CASE.SPEC.02":
        return None
    return {"path": path.relative_to(ROOT).as_posix(), "sha256": checksum(path.read_bytes())}


def _unique(pattern: str, code: str, *, source_root: Path = SOURCE) -> Path:
    paths = sorted(source_root.glob(pattern))
    if len(paths) != 1:
        raise ValueError(code)
    return paths[0]


def _load_repair_instruction(repair_package: Path = REPAIR_PACKAGE) -> tuple[str, dict[str, str]]:
    manifest = _read(repair_package / "manifest.json")
    artifacts = manifest.get("artifacts") or []
    registered = next((item for item in artifacts if item.get("name") == "prompt.md"), None)
    prompt = (repair_package / "prompt.md").read_bytes()
    if (manifest.get("id") != "m5_functional_repair" or manifest.get("version") != "1.0.0"
            or manifest.get("status") != "draft" or not registered
            or registered.get("sha256") != checksum(prompt)):
        raise ValueError("M5_FUNCTIONAL_REPAIR_PACKAGE_INVALID")
    return prompt.decode("utf-8"), {
        "id": manifest["id"], "version": manifest["version"], "checksum": checksum(prompt),
    }


def _protocol_package_ref(protocol_package: Path) -> dict[str, str]:
    raw = (protocol_package / "manifest.json").read_bytes()
    manifest = json.loads(raw)
    expected_version = {"v1": "1.0.0", "v2": "2.0.0"}.get(protocol_package.name)
    artifacts = manifest.get("artifacts")
    expected_names = {"json-retry.md", "tester-addendum.md", "challenger.md"}
    if (not expected_version or manifest.get("schema_version") != 1
            or manifest.get("id") != "m5_functional_protocol"
            or manifest.get("version") != expected_version
            or manifest.get("status") != "draft"
            or not isinstance(artifacts, list)
            or {item.get("name") for item in artifacts if isinstance(item, dict)} != expected_names
            or len(artifacts) != len(expected_names)):
        raise ValueError("M5_FUNCTIONAL_PROTOCOL_PACKAGE_INVALID")
    for item in artifacts:
        if item.get("sha256") != checksum((protocol_package / item["name"]).read_bytes()):
            raise ValueError("M5_FUNCTIONAL_PROTOCOL_PACKAGE_INVALID")
    return {"id": manifest["id"], "version": manifest["version"],
            "checksum": checksum(raw), "path": str(protocol_package.relative_to(ROOT))}


def build_historical_input_snapshot(*, case_id: str, profile: dict[str, Any], operation_id: str,
                         synthetic: bool = False, case_value: dict[str, Any] | None = None,
                         author_as_example: dict[str, Any] | None = None,
                         profile_checksum: str | None = None,
                         case_version_checksum: str | None = None,
                         source_root: Path = SOURCE,
                         repair_package: Path = REPAIR_PACKAGE,
                         protocol_package: Path = PROTOCOL_PACKAGE,
                         provider_contract: dict[str, Any] | None = None) -> dict[str, Any]:
    """Reproduce the input contract of archived 0.2–0.5 laboratory runs."""
    number = case_id.rsplit(".", 1)[-1]
    case_path = _unique(f"02_cases/Case_SPEC_{number}_*.json", f"PERS_CASE_SOURCE_NOT_UNIQUE:{case_id}", source_root=source_root)
    example_path = _unique(f"04_as/AS_SPEC_{number}_FUNCTIONAL_*.json", f"PERS_AS_SOURCE_NOT_UNIQUE:{case_id}", source_root=source_root)
    package_manifest = _read(source_root.parents[1] / "manifest.json")
    source_case, source_example = _read(case_path), _read(example_path)
    case = json.loads(json.dumps(case_value if case_value is not None else source_case, ensure_ascii=False))
    example = json.loads(json.dumps(author_as_example if author_as_example is not None else source_example, ensure_ascii=False))
    if case.get("CaseID") != case_id or example.get("CaseID") != case_id:
        raise ValueError("M5_FUNCTIONAL_SOURCE_IDENTITY_MISMATCH")
    clean_profile = json.loads(json.dumps(profile, ensure_ascii=False))
    profile_checksum = profile_checksum or checksum(clean_profile)
    refs = {
        "package": {"id": package_manifest["id"], "version": package_manifest["version"],
                    "compiler": package_manifest.get("compiler")},
        "case": {"path": str(case_path.relative_to(ROOT)), "sha256": checksum(case_path.read_bytes()),
                 "case_version_checksum": case_version_checksum or checksum(case)},
        "author_as_example": {"path": str(example_path.relative_to(ROOT)), "sha256": checksum(example_path.read_bytes())},
        "profile": {"sha256": profile_checksum},
        "generator_prompt": {"path": str((source_root / "07_generation/Generator_instruction_v0.2.txt").relative_to(ROOT)),
                             "sha256": checksum((source_root / "07_generation/Generator_instruction_v0.2.txt").read_bytes())},
        "tester_prompt": {"path": str((source_root / "07_generation/Tester_instruction_v0.2.txt").relative_to(ROOT)),
                          "sha256": checksum((source_root / "07_generation/Tester_instruction_v0.2.txt").read_bytes())},
        "generation_contract": {"path": str((source_root / "07_generation/Generation_contract_v0.2.json").relative_to(ROOT)),
                                "sha256": checksum((source_root / "07_generation/Generation_contract_v0.2.json").read_bytes())},
        "repair_package": {"path": str(repair_package.relative_to(ROOT))},
        "protocol_package": _protocol_package_ref(protocol_package),
        **{
            f"protocol_{name.replace('-', '_')}": {
                "path": str((protocol_package / f"{name}.md").relative_to(ROOT)),
                "sha256": checksum((protocol_package / f"{name}.md").read_bytes()),
            }
            for name in ("json-retry", "tester-addendum", "challenger")
        },
    }
    if provider_contract is not None:
        refs["provider_contract"] = {key: provider_contract[key] for key in (
            "version", "checksum", "provider", "endpoint", "model", "thinking", "supported_response_formats"
        )}
    if (package_manifest.get("compiler") or {}).get("source_schema_profile") == "functional-personalization-indicator-v2":
        adaptation_contract = source_root.parents[1] / "indicator-adaptation-contract.json"
        refs["indicator_adaptation_contract"] = {
            "path": str(adaptation_contract.relative_to(ROOT)),
            "sha256": checksum(adaptation_contract.read_bytes()),
        }
    return {
        "schema_version": 1,
        "operation_id": operation_id,
        "synthetic": synthetic,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "case": case,
        "author_as_example": example,
        "profile": clean_profile,
        "refs": refs,
    }


def build_passport_snapshot(*, case_version: dict, profile: dict, operation_id: str, synthetic: bool = False,
                            profile_checksum: str | None = None, case_version_checksum: str | None = None,
                            as_package: Path = passport_generation.CURRENT_AS_PACKAGE,
                            review_response_package: Path | None = None,
                            participant_grounding_package: Path | None = None,
                            spec02_material_rules_path: Path | None = None,
                            spec02_fact_snapshot: dict | None = None,
                            m2_path: Path = passport_generation.M2, m3_path: Path = passport_generation.M3,
                            provider_contract: dict[str, Any] | None = None,
                            profile_sources: dict | None = None,
                            selected_base_role: str | None = None,
                            runtime_rule_ref: dict | None = None, package_ref: dict | None = None,
                            project_role: dict | None = None,
                            project_role_prompt: Path | None = None,
                            battery_scenario_package: Path | None = None, battery_pilot: bool = False,
                            battery_profile_fit: dict | None = None,
                            specialist_policy: dict | None = None, evidence_scope: dict | None = None) -> dict:
    from Api import m5_battery_contract, m5_specialist_policy

    contract, contract_ref, refs = passport_generation.read_as_package(as_package)
    if review_response_package is not None:
        if refs["protocol_package"]["version"] not in {"7.0.0", "8.0.0", "9.0.0"}:
            raise ValueError("M5_REVIEW_RESPONSE_CONTRACT_PROTOCOL_MISMATCH")
        refs["review_response"] = review_clarification.load_response_contract(review_response_package)
    case_contract_ref = contract.pop("case_as_contract_ref", contract_ref)
    event_material_rules = contract.pop("event_material_rules", None)
    actual = runtime_checksum(case_version)
    battery = case_version.get("passport_version") == "1.2"
    if battery:
        if (not (synthetic or battery_pilot) or battery_scenario_package is None
                or (battery_pilot and refs["protocol_package"]["version"] not in SERVER_BOUND_REVIEW_PACKAGES.values())):
            raise ValueError("M5_BATTERY_PREPARATION_NOT_ENABLED")
    if battery_pilot and not battery:
        raise ValueError("M5_BATTERY_PILOT_CASE_VERSION_INVALID")
    if battery:
        case_contract_ref = contract.pop("battery_case_as_contract_ref", contract_ref)
    if case_version_checksum and case_version_checksum != actual:
        raise missing(case_version["case_id"], case_version["version"], "content_checksum")
    projected, m2_ref, m2 = passport_generation.normalize_case(
        case_version, case_contract_ref, m2_path=m2_path, m3_path=m3_path,
    )
    if selected_base_role is not None and selected_base_role != projected["base_role"]:
        raise missing(projected["case_id"], projected["version"], "BaseRole→profile")
    case = {"CaseID": projected["case_id"], "Version": projected["version"], "Паспорт": projected["passport"]}
    if material_rules_ref := _spec02_material_rules_ref(spec02_material_rules_path, projected["case_id"]):
        if not battery or refs["protocol_package"]["version"] != "7.0.0":
            raise ValueError("M5_SPEC02_MATERIAL_RULES_PROTOCOL_MISMATCH")
        refs["spec02_material_rules"] = material_rules_ref
    design = (runtime_rule_ref or {}).get("scenario_contract")
    battery_design = (m5_battery_contract.load_scenario(projected, battery_scenario_package, pilot=battery_pilot)
                      if battery else None)
    if specialist_policy is not None:
        if not battery_pilot or battery_design["ref"]["version"] != "1.11.1":
            raise ValueError("M5_SPECIALIST_PREPARATION_POLICY_INVALID")
        refs[m5_specialist_policy.DEPENDENCY] = specialist_policy["ref"]
    profile_view = allowed_profile(profile, include_confirmed_work=participant_grounding_package is not None)
    profile_ref = {"sha256": profile_checksum or checksum(profile), "sources": profile_sources or {}}
    grounding = {}
    if participant_grounding_package is not None:
        if not battery or refs["protocol_package"]["version"] not in {"7.0.0", "9.0.0"}:
            raise ValueError("M5_PARTICIPANT_GROUNDING_PROTOCOL_MISMATCH")
        rules, refs["participant_grounding"] = participant_grounding.load_package(participant_grounding_package)
        grounding = {
            "participant_grounding": participant_grounding.build(
                profile_view, case["CaseID"], rules, work_task_bound="work_task" in (battery_design or {}),
                all_confirmed_work_fields=specialist_policy is not None,
            ),
            "participant_grounding_rules": rules,
        }
    fit = None
    work_task = None
    if battery_design is not None:
        fit = m5_battery_contract.validate_profile(
            profile, battery_design, battery_profile_fit,
            has_work_evidence=bool(grounding) and participant_grounding.has_work_evidence(profile_view),
            specialist_policy=specialist_policy, evidence_scope=evidence_scope,
        )
        if fit is not None:
            if fit["status"] != "applicable":
                stage = fit.get("stage", f"18/{fit['criterion']}")
                raise ValueError(f"M5_BATTERY_PROFILE_{fit['status'].upper()}:{stage}: {fit['message']}")
            refs["battery_profile_fit_checksum"] = runtime_checksum(fit)
            if evidence_scope is not None:
                refs["profile_evidence_scope"] = evidence_scope
            if "work_task" in battery_design:
                work_task = {"passport_ref": battery_design["work_task"]["passport_ref"],
                             **fit["work_task_review"]["task"]}
        contract = m5_battery_contract.candidate_contract(contract)
        refs["battery_scenario"] = battery_design["ref"]
        package_ref = {**(package_ref or {}), "compiler": {"source_schema_profile": "functional-passport-v1.2"}}
    if design is not None:
        validate_scenario_contract(projected, design)
        contract = passport_generation.addressed_candidate_contract(contract, design)
    delivery = (passport_generation.build_event_material_delivery(projected, event_material_rules)
                if event_material_rules is not None and design is None and not battery else None)
    refs.update({
        "package": package_ref or {"compiler": {"source_schema_profile": "functional-passport-v1"}},
        "case": {"passport": projected["passport_source"], "case_version_checksum": actual},
        "m2": m2_ref, "as_contract": contract_ref,
        "runtime_rule": runtime_rule_ref,
        "profile": profile_ref,
    })
    if provider_contract is not None:
        refs["provider_contract"] = {key: provider_contract[key] for key in (
            "version", "checksum", "provider", "endpoint", "model", "thinking", "supported_response_formats",
        )}
    if project_role is not None:
        if project_role_prompt is None:
            raise ValueError("M5_EDUCATIONAL_ROLE_PROMPT_NOT_FROZEN")
        refs["project_role_prompt"] = {
            "path": str(project_role_prompt.relative_to(ROOT)),
            "sha256": checksum(project_role_prompt.read_bytes()),
        }
        refs["project_role"] = {key: project_role[key] for key in ("code", "version", "checksum", "snapshot_checksum")}
    if fit is not None:
        from Api.m5_battery_profile import FIELDS

        profile_view["user_context"].update({key: profile["user_context"][key] for key in FIELDS
                                              if key in profile["user_context"]})
    snapshot = {
        "schema_version": 2, "operation_id": operation_id, "synthetic": synthetic,
        "created_at": datetime.now(timezone.utc).isoformat(), "case": case, "case_version": projected,
        "as_contract": contract, "profile": profile_view, "refs": refs, **grounding,
        **({"project_role": {**project_role, "interactions": list(project_role["interactions"])}}
           if project_role is not None else {}),
        **({"scenario_contract": design} if design is not None else {}),
        **({"battery_scenario": battery_design} if battery_design is not None else {}),
        **({"battery_pilot": True} if battery_pilot else {}),
        **({"work_task": work_task, "work_task_profile_fit": fit} if work_task is not None else {}),
        **({"specialist_profile_fit": fit} if specialist_policy and fit and work_task is None else {}),
        **({"event_material_delivery": delivery} if delivery is not None else {}),
    }
    material_rules = _spec02_material_rules(snapshot)
    if material_rules and "facts" in material_rules:
        snapshot[m5_spec02_facts.SNAPSHOT_KEY] = deepcopy(spec02_fact_snapshot)
        snapshot["spec02_records"] = m5_spec02_facts.validated_records(
            material_rules, spec02_fact_snapshot,
            source=refs["spec02_material_rules"], case_version=projected["version"],
        )
        if "p00_record_refs" in material_rules:
            snapshot["spec02_p00"] = m5_spec02_facts.p00_sources(material_rules, profile_view, grounding["participant_grounding"])
    elif spec02_fact_snapshot is not None:
        raise ValueError("M5_SPEC02_FACT_SCOPE_INVALID")
    # Resolve all mandatory checks before entering the provider.
    try:
        if "tester_protocol" in refs:
            protocol = load_protocol(_frozen_file(snapshot, "tester_protocol"))
            if protocol["version"] in SERVER_BOUND_REVIEW_PACKAGES and (
                SERVER_BOUND_REVIEW_PACKAGES[protocol["version"]] != refs["protocol_package"]["version"]
            ):
                raise ValueError("M5_FUNCTIONAL_REVIEW_PROTOCOL_MISMATCH")
            if protocol.get("scope") in BATTERY_REVIEW_SCOPES:
                from Api.m5_battery_review import build_plan

                if not battery:
                    raise ValueError("M5_BATTERY_REVIEW_REQUIRES_DIAGNOSTIC_PASSPORT")
                snapshot["applicability_plan"] = build_plan(
                    snapshot, protocol, _frozen_file(snapshot, "case_content_contract"), m2,
                    material_rules=material_rules,
                )
                return snapshot
            content = None if battery else passport_generation.read_case_content_contract(
                _frozen_file(snapshot, "case_content_contract"), projected["case_id"],
            )
            snapshot["applicability_plan"] = build_applicability_plan(
                case, protocol, case_content_contract=content, scenario_qa=battery,
            )
            if content:
                indicator_ids = content["indicator_fields"].keys() | set(content["initial_material_refs_required"])
                if not indicator_ids <= {target["indicator_id"] for target in projected["indicator_targets"]}:
                    raise ValueError("M5_AS_CASE_CONTENT_INDICATOR_NOT_IN_PASSPORT")
                snapshot["case_content_contract"] = content
                snapshot["m2_indicator_descriptors"] = {key: m2[key]["descriptor"] for key in sorted(indicator_ids)}
        else:
            build_applicability_plan(case)
    except (KeyError, TypeError, ValueError) as exc:
        raise missing(projected["case_id"], projected["version"], "16–18,21–22→Tester") from exc
    return snapshot


def _frozen_file(snapshot: dict[str, Any], ref_name: str) -> Path:
    ref = snapshot["refs"][ref_name]
    path = ROOT / ref["path"]
    if not path.is_file():
        raise ValueError(f"CYCLE_DEPENDENCY_UNAVAILABLE:{ref_name}")
    if checksum(path.read_bytes()) != ref["sha256"]:
        raise ValueError(f"CYCLE_DEPENDENCY_CHECKSUM_MISMATCH:{ref_name}")
    return path


def _material_text(candidate: Any, material_id: str) -> str:
    materials = candidate.get("Материалы") if isinstance(candidate, dict) else None
    return next((row["Текст"] for row in materials if isinstance(row, dict) and row.get("MaterialID") == material_id
                 and isinstance(row.get("Текст"), str)), "") if isinstance(materials, list) else ""


def deterministic_checks(snapshot: dict[str, Any], candidate: Any) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    errors = []
    battery_review = snapshot.get("applicability_plan", {}).get("protocol", {}).get("scope") in BATTERY_REVIEW_SCOPES

    def check(code: str, passed: bool, actual: Any = None, *, path: str = "candidate_as", **diagnostic: Any) -> None:
        row = {"code": code, "result": "PASS" if passed else "FAIL", "actual": actual}
        if not passed and (diagnostic or battery_review):
            row.update(path=path, **diagnostic)
        checks.append(row)
        if not passed:
            errors.append({"error_class": "candidate_validation", "check": code, "path": path})
    check("json_object", isinstance(candidate, dict), **(
        {"actual": type(candidate).__name__, "expected": "object", "reason": "Подготовка принимает объект AS."}
        if battery_review else {}
    ))
    if not isinstance(candidate, dict):
        return {"status": "FAIL", "checks": checks, "errors": errors}
    if "as_contract" in snapshot:
        serialized = json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))
        check("response_size", len(serialized) <= snapshot["as_contract"]["maximum_output_characters"],
              len(serialized), **(
                  {"expected": {"maximum": snapshot["as_contract"]["maximum_output_characters"]},
                   "reason": "Размер AS должен укладываться в контракт генерации."}
                  if battery_review else {}
              ))
        forbidden = {"Evidence", "IA", "participant_score", "participant_level", "author_assessment_situation", "author_as_example"}
        def forbidden_keys(value):
            if isinstance(value, dict):
                return (set(value) & forbidden) | set().union(*(forbidden_keys(item) for item in value.values()))
            if isinstance(value, list):
                return set().union(*(forbidden_keys(item) for item in value))
            return set()
        violations = sorted(forbidden_keys(candidate))
        check("no_premature_assessment", not violations, violations, **(
            {"expected": [], "reason": "В AS отсутствуют поля оценки, Evidence и авторские AS."}
            if battery_review else {}
        ))
        if "battery_scenario" in snapshot:
            from Api.m5_battery_contract import validate_candidate

            missing_paths = validate_candidate(snapshot, candidate, check, detailed=battery_review)
            if "participant_grounding" in snapshot:
                participant_grounding.check_position_label(
                    candidate, snapshot["profile"], snapshot["participant_grounding"], snapshot["participant_grounding_rules"], check,
                )
            if (snapshot["refs"].get("spec02_material_rules") or {}).get("path") == M5_SPEC02_MATERIAL_RULES:
                calendar = premature_measurement(_material_text(candidate, "M03"))
                diagnostic = {}
                if calendar:
                    authored, record = calendar
                    diagnostic = {
                        "actual": {"document_date": authored, "period": record.period.text, "quote": record.quote},
                        "path": "candidate_as/Материалы/M03/Текст",
                        "reason": (f"M03 датирован «{authored}», а подтверждённый замер охватывает "
                                   f"«{record.period.text}». Период не истёк к дате документа."),
                        "expected": "Окончание подтверждённого замера не позже даты источника. "
                                    "Исправление даты, периода или статуса должно опираться на исходный источник.",
                    }
                check("spec02_measurement_after_document_date", calendar is None, **diagnostic)
            if records := snapshot.get("spec02_records"):
                findings = m5_spec02_facts.material_findings(candidate, records, p00=snapshot.get("spec02_p00"))
                for finding in findings:
                    check(finding["code"], False, finding["actual"],
                          path=f"candidate_as/Материалы/{finding['material_id']}/Текст",
                          expected=finding["expected"], reason=finding["reason"],
                          record_ref=finding.get("record_ref"))
                if not findings:
                    check("spec02_fact_records", True)
        else:
            missing_paths = passport_generation.validate_candidate(snapshot, candidate, check)
        return {"status": "FAIL" if errors else "PASS", "checks": checks, "errors": errors,
                **({"missing_required_paths": missing_paths} if missing_paths else {})}
    expected = snapshot["author_as_example"]
    package_ref = (snapshot.get("refs") or {}).get("package") or {}
    compiler = package_ref.get("compiler") or {}
    required = set(expected)
    if compiler.get("source_schema_profile") == "functional-personalization-indicator-v2":
        required.add(INDICATOR_LAYER_FIELD)
    check("top_level_contract", required <= set(candidate), sorted(required - set(candidate)))
    check("case_identity", candidate.get("CaseID") == expected.get("CaseID") and candidate.get("CaseVersion") == expected.get("CaseVersion"))
    check("base_role", candidate.get("BaseRole") == expected.get("BaseRole"), candidate.get("BaseRole"))
    check("indicator_targets", candidate.get("IndicatorIDs") == expected.get("IndicatorIDs"), candidate.get("IndicatorIDs"))
    check("m2_versions", candidate.get("Версии M2") == expected.get("Версии M2"))
    def indexed(values: Any, field: str) -> tuple[dict[str, dict[str, Any]], list[Any]]:
        if not isinstance(values, list):
            return {}, ["NOT_A_LIST"]
        invalid = [index for index, item in enumerate(values)
                   if not isinstance(item, dict) or not isinstance(item.get(field), str)
                   or not item.get(field).strip()]
        ids = [item[field] for item in values if isinstance(item, dict)
               and isinstance(item.get(field), str) and item.get(field).strip()]
        duplicates = sorted({value for value in ids if ids.count(value) > 1})
        return ({item[field]: item for item in values if isinstance(item, dict)
                 and isinstance(item.get(field), str) and item.get(field).strip()},
                [{"invalid_indexes": invalid}, {"duplicate_ids": duplicates}]
                if invalid or duplicates else [])
    if compiler.get("source_schema_profile") == "functional-personalization-indicator-v1":
        expected_targets = expected.get("IndicatorObservability")
        candidate_targets = candidate.get("IndicatorObservability")
        expected_by_id, expected_shape_errors = indexed(expected_targets, "IndicatorID")
        candidate_by_id, candidate_shape_errors = indexed(candidate_targets, "IndicatorID")
        check("indicator_content_target_set", bool(expected_by_id)
              and not expected_shape_errors and not candidate_shape_errors
              and len(candidate_targets) == len(expected_targets)
              and set(candidate_by_id) == set(expected_by_id),
              candidate_shape_errors or sorted(candidate_by_id))
        differences = []
        if set(candidate_by_id) == set(expected_by_id):
            for indicator_id, source_target in expected_by_id.items():
                candidate_target = candidate_by_id[indicator_id]
                for field in AUTHOR_INDICATOR_FIELDS:
                    if candidate_target.get(field) != source_target.get(field):
                        differences.append({"indicator_id": indicator_id, "field": field})
        check("indicator_author_content_preserved", not differences, differences)
    if compiler.get("source_schema_profile") == "functional-personalization-indicator-v2":
        expected_targets = expected.get("IndicatorObservability")
        candidate_targets = candidate.get("IndicatorObservability")
        expected_by_id, expected_shape_errors = indexed(expected_targets, "IndicatorID")
        candidate_by_id, candidate_shape_errors = indexed(candidate_targets, "IndicatorID")
        check("indicator_content_target_set", bool(expected_by_id)
              and not expected_shape_errors and not candidate_shape_errors
              and len(candidate_targets) == len(expected_targets)
              and set(candidate_by_id) == set(expected_by_id),
              candidate_shape_errors or sorted(candidate_by_id))
        differences = []
        if set(candidate_by_id) == set(expected_by_id):
            for indicator_id, source_target in expected_by_id.items():
                candidate_target = candidate_by_id[indicator_id]
                for field in AUTHOR_INDICATOR_FIELDS:
                    if candidate_target.get(field) != source_target.get(field):
                        differences.append({"indicator_id": indicator_id, "field": field})
        check("indicator_author_content_preserved", not differences, differences)
        layers = candidate.get(INDICATOR_LAYER_FIELD)
        author_layer = layers.get("author") if isinstance(layers, dict) else None
        adapted_layer = layers.get("adapted") if isinstance(layers, dict) else None
        check("indicator_layer_contract", isinstance(layers, dict)
              and layers.get("contract_version") == INDICATOR_LAYER_CONTRACT_VERSION)
        author_targets = author_layer.get("targets") if isinstance(author_layer, dict) else None
        check("indicator_author_layer_checksum", isinstance(author_layer, dict)
              and author_layer.get("version") == "functional-indicator-author/1.0.0"
              and author_layer.get("source_ref") == snapshot["refs"]["author_as_example"]
              and author_targets == expected_targets
              and author_layer.get("checksum") == checksum(expected_targets))
        adapted_targets = adapted_layer.get("targets") if isinstance(adapted_layer, dict) else None
        adapted_by_id, adapted_shape_errors = indexed(adapted_targets, "IndicatorID")
        check("indicator_adapted_target_set", bool(expected_by_id)
              and not adapted_shape_errors and len(adapted_targets) == len(expected_targets)
              and set(adapted_by_id) == set(expected_by_id),
              adapted_shape_errors or sorted(adapted_by_id))
        materials_by_id, material_shape_errors = indexed(candidate.get("Материалы"), "MaterialID")
        events_by_id, event_shape_errors = indexed(candidate.get("События"), "EventID")
        characters_by_id, character_shape_errors = indexed(candidate.get("Активные персонажи"), "CharacterID")
        check("indicator_reference_namespaces_unambiguous",
              not material_shape_errors and not event_shape_errors and not character_shape_errors,
              {"materials": material_shape_errors, "events": event_shape_errors,
               "characters": character_shape_errors})
        material_ids = set(materials_by_id)
        event_ids = set(events_by_id)
        character_ids = set(characters_by_id)
        authority_ids = {f"character:{character_id}" for character_id in characters_by_id}
        authority_ids.add("participant")
        adapted_failures = []
        for indicator_id, target in adapted_by_id.items():
            if indicator_id not in expected_by_id:
                continue  # The target-set check owns this error, not mapping lookup.
            missing = [field for field in ADAPTED_TARGET_FIELDS if field not in target]
            mapping = target.get("author_mapping")
            expected_pointer = f"/IndicatorObservability/{list(expected_by_id).index(indicator_id)}"
            ref_type_errors = {}
            for field in ("material_refs", "event_refs", "character_refs", "authority_refs"):
                values = target.get(field)
                if (not isinstance(values, list) or any(not isinstance(value, str) or not value.strip()
                                                        for value in values)
                        or (isinstance(values, list) and len(values) != len(set(values)))):
                    ref_type_errors[field] = values
            def refs(field: str) -> set[str]:
                values = target.get(field)
                return set(values) if isinstance(values, list) and all(
                    isinstance(value, str) for value in values
                ) else set()
            invalid = {
                "missing_fields": missing,
                "empty_condition": not str(target.get("Конкретное условие") or "").strip(),
                "material_refs": sorted(refs("material_refs") - material_ids),
                "event_refs": sorted(refs("event_refs") - event_ids),
                "character_refs": sorted(refs("character_refs") - character_ids),
                "authority_refs": sorted(refs("authority_refs") - authority_ids),
                "reference_types": ref_type_errors,
                "author_mapping": mapping != {
                    "source_pointer": expected_pointer,
                    "source_checksum": checksum(expected_by_id[indicator_id]),
                },
            }
            if (missing or invalid["empty_condition"] or invalid["material_refs"]
                    or invalid["event_refs"] or invalid["character_refs"]
                    or invalid["authority_refs"] or invalid["reference_types"]
                    or invalid["author_mapping"]):
                adapted_failures.append({"indicator_id": indicator_id, **invalid})
        check("indicator_adaptation_references", not adapted_failures, adapted_failures)
        for failure in adapted_failures:
            for field in ("material_refs", "event_refs", "character_refs", "authority_refs", "author_mapping"):
                if failure.get(field) or field in failure["reference_types"]:
                    errors.append({"error_class": "candidate_validation", "check": "indicator_adaptation_references",
                                   "path": f"candidate_as/{INDICATOR_LAYER_FIELD}/adapted/targets/{failure['indicator_id']}/{field}"})
        check("indicator_adapted_layer_checksum", isinstance(adapted_layer, dict)
              and adapted_layer.get("version") == "functional-indicator-adaptation/1.0.0"
              and adapted_layer.get("checksum") == checksum(adapted_targets))
    # Only validated namespaces may feed dependent reference checks, including
    # legacy compiler profiles. Empty lists remain valid when the passport allows.
    namespaces = {}
    for field, id_field in (("Активные персонажи", "CharacterID"),
                            ("Материалы", "MaterialID"), ("События", "EventID")):
        namespace, shape_errors = indexed(candidate.get(field), id_field)
        namespaces[field] = namespace
        check("namespace_shape:" + id_field, not shape_errors, shape_errors,
              path="candidate_as/" + field)
    characters = candidate.get("Активные персонажи")
    check("character_count", isinstance(characters, list) and len(characters) == len(expected.get("Активные персонажи", [])))
    material_ids = set(namespaces["Материалы"])
    starts = candidate.get("Стартовые MaterialIDs")
    check("start_material_refs", isinstance(starts, list)
          and all(isinstance(value, str) and value.strip() for value in starts)
          and set(starts) <= material_ids, starts, path="candidate_as/Стартовые MaterialIDs")
    events = candidate.get("События")
    check("events_present", isinstance(events, list) and len(events) == len(expected.get("События", [])))
    forbidden = {"Evidence", "IA", "participant_score", "participant_level"}
    def keys(value: Any) -> set[str]:
        if isinstance(value, dict): return set(value) | set().union(*(keys(x) for x in value.values()), set())
        if isinstance(value, list): return set().union(*(keys(x) for x in value), set())
        return set()
    check("no_premature_assessment", not (keys(candidate) & forbidden), sorted(keys(candidate) & forbidden))
    return {"status": "PASS" if all(x["result"] == "PASS" for x in checks) else "FAIL",
            "checks": checks, "errors": errors}


def bind_indicator_target_layers(snapshot: dict[str, Any], candidate: Any) -> Any:
    """Freeze the author layer and retain the provider projection as a distinct layer."""
    package_ref = (snapshot.get("refs") or {}).get("package") or {}
    compiler = package_ref.get("compiler") or {}
    if (compiler.get("source_schema_profile") != "functional-personalization-indicator-v2"
            or not isinstance(candidate, dict)):
        return candidate
    source_targets = snapshot["author_as_example"].get("IndicatorObservability")
    candidate_targets = candidate.get("IndicatorObservability")
    if not isinstance(source_targets, list) or not isinstance(candidate_targets, list):
        return candidate
    bound = deepcopy(candidate)
    adapted_targets = deepcopy(candidate_targets)
    source_indexes = {item.get("IndicatorID"): index for index, item in enumerate(source_targets)
                      if isinstance(item, dict)}
    for target in adapted_targets:
        if not isinstance(target, dict):
            continue
        indicator_id = target.get("IndicatorID")
        source_index = source_indexes.get(indicator_id) if isinstance(indicator_id, str) else None
        mapping = target.get("author_mapping")
        expected_pointer = (f"/IndicatorObservability/{source_index}"
                            if source_index is not None else None)
        if source_index is not None and isinstance(mapping, dict) and mapping.get("source_pointer") == expected_pointer:
            mapping["source_checksum"] = checksum(source_targets[source_index])
    bound["IndicatorObservability"] = deepcopy(source_targets)
    bound[INDICATOR_LAYER_FIELD] = {
        "contract_version": INDICATOR_LAYER_CONTRACT_VERSION,
        "author": {
            "version": "functional-indicator-author/1.0.0",
            "source_ref": deepcopy(snapshot["refs"]["author_as_example"]),
            "checksum": checksum(source_targets),
            "targets": deepcopy(source_targets),
        },
        "adapted": {
            "version": "functional-indicator-adaptation/1.0.0",
            "checksum": checksum(adapted_targets),
            "targets": adapted_targets,
        },
    }
    return bound


# Compatibility alias for callers/tests created for package 0.3.
bind_frozen_author_indicator_content = bind_indicator_target_layers


def concrete_adapted_candidate(candidate: Any) -> Any:
    """Return the concrete AS view while keeping the frozen author layer separate."""
    if not isinstance(candidate, dict):
        return candidate
    concrete = deepcopy(candidate)
    layers = candidate.get(INDICATOR_LAYER_FIELD)
    adapted = layers.get("adapted") if isinstance(layers, dict) else None
    targets = adapted.get("targets") if isinstance(adapted, dict) else None
    if isinstance(targets, list):
        concrete["IndicatorObservability"] = deepcopy(targets)
        concrete.pop(INDICATOR_LAYER_FIELD, None)
    return concrete


def _trace(response: Any, *, operation_id: str, kind: str, input_checksum: str) -> dict[str, Any]:
    return {"operation_id": operation_id, "kind": kind, "input_checksum": input_checksum,
            "sent": response.sent if response is not None else {},
            "provider": response.provider if response is not None else {}}


def _review_batches(checks: list[dict], batch_size: int):
    source_review = [row for row in checks if row.get("i02_basis_version") in (3, 4, 5, 6, 7, 8, 9)]
    others = [row for row in checks if row not in source_review]
    yield from (others[offset:offset + batch_size] for offset in range(0, len(others), batch_size))
    if source_review:
        yield source_review


def _review_message(payload: dict, batch_checks: list[dict], *, passport: bool) -> dict[str, str]:
    if payload.get("protocol", {}).get("version") in EXPLICIT_REVIEW_BATCH_PROTOCOLS:
        required_output = deepcopy(payload["required_output"])
        required_output["checks"][0]["check_id"] = "Copy each id from review_dispatch.check_ids exactly once"
        dispatch = {**payload["review_dispatch"], "check_ids": [item["check_id"] for item in batch_checks]}
        payload = {**payload, "required_output": required_output, "review_dispatch": dispatch}
    basis_version = batch_checks[0].get("i02_basis_version")
    if basis_version == 9:
        fields = ("candidate_as", "profile", "participant_grounding", "spec02_records", "spec02_p00", "protocol",
                  "review_dispatch", "applicability_plan", "protected_checks")
        payload = {key: payload[key] for key in fields if key in payload}
        payload["required_output"] = {"checks": [{
            "check_id": batch_checks[0]["check_id"], "status": "PASS|FAIL", "reason": "Одно короткое обоснование.",
            "evidence_paths": ["/candidate_as/Материалы/1/Текст", "/candidate_as/Материалы/2/Текст",
                               "/candidate_as/Материалы/4/Текст", "/candidate_as/Материалы/6/Текст"],
            "adversarial_review": {"candidate_conflicts": [], "resolution": "Одна фраза после сверки записей."},
            "findings": [],
            "i02_basis": {key: "точный ref из spec02_records" for key in m5_spec02_facts.PROOF_REFS},
        }]}
        payload["response_rules"] = (
            "Верни полный JSON с одной строкой. Для PASS верни i02_basis с четырьмя ref из spec02_records. "
            "Локализуй дефект содержания через FAIL и blocking finding в нужном материале. "
            "При FAIL опусти i02_basis."
        )
    elif basis_version in (3, 4, 5, 6, 7, 8):
        fields = ("candidate_as", "profile", "participant_grounding", "protocol", "review_dispatch",
                  "applicability_plan", "protected_checks")
        sample_source = {"material_id": "M03", "quote": "дословно", "value": "89",
                         "status": "дословно", "period": "дословно", "basis": "дословно"}
        if basis_version in (4, 5, 6, 7, 8):
            sample_source.update(
                quote="Дословная запись числа, периода и базы из своего документа.",
                status_quote="Статус: подтверждённый замер по журналу заявок.",
                status="подтверждённый замер по журналу заявок",
            )
            sample_b = {**sample_source, "material_id": "M04", "value": "85",
                        "status_quote": "Статус: заявленный план, фактическое значение неизвестно.",
                        "status": "заявленный план, фактическое значение неизвестно"}
        else:
            sample_b = {**sample_source, "material_id": "M04", "value": "85"}
        if basis_version in (5, 6, 7, 8):
            for source in (sample_source, sample_b):
                source.update(
                    quote="Дословная запись показателя, числа и базы из своего документа.",
                    period="Дословный период из этой записи или заголовка её таблицы.",
                )
        if basis_version in (6, 7, 8):
            for source in (sample_source, sample_b):
                source["basis"] = "Для доли поясни базу своими словами. Для иной единицы скопируй базу из quote."
        row = {
            "check_id": batch_checks[0]["check_id"], "status": "PASS|FAIL", "reason": "Одно короткое обоснование.",
            "evidence_paths": ["/candidate_as/Материалы/1/Текст", "/candidate_as/Материалы/3/Текст",
                               "/candidate_as/Материалы/4/Текст", "/candidate_as/Материалы/6/Текст"],
            "adversarial_review": {"candidate_conflicts": [], "resolution": "Одна фраза после сверки цитат."},
            "findings": [],
            "i02_basis": {"requirement": "цитата M01", "metric": "название показателя", "unit": "%",
                          "a": sample_source, "b": sample_b,
                          "m06_quote": "цитата M06"},
        }
        payload = {key: payload[key] for key in fields if key in payload}
        payload["required_output"] = {"checks": [row]}
        payload["response_rules"] = (
            "Верни полный JSON с одной строкой checks. В PASS i02_basis стоит рядом с reason и adversarial_review. "
            "Используй реальные пути и цитаты, числа в образце только показывают форму. При FAIL опусти i02_basis "
            "и приложи blocking finding с code, severity, reason, paths и requirement_ref."
        )
        if basis_version in (4, 5, 6, 7, 8):
            payload["response_rules"] += (
                " Для каждой стороны скопируй значение и статус из её источника: quote и status_quote. "
                "Само поле status дословно находится в status_quote."
            )
        if basis_version in (5, 6, 7, 8):
            payload["response_rules"] += (
                " period можно скопировать отдельно из записи этой величины или из заголовка её таблицы. "
                "Для каждой стороны сверь, что период относится к тому же показателю и числу."
            )
        if basis_version in (6, 7, 8):
            payload["response_rules"] += (
                " Для доли укажи дословную запись с числителем и знаменателем, если формула в самой записи. "
                "Если формула в заголовке её таблицы, сверяй её там. basis для доли — пояснение к источнику."
            )
        if basis_version == 8:
            payload["response_rules"] += (
                " Сверь весь M06. Цитируй только одну действующую пару A и B, сохрани обе подписи и статусы. "
                "Историческая справка допустима отдельно. Если другая фраза M06 выдаёт прежнее значение за довод "
                "или сравнивает разные периоды, верни предметный FAIL вместо выбора удобной цитаты."
            )
    elif any(item.get("i02_basis_required") for item in batch_checks):
        required_output = deepcopy(payload["required_output"])
        source_fields = {
            "quote": "Дословно скопируй запись с числом, статусом, периодом и критерием.",
            "value": "Число строкой, без единицы.",
            "status": "Дословная фраза статуса из quote.",
        }
        required_output["checks"][0]["i02_basis"] = {
            "requirement": "Дословная строка из M01 с названием, порогом и единицей.",
            "metric": "Общее дословное название показателя.",
            "unit": "Общая дословная единица после числа.",
            "period": "Общий дословный датированный период из обеих цитат.",
            "criterion": "Дословное определение из M01 и обеих цитат.",
            "a": {"material_id": "M02 или M03", **source_fields},
            "b": {"material_id": "M04", **source_fields},
            "m06_quote": "Дословная фраза M06 с названием и обеими величинами.",
        }
        required_output["i02_basis_placement"] = (
            "Только для PASS по I02. Верни i02_basis в той же строке checks, рядом с status и reason, "
            "вне adversarial_review. Не добавляй это поле в другие строки."
        )
        payload = {**payload, "required_output": required_output}
    p00_sources = payload.get("spec02_p00")
    if p00_sources is not None and any(row["check_id"] == m5_spec02_facts.P00_CHECK for row in batch_checks):
        basis_output = {
            "placement": "Только в строке common.professional_consistency при PASS, рядом с reason.",
            "context_quote": "Весь профессиональный абзац P00 дословно.",
            "profile_evidence": [{
                "profile_ref": "Ключ источника из spec02_p00.profile_sources.",
                "profile_quote": "Дословная выдержка этого источника M4.",
            }],
        }
        options = m5_spec02_facts.review_profile_evidence(p00_sources, batch_checks)
        if options is not None:
            payload = {**payload, "p00_profile_evidence_options": options}
            basis_output["profile_evidence_rule"] = m5_spec02_facts.review_rule(batch_checks, "p00_profile_evidence")
            basis_output["profile_evidence"] = [{
                "profile_ref": "Дословный profile_ref выбранной пары из p00_profile_evidence_options.",
                "profile_quote": "Дословный profile_quote этой же пары.",
            }]
        payload["required_output"] = {**payload["required_output"], "p00_basis": basis_output}
    p00_paragraphs = m5_spec02_facts.review_paragraphs(
        payload.get("candidate_as"), payload.get("spec02_records"), p00_sources, batch_checks,
    )
    if p00_paragraphs is not None:
        payload = {**payload, "p00_paragraph_sources": p00_paragraphs}
    if passport:
        payload = passport_generation.compact_review_payload(payload, batch_checks)
    return {"role": "user", "content": json.dumps(
        payload, ensure_ascii=False, separators=(",", ":") if passport else None,
    )}


def _message_fingerprint(messages: list[dict[str, str]]) -> tuple[str, int]:
    encoded = canonical(messages)
    return checksum(encoded), len(encoded)


REVIEW_JSON_INVALID = "PROVIDER_JSON_INVALID_RETRY_EXHAUSTED"


def _review_error(checks: list[dict], code: str, candidate_checksum: str | None = None) -> dict:
    reasons = {
        review_policy.REVIEW_CALL_UNAVAILABLE: "Рецензент не вернул ответ.",
        REVIEW_JSON_INVALID: "Исчерпан технический повтор JSON-ответа проверки.",
    }
    return {"candidate_checksum": candidate_checksum, "checks": [{
        "check_id": item["check_id"], "status": "TECHNICAL_ERROR",
        "reason": reasons[code], "protocol_error_code": code,
    } for item in checks]}


def _strict_json_call(gateway: Any, messages: list[dict[str, str]], *, operation_id: str,
                      max_tokens: int, temperature: float,
                      retry_instruction: str, review_checks: list[dict[str, Any]] | None = None,
                      candidate_checksum: str | None = None,
                      calls: list[dict[str, Any]] | None = None,
                      initial_fingerprint: tuple[str, int] | None = None,
                      record_response: bool = False, allow_invalid_repair: bool = False,
                      review_context: dict[str, Any] | None = None,
                      budget: dict[str, Any] | None = None, clarification: bool = False,
                      capture_role: str | None = None, previous_attempt_id: int | None = None,
                      candidate_response: _CandidateResponse | None = None) -> tuple[Any, Any, list[dict[str, Any]]]:
    """Share the remaining application attempt across JSON, candidate response and review corrections."""
    from Api import cycle_review_capture

    failures: list[dict[str, Any]] = []
    current = list(messages)
    original_response = None
    if budget is None:
        budget = _operation_budget(gateway, operation_id)
    suffix = review_clarification.CLARIFICATION_SUFFIX if clarification else ":json-retry"
    for attempt in ((2,) if clarification else (1, 2)):
        routing_key = operation_id if attempt == 1 else operation_id + suffix
        fingerprint = (initial_fingerprint if attempt == 1 and initial_fingerprint is not None
                       else _message_fingerprint(current))
        input_checksum, messages_size = fingerprint
        # The trusted synchronous gateway returns the trace of the request it actually sent.
        # Bind the receipt before yielding to the gateway, independently of model output.
        dispatch = ({
            **review_context, "request_sha256": input_checksum, "request_id": routing_key, "attempt": attempt,
        } if review_context is not None else None)
        started_at = perf_counter()
        try:
            role = capture_role or ("repair" if allow_invalid_repair else "generator")
            response = cycle_review_capture.invoke(
                gateway, current, role=role, trace=True,
                capture_refs={"candidate_checksum": candidate_checksum or (review_context or {}).get("candidate_sha256"),
                              "call_attempt": attempt,
                              "retry_of_attempt_id": previous_attempt_id,
                              "review_dispatch": dispatch},
                temperature=temperature, timeout_seconds=300, max_tokens=max_tokens,
                routing_key=routing_key,
                response_format={"type": "json_object"}, **budget,
            )
        except (LlmGatewayError, TimeoutError, ConnectionError, ValueError) as exc:
            budget_error = isinstance(exc, ValueError) and str(exc) in {
                "OPERATION_DEADLINE_EXCEEDED", "OPERATION_ATTEMPT_LIMIT",
            }
            if candidate_response is not None and attempt == 2 and (budget_error or not isinstance(exc, ValueError)):
                reason = str(exc) if budget_error else review_policy.REVIEW_CALL_UNAVAILABLE
                receipt = _candidate_failure(m5_specialist_supplements.SupplementReceiptError(
                    failures[-1]["path"], reason), attempt, cycle_review_capture.last_attempt_id())
                failures.append(receipt)
                if not allow_invalid_repair:
                    raise m5_specialist_supplements.SupplementReceiptError(receipt["path"], reason) from exc
            if (clarification or (review_checks is None and not allow_invalid_repair)
                    or (isinstance(exc, ValueError) and not budget_error)):
                raise
            if calls is not None:
                partial_response = getattr(exc, "response_content", None)
                sent = getattr(exc, "sent", {})
                binding = {}
                if dispatch is not None and "messages" in sent:
                    actual_messages = sent["messages"]
                    binding["review_binding_matches"] = (isinstance(actual_messages, list)
                                                         and _message_fingerprint(actual_messages) == fingerprint)
                calls.append({
                    "attempt": attempt, "input_checksum": input_checksum, "request_id": routing_key,
                    **({"request_messages": current} if candidate_response is None else {}),
                    "elapsed_ms": round((perf_counter() - started_at) * 1000, 3),
                    "call_error": review_policy.REVIEW_CALL_UNAVAILABLE,
                    "error_category": str(exc) if isinstance(exc, ValueError) else type(exc).__name__,
                    **({"partial_response_content": partial_response}
                       if partial_response is not None and candidate_response is None else {}),
                    **({"review_dispatch": dispatch} if dispatch is not None else {}),
                    **binding,
                    "provider": {key: value for key, value in getattr(exc, "provider", {}).items()
                                 if key in {"finish_reason", "transport_attempts", "queue_wait_ms"}},
                })
            raw = (_review_error(review_checks, review_policy.REVIEW_CALL_UNAVAILABLE, candidate_checksum)
                   if review_checks is not None else None)
            return raw, None, failures
        previous_attempt_id = cycle_review_capture.last_attempt_id()
        binding_matches = True
        if dispatch is not None:
            sent_messages = response.sent.get("messages")
            binding_matches = isinstance(sent_messages, list) and _message_fingerprint(sent_messages) == fingerprint
        if calls is not None:
            elapsed_ms = (perf_counter() - started_at) * 1000
            calls.append({
                "attempt": attempt, "input_checksum": input_checksum, "message_count": len(current),
                "messages_utf8_bytes": messages_size, "elapsed_ms": round(elapsed_ms, 3),
                **({"response_content": response.content} if record_response else {}),
                **({"review_dispatch": dispatch, "review_binding_matches": binding_matches,
                    "response_sha256": checksum(response.content.encode("utf-8"))} if dispatch is not None else {}),
                "model": response.sent.get("model"), "parameters": response.sent.get("parameters"),
                "provider": {key: response.provider.get(key) for key in (
                    "model", "revision", "finish_reason", "usage", "queue_wait_ms", "transport_attempts",
                )},
            })
        if not binding_matches:
            cycle_review_capture.record_processing({"code": "REVIEW_DISPATCH_MISMATCH"},
                                                   attempt_id=previous_attempt_id)
            return {"checks": [{
                "check_id": item["check_id"], "status": "TECHNICAL_ERROR",
                "reason": "Отправка рецензенту не подтверждена трассой шлюза.",
                "protocol_error_code": "REVIEW_DISPATCH_MISMATCH",
            } for item in review_checks]}, response, failures
        if candidate_response is not None:
            raw = None
            try:
                raw = _strict_candidate_json(response.content)
                assembled = candidate_response.validate(raw, original_response)
            except json.JSONDecodeError as exc:
                raw = _recover_candidate_json(response.content)
                failure = m5_specialist_supplements.SupplementReceiptError("", "PROVIDER_JSON_INVALID")
                failures.append(_candidate_failure(failure, attempt, previous_attempt_id, position=exc.pos))
            except m5_specialist_supplements.SupplementReceiptError as exc:
                failure = exc
                if isinstance(exc, _CandidateJSONError):
                    raw = exc.recoverable
                failures.append(_candidate_failure(failure, attempt, previous_attempt_id))
            else:
                return assembled, response, failures
            if attempt == 2:
                if allow_invalid_repair:
                    return None, response, failures
                raise failure
            original_response = raw
            current = candidate_response.correction(messages, raw, failures[-1])
            continue
        try:
            return json.loads(response.content), response, failures
        except json.JSONDecodeError as exc:
            cycle_review_capture.record_processing({"code": "PROVIDER_JSON_INVALID", "position": exc.pos},
                                                   attempt_id=previous_attempt_id)
            failures.append({"attempt": attempt, "code": "PROVIDER_JSON_INVALID",
                             "position": exc.pos, "response_characters": len(response.content),
                             "finish_reason": response.provider.get("finish_reason")})
            if attempt == 2:
                if review_checks is not None:
                    return _review_error(review_checks, REVIEW_JSON_INVALID, candidate_checksum), response, failures
                if allow_invalid_repair:
                    return None, response, failures
                raise ValueError("M5_FUNCTIONAL_PROVIDER_JSON_INVALID") from exc
            current = [*messages, {"role": "system", "content": retry_instruction}]
    raise AssertionError("unreachable")


class _CandidateJSONError(m5_specialist_supplements.SupplementReceiptError):
    def __init__(self, reason, recoverable):
        super().__init__("", reason)
        self.recoverable = recoverable


def _strict_candidate_json(content: str):
    had_duplicate = False
    had_invalid_constant = False

    def unique_keys(pairs):
        nonlocal had_duplicate
        value = {}
        for key, item in pairs:
            if key not in value:
                value[key] = item
                continue
            had_duplicate = True
            previous = value[key]
            if key == "supplements":
                # Preserve recoverable rows from each occurrence without treating a later empty array
                # as permission to discard earlier evidence.
                earlier = m5_specialist_supplements.recover_supplement_rows(previous)
                later = m5_specialist_supplements.recover_supplement_rows(item)
                value[key] = (m5_specialist_supplements.combine_recoverable_rows(earlier, later)
                              if earlier is not None and later is not None else [previous, item])
            elif checksum(previous) != checksum(item):
                # Competing passport wrappers must remain distinguishable during correction.
                structural = isinstance(previous, (dict, list)) or isinstance(item, (dict, list))
                value[key] = [previous, item] if structural else None
        return value

    def invalid_constant(_value):
        nonlocal had_invalid_constant
        had_invalid_constant = True
        return None

    raw = json.loads(content, object_pairs_hook=unique_keys, parse_constant=invalid_constant)
    if had_duplicate:
        raise _CandidateJSONError("DUPLICATE_JSON_KEY", raw)
    if had_invalid_constant:
        raise _CandidateJSONError("INVALID_JSON_CONSTANT", raw)
    return raw


_JSON_TRAILING_COMMA = re.compile(
    r'"(?:[^"\\]|\\.)*"(?P<string_tail>[ \t\r\n]*,(?=[ \t\r\n]*[}\]]))?'
    r'|(?P<value_tail>[}\]0-9el])[ \t\r\n]*,(?=[ \t\r\n]*[}\]])',
)


def _recover_candidate_json(content):
    """Recover correction anchors from a complete JSON document with a technical defect."""
    opening, newline, body = content.strip().partition("\n")
    payload, closing_newline, closing = body.rpartition("\n")
    fenced = (newline and closing_newline and opening.strip().casefold() in {"```", "```json"}
              and closing.strip() == "```")
    if not fenced:
        payload = content
    # Match strings as tokens, so a comma inside quoted content stays byte-for-byte unchanged.
    cleaned = _JSON_TRAILING_COMMA.sub(
        lambda match: match[0][:-1] if match["string_tail"] or match["value_tail"] else match[0], payload,
    )
    if not fenced and cleaned == content:
        return None
    try:
        return _strict_candidate_json(cleaned)
    except _CandidateJSONError as error:
        return error.recoverable
    except json.JSONDecodeError:
        return None


def _candidate_failure(error, attempt, attempt_id, **details):
    from Api import cycle_review_capture

    receipt = {"attempt": attempt, "code": m5_specialist_supplements.ERROR,
               "reason": error.reason, "path": error.path, **details}
    cycle_review_capture.record_processing({"kind": "candidate_response", "status": "rejected", **receipt},
                                           attempt_id=attempt_id)
    return receipt


def _operation_budget(gateway: Any, operation_id: str) -> dict:
    return ({"operation_budget": gateway.operation_budget(operation_id)}
            if hasattr(gateway, "operation_budget") else {})


def _bound_batch_checks(raw: Any, batch_checks: list[dict[str, Any]],
                        expected_candidate_checksum: str | None = None, *, reviewer: str = "Tester") -> list[dict[str, Any]]:
    """Only check IDs requested in this batch may satisfy it."""
    ids = {item["check_id"] for item in batch_checks}
    if expected_candidate_checksum is not None:
        actual = raw.get("candidate_checksum") if isinstance(raw, dict) else None
        if actual != expected_candidate_checksum:
            reason = (f"Ответ {reviewer} не содержит привязки к кандидату."
                      if actual is None else f"Ответ {reviewer} относится к другому кандидату.")
            return [{"check_id": check_id, "status": "TECHNICAL_ERROR", "reason": reason,
                     "protocol_error_code": ("CANDIDATE_CHECKSUM_REQUIRED" if actual is None
                                             else "CANDIDATE_CHECKSUM_MISMATCH")}
                    for check_id in (item["check_id"] for item in batch_checks)]
    checks = raw.get("checks") if isinstance(raw, dict) else None
    return [item for item in checks if isinstance(item, dict)
            and isinstance(item.get("check_id"), str) and item["check_id"] in ids] \
        if isinstance(checks, list) else []


def _review_batch(gateway: Any, messages: list[dict], *, plan: dict, review_basis: dict,
                  snapshot: dict, reviewer: str, batch_no: int, context: dict | None,
                  review_ref: dict, candidate_checksum: str | None, echo_checksum: bool,
                  instruction: str | None, grounding_review: str | None) -> tuple[list[dict], dict]:
    definitions = plan["required_checks"]
    fingerprint = _message_fingerprint(messages)
    operation_id = f"{snapshot['operation_id']}:{reviewer}:{batch_no:02d}:{fingerprint[0][:12]}"
    budget = _operation_budget(gateway, operation_id)
    retry_instruction = _frozen_file(snapshot, "protocol_json_retry").read_text(encoding="utf-8")
    calls = []
    raw, response, parse_failures = _strict_json_call(
        gateway, messages, operation_id=operation_id, max_tokens=16384, temperature=0,
        retry_instruction=retry_instruction, review_checks=definitions, candidate_checksum=candidate_checksum,
        calls=calls, initial_fingerprint=fingerprint, record_response=True,
        review_context=context, budget=budget, capture_role=reviewer,
    )
    from Api import cycle_review_capture

    initial_attempt_id = cycle_review_capture.last_attempt_id()
    checks = _bound_batch_checks(
        raw, definitions, candidate_checksum if echo_checksum else None, reviewer=reviewer.capitalize(),
    )
    cycle_review_capture.record_processing({"kind": "independent_review", "checks": checks},
                                           attempt_id=initial_attempt_id)
    if initial_attempt_id is not None:
        normalized = normalize_results(plan, checks, reviewer=reviewer, **review_basis)
        cycle_review_capture.record_processing({"kind": "normalized_review", "checks": normalized},
                                               attempt_id=initial_attempt_id)
    batch = {
        **_trace(response, operation_id=operation_id, input_checksum=fingerprint[0],
                 kind="independent_tester_v2_batch" if reviewer == "tester" else "independent_tester_v2_challenger_batch"),
        "batch_no": batch_no, "required_check_ids": [item["check_id"] for item in definitions],
        "parse_failures": parse_failures, "calls": calls,
        **({**review_ref, "reviewer": reviewer} if review_ref else {}),
    }
    if instruction is None or len(calls) != 1 or calls[0].get("review_binding_matches") is not True:
        return checks, batch
    scoped_messages, scope = review_clarification.clarification_messages(
        plan, checks, call=calls[0], initial_messages=messages, review_basis=review_basis, instruction=instruction,
        grounding_review=grounding_review,
    )
    if not scope:
        return checks, batch
    scoped_context = {**context, "check_ids": [item["check_id"] for item in scope]}
    started = perf_counter()
    try:
        corrected, correction_response, failures = _strict_json_call(
            gateway, scoped_messages, operation_id=operation_id, max_tokens=16384, temperature=0,
            retry_instruction=retry_instruction, review_checks=scope, calls=calls, record_response=True,
            review_context=scoped_context, budget=budget, clarification=True, capture_role=reviewer,
            previous_attempt_id=initial_attempt_id,
        )
    except (LlmGatewayError, TimeoutError, ConnectionError, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc) not in {"OPERATION_DEADLINE_EXCEEDED", "OPERATION_ATTEMPT_LIMIT"}:
            raise
        batch["clarification"] = {
            "sent": getattr(exc, "sent", {}), "accepted_check_ids": [], "error": "REVIEW_CLARIFICATION_UNAVAILABLE",
            "request_messages": scoped_messages,
            "error_category": str(exc) if isinstance(exc, ValueError) else type(exc).__name__,
            "partial_response_content": getattr(exc, "response_content", None),
            "elapsed_ms": round((perf_counter() - started) * 1000, 3),
        }
        return checks, batch
    checks, accepted = review_clarification.apply_clarification(
        checks, corrected, scoped_messages, plan, scope, review_basis=review_basis, reviewer=reviewer,
    )
    scoped_ids = {item["check_id"] for item in scope}
    cycle_review_capture.record_processing({
        "kind": "independent_review", "checks": [item for item in checks if item["check_id"] in scoped_ids],
        "accepted_check_ids": accepted,
    }, attempt_id=cycle_review_capture.last_attempt_id())
    clarified_attempt_id = cycle_review_capture.last_attempt_id()
    if clarified_attempt_id is not None:
        scoped_plan = {**plan, "required_checks": scope, "not_applicable_checks": []}
        normalized = normalize_results(scoped_plan, _bound_batch_checks(corrected, scope), reviewer=reviewer,
                                       **review_basis)
        cycle_review_capture.record_processing({"kind": "normalized_review", "checks": normalized},
                                               attempt_id=clarified_attempt_id)
    batch["parse_failures"].extend(failures)
    batch["clarification"] = {"sent": correction_response.sent, "accepted_check_ids": accepted}
    return checks, batch


def _generation_instructions(snapshot: dict) -> tuple[str, str]:
    design = snapshot.get("scenario_contract")
    if "battery_scenario" in snapshot:
        battery = snapshot["battery_scenario"]
        instruction = battery["instructions"]["generation"]
        if addendum := battery.get("generation_addendum"):
            instruction = f"{instruction}\n\n{addendum}"
        contract = json.dumps(snapshot["as_contract"], ensure_ascii=False)
    elif design:
        instruction = design["candidate_contract"]["instruction"]
        contract = json.dumps(snapshot["as_contract"], ensure_ascii=False)
    else:
        instruction = _frozen_file(snapshot, "generator_prompt").read_text(encoding="utf-8")
        contract = _frozen_file(snapshot, "generation_contract").read_text(encoding="utf-8")
        if "event_material_delivery" in snapshot:
            contract = json.dumps(snapshot["as_contract"], ensure_ascii=False)
    if grounding_ref := snapshot["refs"].get("participant_grounding"):
        addendum = _frozen_file({"refs": grounding_ref}, "generation").read_text(encoding="utf-8")
        instruction = f"{instruction}\n\n{addendum}"
    if material_rules := _spec02_material_rules(snapshot):
        instruction = f"{instruction}\n\n{material_rules['generation']}"
    if "project_role" in snapshot:
        addendum = _frozen_file(snapshot, "project_role_prompt").read_text(encoding="utf-8")
        instruction = f"{instruction}\n\n{addendum}"
    return instruction, contract


def _spec02_material_rules(snapshot: dict) -> dict | None:
    if "spec02_material_rules" not in snapshot["refs"]:
        return None
    rules = _read(_frozen_file(snapshot, "spec02_material_rules"))
    from Api.cycle_execution_manifest import M5_SPEC02_MATERIAL_RULES_V1

    fields = {"generation", "repair", "review"}
    path = snapshot["refs"]["spec02_material_rules"]["path"]
    if path != M5_SPEC02_MATERIAL_RULES_V1:
        fields.add("i02_basis")
    if path in M5_SPEC02_M02_SLOT_RULE_PATHS:
        fields.update(("m02_text_slot", "p00_sentence_ends"))
    if path in {M5_SPEC02_FACT_RULES_V12, M5_SPEC02_FACT_RULES}:
        fields.add("p00_review_sources")
    if path == M5_SPEC02_FACT_RULES:
        fields.add("p00_profile_evidence")
    required = set(fields)
    if path in M5_SPEC02_FACT_RULE_PATHS:
        required.add("facts")
        if path != M5_SPEC02_FACT_RULES_V9:
            required.add("p00_record_refs")
    if (not isinstance(rules, dict) or rules.keys() != required
            or any(not isinstance(rules[key], str) or not rules[key].strip() for key in fields)
            or ("facts" in rules and not isinstance(rules["facts"], dict))):
        raise ValueError("M5_SPEC02_MATERIAL_RULES_INVALID")
    return rules


def _unpack_candidate_response(snapshot: dict, raw: Any) -> tuple[Any, int, list | None]:
    raw, supplement_rows = m5_specialist_supplements.split_response(raw, snapshot)
    if ("spec02_material_rules" in snapshot["refs"] and isinstance(raw, dict)
            and raw.keys() == {"candidate_as", "m06_comparisons"} and isinstance(raw["candidate_as"], dict)):
        # Archived responses can carry the comparison envelope of the draft.
        raw = {"candidate_as": raw["candidate_as"]}
    proposed, depth = extract_candidate_as(raw)
    return proposed, depth, supplement_rows


def _assemble_candidate(snapshot: dict, proposed: Any, *, envelope_depth: int = 0,
                        supplement_rows: list | None = None, fixed_m03: dict | None = None) -> dict:
    condition_changes = []
    if "battery_scenario" in snapshot:
        from Api.m5_battery_contract import bind

        candidate, changes = bind(snapshot, proposed), []
        source = "frozen_input_snapshot.battery_scenario"
    elif "as_contract" in snapshot:
        candidate, changes = passport_generation.bind_event_materials(snapshot, proposed)
        candidate, condition_changes = passport_generation.bind_event_conditions(snapshot, candidate)
        source = "frozen_input_snapshot.case_version.passport"
    else:
        candidate, changes = bind_indicator_target_layers(snapshot, proposed), []
        source = "frozen_input_snapshot.author_as_example"
    if "participant_grounding" in snapshot and isinstance(candidate, dict):
        candidate = participant_grounding.bind_p00(
            candidate, snapshot["profile"], snapshot["participant_grounding"], snapshot["participant_grounding_rules"],
        )
    bound_m02 = False
    if (snapshot["refs"].get("spec02_material_rules") or {}).get("path") in M5_SPEC02_M02_SLOT_RULE_PATHS:
        rules = _spec02_material_rules(snapshot)
        candidate, bound_m02 = m5_spec02_facts.bind_m02(candidate, snapshot["spec02_records"], rules["m02_text_slot"])
    provider_checksum = checksum(proposed)
    preserved = False
    if fixed_m03 and isinstance(candidate, dict) and isinstance(candidate.get("Материалы"), list):
        materials = [fixed_m03 if isinstance(row, dict) and row.get("MaterialID") == "M03" else row
                     for row in candidate["Материалы"]]
        if materials != candidate["Материалы"]:
            candidate = {**candidate, "Материалы": materials}
            preserved = True
    candidate_checksum = checksum(candidate)
    return {
        "candidate_as": candidate,
        "candidate_checksum": candidate_checksum,
        "author_content_binding": {
            "source": source,
            "provider_candidate_checksum": provider_checksum,
            "bound_candidate_checksum": candidate_checksum,
            "changed": provider_checksum != candidate_checksum,
            **({"record_bound_materials": ["M02"]} if bound_m02 else {}),
            **({"preserved_materials": ["M03"]} if preserved else {}),
            **({"event_material_changes": changes} if changes else {}),
            **({"event_condition_changes": condition_changes} if condition_changes else {}),
        },
        "response_envelope_depth": envelope_depth,
        **({"situation_supplements": m5_specialist_supplements.bind_sources(snapshot, candidate, supplement_rows)}
           if supplement_rows is not None else {}),
        "deterministic_validation": deterministic_checks(snapshot, candidate),
    }


def _candidate_messages(snapshot, instruction, contract):
    messages = [{"role": "system", "content": instruction}]
    if m5_specialist_supplements.strict_contract(snapshot):
        rules = m5_specialist_supplements.rules_for(snapshot)
        nested_contract = {"required_top_level_fields_exact": list(m5_specialist_supplements.FRAME_FIELDS),
                           "candidate_as": json.loads(contract),
                           "supplements": m5_specialist_supplements.supplement_array_contract(rules)}
        return [*messages, {"role": "system", "content": json.dumps(nested_contract, ensure_ascii=False)},
                {"role": "system", "content": rules["instruction"]}]
    return [*messages, {"role": "system", "content": "Содержательный контракт:\n" + contract}]


class _CandidateResponse:
    """Assemble, bind sources and freeze what the technical correction may change."""

    def __init__(self, snapshot, *, fixed_m03=None, previous_supplements=None, previous_candidate=None):
        self.snapshot = snapshot
        self.fixed_m03 = fixed_m03
        self.previous_supplements = previous_supplements
        self.previous_candidate = previous_candidate
        self.bound_candidate = None

    def validate(self, raw, original):
        proposed, depth, rows = _unpack_candidate_response(self.snapshot, raw)
        result = _assemble_candidate(self.snapshot, proposed, envelope_depth=depth, fixed_m03=self.fixed_m03)
        self.bound_candidate = result["candidate_as"]
        if original is not None:
            m5_specialist_supplements.validate_technical_correction(
                self.snapshot, original, raw, assembled_candidate=self.bound_candidate,
                previous_supplements=self.previous_supplements, previous_candidate=self.previous_candidate,
            )
        supplements = m5_specialist_supplements.bind_sources(self.snapshot, self.bound_candidate, rows)
        if self.previous_supplements is not None:
            m5_specialist_supplements.validate_repair_supplements(
                self.snapshot, self.bound_candidate, self.previous_supplements, supplements,
                previous_candidate=self.previous_candidate,
            )
        return {**result, "situation_supplements": supplements}

    def correction(self, messages, raw, failure):
        rules = m5_specialist_supplements.rules_for(self.snapshot)
        instruction = rules["technical_correction_instruction"]
        correction = {key: value for key, value in failure.items() if key != "attempt"}
        if hints := rules.get("technical_correction_hints"):
            correction["expected_form"] = hints.get(failure["reason"], hints["default"])
        correction["validation_scope"] = (
            "Указанный сбой может скрывать независимые нарушения той же оболочки или записи. "
            "При одной коррекции исправь также такие нарушения, проверяемые по объявленной форме "
            "и дословным привязкам. Сохрани каждое верное поле и все распознанные строки. "
            "Если исходный список распознан, добавляй только указанные в restore_missing_keys "
            "отсутствующие строки о сохранившихся сведениях."
        )
        proposed = m5_specialist_supplements.recoverable_candidate_as(self.snapshot, raw)
        if proposed is not None:
            correction.update(candidate_as=proposed, candidate_as_checksum=checksum(proposed))
        rows = m5_specialist_supplements.recoverable_supplements(raw)
        if rows is not None:
            correction["supplements"] = rows
            if self.bound_candidate is not None and self.previous_supplements:
                restore = m5_specialist_supplements.required_repair_supplement_keys(
                    self.bound_candidate, self.previous_supplements, rows, previous_candidate=self.previous_candidate,
                )
                if restore:
                    correction["restore_missing_keys"] = sorted(restore)
        material = self._correction_material(rows, failure["path"])
        if material is not None:
            correction["bound_material"] = material
        user = json.loads(messages[-1]["content"])
        return [*messages[:-1], {"role": "system", "content": instruction},
                {"role": "user", "content": json.dumps({**user, "technical_correction": correction}, ensure_ascii=False)}]

    def _correction_material(self, rows, path):
        parts = path.split("/")
        if self.bound_candidate is None or len(parts) < 3 or not parts[2].isdecimal():
            return None
        source = {"supplements": rows, "previous_supplements": self.previous_supplements}.get(parts[1])
        index = int(parts[2])
        if source is None or index >= len(source):
            return None
        row = source[index]
        materials = self.bound_candidate.get("Материалы")
        if not isinstance(row, dict) or not isinstance(materials, list):
            return None
        material_id = m5_specialist_supplements.technical_material_id(self.bound_candidate, row)
        matches = [item for item in materials if isinstance(item, dict) and item.get("MaterialID") == material_id]
        return matches[0] if len(matches) == 1 else None


def _supplement_binding(assembled):
    return {"candidate_checksum": assembled["candidate_checksum"],
            "supplement_receipt_checksum": checksum(assembled["situation_supplements"])}


def generate(snapshot: dict[str, Any], gateway: Any) -> dict[str, Any]:
    instruction, contract = _generation_instructions(snapshot)
    if "as_contract" in snapshot:
        payload = passport_generation.provider_basis(snapshot)
    else:
        compiler_profile = (((snapshot.get("refs") or {}).get("package") or {}).get("compiler") or {}).get(
            "source_schema_profile"
        )
        two_layer = compiler_profile == "functional-personalization-indicator-v2"
        required_fields = list(snapshot["author_as_example"].keys())
        if two_layer:
            required_fields.append(INDICATOR_LAYER_FIELD)
        payload = {"profile": snapshot["profile"], "case": snapshot["case"],
                   "author_as_example": snapshot["author_as_example"], "requirements": {
                       "output": "Верни только один JSON-объект полной AS с теми же верхнеуровневыми полями, что у author_as_example.",
                       "required_top_level_fields_exact": required_fields,
                       "omit_empty_required_fields": False,
                       "status": "TEST_DRAFT", "current": False, "synthetic": snapshot["synthetic"],
                       "must_adapt_all_dependent_parts": True, "must_not_create_evidence_or_scores": True,
                       "compact_json": True, "do_not_expand_or_duplicate_author_content": True,
                       **({"indicator_target_layers": {
                           "author_layer": "server binds immutable author source after generation",
                           "adapted_projection_location": "IndicatorObservability",
                           "required_fields_per_adapted_target": list(ADAPTED_TARGET_FIELDS),
                           "author_mapping": {"source_pointer": "/IndicatorObservability/{source_index}",
                                              "source_checksum": "server-bound; provider must not calculate it"},
                           "reference_namespaces": {
                               "material_refs": "Материалы[].MaterialID",
                               "event_refs": "События[].EventID",
                               "character_refs": "Активные персонажи[].CharacterID",
                               "authority_refs": "participant or character:<CharacterID>",
                           },
                           "preserve_author_meaning_observability_and_constraints": True,
                       }} if two_layer else {}),
                       "maximum_output_characters": int(len(canonical(snapshot["author_as_example"])) * 1.35)}}
    payload = m5_specialist_supplements.add_request_basis(payload, snapshot)
    candidate_response = _CandidateResponse(snapshot) if m5_specialist_supplements.strict_contract(snapshot) else None
    messages = [*_candidate_messages(snapshot, instruction, contract),
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
    fingerprint = _message_fingerprint(messages)
    input_checksum = fingerprint[0]
    operation_id = f"{snapshot['operation_id']}:generation:{input_checksum[:12]}"
    calls = []
    raw, response, parse_failures = _strict_json_call(
        gateway, messages, operation_id=operation_id, max_tokens=32768, temperature=0.2,
        retry_instruction=_frozen_file(snapshot, "protocol_json_retry").read_text(encoding="utf-8"),
        calls=calls, initial_fingerprint=fingerprint,
        record_response=candidate_response is None and ("participant_grounding" in snapshot or "work_task" in snapshot),
        candidate_response=candidate_response,
    )
    if candidate_response is None:
        proposed, depth, supplement_rows = _unpack_candidate_response(snapshot, raw)
        assembled = _assemble_candidate(snapshot, proposed, envelope_depth=depth, supplement_rows=supplement_rows)
    else:
        assembled = raw
    return {**assembled,
            "provider_operation": {**_trace(response, operation_id=operation_id, kind="generation", input_checksum=input_checksum),
                                   "parse_failures": parse_failures, "calls": calls,
                                   **(_supplement_binding(assembled) if candidate_response is not None else {})}}


def _run_review_batches(tester_batches, challenger_batches):
    futures = {"tester": [], "challenger": []}
    executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="m5-review")
    try:
        # Both roles can start immediately. A worker owns its batch through any
        # JSON retry or scoped clarification, sharing the same two slots.
        for pair in zip_longest(tester_batches, challenger_batches):
            for reviewer, batch in zip(futures, pair):
                if batch is not None:
                    futures[reviewer].append(executor.submit(copy_context().run, batch))

        reviews = {}
        for reviewer, pending in futures.items():
            checks, operations = [], []
            for future in pending:
                rows, operation = future.result()
                checks.extend(rows)
                operations.append(operation)
            reviews[reviewer] = (checks, operations)
        return reviews
    finally:
        # Quiesce this round even on failure, before a retry can start.
        executor.shutdown(wait=True, cancel_futures=True)


def test_candidate(snapshot: dict[str, Any], generation: dict[str, Any], gateway: Any, *,
                   review_round: int = 1) -> dict[str, Any]:
    plan = snapshot.get("applicability_plan") or build_applicability_plan(snapshot["case"])
    batch_size = 8
    battery_review = plan["protocol"].get("scope") in BATTERY_REVIEW_SCOPES
    server_bound = plan["protocol"].get("version") in SERVER_BOUND_REVIEW_PACKAGES
    candidate = generation["candidate_as"]
    concrete_candidate = candidate if battery_review else concrete_adapted_candidate(candidate)
    layers = candidate.get(INDICATOR_LAYER_FIELD, {}) if isinstance(candidate, dict) and not battery_review else {}
    review_basis = {
        "candidate_as": concrete_candidate if isinstance(concrete_candidate, dict) else None,
        "missing_required_paths": generation["deterministic_validation"].get("missing_required_paths", ()),
        **{key: snapshot[key] for key in ("spec02_records", "spec02_p00") if key in snapshot},
    }
    protocol_ref = (snapshot.get("refs") or {}).get("protocol_package") or {}
    response_contract = (snapshot.get("refs") or {}).get("review_response")
    instruction = None
    if response_contract is not None:
        instruction = _frozen_file({"refs": response_contract}, "instruction").read_text(encoding="utf-8")
    passport_basis = passport_generation.provider_basis(snapshot) if "as_contract" in snapshot else None
    candidate_binding = passport_basis is not None or protocol_ref.get("version") == "2.0.0"
    candidate_checksum = checksum(concrete_candidate) if candidate_binding else None
    echo_checksum = candidate_binding and not server_bound
    payload_base = {"case": snapshot["case"], "profile": snapshot["profile"],
               "candidate_as": concrete_candidate,
               **({"candidate_checksum": candidate_checksum} if echo_checksum else {}),
               "author_indicator_layer": layers.get("author"),
               "adapted_indicator_layer": layers.get("adapted"),
               "deterministic_validation": generation["deterministic_validation"],
               "protocol_rules": {"evaluate_every_required_check_exactly_once": True,
                 "llm_must_not_change_applicability": True,
                 "candidate_as_is_concrete_adapted_view": True,
                 "author_indicator_layer_is_provenance_not_professional_content": True,
                 "author_only_names_are_not_adapted_defects": True,
                 "never_require_mutating_immutable_author_layer": True,
                 "reference_namespaces_are_closed": {
                     "material_refs": "Материалы[].MaterialID only; hidden fact IDs are forbidden",
                     "event_refs": "События[].EventID only",
                     "character_refs": "Активные персонажи[].CharacterID only",
                 },
                 "hidden_fact_semantics_are_checked_in_conditions_and_events_not_material_refs": True,
                 "missing_required_material_or_condition_is_fail_not_not_applicable": True,
                 "allowed_statuses": ["PASS", "FAIL", "NOT_RUN", "INDETERMINATE", "TECHNICAL_ERROR"],
                 "do_not_return_overall_status": True},
               "required_output": {**({"candidate_checksum": "exact candidate_checksum from input"}
                                     if echo_checksum else {}), "checks": [{
                   "check_id": "exact id from applicability_plan.required_checks",
                   "status": "PASS|FAIL|NOT_RUN|INDETERMINATE|TECHNICAL_ERROR",
                   "evidence_paths": ["JSON path"], "reason": "string",
                   "adversarial_review": {"candidate_conflicts": ["JSON path потенциального противоречия"],
                                          "resolution": "Почему каждый конфликт не нарушает требование; для FAIL — пустая строка допустима"},
                   "findings": [{"code": "string", "severity": "blocking|non_blocking",
                                 "paths": ["JSON path"], "reason": "string",
                                 "requirement_ref": "check_id/source_ref"}],
               }]}}
    if passport_basis is not None:
        payload_base = {
            **passport_basis, "candidate_as": concrete_candidate,
            **({"candidate_checksum": candidate_checksum} if echo_checksum else {}),
            "required_output": payload_base["required_output"],
            "deterministic_validation": generation["deterministic_validation"],
        }
    review_ref = {}
    if battery_review:
        review_ref = {
            "source_ref": plan["case_ref"], "protocol": plan["protocol"],
            "review_package": snapshot["refs"]["protocol_package"],
            **({"response_contract": response_contract} if response_contract is not None else {}),
            "scenario_source": snapshot["refs"]["battery_scenario"], "m2_source": snapshot["refs"]["m2"],
            "candidate_checksum": candidate_checksum,
            "assessment_situation_id": concrete_candidate.get("AssessmentSituationID") if isinstance(concrete_candidate, dict) else None,
            "as_version": concrete_candidate.get("Version") if isinstance(concrete_candidate, dict) else None,
        }
        payload_base.update({key: value for key, value in review_ref.items()
                             if echo_checksum or key != "candidate_checksum"},
                            risk_context=plan["risk_context"], m2_indicator_descriptors=plan["indicator_descriptors"])
        required_check_output = payload_base["required_output"]["checks"][0]
        required_check_output["adversarial_review"]["resolution"] = (
            "Для PASS по обязательному защищённому критерию заполни содержательную строку со ссылками "
            "на материалы и поля из evidence_paths, даже если вывод уже есть в reason. "
            "При пустом candidate_conflicts укажи, какие материалы сопоставил и почему критерий выполнен. "
            "При непустом candidate_conflicts объясни, как разрешён каждый указанный конфликт. "
            "Пустая строка даёт TECHNICAL_ERROR. Для FAIL она допустима."
        )
        required_check_output["findings"][0].update(
            requirement_ref="exact check_id", expected="known requirement, if available",
            actual="observed value, if available",
        )
        if "work_task" in snapshot:
            required_check_output["findings"][0]["actual"] = (
                "For work task findings, object {phrase: verbatim located material fragment} "
                "or {missing: true} with a path to the text of the document that needs it."
            )
    if instruction is not None:
        payload_base["required_output"] = review_clarification.response_forms(payload_base["required_output"])
    deterministic = generation["deterministic_validation"]
    if server_bound and deterministic["status"] != "PASS":
        failures = {row["check"] for row in deterministic["errors"]}
        reviewable_failures = set()
        if snapshot.get("battery_scenario", {}).get("quantity_basis_calculation_materials"):
            reviewable_failures.update(("battery_division_basis", "battery_division_result"))
        if (snapshot["refs"].get("spec02_material_rules") or {}).get("path") == M5_SPEC02_MATERIAL_RULES:
            reviewable_failures.update(("spec02_measurement_after_document_date", "spec02_calendar_repair_source"))
        if "spec02_records" in snapshot:
            reviewable_failures.update(m5_spec02_facts.MATERIAL_FAILURES)
        # A readable AS can contain several content defects.
        # Collect both sets of findings before the single repair attempt.
        if not failures or not failures <= reviewable_failures:
            return {
                "protocol": plan["protocol"], "checks": [], "review_skipped": "INVALID_CANDIDATE_STRUCTURE",
                "aggregation": aggregate(deterministic, [], scoped_findings=True),
                "review_statuses": {"tester": "NOT_RUN", "challenger": "NOT_RUN"},
                "candidate_checksum": generation["candidate_checksum"], "reviewed_candidate_checksum": None,
                "review_source": review_ref, "independent_checks": {"tester": [], "challenger": []},
                "provider_operation": {"batches": []}, "challenger_operation": {"batches": []},
            }

    def review_context(reviewer, batch_no, batch_checks):
        if not server_bound:
            return None
        return {
            "operation_id": snapshot["operation_id"], "round": review_round, "reviewer": reviewer,
            "batch_no": batch_no, "candidate_sha256": candidate_checksum, "package": protocol_ref,
            "check_ids": [item["check_id"] for item in batch_checks],
        }

    adaptation_contract = (_frozen_file(snapshot, "indicator_adaptation_contract").read_text(encoding="utf-8")
                           if "indicator_adaptation_contract" in snapshot["refs"] else None)
    response_instructions = [{"role": "system", "content": instruction}] if instruction is not None else []
    grounding_review = None
    if grounding_ref := snapshot["refs"].get("participant_grounding"):
        grounding_review = _frozen_file({"refs": grounding_ref}, "review").read_text(encoding="utf-8")
        response_instructions.append({"role": "system", "content": grounding_review})
    tester_batches = []
    required_checks = reviewer_checks(plan, "tester")
    for batch_no, batch_checks in enumerate(_review_batches(required_checks, batch_size), start=1):
        batch_plan = {**plan, "required_checks": batch_checks, "not_applicable_checks": []}
        if battery_review:
            batch_plan.pop("indicator_descriptors")
            batch_plan.pop("risk_context")
        payload = {**payload_base, "applicability_plan": batch_plan}
        context = review_context("tester", batch_no, batch_checks)
        if context is not None:
            payload["review_dispatch"] = {key: context[key] for key in ("operation_id", "round", "reviewer", "batch_no")}
        messages = [{"role": "system", "content": _frozen_file(snapshot, "tester_prompt").read_text(encoding="utf-8")},
                    {"role": "system", "content": _frozen_file(snapshot, "protocol_tester_addendum").read_text(encoding="utf-8")},
                    *([{"role": "system", "content": "Контракт двух слоёв IndicatorTarget:\n" + adaptation_contract}]
                      if adaptation_contract else []),
                    *response_instructions,
                    _review_message(payload, batch_checks, passport=passport_basis is not None)]
        tester_batches.append(partial(
            _review_batch,
            gateway, messages, plan=batch_plan, review_basis=review_basis, snapshot=snapshot,
            reviewer="tester", batch_no=batch_no, context=context, review_ref=review_ref,
            candidate_checksum=candidate_checksum, echo_checksum=echo_checksum, instruction=instruction,
            grounding_review=grounding_review,
        ))
    challenge_definitions = reviewer_checks(plan, "challenger")
    challenge_payload = {
        **(passport_basis if passport_basis is not None else {
            "case": snapshot["case"], "author_as_example": snapshot["author_as_example"],
        }),
        "candidate_as": concrete_candidate,
        **({"candidate_checksum": candidate_checksum} if echo_checksum else {}),
        "author_indicator_layer": layers.get("author"),
        "adapted_indicator_layer": layers.get("adapted"),
        "protected_checks": challenge_definitions,
        "required_output": payload_base["required_output"],
        "rules": {
            "purpose": "Ищи опровержение PASS, не подтверждение.",
            "inspect_entire_candidate": True,
            "direct_statement_is_not_uncertain_merely_because_it_has_a_source": True,
            "different_labels_require_different_substance": True,
            "inspect_new_assertions_and_removed_constraints_against_author_example": True,
            "verify_author_layer_unchanged": True,
            "candidate_as_is_concrete_adapted_view": True,
            "source_only_names_are_not_concrete_as_defects": True,
            "author_only_names_are_expected_provenance_and_must_not_be_changed": True,
            "verify_adaptation_preserves_meaning_observability_and_constraints": True,
            "verify_material_event_character_and_authority_mappings": True,
            "reference_namespaces_are_closed": {
                "material_refs": "Материалы[].MaterialID only; never require Fxx hidden fact IDs",
                "event_refs": "События[].EventID only",
                "character_refs": "Активные персонажи[].CharacterID only",
            },
            "hidden_facts_are_verified_semantically_via_conditions_and_events": True,
            "return_each_protected_check_once": True,
        },
    }
    if passport_basis is not None:
        challenge_payload = {
            **passport_basis, "candidate_as": concrete_candidate,
            **({"candidate_checksum": candidate_checksum} if echo_checksum else {}),
            "protected_checks": challenge_definitions, "required_output": payload_base["required_output"],
        }
    if battery_review:
        challenge_payload = {**payload_base, "protected_checks": challenge_definitions}
    challenger_batches = []
    for batch_no, batch_checks in enumerate(_review_batches(challenge_definitions, batch_size), start=1):
        batch_payload = {**challenge_payload, "protected_checks": batch_checks}
        context = review_context("challenger", batch_no, batch_checks)
        if context is not None:
            batch_payload["review_dispatch"] = {key: context[key] for key in (
                "operation_id", "round", "reviewer", "batch_no",
            )}
        challenge_messages = [
            {"role": "system", "content": _frozen_file(snapshot, "protocol_challenger").read_text(encoding="utf-8")},
            *([{"role": "system", "content": _frozen_file(snapshot, "protocol_tester_addendum").read_text(encoding="utf-8")}]
              if battery_review else []),
            *([{"role": "system", "content": "Контракт двух слоёв IndicatorTarget:\n" + adaptation_contract}]
              if adaptation_contract else []),
            *response_instructions,
            _review_message(batch_payload, batch_checks, passport=passport_basis is not None),
        ]
        challenger_batches.append(partial(
            _review_batch,
            gateway, challenge_messages, plan={**plan, "required_checks": batch_checks, "not_applicable_checks": []},
            review_basis=review_basis, snapshot=snapshot, reviewer="challenger", batch_no=batch_no,
            context=context, review_ref=review_ref, candidate_checksum=candidate_checksum,
            echo_checksum=echo_checksum, instruction=instruction, grounding_review=grounding_review,
        ))
    reviews = _run_review_batches(tester_batches, challenger_batches)
    tester_raw_checks, tester_operations = reviews["tester"]
    challenger_raw_checks, challenger_operations = reviews["challenger"]
    checks = [{**item, "reviewer": "tester", "candidate_checksum": generation["candidate_checksum"]}
              for item in normalize_results(plan, tester_raw_checks, **review_basis)]
    challenge_plan = {**plan, "required_checks": challenge_definitions, "not_applicable_checks": []}
    challenge_checks = [{**item, "reviewer": "challenger", "candidate_checksum": generation["candidate_checksum"]}
                        for item in normalize_results(challenge_plan, challenger_raw_checks, reviewer="challenger", **review_basis)]
    if battery_review:
        for records, batches in ((checks, tester_operations), (challenge_checks, challenger_operations)):
            batch_by_id = {check_id: batch for batch in batches for check_id in batch["required_check_ids"]}
            for record in records:
                batch = batch_by_id[record["check_id"]]
                record.update(review_package=review_ref["review_package"], batch_no=batch["batch_no"],
                              operation_id=batch["operation_id"], as_version=review_ref["as_version"])
    challenge_by_id = {item["check_id"]: item for item in challenge_checks
                       if item.get("status") != "NOT_APPLICABLE"}
    merged_checks = []
    for item in checks:
        challenged = challenge_by_id.get(item["check_id"])
        # Keep a localized Tester defect even when Challenger could not check it.
        if (challenged is not None and item.get("protected") and challenged.get("status") != "PASS"
                and not (item.get("status") == "FAIL" and not item.get("protocol_errors"))):
            merged_checks.append(challenged)
        else:
            merged_checks.append(item)
    # Aggregate both independent records: neither can overwrite the other.
    independent_checks = {"tester": checks, "challenger": challenge_checks}
    aggregation = aggregate_reviews(generation["deterministic_validation"], independent_checks, plan["protocol"])
    tester_input_checksum = checksum([item["input_checksum"] for item in tester_operations])
    challenger_input_checksum = checksum([item["input_checksum"] for item in challenger_operations])
    return {"protocol": plan["protocol"], "checks": merged_checks, "aggregation": aggregation,
            "review_statuses": {role: aggregate(None, rows)["status"] if rows else "NOT_RUN"
                                for role, rows in independent_checks.items()},
            "candidate_checksum": generation["candidate_checksum"],
            "reviewed_candidate_checksum": candidate_checksum,
            **({"review_source": review_ref} if battery_review else {}),
            "independent_checks": independent_checks,
            "provider_operation": {"kind": "independent_tester_v2_batched",
                                   "operation_id": f"{snapshot['operation_id']}:tester:batched",
                                   "input_checksum": tester_input_checksum,
                                   "batch_size": batch_size, "batches": tester_operations},
            "challenger_operation": {"kind": "independent_tester_v2_challenger_batched",
                                     "operation_id": f"{snapshot['operation_id']}:challenger:batched",
                                     "input_checksum": challenger_input_checksum,
                                     "batch_size": batch_size, "batches": challenger_operations}}


def _fixed_measurement_source(snapshot: dict, candidate: dict, aggregation: dict) -> dict | None:
    from Api.cycle_execution_manifest import (
        M5_SPEC02_MATERIAL_RULES, M5_SPEC02_MATERIAL_RULES_V4, M5_SPEC02_MATERIAL_RULES_V5, M5_SPEC02_MATERIAL_RULES_V6, M5_SPEC02_MATERIAL_RULES_V7,
    )

    rules_path = (snapshot["refs"].get("spec02_material_rules") or {}).get("path")
    if rules_path not in (
        M5_SPEC02_MATERIAL_RULES_V4, M5_SPEC02_MATERIAL_RULES_V5, M5_SPEC02_MATERIAL_RULES_V6,
        M5_SPEC02_MATERIAL_RULES_V7, M5_SPEC02_MATERIAL_RULES, *M5_SPEC02_FACT_RULE_PATHS,
    ):
        return None
    materials = candidate.get("Материалы") if isinstance(candidate, dict) else None
    if not isinstance(materials, list):
        return None
    m03 = next((row for row in materials if isinstance(row, dict) and row.get("MaterialID") == "M03"), None)
    if m03 is None or (rules_path not in {M5_SPEC02_MATERIAL_RULES, *M5_SPEC02_FACT_RULE_PATHS}
                       and not has_confirmed_measurement(m03.get("Текст"))):
        return None

    def material_ids(paths):
        return {materials[int(location[0][1])].get("MaterialID") for path in paths if isinstance(path, str)
                and (location := _locate_candidate_path(candidate, path, mixed_paths=True))
                and len(location[0]) >= 2 and location[0][0] == "Материалы" and location[0][1].isdigit()
                and int(location[0][1]) < len(materials) and isinstance(materials[int(location[0][1])], dict)}

    if "M03" in material_ids(error.get("path") for error in aggregation["deterministic_failures"]):
        return None
    for row in aggregation["blocking_failures"]:
        if row["check_id"] != "common.professional_consistency":
            continue
        for finding in row["findings"]:
            ids = material_ids(finding["paths"])
            if "M03" in ids and "M06" not in ids:
                return None
    return deepcopy(m03)


def repair_candidate(snapshot: dict[str, Any], generation: dict[str, Any], tested: dict[str, Any],
                     gateway: Any) -> dict[str, Any]:
    """Request one corrected AS and assemble the same server-bound fields as in generation."""
    instruction, contract = _generation_instructions(snapshot)
    battery_review = "review_source" in tested
    if "as_contract" in snapshot:
        repair_instruction = _frozen_file(snapshot, "repair_prompt").read_text(encoding="utf-8")
        repair_prompt_ref = snapshot["refs"]["repair_prompt"]
        blocking = tested["aggregation"]["blocking_failures"]
        if battery_review:
            blocking = [{
                **{key: item[key] for key in ("check_id", "reviewer", "operation_id", "source_ref")},
                "findings": [{key: finding[key] for key in ("code", "paths", "reason", "expected", "actual")
                              if key in finding} for finding in item["findings"]],
            } for item in blocking]
        payload = {
            **passport_generation.provider_basis(snapshot),
            "rejected_candidate_as": generation["candidate_as"],
            "blocking_failures": blocking,
            "deterministic_failures": tested["aggregation"]["deterministic_failures"],
            **({"validation_errors": generation["deterministic_validation"]["errors"]} if not battery_review else {
                "source_ref": tested["review_source"]["source_ref"],
                "rejected_candidate_checksum": generation["candidate_checksum"],
            }),
        }
    else:
        repair_instruction, repair_prompt_ref = _load_repair_instruction(ROOT / snapshot["refs"]["repair_package"]["path"])
        original = generation["candidate_as"]
        layers = original.get(INDICATOR_LAYER_FIELD, {}) if isinstance(original, dict) else {}
        payload = {
            "profile": snapshot["profile"], "case": snapshot["case"],
            "author_as_example": snapshot["author_as_example"],
            "rejected_candidate_as": concrete_adapted_candidate(original),
            "author_indicator_layer": layers.get("author"),
            "adapted_indicator_layer": layers.get("adapted"),
            "blocking_failures": tested["aggregation"]["blocking_failures"],
            "deterministic_failures": tested["aggregation"]["deterministic_failures"],
            "requirements": {
                "output_contract": "full_as_json",
                "preserve_case_identity_and_indicator_targets": True,
                "fix_every_listed_failure_in_all_dependent_fields": True,
                "do_not_weaken_or_remove_observation_conditions": True,
                "must_not_create_evidence_or_scores": True,
                "indicator_target_layers": {
                    "author_layer": "server binds immutable author source after repair",
                    "adapted_projection_location": "IndicatorObservability",
                    "required_fields_per_adapted_target": list(ADAPTED_TARGET_FIELDS),
                    "author_mapping": {
                        "source_pointer": "/IndicatorObservability/{source_index}",
                        "source_checksum": "server-bound; provider must not calculate it",
                    },
                    "preserve_existing_valid_references": True,
                },
                "status": "TEST_DRAFT", "current": False,
            },
        }
    adaptation_contract = (_frozen_file(snapshot, "indicator_adaptation_contract").read_text(encoding="utf-8")
                           if "indicator_adaptation_contract" in snapshot["refs"] else None)
    material_rules = _spec02_material_rules(snapshot)
    fixed_m03 = _fixed_measurement_source(snapshot, generation["candidate_as"], tested["aggregation"])
    if fixed_m03:
        payload["fixed_material_ids"] = ["M03"]
    payload = m5_specialist_supplements.add_request_basis(payload, snapshot)
    if "situation_supplements" in generation:
        payload["previous_supplements"] = generation["situation_supplements"]
    candidate_response = (_CandidateResponse(snapshot, fixed_m03=fixed_m03,
                                             previous_supplements=generation["situation_supplements"],
                                             previous_candidate=generation["candidate_as"])
                          if m5_specialist_supplements.strict_contract(snapshot) else None)
    messages = [
        *_candidate_messages(snapshot, instruction, contract),
        {"role": "system", "content": repair_instruction},
        *([{"role": "system", "content": "Контракт двух слоёв IndicatorTarget:\n" + adaptation_contract}]
          if adaptation_contract else []),
        *([{"role": "system", "content": material_rules["repair"]}] if material_rules else []),
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    fingerprint = _message_fingerprint(messages)
    input_checksum = fingerprint[0]
    operation_id = f"{snapshot['operation_id']}:generation:repair:{input_checksum[:12]}"
    calls = []
    raw, response, parse_failures = _strict_json_call(
        gateway, messages, operation_id=operation_id, max_tokens=32768, temperature=0.1,
        retry_instruction=_frozen_file(snapshot, "protocol_json_retry").read_text(encoding="utf-8"),
        calls=calls, initial_fingerprint=fingerprint, record_response=candidate_response is None, allow_invalid_repair=True,
        candidate_checksum=generation["candidate_checksum"], candidate_response=candidate_response,
    )
    operation = {**_trace(response, operation_id=operation_id, kind="generation_repair",
                          input_checksum=input_checksum),
                 "prompt_ref": repair_prompt_ref, "parse_failures": parse_failures, "calls": calls}
    if response is None:
        return {"repair_unavailable": True, "provider_operation": operation}
    if not isinstance(raw, dict) or not raw:
        return {"invalid_repair_response": True, "provider_operation": operation}
    if candidate_response is None:
        proposed, depth, supplement_rows = _unpack_candidate_response(snapshot, raw)
        if not proposed:
            return {"invalid_repair_response": True, "provider_operation": operation}
        assembled = _assemble_candidate(snapshot, proposed, envelope_depth=depth, supplement_rows=supplement_rows,
                                        fixed_m03=fixed_m03)
    else:
        assembled = raw
        operation.update(_supplement_binding(assembled))
    if (snapshot["refs"].get("spec02_material_rules") or {}).get("path") == M5_SPEC02_MATERIAL_RULES:
        previous = generation["candidate_as"]
        unsupported = unsupported_calendar_repair(_material_text(previous, "M03"),
                                                   _material_text(assembled["candidate_as"], "M03"),
                                                   _material_text(previous, "M02"))
        if unsupported:
            validation = assembled["deterministic_validation"]
            failure = {"code": "spec02_calendar_repair_source", "result": "FAIL",
                       "path": "candidate_as/Материалы/M03/Текст", "actual": unsupported,
                       "reason": "Ремонт изменил запись M03 без основания для новой даты, периода или статуса.",
                       "expected": "Исходный документ подтверждает исправленную запись."}
            validation.update(status="FAIL", checks=[*validation["checks"], failure],
                              errors=[*validation["errors"], {"check": failure["code"], "path": failure["path"],
                                                               "error_class": "candidate_validation"}])
    return {**assembled, "provider_operation": operation}


def _unsubstantiated_period_relabel(original: dict, previous_review: dict, final_review: dict) -> bool:
    rejected = [
        row["i02_basis"] for row in previous_review["aggregation"]["blocking_failures"]
        if row["check_id"] == I02 and row.get("i02_basis")
        and any(isinstance(actual := finding.get("actual"), dict)
                and isinstance(conflict := actual.get("basis_conflict"), dict)
                and conflict.get("missing_period_event") for finding in row["findings"])
    ]
    for previous in rejected:
        for rows in final_review["independent_checks"].values():
            for row in rows:
                current = row.get("i02_basis")
                if row["check_id"] != I02 or row["status"] != "PASS" or not current:
                    continue
                if same_percentage_values(previous, current) and verified_source_advantage(
                    original, {**current, "m06_quote": previous["m06_quote"]}, separate_status=True,
                ) is not True:
                    return True
    return False


def prepare(snapshot: dict[str, Any], gateway: Any, *, functional_package: Path = PACKAGE,
            runtime_package: Path = RUNTIME_PACKAGE, observe_supplements=None,
            observe_candidate=None, admission_rule: dict | None = None) -> dict[str, Any]:
    provider = (snapshot.get("refs") or {}).get("provider_contract")
    if provider and hasattr(gateway, "model") and hasattr(gateway, "base_url"):
        actual_endpoint = f"{str(getattr(gateway, 'base_url', '')).rstrip('/')}/chat/completions"
        if str(getattr(gateway, "model", "")) != provider["model"] or actual_endpoint != provider["endpoint"]:
            raise ValueError("M5_FUNCTIONAL_PROVIDER_IDENTITY_MISMATCH")
    from Api import cycle_review_capture, preparation_observation as observation

    frozen_rule = admission_rule if admission_rule is not None else review_policy.rule()
    standard_mode = frozen_rule["mode"] == "standard"
    strict_supplements = m5_specialist_supplements.strict_contract(snapshot)
    observation.materials()
    generation = generate(snapshot, gateway)
    generator_attempt_id = cycle_review_capture.last_attempt_id()
    candidate_event_id = cycle_review_capture.record("as_candidate", {
        "candidate_as": generation["candidate_as"], "candidate_checksum": generation["candidate_checksum"],
        "deterministic_validation": generation["deterministic_validation"],
        **({"situation_supplements": generation["situation_supplements"],
            "supplement_receipt_checksum": generation["provider_operation"]["supplement_receipt_checksum"]}
           if strict_supplements else {}),
    })
    cycle_review_capture.record_processing({
        "kind": "generated_candidate", "candidate_checksum": generation["candidate_checksum"],
        "status": generation["deterministic_validation"]["status"], "candidate_event_id": candidate_event_id,
    }, attempt_id=generator_attempt_id)
    if observe_candidate is not None:
        observe_candidate(generation)
    original_supplements = generation.get("situation_supplements")
    if observe_supplements is not None and original_supplements:
        observe_supplements(original_supplements)
    observation.progress('checking')
    tested = test_candidate(snapshot, generation, gateway)
    repair = None
    if (not (standard_mode and any(review_policy.unavailable_calls(tested)))
            and not tested["aggregation"]["admitted_for_participant"]
            and (tested["aggregation"]["blocking_failures"]
                 or tested["aggregation"]["deterministic_failures"])):
        observation.materials()
        repaired = repair_candidate(snapshot, generation, tested, gateway)
        repair_attempt_id = cycle_review_capture.last_attempt_id()
        repair_event_fields = ["candidate_as", "candidate_checksum", "invalid_repair_response",
                               "repair_unavailable", "deterministic_validation"]
        if strict_supplements:
            repair_event_fields.append("situation_supplements")
        repair_event_id = cycle_review_capture.record("as_repair", {
            key: repaired[key] for key in repair_event_fields if key in repaired
        }, original_candidate_checksum=generation["candidate_checksum"])
        cycle_review_capture.record_processing({
            "kind": "repair_candidate", "candidate_checksum": repaired.get("candidate_checksum"),
            "candidate_event_id": repair_event_id, "status": ("unavailable" if repaired.get("repair_unavailable")
                else "invalid" if repaired.get("invalid_repair_response")
                else repaired["deterministic_validation"]["status"]),
        }, attempt_id=repair_attempt_id)
        if (not strict_supplements and observe_supplements is not None
                and (original_supplements or repaired.get("situation_supplements"))):
            observe_supplements(_merged_supplements(original_supplements, repaired.get("situation_supplements")))
        repair = {
            "original_candidate_as": generation["candidate_as"],
            "original_candidate_checksum": generation["candidate_checksum"],
            "original_author_content_binding": generation["author_content_binding"],
            "original_deterministic_validation": generation["deterministic_validation"],
            "original_generation_operation": generation["provider_operation"],
            "original_tester": tested,
            "repair_generation_operation": repaired["provider_operation"],
        }
        if strict_supplements:
            repair["original_situation_supplements"] = original_supplements
            if "situation_supplements" in repaired:
                repair["repaired_situation_supplements"] = repaired["situation_supplements"]
                repair["repaired_candidate_checksum"] = repaired["candidate_checksum"]
                repair["repaired_deterministic_validation"] = repaired["deterministic_validation"]
        battery_review = "review_source" in tested
        if repaired.get("repair_unavailable"):
            repair["outcome"] = "REPAIR_CALL_UNAVAILABLE"
        elif repaired.get("invalid_repair_response"):
            repair["outcome"] = "INVALID_REPAIR_RESPONSE"
        elif strict_supplements and repaired["deterministic_validation"]["status"] == "FAIL":
            repair.update(outcome="INVALID_REPAIR_RESPONSE", invalid_reason="SERVER_CHECK_FAILED")
        elif ((snapshot.get("case_content_contract") or battery_review)
              and repaired["candidate_checksum"] == generation["candidate_checksum"]):
            repair["outcome"] = "UNCHANGED_CANDIDATE"
        else:
            observation.progress('checking')
            if observe_candidate is not None:
                observe_candidate(repaired)
            rechecked = test_candidate(snapshot, repaired, gateway, review_round=2)
            period_failure = None
            if (battery_review
                    and _unsubstantiated_period_relabel(repair["original_candidate_as"], repair["original_tester"], rechecked)):
                validation = repaired["deterministic_validation"]
                period_failure = {
                    "check": "spec02_repair_period_basis_source", "result": "FAIL",
                    "path": "candidate_as/Материалы/M06/Текст",
                    "reason": "Ремонт указал новую базу периода для прежней пары чисел без основания в исходных материалах.",
                }
                repaired["deterministic_validation"] = {
                    **validation, "status": "FAIL", "checks": [*validation["checks"], period_failure],
                    "errors": [*validation["errors"], period_failure],
                }
                rechecked["aggregation"] = aggregate_reviews(
                    repaired["deterministic_validation"], rechecked["independent_checks"], rechecked["protocol"],
                )
            if strict_supplements and period_failure is not None:
                repair.update(outcome="INVALID_REPAIR_RESPONSE", invalid_reason="SERVER_CHECK_FAILED",
                              repaired_deterministic_validation=repaired["deterministic_validation"],
                              repaired_review_statuses=rechecked.get("review_statuses"))
                cycle_review_capture.record_processing({
                    "kind": "repair_candidate", "candidate_checksum": repaired["candidate_checksum"],
                    "status": "FAIL", "code": "SERVER_CHECK_FAILED", "path": period_failure["path"],
                }, attempt_id=repair_attempt_id)
            else:
                generation, tested = repaired, rechecked
                if (strict_supplements and observe_supplements is not None
                        and (original_supplements or repaired["situation_supplements"])):
                    observe_supplements(_merged_supplements(original_supplements, repaired["situation_supplements"],
                                                            preserve_final_order=True))
                if battery_review:
                    repair["outcome"] = tested["aggregation"]["status"]
    compiled_case = None
    execution_rules = None
    aggregation = tested["aggregation"]
    provider_call_unavailable = any(review_policy.unavailable_calls(tested, repair))
    review_dispatch_failed = not tested.get("review_skipped") and not review_dispatches_match(
        tested, candidate_sha256=generation["candidate_checksum"],
        review_round=review_policy.review_round(repair), operation_id=snapshot["operation_id"],
    )
    compilation_error = None
    if not (aggregation["deterministic_failures"] or aggregation["deterministic_protocol_errors"]
            or (standard_mode and provider_call_unavailable)):
        try:
            compiled_case, execution_rules = _compile_prepared_candidate(
                snapshot, generation, functional_package, runtime_package,
            )
        except Exception as exc:
            # Keep completed reviews available even when the compiler itself fails.
            compilation_error = {"stage": "compilation", "code": "M5_FUNCTIONAL_COMPILATION_FAILED",
                                 "error": str(exc) or type(exc).__name__}
    admission = review_policy.decision(
        frozen_rule, aggregation, candidate=generation["candidate_as"],
        candidate_checksum=generation["candidate_checksum"], compilation_error=compilation_error,
        review_dispatch_failed=review_dispatch_failed, provider_call_unavailable=provider_call_unavailable,
    )
    admitted = admission["actual"]["admitted"]
    return {"schema_version": 1, "input_snapshot_checksum": checksum(snapshot),
            "candidate_as": generation["candidate_as"], "candidate_checksum": generation["candidate_checksum"],
            "author_content_binding": generation["author_content_binding"],
            "deterministic_validation": generation["deterministic_validation"],
            "generation_operation": generation["provider_operation"], "tester": tested,
            "repair": repair,
            **({"situation_supplements": _merged_supplements(original_supplements, generation["situation_supplements"],
                                                            preserve_final_order=strict_supplements)}
               if original_supplements is not None else {}),
            "admission_decision": admission, "admitted_for_participant": admitted,
            "compiled_case": compiled_case if admitted else None,
            "execution_rules": execution_rules if admitted else None}


def _compile_prepared_candidate(snapshot: dict, generation: dict, functional_package: Path,
                                runtime_package: Path) -> tuple[dict, dict]:
    candidate, version = generation["candidate_as"], generation["candidate_checksum"]
    if "battery_scenario" in snapshot:
        from Api.m5_battery_contract import compile_candidate

        return compile_candidate(snapshot, candidate, version)
    if "as_contract" in snapshot:
        return passport_generation.compile_candidate(snapshot, candidate, version)
    compiler = (snapshot["refs"].get("package") or {}).get("compiler") or {}
    compiled = compile_case_values(
        case=snapshot["case"], situation=candidate,
        case_source_name=Path(snapshot["refs"]["case"]["path"]).name,
        case_source_checksum=snapshot["refs"]["case"]["sha256"],
        as_source_name=f"generated-{version}.json", as_source_checksum=version,
        source_schema_profile=compiler.get("source_schema_profile") or "functional-personalization-indicator-v1",
    )
    package_cases = _read(functional_package / "case-package.json")["cases"]
    package_version = _read(functional_package / "manifest.json")["version"]
    runtime_bindings = load_runtime_rule_package(
        runtime_package, package_cases, expected_case_package_version=package_version,
    )["bindings"]
    return compiled, build_execution_rules([compiled], runtime_bindings)


def _merged_supplements(original: list | None, final: list | None, *, preserve_final_order: bool = False) -> list:
    items = {row["key"]: {**row, "removed": True} for row in original or []}
    final_items = {row["key"]: row for row in final or []}
    if preserve_final_order:
        return [*final_items.values(), *(row for key, row in items.items() if key not in final_items)]
    items.update(final_items)
    return list(items.values())


def review_dispatches_match(tester: dict, *, candidate_sha256: str, review_round: int,
                            operation_id: str | None = None) -> bool:
    protocol_version = tester.get("protocol", {}).get("version")
    package_version = SERVER_BOUND_REVIEW_PACKAGES.get(protocol_version)
    if package_version is None:
        return True
    package = tester.get("review_source", {}).get("review_package")
    if not isinstance(package, dict) or package.get("version") != package_version:
        return False
    for reviewer, trace_key in (("tester", "provider_operation"), ("challenger", "challenger_operation")):
        batches = tester.get(trace_key, {}).get("batches") or []
        if not batches:
            return False
        for batch in batches:
            calls = batch.get("calls") or []
            if len(calls) not in {1, 2}:
                return False
            dispatch = {
                "operation_id": operation_id or batch["operation_id"].split(":" + reviewer + ":", 1)[0],
                "reviewer": reviewer, "round": review_round, "batch_no": batch["batch_no"],
                "candidate_sha256": candidate_sha256, "package": package,
            }
            check_ids = batch["required_check_ids"]
            request_id = batch["operation_id"]
            clarification = batch.get("clarification")
            sent = batch.get("sent", {}).get("messages")
            if clarification is not None:
                unavailable = clarification.get("error") == "REVIEW_CLARIFICATION_UNAVAILABLE"
                if (len(calls) != (1 if unavailable else 2) or not tester["review_source"].get("response_contract")
                        or batch["input_checksum"] != calls[0].get("input_checksum")
                        or not _review_call_matches(calls[0], sent, dispatch, check_ids, request_id, 1)):
                    return False
                if unavailable:
                    requested = clarification.get("request_messages")
                    actual = (clarification.get("sent") or {}).get("messages")
                    if requested is not None and actual is not None and actual != requested:
                        return False
                    continue
                scoped_ids = (calls[1].get("review_dispatch") or {}).get("check_ids")
                if (not isinstance(scoped_ids, list) or not scoped_ids
                        or scoped_ids != [key for key in check_ids if key in scoped_ids]
                        or not _review_call_matches(
                            calls[1], clarification.get("sent", {}).get("messages"), dispatch, scoped_ids,
                            request_id + review_clarification.CLARIFICATION_SUFFIX, 2,
                        )):
                    return False
            elif not _review_call_matches(calls[-1], sent, dispatch, check_ids,
                                          request_id + (":json-retry" if len(calls) == 2 else ""), len(calls)):
                return False
    return True


def _review_call_matches(call: dict, sent: list | None, dispatch: dict, check_ids: list[str],
                         request_id: str, attempt: int) -> bool:
    response = call.get("response_content")
    if call.get("call_error") == review_policy.REVIEW_CALL_UNAVAILABLE:
        sent = call.get("request_messages")
        response_matches = (response is None and call.get("request_id") == request_id
                            and bool(call.get("error_category")) and call.get("review_binding_matches") is not False)
    else:
        response_matches = (isinstance(response, str) and call.get("review_binding_matches") is True
                            and call.get("response_sha256") == checksum(response.encode("utf-8")))
    return (isinstance(sent, list) and response_matches
            and _message_fingerprint(sent)[0] == call.get("input_checksum")
            and call.get("review_dispatch") == {
                **dispatch, "check_ids": check_ids, "request_id": request_id,
                "attempt": attempt, "request_sha256": call["input_checksum"],
            })


def _replay_review_response(call: dict, definitions: list[dict]) -> Any:
    if call.get("call_error") == review_policy.REVIEW_CALL_UNAVAILABLE:
        return _review_error(definitions, review_policy.REVIEW_CALL_UNAVAILABLE)
    try:
        return json.loads(call["response_content"])
    except json.JSONDecodeError:
        return _review_error(definitions, REVIEW_JSON_INVALID)


def archived_diagnostic_review_matches(refs: dict, protocol: dict) -> bool:
    """The v3 QA hand-off froze the scenario but used the general review format."""
    directory = passport_generation.AS_PACKAGE.with_name("v3")
    _, _, package_refs = passport_generation.read_as_package(directory)
    if any(refs.get(key) != ref for key, ref in package_refs.items()):
        return False
    expected = load_protocol(directory / "tester-protocol.json")
    return protocol == {key: expected[key] for key in ("id", "version", "checksum")}


def frozen_battery_review_plan(source: dict, *, cycle: dict | None = None,
                               case_version: dict | None = None, evidence_scope: dict | None = None) -> dict:
    """Rebuild applicability for pre-existing traces using only pinned server inputs."""
    from Api import m5_battery_contract, m5_battery_review, m5_specialist_policy
    from Api.cycle_execution_manifest import (
        BATTERY_V04_SCENARIO_REFS, M5_BATTERY_REVIEW_PACKAGE, M5_REVIEW_RESPONSE_PACKAGE,
        M5_SPEC02_MATERIAL_RULES, M5_SPEC02_MATERIAL_RULES_V1, M5_SPEC02_MATERIAL_RULES_V2, M5_SPEC02_MATERIAL_RULES_V3,
        M5_SPEC02_MATERIAL_RULES_V4, M5_SPEC02_MATERIAL_RULES_V5, M5_SPEC02_MATERIAL_RULES_V6, M5_SPEC02_MATERIAL_RULES_V7,
        STUDENT_BATTERY_BANK_VERSION,
        battery_pilot_review_path, battery_scenario_path, resolve_cycle_dependency, resolve_participant_grounding,
        resolve_review_response, resolve_spec02_material_rules, resolve_specialist_preparation_policy,
    )

    refs = source["refs"]
    policy_ref = refs.get(m5_specialist_policy.DEPENDENCY)
    if cycle is None:
        specialist_policy = m5_specialist_policy.load(policy_ref) if policy_ref is not None else None
    else:
        specialist_policy = resolve_specialist_preparation_policy(cycle)
        if policy_ref != (specialist_policy["ref"] if specialist_policy is not None else None):
            raise ValueError(m5_specialist_policy.ERROR)
    package = refs["protocol_package"]
    projected = source["case_version"]
    if cycle is None:
        # Standalone checks of saved traces have the same immutable package references.
        as_path = ROOT / (M5_BATTERY_REVIEW_PACKAGE if package["version"] == "4.0.0"
                          else battery_pilot_review_path(package))
        scenario_ref = refs["battery_scenario"]
        scenario_path = ROOT / battery_scenario_path(
            refs["package"]["version"],
            scenario_ref if scenario_ref["version"] in BATTERY_V04_SCENARIO_REFS
            or refs["package"]["version"].removesuffix(m5_battery_contract.PILOT_CASE_SUFFIX)
            in {"0.9", "0.10", STUDENT_BATTERY_BANK_VERSION} else None,
        )
        m2_path = passport_generation.M2
        pilot = projected["version"].endswith(m5_battery_contract.PILOT_CASE_SUFFIX)
        response_path = ROOT / M5_REVIEW_RESPONSE_PACKAGE if "review_response" in refs else None
        grounding_ref = refs.get("participant_grounding")
        grounding_path = participant_grounding.package_path(grounding_ref["version"]) if grounding_ref else None
        material_rules_ref = refs.get("spec02_material_rules") or {}
        path = material_rules_ref.get("path")
        material_rules_path = ROOT / path if path in (
            M5_SPEC02_MATERIAL_RULES_V1, M5_SPEC02_MATERIAL_RULES_V2, M5_SPEC02_MATERIAL_RULES_V3,
            M5_SPEC02_MATERIAL_RULES_V4, M5_SPEC02_MATERIAL_RULES_V5, M5_SPEC02_MATERIAL_RULES_V6,
            M5_SPEC02_MATERIAL_RULES_V7, M5_SPEC02_MATERIAL_RULES, *M5_SPEC02_FACT_RULE_PATHS,
        ) else None
    else:
        as_path = resolve_cycle_dependency(cycle, "m5_functional_as")
        scenario_path = resolve_cycle_dependency(cycle, "m5_battery_scenario")
        m2_path = resolve_cycle_dependency(cycle, "m2_methodology") / "methodology.json"
        response_path = resolve_review_response(cycle)
        grounding_path = resolve_participant_grounding(cycle)
        material_rules_path = resolve_spec02_material_rules(cycle)
        pilot = cycle["catalog_ref_json"].get("battery_pilot") is True
        if case_version != projected or runtime_checksum(case_version) != refs["case"]["case_version_checksum"]:
            raise ValueError("PILOT_PLAN_REVIEW_CASE_MISMATCH")

    _, _, package_refs = passport_generation.read_as_package(as_path)
    if any(refs.get(key) != value for key, value in package_refs.items()):
        raise ValueError("PILOT_PLAN_REVIEW_PROTOCOL_MISMATCH")
    protocol = load_protocol(as_path / "tester-protocol.json")
    if (protocol.get("scope") not in BATTERY_REVIEW_SCOPES
            or SERVER_BOUND_REVIEW_PACKAGES.get(protocol["version"], "4.0.0") != package["version"]):
        raise ValueError("PILOT_PLAN_REVIEW_PROTOCOL_MISMATCH")
    scenario = m5_battery_contract.load_scenario(projected, scenario_path, pilot=pilot)
    m2, m2_ref = passport_generation.load_m2(m2_path, passport_generation.SOURCE_MANIFEST)
    if scenario["ref"] != refs["battery_scenario"] or m2_ref != refs["m2"]:
        raise ValueError("PILOT_PLAN_REVIEW_SOURCE_MISMATCH")
    response_contract = review_clarification.load_response_contract(response_path) if response_path else None
    if refs.get("review_response") != response_contract or (
        response_contract and package["version"] not in {"7.0.0", "8.0.0", "9.0.0"}
    ):
        raise ValueError("PILOT_PLAN_REVIEW_RESPONSE_CONTRACT_MISMATCH")
    grounded_profile = source.get("grounded_profile")
    basis = source.get("participant_grounding")
    if grounding_path is not None:
        rules, grounding_ref = participant_grounding.load_package(grounding_path)
        if (refs.get("participant_grounding") != grounding_ref or not isinstance(grounded_profile, dict)
                or not isinstance(basis, dict) or package["version"] not in {"7.0.0", "9.0.0"}
                or (cycle is not None and refs["profile"]["sha256"] != cycle["profile_ref_json"]["checksum"])
                or participant_grounding.build(
                    grounded_profile, projected["case_id"], rules, work_task_bound="work_task" in scenario,
                    all_confirmed_work_fields=specialist_policy is not None,
                ) != basis):
            raise ValueError("PILOT_PLAN_PARTICIPANT_GROUNDING_MISMATCH")
    elif any(value is not None for value in (refs.get("participant_grounding"), grounded_profile, basis)):
        raise ValueError("PILOT_PLAN_PARTICIPANT_GROUNDING_MISMATCH")
    if refs.get("spec02_material_rules") != _spec02_material_rules_ref(material_rules_path, projected["case_id"]):
        raise ValueError("PILOT_PLAN_SPEC02_MATERIAL_RULES_MISMATCH")
    material_rules = _spec02_material_rules(source)
    if "work_task" in scenario or (specialist_policy and "profile_fit" in scenario):
        from Api.m5_battery_profile import verified_receipt

        work_profile = grounded_profile if grounded_profile is not None else source.get("work_task_profile")
        fit = source.get("work_task_profile_fit" if "work_task" in scenario else "specialist_profile_fit")
        if not isinstance(work_profile, dict) or not isinstance(fit, dict):
            raise ValueError("PILOT_PLAN_WORK_TASK_MISMATCH")
        stored_scope = refs.get("profile_evidence_scope")
        if evidence_scope is not None:
            from Api.m5_profile_references import validate_scope

            validate_scope(stored_scope)
        if stored_scope != evidence_scope:
            raise ValueError("PILOT_PLAN_WORK_TASK_MISMATCH")
        verified = verified_receipt(work_profile, scenario, fit, policy=specialist_policy, evidence_scope=evidence_scope)
        if (verified["status"] != "applicable" or refs.get("battery_profile_fit_checksum") != runtime_checksum(verified)
                or (cycle is not None and refs["profile"]["sha256"] != cycle["profile_ref_json"]["checksum"])):
            raise ValueError("PILOT_PLAN_WORK_TASK_MISMATCH")
        if "work_task" in scenario:
            work_task = source.get("work_task")
            if work_task != {"passport_ref": scenario["work_task"]["passport_ref"],
                             **verified["work_task_review"]["task"]}:
                raise ValueError("PILOT_PLAN_WORK_TASK_MISMATCH")
    elif any(key in source for key in ("work_task", "work_task_profile", "work_task_profile_fit")):
        raise ValueError("PILOT_PLAN_WORK_TASK_MISMATCH")
    plan = m5_battery_review.build_plan(
        {**source, "battery_scenario": scenario, "battery_pilot": pilot},
        protocol, as_path / "case-content-contract.json", m2, material_rules=material_rules,
    )
    if "work_task" in scenario:
        plan["work_task_payload"] = {"work_task": work_task}
    if material_rules and "facts" in material_rules:
        plan["spec02_records"] = m5_spec02_facts.validated_records(
            material_rules, source.get(m5_spec02_facts.SNAPSHOT_KEY),
            source=refs["spec02_material_rules"], case_version=projected["version"],
            cycle_id=str(cycle["cycle_id"]) if cycle is not None else None,
        )
        if "p00_record_refs" in material_rules:
            plan["spec02_p00"] = m5_spec02_facts.p00_sources(material_rules, grounded_profile, basis)
    if response_contract:
        plan["review_instruction"] = _frozen_file({"refs": response_contract}, "instruction").read_text(encoding="utf-8")
    if grounding_path is not None:
        plan["participant_grounding_review"] = _frozen_file({"refs": grounding_ref}, "review").read_text(encoding="utf-8")
        plan["participant_grounding_payload"] = {"profile": grounded_profile, "participant_grounding": basis}
    return plan


def bound_review_results_match(plan: dict, definitions: list[dict], records: list[dict],
                               batches: list[dict], *, reviewer: str, candidate: dict,
                               candidate_sha256: str, package: dict, deterministic: dict) -> bool:
    """Check that normalized role results belong to the terminal candidate and receipts."""
    by_id = {item["check_id"]: item for item in definitions}
    record_by_id = {item["check_id"]: item for item in records}
    if len(records) != len(by_id) or record_by_id.keys() != by_id.keys():
        return False
    spec02_records = plan.get("spec02_records")
    review_basis = {"candidate_as": candidate, "missing_required_paths": deterministic.get("missing_required_paths", ()),
                    **{key: plan[key] for key in ("spec02_records", "spec02_p00") if key in plan}}
    raw_checks = []
    for batch in batches:
        for check_id in batch["required_check_ids"]:
            result = record_by_id[check_id]
            if (result.get("status") == "NOT_APPLICABLE"
                    or any(result.get(key) != value for key, value in by_id[check_id].items())
                    or any(result.get(key) != value for key, value in {
                        "reviewer": reviewer, "candidate_checksum": candidate_sha256,
                        "as_version": candidate["Version"], "review_package": package,
                        "operation_id": batch["operation_id"], "batch_no": batch["batch_no"],
                    }.items())):
                return False
        if plan["protocol"]["version"] in SERVER_BOUND_REVIEW_PACKAGES:
            batch_definitions = [by_id[key] for key in batch["required_check_ids"]]
            calls = batch["calls"]
            clarification = batch.get("clarification")
            try:
                instruction = plan.get("review_instruction")
                initial_messages = batch["sent"].get("messages") or calls[-1]["request_messages"]
                if work_task_payload := plan.get("work_task_payload"):
                    if not participant_grounding.sent_with_basis(initial_messages, work_task_payload):
                        return False
                grounding_review = plan.get("participant_grounding_review")
                if grounding_review is not None and (
                    {"role": "system", "content": grounding_review} not in initial_messages
                    or not participant_grounding.sent_with_basis(initial_messages, plan["participant_grounding_payload"])
                ):
                    return False
                if instruction is not None and {"role": "system", "content": instruction} not in initial_messages:
                    return False
                if spec02_records:
                    p00 = plan.get("spec02_p00")
                    paragraphs = m5_spec02_facts.review_paragraphs(candidate, spec02_records, p00, batch_definitions)
                    options = m5_spec02_facts.review_profile_evidence(p00, batch_definitions)
                    if not m5_spec02_facts.sent_with_records(
                        initial_messages, spec02_records, candidate=candidate, p00=p00,
                        p00_paragraph_sources=paragraphs, p00_profile_evidence_options=options,
                    ):
                        return False
                raw = _replay_review_response(calls[0 if clarification else -1], batch_definitions)
                rows = _bound_batch_checks(raw, batch_definitions)
                if clarification:
                    batch_plan = {**plan, "required_checks": batch_definitions, "not_applicable_checks": []}
                    messages, scope = review_clarification.clarification_messages(
                        batch_plan, rows, call=calls[0], initial_messages=initial_messages,
                        review_basis=review_basis, instruction=plan["review_instruction"], grounding_review=grounding_review,
                    )
                    scope_ids = [item["check_id"] for item in scope]
                    if not scope_ids:
                        return False
                    if clarification.get("error") == "REVIEW_CLARIFICATION_UNAVAILABLE":
                        if messages != clarification.get("request_messages"):
                            return False
                        accepted = []
                    else:
                        if (scope_ids != calls[1]["review_dispatch"]["check_ids"]
                                or messages != clarification["sent"]["messages"]):
                            return False
                        rows, accepted = review_clarification.apply_clarification(
                            rows, _replay_review_response(calls[1], scope), messages, batch_plan, scope,
                            review_basis=review_basis, reviewer=reviewer,
                        )
                    if accepted != clarification.get("accepted_check_ids"):
                        return False
            except (json.JSONDecodeError, KeyError, IndexError, TypeError):
                return False
            raw_checks.extend(rows)

    if plan["protocol"]["version"] not in SERVER_BOUND_REVIEW_PACKAGES:
        return True
    normalized = normalize_results(
        {**plan, "required_checks": definitions, "not_applicable_checks": []}, raw_checks,
        **review_basis, reviewer=reviewer,
    )
    receipt_fields = {"reviewer", "candidate_checksum", "as_version", "review_package", "operation_id", "batch_no"}
    return all(item == {key: value for key, value in record_by_id[item["check_id"]].items() if key not in receipt_fields}
               for item in normalized)


def build_persistence_trace(snapshot: dict[str, Any], prepared: dict[str, Any], *,
                            cycle_id: str | None = None) -> dict[str, Any]:
    """Build the immutable PM-03 -> PM-04 hand-off kept in the AS snapshot."""
    if checksum(snapshot) != prepared.get("input_snapshot_checksum"):
        raise ValueError("M5_FUNCTIONAL_INPUT_SNAPSHOT_MISMATCH")
    candidate = prepared.get("candidate_as")
    if not isinstance(candidate, dict) or checksum(candidate) != prepared.get("candidate_checksum"):
        raise ValueError("M5_FUNCTIONAL_CANDIDATE_SNAPSHOT_MISMATCH")
    supplement_receipt = None
    from Api.m5_specialist_supplements import bind_sources, rules_for

    if rules_for(snapshot) is not None:
        rows = [row for row in prepared["situation_supplements"] if not row.get("removed")]
        supplement_receipt = bind_sources(snapshot, candidate, rows)
    verified_spec02_package = "spec02_records" in snapshot or "work_task" in snapshot
    if verified_spec02_package and not m5_spec02_facts.presentation_matches(
        candidate, (prepared.get("compiled_case") or {}).get("participant_presentation", {}),
        numbered="work_task" in snapshot,
    ):
        raise ValueError("M5_SPEC02_PARTICIPANT_MATERIAL_MISMATCH")
    tester = prepared.get("tester") or {}
    if "as_contract" in snapshot and (
        tester.get("candidate_checksum") != prepared["candidate_checksum"]
        or tester.get("reviewed_candidate_checksum") != prepared["candidate_checksum"]
    ):
        raise ValueError("M5_FUNCTIONAL_REVIEWED_CANDIDATE_MISMATCH")
    if not isinstance(tester.get("provider_operation", {}).get("input_checksum"), str):
        raise ValueError("M5_FUNCTIONAL_TESTER_INPUT_TRACE_REQUIRED")
    if (snapshot.get("applicability_plan", {}).get("protocol", {}).get("version") in SERVER_BOUND_REVIEW_PACKAGES
            and tester.get("protocol") != snapshot["applicability_plan"]["protocol"]):
        raise ValueError("M5_FUNCTIONAL_REVIEW_PROTOCOL_MISMATCH")
    if not review_dispatches_match(tester, candidate_sha256=prepared["candidate_checksum"],
                                   review_round=review_policy.review_round(prepared.get("repair")),
                                   operation_id=snapshot["operation_id"]):
        raise ValueError("M5_FUNCTIONAL_REVIEW_DISPATCH_MISMATCH")
    layers = candidate.get(INDICATOR_LAYER_FIELD)
    trace = {
        "schema_version": 3 if isinstance(layers, dict) else 2,
        "input_snapshot_checksum": prepared["input_snapshot_checksum"],
        "source_snapshot": {
            "case": snapshot["case"],
            **({"case_version": snapshot["case_version"]} if "as_contract" in snapshot
               else {"author_as_example": snapshot["author_as_example"]}),
            **({"event_material_delivery": snapshot["event_material_delivery"]}
               if "event_material_delivery" in snapshot else {}),
            "refs": snapshot["refs"],
            "profile_checksum": snapshot["refs"]["profile"]["sha256"],
            **({m5_spec02_facts.SNAPSHOT_KEY: snapshot[m5_spec02_facts.SNAPSHOT_KEY]}
               if m5_spec02_facts.SNAPSHOT_KEY in snapshot else {}),
            **({"participant_grounding": snapshot["participant_grounding"], "grounded_profile": snapshot["profile"]}
               if "participant_grounding" in snapshot else {}),
            **({"work_task": snapshot["work_task"], "work_task_profile_fit": snapshot["work_task_profile_fit"]}
               if "work_task" in snapshot else {}),
            **({"specialist_profile_fit": snapshot["specialist_profile_fit"]}
               if "specialist_profile_fit" in snapshot else {}),
            **({"work_task_profile": snapshot["profile"]}
               if "work_task" in snapshot and "participant_grounding" not in snapshot else {}),
        },
        "accepted_as": candidate,
        **({"situation_supplements": supplement_receipt,
            "situation_supplements_checksum": checksum(supplement_receipt)} if supplement_receipt is not None else {}),
        "candidate_checksum": prepared["candidate_checksum"],
        "author_content_binding": prepared["author_content_binding"],
        "compiled_case_checksum": runtime_checksum(prepared["compiled_case"]),
        "execution_rules_checksum": runtime_checksum(prepared["execution_rules"]),
        "deterministic_validation": prepared["deterministic_validation"],
        "generation_operation": prepared["generation_operation"],
        "repair": prepared.get("repair"),
        "tester": tester,
        "tester_input_checksum": tester["provider_operation"]["input_checksum"],
        "admitted_for_participant": prepared["admitted_for_participant"],
        **({"admission_decision": prepared["admission_decision"]} if "admission_decision" in prepared else {}),
        **({"cycle_id": cycle_id} if cycle_id is not None else {}),
    }
    if isinstance(layers, dict):
        trace["indicator_target_layers"] = layers
        trace["indicator_target_layers_checksum"] = checksum(layers)
    if m5_specialist_supplements.strict_contract(snapshot):
        from Api.assessment_start_readiness import strict_supplement_receipt_gate

        shape = m5_specialist_supplements.response_shape(list(snapshot["as_contract"]["fields"]))
        strict_supplement_receipt_gate(trace, shape=shape, operation_id=snapshot["operation_id"])
    return trace
