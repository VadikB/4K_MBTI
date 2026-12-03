"""Verify and publish the approved first Student release via the TEST operator command."""
from __future__ import annotations

import json
import re
from pathlib import Path

from Api import pilot_plan_binding, questionnaire_sources
from Api.assessment_authoring_service import assessment_authoring_service
from Api.assessment_configuration import definition_checksum
from Api.assessment_methodology_publication import CONFIGURATION_CODE, SCENARIO_CODE, load_verified_m2_package
from Api.assessment_role_profiles import load_published_role_profile
from Api.m5_case_runtime import checksum
from Api.m5_catalog_integrity import catalog_readback
from Api.m5_package import digest
from Api.m7_planning_package import PACKAGE as M7_PACKAGE, load_rules
from scripts.student_pilot_release_support import (
    CONFIGURATION_KEYS, RELEASE_MANIFEST, StudentReleaseBundle, _require, case_checksums, lock_program,
    program_definition, publish_locked_bundle, release_inputs, release_reference,
)


ROOT = Path(__file__).resolve().parents[1]
TEST_MANIFEST = ROOT / "assessment_definitions/planning/student_pilot_test_release/1.0/manifest.json"
APPROVED_TEST_MANIFEST_SHA256 = "2c1fceb55d4799d1165bdc421e0e1091cc16f63d3dd0a68a0de2e38473acabbf"


def load_test_release() -> StudentReleaseBundle:
    """Resolve the approved artifacts without opening a database connection."""
    manifest_bytes = TEST_MANIFEST.read_bytes()
    manifest_sha256 = digest(manifest_bytes)
    _require(manifest_sha256 == APPROVED_TEST_MANIFEST_SHA256, "TEST_APPROVAL_CHECKSUM_MISMATCH")
    approval = json.loads(manifest_bytes)
    _require(isinstance(approval, dict) and approval.keys() == {
        "contract", "accepted_application_sha", "accepted_isolated_manifest_sha256",
        "participant_context_questionnaire", "m7_plan_manifest_sha256", "student_role_checksum",
        "database", "public_origin", "cycle_timing", "participant_notice", "decision_basis",
    }, "TEST_MANIFEST_INVALID")
    _require(approval["contract"] == "student_pilot_test_release/1"
             and approval["database"] == "agent4k_test" and approval["public_origin"] == "https://test.4k-assistant.ru"
             and isinstance(approval["accepted_application_sha"], str)
             and re.fullmatch(r"[0-9a-f]{40}", approval["accepted_application_sha"]) is not None
             and isinstance(approval["student_role_checksum"], str)
             and re.fullmatch(r"[0-9a-f]{64}", approval["student_role_checksum"]) is not None
             and all(isinstance(approval[key], str) and approval[key].strip()
                     for key in ("participant_notice", "decision_basis")), "TEST_MANIFEST_INVALID")

    accepted_bytes = RELEASE_MANIFEST.read_bytes()
    _require(digest(accepted_bytes) == approval["accepted_isolated_manifest_sha256"],
             "TEST_ACCEPTED_INPUT_MISMATCH")
    _require(digest((M7_PACKAGE / "manifest.json").read_bytes()) == approval["m7_plan_manifest_sha256"],
             "TEST_M7_SOURCE_MISMATCH")
    load_rules()
    _require(questionnaire_sources.student_participant_context_ref() == approval["participant_context_questionnaire"],
             "TEST_QUESTIONNAIRE_MISMATCH")
    accepted, package, bank, runtime, execution = release_inputs(accepted_bytes)
    timing = approval["cycle_timing"]
    _require(isinstance(timing, dict) and timing.keys() == {"time_budget_seconds", "calendar_window_seconds"}
             and all(type(value) is int and value > 0 for value in timing.values())
             and timing["time_budget_seconds"] == 60 * sum(accepted["design_minutes"].values())
             and timing["calendar_window_seconds"] >= timing["time_budget_seconds"], "TEST_TIMING_INVALID")
    _require(len(package["cases"]) == 5 and {case["version"] for case in package["cases"]} == {"v0.2-pilot.1"},
             "TEST_CASE_VERSION_MISMATCH")
    m2 = load_verified_m2_package()
    _require(m2["manifest"]["artifact"]["sha256"] == bank["dependencies"]["m2"], "TEST_M2_SOURCE_MISMATCH")
    manifest = {key: value for key, value in accepted.items()
                if key not in {"isolated_cycle_timing", "synthetic_basis"}}
    return StudentReleaseBundle({**manifest, **approval}, manifest_sha256, package, bank, runtime, execution)


