"""Publication adapter for the validated M5 v1.5 passport package."""
from __future__ import annotations

import json
from pathlib import Path

from Api import assessment_programs
from Api.assessment_configuration import definition_checksum
from Api.assessment_methodology_publication import (
    CONFIGURATION_CODE, PACKAGE_DIR as M2_DIR, SCENARIO_CODE, load_verified_m2_package,
)
from Api.assessment_role_profiles import load_published_role_profile
from Api.m5_case_runtime import checksum
from Api.m5_specialist_passport_catalog import (
    CATALOG_ID, CATALOG_PATH, CATALOG_VERSION, PROGRAM_CODE, PROGRAM_VERSION, load_catalog,
)
from Api.m5_catalog_integrity import catalog_readback, publish_catalog, require_release_publisher

ROOT = Path(__file__).resolve().parents[1]
CONFIGURATION = "specialist_pilot_v2_3"
PROGRAM_NAME = "Пилот 4К · 9 кейсов"


def import_passports(connection):
    catalog = load_catalog(ROOT / CATALOG_PATH)
    manifest = catalog['manifest']
    content = {'cases': list(catalog['cases'].values())}
    digest = checksum({'manifest': manifest, 'package': content})
    existing = connection.execute('''SELECT * FROM m5_packages WHERE package_id=%s AND package_version=%s
        FOR UPDATE''', (manifest['id'], manifest['version'])).fetchone()
    if existing:
        if existing['package_checksum'] != digest:
            raise ValueError('M5_PACKAGE_VERSION_CONTENT_CONFLICT')
        return existing['id']
    row = connection.execute('''INSERT INTO m5_packages
        (package_id,package_version,schema_version,status,source_checksum,package_checksum,manifest_json,package_json,runtime_rules_json)
        VALUES(%s,%s,1,'draft',%s,%s,%s::jsonb,%s::jsonb,'{}') RETURNING id''',
        (manifest['id'], manifest['version'], catalog['ref']['checksum'], digest,
         json.dumps(manifest), json.dumps(content))).fetchone()
    from Api.m5_passport import load_m2
    m2, _ = load_m2(M2_DIR / "methodology.json", ROOT / "docs/methodology/source-sets/2026-10-01/manifest.json")
    for case in catalog['cases'].values():
        case_row = connection.execute('''INSERT INTO m5_case_versions
            (package_id,case_id,case_version,status,base_role,content_json,content_checksum)
            VALUES(%s,%s,%s,'FROZEN','specialist_expert',%s::jsonb,%s) RETURNING id''',
            (row['id'], case['ref']['id'], case['ref']['version'], json.dumps(case), checksum(case))).fetchone()
        for position, target in enumerate(case['passport']['Цели']['Наблюдаемость'], 1):
            descriptor = m2[target['IndicatorID']]
            skill = target['IndicatorID'].split('.')[0]
            version = case['passport']['Цели']['Версии M2'][skill]
            if version != descriptor['m2_version']:
                raise ValueError('SPECIALIST_TARGET_M2_VERSION_MISMATCH')
            connection.execute('''INSERT INTO m5_case_targets
                (case_version_id,indicator_id,m2_version,skill_id,component_id,target_json,display_order)
                VALUES(%s,%s,%s,%s,%s,%s::jsonb,%s)''',
                (case_row['id'], target['IndicatorID'], version, descriptor['skill_id'],
                 descriptor['component_id'], json.dumps(target), position))
    return row['id']


def publication_plan(connection, package, selected, usage_scope):
    catalog = load_catalog(ROOT / CATALOG_PATH)
    expected = catalog['cases']
    content = {'cases': list(expected.values())}
    rows = connection.execute('SELECT * FROM m5_case_versions WHERE package_id=%s ORDER BY id', (package['id'],)).fetchall()
    if (usage_scope != 'assessment' or set(selected) != {row['id'] for row in rows}
            or {(row['case_id'], row['case_version']) for row in rows} != set(expected)
            or package['manifest_json'] != catalog['manifest'] or package['package_json'] != content
            or package['package_checksum'] != checksum({'manifest': catalog['manifest'], 'package': content})):
        raise ValueError('SPECIALIST_PUBLICATION_SOURCE_MISMATCH')
    for row in rows:
        source = expected[row['case_id'], row['case_version']]
        if row['content_json'] != source or row['content_checksum'] != checksum(source):
            raise ValueError('SPECIALIST_PUBLICATION_CASE_MISMATCH')
    m2 = load_verified_m2_package()
    return {'package_db_id': package['id'], 'package_id': package['package_id'],
            'package_version': package['package_version'], 'package_checksum': package['package_checksum'],
            'm2_checksum': m2['manifest']['artifact']['sha256'],
            'case_version_ids': selected, 'publishable': True, 'decisions': []}


