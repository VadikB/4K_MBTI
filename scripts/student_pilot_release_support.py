"""Verified inputs, plan and persistence shared by Student release entry points."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from Api import assessment_programs, pilot_plan_binding, questionnaire_sources
from Api.assessment_authoring_service import assessment_authoring_service
from Api.assessment_configuration import definition_checksum
from Api.assessment_methodology_publication import PACKAGE_DIR as M2_DIR
from Api.assessment_methodology_publication import publish_m2_qa_configuration
from Api.assessment_role_profiles import load_published_role_profile, publish_base_roles
from Api.cycle_execution_manifest import battery_scenario_path, battery_scenario_ref
from Api.m5_battery_contract import load_scenario
from Api.m5_case_runtime import checksum
from Api.m5_catalog_integrity import catalog_readback, publish_catalog, require_release_publisher
from Api.m5_package import digest, verify_package_directory
from Api.m5_passport import load_m2
from Api.m5_passport_generation import SOURCE_MANIFEST, read_as_package
from Api.m5_runtime_rules import import_runtime_rule_version, load_runtime_rule_package
from Api.pilot_plan_admission import FIRST_PUBLICATION, PUBLISHER_CONTRACT, validate_program
from scripts.plan_specialist_program_release import build_release_artifacts


ROOT = Path(__file__).resolve().parents[1]
RELEASE_MANIFEST = ROOT / "assessment_definitions/planning/student_pilot_release/1.0/manifest.json"
M5_ROOT = ROOT / "assessment_definitions/cases/competencies_4k"
BANK = M5_ROOT / "student-battery/0.2-student"
RULES = M5_ROOT / "student-battery-runtime/1.11.0"
REVIEW = ROOT / "assessment_definitions/prompts/m5_functional_passport/v8"
M3 = ROOT / "assessment_definitions/role_profiles/competencies_4k/1.1"
CONFIGURATION_KEYS = ("methodology_version_id", "scenario_version_id", "prompt_bundle_checksum")


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise ValueError("STUDENT_RELEASE_" + code)


@dataclass(frozen=True)
class StudentReleaseBundle:
    manifest: dict
    manifest_sha256: str
    package: dict
    bank_manifest: dict
    runtime: dict
    execution: dict


def release_inputs(manifest_bytes: bytes | None = None) -> tuple[dict, dict, dict, dict, dict]:
    """Verify the exact source set before the first database write."""
    if manifest_bytes is None:
        manifest_bytes = RELEASE_MANIFEST.read_bytes()
    release_manifest = json.loads(manifest_bytes)
    _require(release_manifest["contract"] == "student_pilot_isolated_release/1", "MANIFEST_INVALID")
    bank_manifest_bytes = (BANK / "manifest.json").read_bytes()
    _require(digest(bank_manifest_bytes) == release_manifest["bank_manifest_sha256"]
             and digest((RULES / "manifest.json").read_bytes()) == release_manifest["rule_manifest_sha256"],
             "SOURCE_MANIFEST_MISMATCH")
    report = verify_package_directory(BANK)
    source_manifest = json.loads(bank_manifest_bytes)
    package = json.loads((BANK / "case-package.json").read_bytes())
    _require(source_manifest["battery_source"]["provenance"]["battery_archive_sha256"]
             == release_manifest["archive_sha256"] and source_manifest.get("diagnostic_only") is True
             and report["package_checksum"] == checksum(package)
             and report["planned_minutes"] == release_manifest["design_minutes"]["cases"], "SOURCE_MISMATCH")
    _require([case["case_id"] for case in package["cases"]] == release_manifest["case_order"]
             and {case["base_role"] for case in package["cases"]} == {release_manifest["role_code"]}, "CASE_SET_MISMATCH")
    runtime = load_runtime_rule_package(RULES, package["cases"], expected_case_package_version=package["version"])
    for case in package["cases"]:
        case["status"] = "FROZEN"
    bank_manifest, rules = build_release_artifacts(
        package, runtime, usage_scope="assessment", package_dir=BANK,
        battery_runtime_version=release_manifest["admitted_runtime_version"],
    )
    scenario_path = battery_scenario_path(package["version"])
    _require(digest((ROOT / scenario_path / "manifest.json").read_bytes()) == release_manifest["scenario_manifest_sha256"]
             and digest((REVIEW / "manifest.json").read_bytes()) == release_manifest["review_manifest_sha256"],
             "EXECUTION_SOURCE_MANIFEST_MISMATCH")
    scenario_ref = battery_scenario_ref(scenario_path)
    _, _, review_refs = read_as_package(REVIEW)
    for case in package["cases"]:
        _require(load_scenario(case, ROOT / scenario_path, pilot=True)["ref"] == scenario_ref, "SCENARIO_MISMATCH")
    return release_manifest, package, bank_manifest, runtime, {
        "rules": rules, "scenario_ref": scenario_ref, "review_package": review_refs["protocol_package"],
    }


def release_role(connection, *, code: str, publisher: int, reason: str) -> dict:
    def published_role():
        return connection.execute("""SELECT v.id FROM assessment_role_profile_versions v
            JOIN assessment_role_profiles p ON p.id=v.role_profile_id
            WHERE p.code=%s AND p.scope='base' AND v.status='published' AND v.methodology_version='1.1'
            ORDER BY v.version DESC LIMIT 1""", (code,)).fetchone()

    row = published_role()
    if row is None:
        publish_base_roles(connection, package=json.loads((M3 / "base_roles.json").read_bytes()),
                           manifest=json.loads((M3 / "manifest.json").read_bytes()),
                           published_by_user_id=publisher, decision_basis=reason)
        row = published_role()
    _require(row is not None, "ROLE_MISSING")
    role = load_published_role_profile(connection, row["id"])
    return {key: role[key] for key in ("id", "code", "version", "checksum")}


def release_configuration(connection, *, code: str, name: str, catalog_id: int, publisher: int, reason: str,
                          sources: dict | None = None) -> dict:
    if sources is None:
        m2 = publish_m2_qa_configuration(connection, published_by_user_id=publisher, decision_basis=reason)
        sources = {key: m2[key] for key in CONFIGURATION_KEYS[:2]}
    configuration = connection.execute("SELECT * FROM assessment_configurations WHERE code=%s FOR UPDATE", (code,)).fetchone()
    if configuration is None:
        configuration = assessment_authoring_service.create_configuration(
            connection, code=code, name=name, catalog_version_id=catalog_id,
            actor_user_id=publisher, comment=reason, **sources,
        )
    _require(configuration["catalog_version_id"] == catalog_id and not configuration["is_default"]
             and all(configuration[key] == value for key, value in sources.items()), "CONFIGURATION_MISMATCH")
    if configuration["status"] == "draft":
        configuration = assessment_authoring_service.publish_configuration(
            connection, configuration_id=configuration["id"], make_default=False, actor_user_id=publisher, comment=reason,
        )
    _require(configuration["status"] == "published" and isinstance(configuration["prompt_bundle_json"], dict)
             and definition_checksum(configuration["prompt_bundle_json"]) == configuration["prompt_bundle_checksum"],
             "CONFIGURATION_MISMATCH")
    return dict(configuration)


def program_definition(bundle: StudentReleaseBundle, *, configuration: dict, catalog: dict, role: dict,
                       publication: dict) -> dict:
    manifest = bundle.manifest
    m2, m2_ref = load_m2(M2_DIR / "methodology.json", SOURCE_MANIFEST)
    _require(m2_ref["checksum"] == bundle.bank_manifest["dependencies"]["m2"], "M2_SOURCE_MISMATCH")
    matrix = [
        {"indicator_id": indicator_id, **{key: target[key] for key in ("m2_version", "skill_id", "component_id")}}
        for indicator_id, target in m2.items()
    ]
    observations = []
    route = []
    for case in bundle.package["cases"]:
        targets = {target["indicator_id"]: target for target in case["indicator_targets"]}
        for item in case["passport"]["22 IndicatorIDs"]["Проектные условия"]:
            indicator = item["IndicatorID"]
            observations.append({"case_id": case["case_id"], "case_version": case["version"],
                                 "indicator_id": indicator, "m2_version": targets[indicator]["m2_version"],
                                 "observation_condition": item["Условие возникновения"], "actual_opportunity": "NOT_RUN"})
        route.append({"case_id": case["case_id"], "version": case["version"], "target_ids": sorted(targets),
                      "admitted_checksum": checksum(case)})
    planned = set().union(*(set(case["target_ids"]) for case in route))
    sources = {key: configuration[key] for key in CONFIGURATION_KEYS}
    sources["participant_context_questionnaire"] = questionnaire_sources.student_participant_context_ref()
    program = {**manifest["program"], "assessment_configuration_id": configuration["id"],
               "catalog_version_id": catalog["id"], "source_refs_json": sources}
    design = {
        "proposal_id": manifest["id"], "version": manifest["version"], "release_origin": FIRST_PUBLICATION,
        "release_program": program, "configuration": {key: configuration[key] for key in ("id", "code", *CONFIGURATION_KEYS)},
        "catalog_ref": {key: catalog[key] for key in ("catalog_id", "catalog_version", "manifest_checksum")},
        "role_refs": [role], "m2_checksum": catalog["manifest"]["m2_checksum"],
        "full_m2_matrix": matrix, "full_m2_count": len(matrix), "proposed_target_ids": sorted(planned),
        "absent_target_ids": sorted({target["indicator_id"] for target in matrix} - planned), "cases": route,
        "proposed_primary_route": [{**case, "position": position, "pre_generate": False}
                                   for position, case in enumerate(route, 1)],
        "observation_occurrences": observations, "catalog_design_occurrences": len(observations),
        "timing_basis": manifest["cycle_timing"], "design_minutes": manifest["design_minutes"],
    }
    snapshot = {
        "contract": PUBLISHER_CONTRACT, "artifact_id": manifest["id"], "artifact_version": manifest["version"],
        "source_manifest_sha256": bundle.manifest_sha256, "participant_notice": manifest["participant_notice"],
        "publisher_release": publication,
        "review": {"payload": design, "proposal_payload_checksum": checksum(design),
                   "canonicalization": "compact sorted UTF-8 JSON + LF"},
    }
    snapshot["snapshot_checksum"] = checksum(snapshot)
    return {**program, "source_refs_json": {**sources, "pilot_plan_admission": snapshot}}


def lock_program(connection, *, bundle: StudentReleaseBundle, publisher: int) -> dict | None:
    require_release_publisher(connection, publisher)
    program = bundle.manifest["program"]
    program_key = (program["code"], program["version"])
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (program_key[0],))
    versions = connection.execute("SELECT * FROM assessment_program_definitions WHERE code=%s", (program_key[0],)).fetchall()
    existing = next((row for row in versions if row["version"] == program_key[1]), None)
    _require(existing is not None or not versions, "PROGRAM_ALREADY_EXISTS")
    return dict(existing) if existing is not None else None


def case_checksums(bundle: StudentReleaseBundle) -> dict:
    return {case["case_id"]: checksum(case) for case in bundle.package["cases"]}


def release_reference(bundle: StudentReleaseBundle) -> dict:
    return {"archive_sha256": bundle.manifest["archive_sha256"], "proposal_content_sha": checksum({
        "manifest_sha256": bundle.manifest_sha256, "case_checksums": case_checksums(bundle),
        "bank": checksum({"package": bundle.package, "manifest": bundle.bank_manifest}),
        "runtime": bundle.runtime["manifest_checksum"], "scenario": bundle.execution["scenario_ref"],
        "review": bundle.execution["review_package"],
    })}


def publish_locked_bundle(connection, bundle: StudentReleaseBundle, *, publisher: int, publication: dict,
                          sources: dict | None = None, role: dict | None = None,
                          expected_prompt_bundle_checksum: str | None = None) -> dict:
    from Api.m5_storage import import_package

    manifest, execution = bundle.manifest, bundle.execution
    reason = manifest["decision_basis"]
    package_id = import_package(connection, package=bundle.package, manifest=bundle.bank_manifest,
                                execution_rules=execution["rules"])["package_db_id"]
    rule = import_runtime_rule_version(connection, bundle.runtime, execution["rules"], package_db_id=package_id)
    case_ids = [row["id"] for row in connection.execute(
        "SELECT id FROM m5_case_versions WHERE package_id=%s ORDER BY id", (package_id,)
    ).fetchall()]
    published = publish_catalog(
        connection, catalog_id=manifest["catalog_id"], catalog_version=manifest["catalog_version"],
        package_db_id=package_id, case_version_ids=case_ids, usage_scope="assessment",
        published_by=publisher, decision_basis=reason,
        idempotency_key="@".join(manifest["program"][key] for key in ("code", "version")),
        runtime_rule_version_id=rule["id"], review_package=execution["review_package"], scenario_ref=execution["scenario_ref"],
        publisher_release={**release_reference(bundle), "principal": publication["principal"],
                           "case_checksums": case_checksums(bundle)},
    )
    catalog = catalog_readback(connection, published["catalog_db_id"])
    configuration = release_configuration(connection, code=manifest["configuration_code"], name=manifest["program"]["name"],
                                          catalog_id=catalog["id"], publisher=publisher, reason=reason, sources=sources)
    if expected_prompt_bundle_checksum is not None:
        _require(configuration["prompt_bundle_checksum"] == expected_prompt_bundle_checksum,
                 "PROMPT_BUNDLE_CHANGED_DURING_PUBLICATION")
    if role is None:
        role = release_role(connection, code=manifest["role_code"], publisher=publisher, reason=reason)
    program = program_definition(bundle, configuration=configuration, catalog=catalog, role=role,
                                 publication=publication)
    snapshot = program["source_refs_json"]["pilot_plan_admission"]
    validate_program(program, [role["id"]], snapshot)
    pilot_plan_binding.validate_case_sources(connection, snapshot, catalog["id"])
    row = assessment_programs.publish_definition(connection, program=program, role_ids=[role["id"]],
                                                 publisher_user_id=publisher)
    pilot_plan_binding.validate_published_program(connection, row)
    return {"program_id": row["id"], "program_version": row["version"], "definition_checksum": row["definition_checksum"],
            "catalog_db_id": catalog["id"], "catalog_manifest_checksum": catalog["manifest_checksum"],
            "configuration_id": configuration["id"], "role_ref": role, "package_db_id": package_id,
            "runtime_rule_version_id": rule["id"], "case_ids": case_ids, "snapshot_checksum": snapshot["snapshot_checksum"]}
