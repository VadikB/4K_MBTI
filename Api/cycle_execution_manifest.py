from __future__ import annotations

import hashlib
import json
import tomllib
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping


ROOT = Path(__file__).resolve().parents[1]
SCHEMA_VERSION = 2
CHECKSUM_KIND = "sha256-canonical-json-v1"
CONTENT_CHECKSUM_KIND = "sha256-raw-bytes-v1"
M5_FUNCTIONAL_AS_PACKAGE = "assessment_definitions/prompts/m5_functional_passport/v3"
M5_BATTERY_PILOT_REVIEW_PACKAGE = "assessment_definitions/prompts/m5_functional_passport/v5"
M5_BATTERY_PILOT_REVIEW_PACKAGES = {
    "5.0.0": M5_BATTERY_PILOT_REVIEW_PACKAGE,
    "6.0.0": "assessment_definitions/prompts/m5_functional_passport/v6",
    "7.0.0": "assessment_definitions/prompts/m5_functional_passport/v7",
    "8.0.0": "assessment_definitions/prompts/m5_functional_passport/v8",
    "9.0.0": "assessment_definitions/prompts/m5_functional_passport/v9",
}
M5_BATTERY_REVIEW_PACKAGE = "assessment_definitions/prompts/m5_functional_passport/v4"
M5_REVIEW_RESPONSE_PACKAGE = "assessment_definitions/prompts/m5_review_response/v1"
M5_REVIEW_RESPONSE_DEPENDENCY = "m5_review_response"
M5_PARTICIPANT_GROUNDING_PACKAGE = "assessment_definitions/prompts/m5_participant_grounding/v2"
M5_PARTICIPANT_GROUNDING_PACKAGES = {
    "1.0.0": "assessment_definitions/prompts/m5_participant_grounding/v1",
    "2.0.0": M5_PARTICIPANT_GROUNDING_PACKAGE,
}
M5_PARTICIPANT_GROUNDING_DEPENDENCY = "m5_participant_grounding"
M5_SPEC02_MATERIAL_RULES_V1 = "assessment_definitions/prompts/m5_spec02_materials/v1/rules.json"
M5_SPEC02_MATERIAL_RULES_V2 = "assessment_definitions/prompts/m5_spec02_materials/v2/rules.json"
M5_SPEC02_MATERIAL_RULES_V3 = "assessment_definitions/prompts/m5_spec02_materials/v3/rules.json"
M5_SPEC02_MATERIAL_RULES_V4 = "assessment_definitions/prompts/m5_spec02_materials/v4/rules.json"
M5_SPEC02_MATERIAL_RULES_V5 = "assessment_definitions/prompts/m5_spec02_materials/v5/rules.json"
M5_SPEC02_MATERIAL_RULES_V6 = "assessment_definitions/prompts/m5_spec02_materials/v6/rules.json"
M5_SPEC02_MATERIAL_RULES_V7 = "assessment_definitions/prompts/m5_spec02_materials/v7/rules.json"
M5_SPEC02_MATERIAL_RULES = "assessment_definitions/prompts/m5_spec02_materials/v8/rules.json"
M5_SPEC02_FACT_RULES_V9 = "assessment_definitions/prompts/m5_spec02_materials/v9/rules.json"
M5_SPEC02_FACT_RULES_V10 = "assessment_definitions/prompts/m5_spec02_materials/v10/rules.json"
M5_SPEC02_FACT_RULES_V11 = "assessment_definitions/prompts/m5_spec02_materials/v11/rules.json"
M5_SPEC02_FACT_RULES_V12 = "assessment_definitions/prompts/m5_spec02_materials/v12/rules.json"
M5_SPEC02_FACT_RULES = "assessment_definitions/prompts/m5_spec02_materials/v13/rules.json"
M5_SPEC02_FACT_RULE_PATHS = (
    M5_SPEC02_FACT_RULES_V9, M5_SPEC02_FACT_RULES_V10, M5_SPEC02_FACT_RULES_V11, M5_SPEC02_FACT_RULES_V12,
    M5_SPEC02_FACT_RULES,
)
M5_SPEC02_M02_SLOT_RULE_PATHS = (M5_SPEC02_FACT_RULES_V11, M5_SPEC02_FACT_RULES_V12, M5_SPEC02_FACT_RULES)
M5_SPEC02_MATERIAL_RULES_DEPENDENCY = "m5_spec02_material_rules"
M6_FINAL_ASSESSMENT_DEPENDENCY = "m6_final_indicator_assessment"
PROJECT_ROLE_PROMPT = "assessment_definitions/prompts/m5_educational_role_interactions/v1/prompt.md"
BATTERY_CASE_PACKAGE = "assessment_definitions/cases/competencies_4k/functional-personalization/0.7"
BATTERY_RULE_PACKAGE = "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.5.0"
BATTERY_V04_CASE_PACKAGE = "assessment_definitions/cases/competencies_4k/functional-personalization/0.8"
BATTERY_V04_RULE_PACKAGE = "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.7.0"
BATTERY_V04_SCENARIO_PACKAGE = "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.8.0"
BATTERY_V04_SCENARIO_PATCH = "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.8.1"
BATTERY_V04_SCENARIO_182 = "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.8.2"
BATTERY_V04_SCENARIO_183 = "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.8.3"
BATTERY_V04_SCENARIO_CURRENT = "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.8.4"
BATTERY_V04_SCENARIO_REFS = {
    "1.8.1": BATTERY_V04_SCENARIO_PATCH, "1.8.2": BATTERY_V04_SCENARIO_182,
    "1.8.3": BATTERY_V04_SCENARIO_183, "1.8.4": BATTERY_V04_SCENARIO_CURRENT,
}

