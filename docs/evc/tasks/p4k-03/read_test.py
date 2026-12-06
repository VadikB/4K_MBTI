"""Read versioned definitions from the TEST checkout, through a read-only connection."""

import json
import subprocess
from datetime import datetime, timezone
from urllib.request import urlopen

import psycopg
from psycopg.rows import dict_row

from Api.config import settings


def collect(connection):
    database = connection.execute("SELECT current_database() AS name").fetchone()["name"]
    if database != "agent4k_test":
        raise SystemExit("Expected the TEST database agent4k_test")
    programs = connection.execute("""
        SELECT p.id, p.code, p.version, p.status, p.definition_checksum,
               p.catalog_version_id AS catalog_db_id, c.code AS configuration,
               s.code AS configuration_scenario, sv.version AS configuration_scenario_version,
               p.source_refs_json#>>'{pilot_plan_admission,artifact_version}' AS plan_version,
               p.source_refs_json#>>'{pilot_plan_admission,snapshot_checksum}' AS plan_sha256,
               (SELECT jsonb_agg(jsonb_build_object('code', role.code, 'version', rv.version)
                                 ORDER BY role.code, rv.version)
                  FROM assessment_program_allowed_roles pr
                  JOIN assessment_role_profile_versions rv ON rv.id=pr.role_profile_version_id
                  JOIN assessment_role_profiles role ON role.id=rv.role_profile_id
                 WHERE pr.program_definition_id=p.id) AS roles
        FROM assessment_program_definitions p
        JOIN assessment_configurations c ON c.id=p.assessment_configuration_id
        JOIN assessment_scenario_versions sv ON sv.id=c.scenario_version_id
        JOIN assessment_scenarios s ON s.id=sv.scenario_id
        WHERE p.status='published'
        ORDER BY p.code, p.id
    """).fetchall()
    catalogs = connection.execute("""
        SELECT c.id, c.catalog_id, c.catalog_version, c.status, c.usage_scope,
               c.manifest_checksum, p.package_id, p.package_version, p.package_checksum,
               c.manifest_json->'scenario_ref' AS scenario_ref,
               c.manifest_json->'review_package' AS review_package,
               (SELECT count(*) FROM m5_catalog_case_versions cv WHERE cv.catalog_db_id=c.id) AS case_count
        FROM m5_catalogs c JOIN m5_packages p ON p.id=c.package_db_id
        ORDER BY c.catalog_id, c.id
    """).fetchall()
    cases = connection.execute("""
        SELECT link.catalog_db_id, cv.id AS case_db_id, cv.case_id, cv.case_version,
               cv.status AS case_status, cv.base_role, cv.content_checksum, cv.content_json,
               rv.artifact_id AS rule_id, rv.artifact_version AS rule_version,
               rv.rules_checksum, rb.binding_checksum
        FROM m5_catalog_case_versions link
        JOIN m5_case_versions cv ON cv.id=link.case_version_id
        LEFT JOIN m5_runtime_rule_versions rv ON rv.id=link.runtime_rule_version_id
        LEFT JOIN m5_runtime_rule_case_bindings rb
          ON rb.runtime_rule_version_id=rv.id AND rb.case_version_id=cv.id
        WHERE EXISTS (SELECT 1 FROM assessment_program_definitions p
                      WHERE p.status='published' AND p.catalog_version_id=link.catalog_db_id)
          AND cv.case_id ~ '^CASE[.](SPEC|STUD)[.][0-9]{2}$'
        ORDER BY link.catalog_db_id, cv.case_id, cv.case_version
    """).fetchall()
    inputs = connection.execute("""
        WITH saved AS (
            SELECT cy.catalog_ref_json->>'db_id' AS catalog_db_id, cv.case_id, cv.case_version,
                   cv.content_json AS definition,
                   a.execution_payload_json#>'{ai_operations,functional_personalization}' AS trace
            FROM m5_assessment_situations a
            JOIN m5_cycles cy ON cy.id=a.cycle_db_id
            JOIN m5_case_versions cv ON cv.id=a.case_version_id
            WHERE a.usage_scope='assessment'
              AND cv.case_id ~ '^CASE[.](SPEC|STUD)[.][0-9]{2}$'
              AND EXISTS (SELECT 1 FROM assessment_program_definitions p
                     WHERE p.status='published' AND p.catalog_version_id::text=cy.catalog_ref_json->>'db_id')
        )
        SELECT catalog_db_id::bigint, case_id, case_version, count(*) AS stored_as,
               count(trace#>'{source_snapshot,case,Паспорт}') AS traced_passports,
               count(*) FILTER (WHERE trace#>'{source_snapshot,case,Паспорт}' = definition->'passport'
                     AND trace#>>'{source_snapshot,case,CaseID}'=case_id
                     AND trace#>>'{source_snapshot,case,Version}'=case_version) AS matching_passports,
               count(trace#>'{source_snapshot,case_version,indicator_targets}') AS traced_target_sets,
               count(*) FILTER (WHERE trace#>'{source_snapshot,case_version,indicator_targets}'
                     =definition->'indicator_targets') AS matching_targets,
               count(trace#>>'{source_snapshot,case_version,base_role}') AS traced_base_roles,
               count(*) FILTER (WHERE trace#>>'{source_snapshot,case_version,base_role}'
                     =definition->>'base_role') AS matching_roles,
               count(trace#>'{generation_operation,input_checksum}') AS request_fingerprints,
               array_agg(DISTINCT trace#>>'{source_snapshot,refs,battery_scenario,version}')
                     FILTER (WHERE trace#>>'{source_snapshot,refs,battery_scenario,version}' IS NOT NULL)
                     AS battery_scenario_versions
        FROM saved GROUP BY catalog_db_id, case_id, case_version
        ORDER BY catalog_db_id, case_id, case_version
    """).fetchall()
    return {"database": database, "programs": programs, "catalogs": catalogs, "cases": cases, "inputs": inputs}


def main():
    if settings.db_name != "agent4k_test":
        raise SystemExit("Run this command only from the TEST checkout")
    with urlopen("http://127.0.0.1:8002/users/version", timeout=8) as response:
        release = json.load(response)
    if release["public_origin"] != "https://test.4k-assistant.ru":
        raise SystemExit("Unexpected TEST service origin")
    with psycopg.connect(host=settings.db_host, port=settings.db_port, dbname=settings.db_name,
                         user=settings.db_user, password=settings.db_password, row_factory=dict_row,
                         connect_timeout=8, options="-c default_transaction_read_only=on "
                         "-c default_transaction_isolation=repeatable\\ read -c statement_timeout=15000") as connection:
        result = collect(connection)
    result.update({"read_at": datetime.now(timezone.utc).isoformat(), "release": release,
                   "sha": subprocess.check_output(("git", "rev-parse", "HEAD"), text=True).strip()})
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
