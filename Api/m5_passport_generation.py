"""Use the immutable CaseVersion and the AS result contract to prepare and compile C-34."""

from __future__ import annotations

from copy import deepcopy

import json

from pathlib import Path

from Api.assessment_case_contracts import PreparedCaseV4

from Api.cycle_execution_manifest import M5_FUNCTIONAL_AS_PACKAGE, ROOT

from Api.m5_case_runtime import checksum as runtime_checksum

from Api.m5_package import digest

from Api.m5_passport import compile_passport, load_m2, missing

from Api.m5_runtime_rules import ALLOWED_FUNCTIONS

from scripts.build_m5_sales_package import _participant_presentation, _ref, build_execution_rules

BANK_PACKAGE = ROOT / "assessment_definitions/cases/competencies_4k/functional-personalization/0.6"

AS_PACKAGE = ROOT / "assessment_definitions/prompts/m5_functional_passport/v1"

CURRENT_AS_PACKAGE = ROOT / M5_FUNCTIONAL_AS_PACKAGE

M2 = ROOT / "assessment_definitions/methodologies/competencies_4k/1.1/methodology.json"

M3 = ROOT / "assessment_definitions/role_profiles/competencies_4k/1.1/base_roles.json"

ADDRESSED_RUNTIME = ROOT / "assessment_definitions/cases/competencies_4k/functional-personalization-runtime/1.4.0"

SOURCE_MANIFEST = ROOT / "docs/methodology/source-sets/2026-10-01/manifest.json"

PROMPT_FILES = {
    "generator_prompt": "generator.md", "tester_prompt": "tester.md", "repair_prompt": "repair.md",
    "protocol_challenger": "challenger.md", "protocol_json_retry": "json-retry.md",
    "protocol_tester_addendum": "tester-addendum.md", "generation_contract": "as-contract.json",
}

V2_FILES = {
    **PROMPT_FILES,
    "case_content_contract": "case-content-contract.json",
    "tester_protocol": "tester-protocol.json",
}

ADAPTED_FIELDS = ("Конкретное условие", "Форма проявления", "Дефект потери")

REF_FIELDS = {"material_refs": "Материалы", "event_refs": "События",
              "character_refs": "Активные персонажи", "authority_refs": "authority"}

EVENT_CONDITION_FIELD = "Условие запуска"

LEGACY_EVENT_CONDITION_FIELD = "Условие возникновения"

def read_as_package(directory: Path = AS_PACKAGE) -> tuple[dict, dict, dict]:
    manifest_raw = (directory / "manifest.json").read_bytes()
    manifest = json.loads(manifest_raw)
    layout = {
        "1.0.0": (PROMPT_FILES, "1.0.0"),
        "2.0.0": (V2_FILES, "1.0.0"),
        "3.0.0": (V2_FILES, "2.0.0"),
        "4.0.0": (V2_FILES, "2.0.0"),
        "5.0.0": (V2_FILES, "2.1.0"),
        "6.0.0": (V2_FILES, "2.1.0"),
        "7.0.0": (V2_FILES, "2.1.0"),
        "8.0.0": (V2_FILES, "2.1.0"),
        "9.0.0": (V2_FILES, "2.1.0"),
    }.get(manifest.get("version"))
    if layout is None or (manifest.get("schema_version"), manifest.get("id"), manifest.get("status")) != (
        1, "m5-functional-passport", "draft"
    ):
        raise ValueError("M5_AS_PROMPT_PACKAGE_INVALID")
    files, as_version = layout
    artifacts = {item["name"]: item["sha256"] for item in manifest["artifacts"]}
    if set(artifacts) != set(files.values()) or len(manifest["artifacts"]) != len(files):
        raise ValueError("M5_AS_PROMPT_PACKAGE_INVALID")
    refs = {}
    for key, name in files.items():
        path = directory / name
        if digest(path.read_bytes()) != artifacts[name]:
            raise ValueError(f"M5_AS_PROMPT_CHECKSUM_MISMATCH:{name}")
        refs[key] = {"path": path.relative_to(ROOT).as_posix(), "sha256": artifacts[name]}
    refs["protocol_package"] = {"id": manifest["id"], "version": manifest["version"],
                                "checksum": digest(manifest_raw), "path": directory.relative_to(ROOT).as_posix()}
    contract = json.loads((directory / PROMPT_FILES["generation_contract"]).read_bytes())
    if (contract.get("schema_version"), contract.get("id"), contract.get("version")) != (1, "m5-functional-as", as_version):
        raise ValueError("M5_AS_PROMPT_PACKAGE_INVALID")
    if as_version in {"2.0.0", "2.1.0"} and not (
        isinstance(contract.get("case_as_contract_ref"), dict)
        and isinstance(contract.get("event_material_rules"), dict)
    ):
        raise ValueError("M5_AS_PROMPT_PACKAGE_INVALID")
    ref = {"id": contract["id"], "version": contract["version"], "checksum": artifacts["as-contract.json"]}
    return contract, ref, refs