BATTERY_V06_CASE_PACKAGE = "assessment_definitions/cases/competencies_4k/functional-personalization/0.9"
BATTERY_V06_RULE_PACKAGE = "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.9.0"
BATTERY_V06_SCENARIO_INITIAL = "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.10.0"
BATTERY_V06_SCENARIO_ARITHMETIC = "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.10.1"
BATTERY_V06_SCENARIO_TIMING = "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.10.2"
BATTERY_V06_SCENARIO_DOCUMENTS = "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.10.3"
BATTERY_V06_SCENARIO_PACKAGE = "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.10.4"
BATTERY_V06_SCENARIO_REFS = {
    "1.10.0": BATTERY_V06_SCENARIO_INITIAL,
    "1.10.1": BATTERY_V06_SCENARIO_ARITHMETIC,
    "1.10.2": BATTERY_V06_SCENARIO_TIMING,
    "1.10.3": BATTERY_V06_SCENARIO_DOCUMENTS,
    "1.10.4": BATTERY_V06_SCENARIO_PACKAGE,
}

BATTERY_V07_CASE_PACKAGE = "assessment_definitions/cases/competencies_4k/functional-personalization/0.10"
BATTERY_V07_RULE_PACKAGE = "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.13.0"
BATTERY_V07_SCENARIO_PACKAGE = "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.11.1"
BATTERY_V07_REVIEW_PACKAGE = M5_BATTERY_PILOT_REVIEW_PACKAGES["9.0.0"]

STUDENT_BATTERY_BANK_VERSION = "0.2-student"
STUDENT_BATTERY_CASE_PACKAGE = "assessment_definitions/cases/competencies_4k/student-battery/0.2-student"
STUDENT_BATTERY_RUNTIME_PACKAGE = "assessment_definitions/cases/competencies_4k/student-battery-runtime/1.11.0"
STUDENT_BATTERY_SCENARIO_PACKAGE = "assessment_definitions/cases/competencies_4k/student-battery-runtime/1.12.0"
STUDENT_BATTERY_REVIEW_PACKAGE = M5_BATTERY_PILOT_REVIEW_PACKAGES["8.0.0"]