def preview_test_release(bundle: StudentReleaseBundle) -> dict:
    manifest = bundle.manifest
    return {
        "environment": "TEST", "public_origin": manifest["public_origin"],
        "accepted_application_sha": manifest["accepted_application_sha"],
        "manifest_sha256": bundle.manifest_sha256, "program": manifest["program"],
        "catalog_id": manifest["catalog_id"], "catalog_version": manifest["catalog_version"],
        "configuration_code": manifest["configuration_code"], "role_code": manifest["role_code"],
        "student_role_checksum": manifest["student_role_checksum"],
        "cycle_timing": manifest["cycle_timing"], "participant_notice": manifest["participant_notice"],
        "case_order": manifest["case_order"],
        "cases": [{"case_id": case["case_id"], "version": case["version"], "checksum": checksum(case)}
                  for case in bundle.package["cases"]],
        "participant_context_questionnaire": manifest["participant_context_questionnaire"],
        "m7_plan_manifest_sha256": manifest["m7_plan_manifest_sha256"],
    }


def _read_sources(connection, bundle: StudentReleaseBundle) -> tuple[dict, dict, dict]:
    # Require the established M2 publication. The Student release does not install or activate these sources.
    repository_m2 = load_verified_m2_package()
    source = connection.execute("""SELECT config.methodology_version_id,config.scenario_version_id,
                m.version AS methodology_version,m.definition_json AS methodology_definition,
                m.checksum AS methodology_checksum,s.definition_json AS scenario_definition,s.checksum AS scenario_checksum
        FROM assessment_methodology_publications publication
        JOIN assessment_configurations config ON config.id=publication.configuration_id
        JOIN assessment_methodology_versions m ON m.id=config.methodology_version_id
        JOIN assessment_scenario_versions s ON s.id=config.scenario_version_id
        JOIN assessment_scenarios scenario ON scenario.id=s.scenario_id
        WHERE publication.methodology_code='competencies_4k' AND publication.methodology_version='1.1'
          AND publication.source_artifact_checksum=%s AND publication.methodology_version_id=m.id
          AND config.code=%s AND config.status='published' AND NOT config.is_default
          AND scenario.code=%s AND s.status='published' AND m.status='published'""",
        (bundle.bank_manifest["dependencies"]["m2"], CONFIGURATION_CODE, SCENARIO_CODE)).fetchone()
    _require(source is not None, "TEST_PUBLISHED_CONFIGURATION_SOURCES_REQUIRED")
    expected_m2 = {**repository_m2["methodology"], "version": source["methodology_version"]}
    _require(source["methodology_definition"] == expected_m2
             and source["methodology_checksum"] == definition_checksum(expected_m2)
             and source["scenario_checksum"] == definition_checksum(source["scenario_definition"]),
             "TEST_CONFIGURATION_SOURCE_MISMATCH")
    role_ids = connection.execute("""SELECT v.id FROM assessment_role_profile_versions v
        JOIN assessment_role_profiles profile ON profile.id=v.role_profile_id
        WHERE profile.code=%s AND profile.scope='base' AND v.status='published'
          AND v.methodology_version='1.1' AND v.checksum=%s""",
        (bundle.manifest["role_code"], bundle.manifest["student_role_checksum"])).fetchall()
    _require(len(role_ids) == 1, "TEST_PUBLISHED_STUDENT_ROLE_REQUIRED")
    role = load_published_role_profile(connection, role_ids[0]["id"])
    return ({key: source[key] for key in CONFIGURATION_KEYS[:2]},
            {key: role[key] for key in ("id", "code", "version", "checksum")},
            source["methodology_definition"])