def read_case_content_contract(path: Path, case_id: str) -> dict | None:
    contract = json.loads(path.read_bytes())
    requirements = contract.get("requirements")
    evidence_sections = contract.get("finding_evidence_sections")
    indicator_fields = contract.get("indicator_fields")
    if not (
        contract.get("schema_version") == 1 and contract.get("id") == "m5-functional-passport-content"
        and contract.get("version") in ("1.0.0", "1.1.0") and _text(contract.get("case_id"))
        and isinstance(requirements, dict) and requirements and all(_text(value) for value in requirements.values())
        and isinstance(evidence_sections, dict) and evidence_sections.keys() == requirements.keys()
        and all(
            _ids(paths) and paths and all(path.startswith("candidate_as/") and all(path.split("/")) for path in paths)
            for paths in evidence_sections.values()
        )
        and isinstance(indicator_fields, dict) and all(_ids(fields) for fields in indicator_fields.values())
        and _ids(contract.get("initial_material_refs_required"))
    ):
        raise ValueError("M5_AS_CASE_CONTENT_CONTRACT_INVALID")
    return contract if contract["case_id"] == case_id else None

def load_bank_case(case_id: str, directory: Path = BANK_PACKAGE) -> tuple[dict, dict]:
    manifest = json.loads((directory / "manifest.json").read_bytes())
    raw = (directory / "case-package.json").read_bytes()
    expected = next(item["sha256"] for item in manifest["artifacts"] if item["name"] == "case-package.json")
    if digest(raw) != expected:
        raise ValueError("M5_BANK_PACKAGE_CHECKSUM_MISMATCH")
    package = json.loads(raw)
    case = next((item for item in package["cases"] if item["case_id"] == case_id), None)
    if case is None:
        raise ValueError(f"M5_CASE_VERSION_NOT_FOUND:{case_id}")
    return case, {"id": manifest["id"], "version": manifest["version"], "checksum": expected,
                  "compiler": manifest["compiler"]}

def normalize_case(case: dict, as_contract_ref: dict, *, m2_path: Path = M2,
                   m3_path: Path = M3) -> tuple[dict, dict, dict]:
    case_id, version = case["case_id"], case["version"]
    old_source = case.get("author_case_source") if case.get("schema_version") == 3 else case.get("passport_source")
    if not old_source:
        raise missing(case_id, version, "passport_source")
    m2, m2_ref = load_m2(m2_path, SOURCE_MANIFEST)
    projected = compile_passport(raw=case["passport"], case_id=case_id, version=version,
                                 status=case["status"], source=old_source, m2=m2,
                                 m3=json.loads(m3_path.read_bytes()), as_contract_ref=as_contract_ref,
                                 selected_base_role=case["base_role"],
                                 passport_version=case.get("passport_version", "1.1"))
    if case.get("schema_version") == 4 and case.get("as_contract_ref") != as_contract_ref:
        raise missing(case_id, version, "as_contract_ref")
    for key in ("base_role", "case_type_ids", "applicability"):
        if case[key] != projected[key]:
            raise missing(case_id, version, f"{key}→passport")
    if case.get("schema_version") == 4 and case != projected:
        raise missing(case_id, version, "CaseVersion→passport")
    return projected, m2_ref, m2


def _indexed(value: object, key: str) -> dict | None:
    if not isinstance(value, list) or any(
        not isinstance(row, dict) or not isinstance(row.get(key), str) or not row[key].strip() for row in value
    ):
        return None
    result = {row[key]: row for row in value}
    return result if len(result) == len(value) else None

def _ids(value: object) -> bool:
    return (isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value)
            and len(value) == len(set(value)))

def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())