# Logical names are part of the persisted contract. Paths always identify an
# immutable, versioned publication; callers must never replace them with latest/current.
DEFAULT_DEPENDENCIES: dict[str, str] = {
    "source_set": "docs/methodology/source-sets/2026-10-01",
    "m2_methodology": "assessment_definitions/methodologies/competencies_4k/1.1",
    "m3_role_profiles": "assessment_definitions/role_profiles/competencies_4k/1.1",
    "m4_context": "assessment_definitions/contexts/competencies_4k/1.1",
    "m5_case_catalog": "assessment_definitions/cases/competencies_4k/1.1",
    "m5_functional_as": M5_FUNCTIONAL_AS_PACKAGE,
    "m5_semantic_decision": "assessment_definitions/prompts/m5_semantic_decision/v2",
    "m5_character_response": "assessment_definitions/prompts/m5_character_response/v2",
    "m5_technical_c45": "assessment_definitions/prompts/m5_technical_c45/v1",
    "m6_evidence": "assessment_definitions/prompts/m6_evidence/v1.0.4",
    "m6_indicator_assessment": "assessment_definitions/prompts/m6_indicator_assessment/v1.0.1",
    M6_FINAL_ASSESSMENT_DEPENDENCY: "assessment_definitions/prompts/m6_indicator_assessment/v1.0.2",
    "m6_substantive_admission": "assessment_definitions/prompts/m6_substantive_admission/v2",
    "m6_cycle_aggregation": "assessment_definitions/aggregation/m6_cycle_aggregation/v1",
    "m7_cycle_plan": "assessment_definitions/planning/m7_cycle_plan/v1",
    "m7_return_integration": "assessment_definitions/planning/m7_return_integration/v2",
    "m7_clarification": "assessment_definitions/prompts/m7_assessment_clarification/v1",
    "m8_descriptive_report": "assessment_definitions/prompts/m8_descriptive_report/v2",
    "m8_report_projection": "assessment_definitions/reports/m8_basic_report/v1_5",
    "m8_recommendations": "assessment_definitions/recommendations/m8/v1_2",
    "provider_contract": "assessment_definitions/providers/deepseek/v1",
}