def _preflight_first_release(connection, bundle: StudentReleaseBundle) -> None:
    manifest = bundle.manifest
    catalog = connection.execute("SELECT id FROM m5_catalogs WHERE catalog_id=%s AND catalog_version=%s",
                                 (manifest["catalog_id"], manifest["catalog_version"])).fetchone()
    _require(catalog is None, "TEST_CATALOG_WITHOUT_PROGRAM")
    configuration = connection.execute("SELECT id FROM assessment_configurations WHERE code=%s",
                                       (manifest["configuration_code"],)).fetchone()
    _require(configuration is None, "TEST_CONFIGURATION_WITHOUT_PROGRAM")

    bank = connection.execute("""SELECT id,package_checksum,package_json,manifest_json,runtime_rules_json
        FROM m5_packages WHERE package_id=%s AND package_version=%s""",
        (bundle.bank_manifest["id"], bundle.bank_manifest["version"])).fetchone()
    if bank:
        _require(bank["package_checksum"] == checksum({"package": bundle.package, "manifest": bundle.bank_manifest})
                 and bank["package_json"] == bundle.package and bank["manifest_json"] == bundle.bank_manifest
                 and bank["runtime_rules_json"] == bundle.execution["rules"], "TEST_PACKAGE_MISMATCH")
        cases = connection.execute("SELECT id,case_id,content_checksum,content_json FROM m5_case_versions WHERE package_id=%s",
                                   (bank["id"],)).fetchall()
        _require(len(cases) == len(bundle.package["cases"])
                 and {case["case_id"]: case["content_checksum"] for case in cases} == case_checksums(bundle)
                 and all(checksum(case["content_json"]) == case["content_checksum"] for case in cases),
                 "TEST_PACKAGE_CASE_MISMATCH")

    runtime = bundle.runtime
    version = connection.execute("""SELECT id,manifest_checksum,rules_checksum FROM m5_runtime_rule_versions
        WHERE artifact_id=%s AND artifact_version=%s""",
        (runtime["manifest"]["id"], runtime["manifest"]["version"])).fetchone()
    if version:
        _require(bank is not None and version["manifest_checksum"] == runtime["manifest_checksum"]
                 and version["rules_checksum"] == checksum(bundle.execution["rules"]), "TEST_RUNTIME_MISMATCH")
        loaded = connection.execute("""SELECT cv.package_id,cv.case_id,link.binding_json,link.binding_checksum
            FROM m5_runtime_rule_case_bindings link JOIN m5_case_versions cv ON cv.id=link.case_version_id
            WHERE link.runtime_rule_version_id=%s""", (version["id"],)).fetchall()
        _require(len(loaded) == len(bundle.package["cases"])
                 and {row["case_id"]: row["binding_json"] for row in loaded} == runtime["bindings"]["case_bindings"]
                 and all(row["package_id"] == bank["id"] and checksum(row["binding_json"]) == row["binding_checksum"]
                         for row in loaded), "TEST_RUNTIME_BINDING_MISMATCH")