def _configuration_source(connection, baseline_configuration_id):
    m2 = load_verified_m2_package()
    if baseline_configuration_id is None:
        source = connection.execute("""SELECT c.*,m.version AS methodology_version,
                m.definition_json AS methodology,m.checksum AS methodology_checksum,
                s.definition_json AS scenario_definition,s.checksum AS scenario_checksum
            FROM assessment_methodology_publications publication
            JOIN assessment_configurations c ON c.id=publication.configuration_id
            JOIN assessment_methodology_versions m ON m.id=c.methodology_version_id
            JOIN assessment_scenario_versions s ON s.id=c.scenario_version_id
            JOIN assessment_scenarios scenario ON scenario.id=s.scenario_id
            WHERE publication.methodology_code='competencies_4k' AND publication.methodology_version='1.1'
              AND publication.source_artifact_checksum=%s AND publication.methodology_version_id=m.id
              AND c.code=%s AND c.status='published' AND NOT c.is_default
              AND scenario.code=%s AND s.status='published' AND m.status='published'""",
            (m2["manifest"]["artifact"]["sha256"], CONFIGURATION_CODE, SCENARIO_CODE)).fetchone()
        if source is None:
            raise ValueError("SPECIALIST_TEST_PUBLISHED_SOURCES_REQUIRED")
        if definition_checksum(source["scenario_definition"]) != source["scenario_checksum"]:
            raise ValueError("SPECIALIST_SCENARIO_SOURCE_MISMATCH")
        baseline = {**source, "name": PROGRAM_NAME}
    else:
        baseline = connection.execute("""SELECT config.*, m.version AS methodology_version,
            m.definition_json AS methodology, m.checksum AS methodology_checksum
            FROM assessment_configurations config
            JOIN assessment_methodology_versions m ON m.id=config.methodology_version_id
            WHERE config.id=%s AND config.status='published' AND m.status='published'""",
            (baseline_configuration_id,)).fetchone()
    if baseline is None or baseline["methodology"] != {
        **m2["methodology"], "version": baseline["methodology_version"]
    } or definition_checksum(baseline["methodology"]) != baseline["methodology_checksum"]:
        raise ValueError("SPECIALIST_M2_MISMATCH")
    return baseline


def _program(source, keys, baseline, config, catalog):
    execution = {
        "schema_version": 1,
        "route": [{"id": case_id, "version": version, "checksum": checksum(source["cases"][case_id, version])}
                  for case_id, version in keys],
        "timing": source["manifest"]["program_timing"],
        "catalog_checksum": catalog["manifest_checksum"],
    }
    return {
        "code": PROGRAM_CODE, "version": PROGRAM_VERSION, "name": baseline["name"],
        "assignment_ref": "specialist-pilot", "mode": "dialogue",
        "assessment_configuration_id": config["id"], "catalog_version_id": catalog["id"],
        "source_refs_json": {
            "methodology_version_id": config["methodology_version_id"],
            "methodology_checksum": baseline["methodology_checksum"],
            "m2_checksum": catalog["manifest"]["m2_checksum"],
            "assessment_execution": execution,
        },
    }