# Schema v1 predated these explicit logical names. The compatibility map is
# intentionally closed and points only to the exact versioned publications that
# v1 consumers used; it is never consulted for schema v2 manifests.
LEGACY_V1_COMPATIBILITY: dict[str, str] = {
    "m5_semantic_decision": "assessment_definitions/prompts/m5_semantic_decision/v2",
    "m5_character_response": "assessment_definitions/prompts/m5_character_response/v2",
    "m5_technical_c45": "assessment_definitions/prompts/m5_technical_c45/v1",
    "m7_clarification": "assessment_definitions/prompts/m7_assessment_clarification/v1",
}


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def checksum(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _content_snapshot(path: Path, *, root: Path) -> dict[str, Any]:
    if not path.exists():
        raise ValueError(f"CYCLE_DEPENDENCY_UNAVAILABLE:{path.relative_to(root).as_posix()}")
    files = [path] if path.is_file() else sorted(item for item in path.rglob("*") if item.is_file())
    entries = [
        {
            "path": item.relative_to(root).as_posix(),
            "checksum": hashlib.sha256(item.read_bytes()).hexdigest(),
            "checksum_kind": CONTENT_CHECKSUM_KIND,
        }
        for item in files
    ]
    return {
        "path": path.relative_to(root).as_posix(),
        "kind": "file" if path.is_file() else "directory",
        "content_checksum": checksum(entries),
        "content_checksum_kind": CHECKSUM_KIND,
        "files": entries,
    }


def application_version(*, root: Path = ROOT) -> str:
    with (root / "pyproject.toml").open("rb") as source:
        return str(tomllib.load(source)["project"]["version"])


@lru_cache(maxsize=4)
def _dependency_snapshot(root: Path, dependency_items: tuple[tuple[str, str], ...]) -> dict[str, Any]:
    return {
        name: _content_snapshot(root / relative_path, root=root)
        for name, relative_path in dependency_items
    }


def battery_pilot_review_path(ref: Mapping[str, Any], *, root: Path = ROOT) -> str:
    version = ref.get("version") if isinstance(ref, Mapping) else None
    path = M5_BATTERY_PILOT_REVIEW_PACKAGES.get(version) if isinstance(version, str) else None
    recorded_path = ref.get("path") if path is not None else None
    if not isinstance(recorded_path, str) or recorded_path.replace("\\", "/") != path or ref.get("id") != "m5-functional-passport":
        raise ValueError("M5_BATTERY_PILOT_REVIEW_PACKAGE_INVALID")
    if ref.get("checksum") != hashlib.sha256((root / path / "manifest.json").read_bytes()).hexdigest():
        raise ValueError("M5_BATTERY_PILOT_REVIEW_PACKAGE_INVALID")
    return path


def battery_scenario_ref(path: str, *, root: Path = ROOT) -> dict[str, str]:
    raw = (root / path / "scenario-rules.json").read_bytes()
    value = json.loads(raw)
    return {"id": value["id"], "version": value["version"], "checksum": hashlib.sha256(raw).hexdigest()}


def battery_scenario_path(package_version: str, ref: Mapping[str, Any] | None = None, *, root: Path = ROOT) -> str:
    from Api.m5_battery_contract import PILOT_CASE_SUFFIX, RULE_PACKAGE

    source_version = package_version.removesuffix(PILOT_CASE_SUFFIX)
    paths = {
        "0.7": RULE_PACKAGE, "0.8": BATTERY_V04_SCENARIO_PACKAGE, "0.9": BATTERY_V06_SCENARIO_PACKAGE,
        "0.10": BATTERY_V07_SCENARIO_PACKAGE,
        STUDENT_BATTERY_BANK_VERSION: STUDENT_BATTERY_SCENARIO_PACKAGE,
    }
    if source_version not in paths:
        raise ValueError("M5_BATTERY_PACKAGE_VERSION_INVALID")
    if ref is not None:
        accepted_refs = {
            "0.8": BATTERY_V04_SCENARIO_REFS,
            "0.9": BATTERY_V06_SCENARIO_REFS,
            "0.10": {"1.11.1": BATTERY_V07_SCENARIO_PACKAGE},
            STUDENT_BATTERY_BANK_VERSION: {"1.12.0": STUDENT_BATTERY_SCENARIO_PACKAGE},
        }
        path = accepted_refs.get(source_version, {}).get(str(ref.get("version"))) if isinstance(ref, Mapping) else None
        if not path or ref != battery_scenario_ref(path, root=root):
            raise ValueError("M5_BATTERY_SCENARIO_REF_INVALID")
        return path
    return paths[source_version]


def build_manifest(
    *,
    profile_ref: Mapping[str, Any],
    selected_role_ref: Mapping[str, Any],
    target_set_checksum: str,
    parameter_sources: Mapping[str, Any],
    catalog_ref: Mapping[str, Any] | None,
    program_ref: Mapping[str, Any] | None = None,
    specialist_policy_ref: Mapping[str, Any] | None = None,
    project_role: Mapping[str, Any] | None = None,
    situation_review: Mapping[str, Any] | None = None,
    root: Path = ROOT,
    dependencies: Mapping[str, str] = DEFAULT_DEPENDENCIES,
) -> tuple[dict[str, Any], str]:
    from Api import m5_specialist_passport_catalog as specialist_passports

    specialist_passport_program = (program_ref is not None and
        (program_ref.get("code"), program_ref.get("version")) ==
        (specialist_passports.PROGRAM_CODE, specialist_passports.PROGRAM_VERSION))
    specialist_passport_catalog = (catalog_ref is not None and
        (catalog_ref.get("id"), catalog_ref.get("version")) ==
        (specialist_passports.CATALOG_ID, specialist_passports.CATALOG_VERSION))
    if specialist_passport_program or specialist_passport_catalog:
        if (not specialist_passport_program or not specialist_passport_catalog
                or catalog_ref.get("package_version") != specialist_passports.PACKAGE_VERSION
                or selected_role_ref.get("code") != "specialist_expert"
                or any(catalog_ref.get(key) for key in ("battery_pilot", "diagnostic_only", "scenario_ref"))
                or specialist_policy_ref is not None or project_role is not None):
            raise ValueError("M5_SPECIALIST_PASSPORT_BINDING_INVALID")
        dependencies = {key: value for key, value in dependencies.items() if key != "m5_functional_as"}
        dependencies["m5_specialist_passport_catalog"] = specialist_passports.CATALOG_PATH
    elif catalog_ref and (catalog_ref.get("diagnostic_only") is True or catalog_ref.get("battery_pilot") is True):
        from Api.m5_battery_contract import PILOT_CASE_SUFFIX

        pilot = catalog_ref.get("battery_pilot") is True
        package_version = catalog_ref["package_version"]
        scenario_path = battery_scenario_path(package_version, catalog_ref.get("scenario_ref"), root=root)
        source_version = package_version.removesuffix(PILOT_CASE_SUFFIX)
        case_path, runtime_path = {
            "0.7": (BATTERY_CASE_PACKAGE, BATTERY_RULE_PACKAGE),
            "0.8": (BATTERY_V04_CASE_PACKAGE, BATTERY_V04_RULE_PACKAGE),
            "0.9": (BATTERY_V06_CASE_PACKAGE, BATTERY_V06_RULE_PACKAGE),
            "0.10": (BATTERY_V07_CASE_PACKAGE, BATTERY_V07_RULE_PACKAGE),
            STUDENT_BATTERY_BANK_VERSION: (STUDENT_BATTERY_CASE_PACKAGE, STUDENT_BATTERY_RUNTIME_PACKAGE),
        }[source_version]
        student = source_version == STUDENT_BATTERY_BANK_VERSION
        requires_v7_review = source_version in {"0.8", "0.9"}
        requires_v9_review = source_version == "0.10"
        if student and (catalog_ref.get("scenario_ref") is None or selected_role_ref.get("code") != "student"):
            raise ValueError("M5_STUDENT_BATTERY_SOURCE_INVALID")
        if requires_v9_review and (catalog_ref.get("scenario_ref") is None or selected_role_ref.get("code") != "specialist_expert"):
            raise ValueError("M5_BATTERY_V07_SOURCE_INVALID")
        dependencies = {**dependencies, "m5_functional_package": case_path, "m5_functional_runtime": runtime_path}
        if pilot or catalog_ref.get("scenario_test_route"):
            review_v7 = M5_BATTERY_PILOT_REVIEW_PACKAGES["7.0.0"]
            if pilot:
                review_path = (battery_pilot_review_path(catalog_ref["review_package"], root=root)
                               if "review_package" in catalog_ref else M5_BATTERY_PILOT_REVIEW_PACKAGE)
                if (student != (review_path == STUDENT_BATTERY_REVIEW_PACKAGE)
                        or requires_v7_review != (review_path == review_v7)
                        or requires_v9_review != (review_path == BATTERY_V07_REVIEW_PACKAGE)):
                    raise ValueError("M5_BATTERY_PILOT_REVIEW_PACKAGE_INVALID")
            else:
                review_path = (STUDENT_BATTERY_REVIEW_PACKAGE if student else
                               BATTERY_V07_REVIEW_PACKAGE if requires_v9_review else
                               review_v7 if requires_v7_review else M5_BATTERY_REVIEW_PACKAGE)
            dependencies.update(m5_battery_scenario=scenario_path, m5_functional_as=review_path)
            if review_path in {review_v7, STUDENT_BATTERY_REVIEW_PACKAGE, BATTERY_V07_REVIEW_PACKAGE}:
                dependencies[M5_REVIEW_RESPONSE_DEPENDENCY] = M5_REVIEW_RESPONSE_PACKAGE
            if pilot and review_path in {review_v7, BATTERY_V07_REVIEW_PACKAGE}:
                dependencies[M5_PARTICIPANT_GROUNDING_DEPENDENCY] = M5_PARTICIPANT_GROUNDING_PACKAGE
                if source_version == "0.9":
                    corporate_spec02 = (
                        program_ref is not None
                        and (program_ref.get("code"), program_ref.get("version")) == ("specialist_pilot", "2.1")
                        and (catalog_ref.get("id"), catalog_ref.get("version"), package_version)
                        == ("specialist-pilot", "1.4.5", "0.9-pilot.1")
                    )
                    dependencies[M5_SPEC02_MATERIAL_RULES_DEPENDENCY] = (
                        M5_SPEC02_FACT_RULES if corporate_spec02 else M5_SPEC02_MATERIAL_RULES
                    )
    if project_role is not None:
        dependencies = {**dependencies, "m5_educational_role_interactions": PROJECT_ROLE_PROMPT}
    if specialist_policy_ref is not None:
        from Api import m5_specialist_policy

        if (program_ref is None or catalog_ref is None
                or specialist_policy_ref != m5_specialist_policy.binding_ref(
                    program_ref, catalog_ref, root=root, version=specialist_policy_ref.get("version"),
                )):
            raise ValueError(m5_specialist_policy.ERROR)
        dependencies = {**dependencies, m5_specialist_policy.DEPENDENCY: specialist_policy_ref["path"]}
    snapshot = deepcopy(_dependency_snapshot(root, tuple(sorted(dependencies.items()))))
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "application_version": application_version(root=root),
        "application_version_role": "deployment_trace_only",
        "canonicalization": CHECKSUM_KIND,
        "dependencies": snapshot,
        "runtime_refs": {
            "profile_ref": dict(profile_ref),
            "selected_role_ref": dict(selected_role_ref),
            "target_set_checksum": target_set_checksum,
            "parameter_sources": dict(parameter_sources),
            "catalog_ref": dict(catalog_ref) if catalog_ref else None,
            **({"program_ref": dict(program_ref)} if specialist_passport_program else {}),
            **({"situation_review": dict(situation_review)} if situation_review is not None else {}),
            **({"project_role": deepcopy(dict(project_role))} if project_role is not None else {}),
            **({"specialist_preparation_policy_ref": dict(specialist_policy_ref)}
               if specialist_policy_ref is not None else {}),
        },
    }
    return manifest, checksum(manifest)