def _verify_existing_release(connection, bundle, program, *, sources, role) -> tuple[dict, dict]:
    manifest = bundle.manifest
    snapshot = pilot_plan_binding.validate_published_program(connection, program)
    publication = snapshot.get("publisher_release") or {}
    _require(snapshot["source_manifest_sha256"] == bundle.manifest_sha256
             and all(publication.get(key) == value for key, value in release_reference(bundle).items()),
             "PROGRAM_MISMATCH")
    catalog = catalog_readback(connection, program["catalog_version_id"])
    _require((catalog["catalog_id"], catalog["catalog_version"], catalog["status"])
             == (manifest["catalog_id"], manifest["catalog_version"], "published")
             and catalog["manifest"]["usage_scope"] == "assessment"
             and catalog["manifest"]["organization_id"] is None
             and catalog["manifest"]["scenario_ref"] == bundle.execution["scenario_ref"]
             and catalog["manifest"]["review_package"] == bundle.execution["review_package"]
             and catalog["manifest"]["package_ref"]["checksum"]
             == checksum({"package": bundle.package, "manifest": bundle.bank_manifest}),
             "TEST_CATALOG_MISMATCH")
    configuration = connection.execute("SELECT * FROM assessment_configurations WHERE id=%s",
                                       (program["assessment_configuration_id"],)).fetchone()
    _require(configuration is not None and configuration["name"] == manifest["program"]["name"]
             and configuration["code"] == manifest["configuration_code"] and not configuration["is_default"]
             and all(configuration[key] == value for key, value in sources.items())
             and isinstance(configuration["prompt_bundle_json"], dict)
             and definition_checksum(configuration["prompt_bundle_json"]) == configuration["prompt_bundle_checksum"],
             "TEST_CONFIGURATION_MISMATCH")
    expected = program_definition(bundle, configuration=configuration, catalog=catalog, role=role,
                                  publication=publication)
    _require(all(program[key] == value for key, value in expected.items()), "PROGRAM_MISMATCH")
    pilot_plan_binding.validate_case_sources(connection, snapshot, catalog["id"])
    binding = connection.execute("""SELECT DISTINCT catalog.package_db_id,member.runtime_rule_version_id,
                rules.manifest_checksum,rules.rules_checksum
        FROM m5_catalogs catalog
        JOIN m5_catalog_case_versions member ON member.catalog_db_id=catalog.id
        JOIN m5_runtime_rule_versions rules ON rules.id=member.runtime_rule_version_id
        WHERE catalog.id=%s""", (catalog["id"],)).fetchall()
    _require(len(binding) == 1 and binding[0]["runtime_rule_version_id"] is not None, "TEST_RUNTIME_BINDING_MISMATCH")
    _require(binding[0]["manifest_checksum"] == bundle.runtime["manifest_checksum"]
             and binding[0]["rules_checksum"] == checksum(bundle.execution["rules"]), "TEST_RUNTIME_MISMATCH")
    return {
        "program_id": program["id"], "program_version": program["version"],
        "definition_checksum": program["definition_checksum"], "catalog_db_id": catalog["id"],
        "catalog_manifest_checksum": catalog["manifest_checksum"], "configuration_id": configuration["id"],
        "role_ref": role, "package_db_id": binding[0]["package_db_id"],
        "runtime_rule_version_id": binding[0]["runtime_rule_version_id"],
        "case_ids": catalog["manifest"]["case_version_ids"], "snapshot_checksum": snapshot["snapshot_checksum"],
    }, publication


def publish_test_release(connection, bundle: StudentReleaseBundle, *, publisher: int, principal: str) -> dict:
    """Atomic release core. The CLI separately validates the actual deployed TEST target."""
    _require(bool(principal.strip()) and not principal.startswith("synthetic:") and publisher > 0,
             "TEST_PUBLISHER_INVALID")
    with connection.transaction():
        existing = lock_program(connection, bundle=bundle, publisher=publisher)
        sources, role, methodology = _read_sources(connection, bundle)
        if existing is not None:
            receipt, publication = _verify_existing_release(connection, bundle, existing, sources=sources, role=role)
            result = "existing"
        else:
            _preflight_first_release(connection, bundle)
            prompt_bundle = assessment_authoring_service.configuration_prompt_bundle(
                connection, methodology_definition=methodology,
            )
            publication = {**release_reference(bundle), "principal": principal, "publisher_user_id": publisher}
            receipt = publish_locked_bundle(
                connection, bundle, publisher=publisher, publication=publication, sources=sources, role=role,
                expected_prompt_bundle_checksum=definition_checksum(prompt_bundle),
            )
            result = "published"
    return {
        **preview_test_release(bundle), **receipt, "result": result,
        "publisher": {"user_id": publication["publisher_user_id"], "principal": publication["principal"]},
    }