def _read_existing(connection, existing, source, keys, baseline, role_id):
    config = connection.execute("SELECT * FROM assessment_configurations WHERE id=%s",
                                (existing["assessment_configuration_id"],)).fetchone()
    if (existing["status"] != "published" or config is None or config["status"] != "published"
            or config["code"] != CONFIGURATION or config["name"] != baseline["name"] or config["is_default"]
            or config["catalog_version_id"] != existing["catalog_version_id"]
            or any(config[key] != baseline[key] for key in ("methodology_version_id", "scenario_version_id"))
            or not isinstance(config["prompt_bundle_json"], dict)
            or definition_checksum(config["prompt_bundle_json"]) != config["prompt_bundle_checksum"]):
        raise ValueError("PROGRAM_VERSION_CONFLICT")

    catalog = catalog_readback(connection, existing["catalog_version_id"])
    package = connection.execute("""SELECT p.* FROM m5_catalogs c
        JOIN m5_packages p ON p.id=c.package_db_id WHERE c.id=%s""", (catalog["id"],)).fetchone()
    manifest = catalog["manifest"]
    if ((catalog["catalog_id"], catalog["catalog_version"], catalog["status"]) !=
            (CATALOG_ID, CATALOG_VERSION, "published") or package is None):
        raise ValueError("PROGRAM_VERSION_CONFLICT")
    plan = publication_plan(connection, package, manifest["case_version_ids"], "assessment")
    expected_manifest = {
        "schema_version": 1, "catalog_id": CATALOG_ID, "catalog_version": CATALOG_VERSION,
        "package_ref": {"id": plan["package_id"], "version": plan["package_version"],
                        "checksum": plan["package_checksum"]},
        "m2_checksum": plan["m2_checksum"], "organization_id": None,
        "usage_scope": "assessment", "case_version_ids": plan["case_version_ids"],
    }
    if manifest != expected_manifest:
        raise ValueError("PROGRAM_VERSION_CONFLICT")

    expected = _program(source, keys, baseline, config, catalog)
    roles = connection.execute("""SELECT role_profile_version_id FROM assessment_program_allowed_roles
        WHERE program_definition_id=%s ORDER BY display_order""", (existing["id"],)).fetchall()
    digest = assessment_programs.definition_checksum(
        code=expected["code"], version=expected["version"], name=expected["name"],
        assignment_ref=expected["assignment_ref"], mode=expected["mode"],
        configuration_id=config["id"], catalog_version_id=catalog["id"],
        role_version_ids=[role_id], source_refs=expected["source_refs_json"],
    )
    if (any(existing[key] != value for key, value in expected.items())
            or roles != [{"role_profile_version_id": role_id}] or existing["definition_checksum"] != digest):
        raise ValueError("PROGRAM_VERSION_CONFLICT")
    return config, catalog, package["id"]


def publish(connection, *, publisher, role_id, route, reason, baseline_configuration_id=None):
    """Publish the approved program or verify its exact existing definition."""
    require_release_publisher(connection, publisher)
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(hashtext('specialist-pilot@1.4.7'))")
        source = load_catalog(ROOT / CATALOG_PATH)
        keys = [(ref["id"], ref["version"]) for ref in route]
        if (not keys or len(keys) != len(set(keys)) or any(key not in source["cases"] for key in keys)
                or (baseline_configuration_id is None and keys != list(source["cases"]))):
            raise ValueError("SPECIALIST_ROUTE_INVALID")
        baseline = _configuration_source(connection, baseline_configuration_id)
        role = load_published_role_profile(connection, role_id)
        if role["scope"] != "base":
            raise ValueError("SPECIALIST_ROLE_NOT_PUBLISHED")
        if baseline_configuration_id is None and role["code"] != "specialist_expert":
            raise ValueError("SPECIALIST_ROLE_NOT_SUPPORTED")
        role_name = role["definition"]["description"]["name"]
        if any(role_name not in source["cases"][key]["passport"]["Шапка"]["Допустимые базовые роли"] for key in keys):
            raise ValueError("SPECIALIST_ROLE_NOT_SUPPORTED")

        program = connection.execute("""SELECT * FROM assessment_program_definitions
            WHERE code=%s AND version=%s""", (PROGRAM_CODE, PROGRAM_VERSION)).fetchone()
        if program is not None:
            config, catalog, package_id = _read_existing(connection, program, source, keys, baseline, role_id)
        else:
            package_id = import_passports(connection)
            cases = connection.execute("SELECT id FROM m5_case_versions WHERE package_id=%s ORDER BY id",
                                       (package_id,)).fetchall()
            publication = publish_catalog(connection, catalog_id=CATALOG_ID, catalog_version=CATALOG_VERSION,
                package_db_id=package_id, case_version_ids=[row["id"] for row in cases], usage_scope="assessment",
                published_by=publisher, decision_basis=reason, idempotency_key="specialist-pilot-1.4.7")
            catalog = catalog_readback(connection, publication["catalog_db_id"])
            config = assessment_programs.publish_catalog_configuration(connection, code=CONFIGURATION, baseline=baseline,
                catalog_id=catalog["id"], publisher=publisher, reason=reason)
            if baseline_configuration_id is None and config["name"] != baseline["name"]:
                raise ValueError("PROGRAM_VERSION_CONFLICT")
            program = assessment_programs.publish_definition(connection,
                program=_program(source, keys, baseline, config, catalog), role_ids=[role_id], publisher_user_id=publisher)
    return {
        "program_id": program["id"], "program_version": program["version"],
        "program_checksum": program["definition_checksum"], "configuration_id": config["id"],
        "catalog_db_id": catalog["id"], "catalog_version": catalog["catalog_version"],
        "catalog_checksum": catalog["manifest_checksum"], "package_db_id": package_id,
        "package_checksum": catalog["manifest"]["package_ref"]["checksum"],
        "m2_checksum": catalog["manifest"]["m2_checksum"],
    }