def resolve_review_response(cycle: Mapping[str, Any]) -> Path | None:
    manifest = cycle.get("execution_manifest_json") or {}
    if M5_REVIEW_RESPONSE_DEPENDENCY not in manifest.get("dependencies", {}):
        return None
    return resolve_cycle_dependency(cycle, M5_REVIEW_RESPONSE_DEPENDENCY)


def resolve_participant_grounding(cycle: Mapping[str, Any]) -> Path | None:
    manifest = cycle.get("execution_manifest_json") or {}
    if M5_PARTICIPANT_GROUNDING_DEPENDENCY not in manifest.get("dependencies", {}):
        return None
    return resolve_cycle_dependency(cycle, M5_PARTICIPANT_GROUNDING_DEPENDENCY)


def resolve_spec02_material_rules(cycle: Mapping[str, Any]) -> Path | None:
    manifest = cycle.get("execution_manifest_json") or {}
    if M5_SPEC02_MATERIAL_RULES_DEPENDENCY not in manifest.get("dependencies", {}):
        return None
    return resolve_cycle_dependency(cycle, M5_SPEC02_MATERIAL_RULES_DEPENDENCY)


def resolve_specialist_preparation_policy(cycle: Mapping[str, Any]) -> dict | None:
    from Api import m5_specialist_policy

    manifest = cycle.get("execution_manifest_json") or {}
    ref = manifest.get("runtime_refs", {}).get("specialist_preparation_policy_ref")
    if ref is None and m5_specialist_policy.DEPENDENCY not in manifest.get("dependencies", {}):
        return None
    path = resolve_cycle_dependency(cycle, m5_specialist_policy.DEPENDENCY)
    policy = m5_specialist_policy.load(ref)
    if path != ROOT / policy["ref"]["path"]:
        raise ValueError(m5_specialist_policy.ERROR)
    return policy


def validate_manifest(manifest: Mapping[str, Any], expected_checksum: str) -> None:
    if manifest.get("schema_version") not in {1, SCHEMA_VERSION} or manifest.get("canonicalization") != CHECKSUM_KIND:
        raise ValueError("CYCLE_EXECUTION_MANIFEST_UNSUPPORTED")
    if checksum(manifest) != expected_checksum:
        raise ValueError("CYCLE_EXECUTION_MANIFEST_CHECKSUM_MISMATCH")


def resolve_dependency(
    manifest: Mapping[str, Any],
    expected_checksum: str,
    name: str,
    *,
    root: Path = ROOT,
) -> Path:
    validate_manifest(manifest, expected_checksum)
    dependency = manifest.get("dependencies", {}).get(name)
    if not isinstance(dependency, dict) and manifest.get("schema_version") == 1 and name in LEGACY_V1_COMPATIBILITY:
        path = root / LEGACY_V1_COMPATIBILITY[name]
        if not path.exists():
            raise ValueError(f"CYCLE_DEPENDENCY_UNAVAILABLE:{name}")
        return path
    if not isinstance(dependency, dict):
        raise ValueError(f"CYCLE_DEPENDENCY_NOT_FROZEN:{name}")
    path = root / str(dependency.get("path", ""))
    if not path.exists():
        raise ValueError(f"CYCLE_DEPENDENCY_UNAVAILABLE:{name}")
    actual = _content_snapshot(path, root=root)
    if actual["content_checksum"] != dependency.get("content_checksum"):
        raise ValueError(f"CYCLE_DEPENDENCY_CHECKSUM_MISMATCH:{name}")
    return path


def resolve_cycle_dependency(cycle: Mapping[str, Any], name: str, *, root: Path = ROOT) -> Path:
    manifest = cycle.get("execution_manifest_json")
    manifest_checksum = cycle.get("execution_manifest_checksum")
    if not isinstance(manifest, dict) or not manifest_checksum:
        raise ValueError("CYCLE_EXECUTION_MANIFEST_MISSING")
    return resolve_dependency(manifest, str(manifest_checksum), name, root=root)
