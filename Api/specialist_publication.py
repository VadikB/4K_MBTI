"""Publication adapter for the validated M5 v1.5 passport package."""
from __future__ import annotations

import json

from Api import assessment_programs
from Api.cycle_execution_manifest import ROOT, checksum
from Api.m5_specialist_passport_catalog import CATALOG_PATH, load_catalog
from Api.m5_catalog_integrity import publish_catalog, require_release_publisher
from scripts.release_specialist_pilot import release_configuration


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
    from Api.m5_passport_generation import M2, SOURCE_MANIFEST
    m2, _ = load_m2(M2, SOURCE_MANIFEST)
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
    rows = connection.execute('SELECT * FROM m5_case_versions WHERE package_id=%s ORDER BY id', (package['id'],)).fetchall()
    if (usage_scope != 'assessment' or set(selected) != {row['id'] for row in rows}
            or {(row['case_id'], row['case_version']) for row in rows} != set(expected)
            or package['package_checksum'] != checksum({'manifest': catalog['manifest'],
                                                        'package': {'cases': list(expected.values())}})):
        raise ValueError('SPECIALIST_PUBLICATION_SOURCE_MISMATCH')
    for row in rows:
        source = expected[row['case_id'], row['case_version']]
        if row['content_json'] != source or row['content_checksum'] != checksum(source):
            raise ValueError('SPECIALIST_PUBLICATION_CASE_MISMATCH')
    m2 = json.loads((ROOT / 'assessment_definitions/methodologies/competencies_4k/1.1/manifest.json').read_bytes())
    return {'package_db_id': package['id'], 'package_id': package['package_id'],
            'package_version': package['package_version'], 'package_checksum': package['package_checksum'],
            'm2_checksum': checksum(m2), 'case_type_catalog_ref': catalog['manifest']['case_type_binding']['definition_ref'],
            'case_version_ids': selected, 'publishable': True, 'decisions': []}


def publish(connection, *, publisher, baseline_configuration_id, role_id, route, budget_minutes, generation_attempt_limit, reason):
    require_release_publisher(connection, publisher)
    connection.execute("SELECT pg_advisory_xact_lock(hashtext('specialist-pilot@1.4.7'))")
    package_id = import_passports(connection)
    cases = connection.execute('SELECT id FROM m5_case_versions WHERE package_id=%s ORDER BY id', (package_id,)).fetchall()
    bank = load_catalog(ROOT / CATALOG_PATH)['cases']
    keys = [(ref['id'], ref['version']) for ref in route]
    if not keys or len(keys) != len(set(keys)) or any(key not in bank for key in keys):
        raise ValueError('SPECIALIST_ROUTE_INVALID')
    if budget_minutes < sum(bank[key]['passport']['Шапка']['Примерное время прохождения, мин'] for key in keys):
        raise ValueError('ASSIGNMENT_BUDGET_EXCEEDED')
    catalog = publish_catalog(connection, catalog_id='specialist-pilot', catalog_version='1.4.7',
        package_db_id=package_id, case_version_ids=[row['id'] for row in cases], usage_scope='assessment',
        published_by=publisher, decision_basis=reason, idempotency_key='specialist-pilot-1.4.7')
    baseline = connection.execute('SELECT * FROM assessment_configurations WHERE id=%s',
                                  (baseline_configuration_id,)).fetchone()
    config = release_configuration(connection, code='specialist_pilot_v2_3', baseline=baseline,
        catalog_id=catalog['catalog_db_id'], publisher=publisher, reason=reason)
    role = connection.execute('''SELECT r.code,v.status FROM assessment_role_profile_versions v
        JOIN assessment_role_profiles r ON r.id=v.role_profile_id WHERE v.id=%s''', (role_id,)).fetchone()
    if not role or role['code'] != 'specialist_expert' or role['status'] != 'published':
        raise ValueError('SPECIALIST_ROLE_NOT_PUBLISHED')
    if type(generation_attempt_limit) is not int or generation_attempt_limit < 1:
        raise ValueError('SPECIALIST_GENERATION_ATTEMPT_LIMIT_INVALID')
    execution = {'generation_attempt_limit': generation_attempt_limit, 'schema_version': 1, 'route': route, 'budget_minutes': budget_minutes,
                 'catalog': {'id': 'specialist-pilot', 'version': '1.4.7'}}
    from Api.specialist_preparation import prompt_snapshot
    preparation_prompts = prompt_snapshot()
    program = assessment_programs.publish_definition(connection, program={
        'code': 'specialist_pilot', 'version': '2.3', 'name': baseline['name'],
        'assignment_ref': 'specialist-pilot', 'mode': 'dialogue',
        'assessment_configuration_id': config['id'], 'catalog_version_id': catalog['catalog_db_id'],
        'source_refs_json': {**{key: config[key] for key in (
            'methodology_version_id', 'scenario_version_id', 'prompt_bundle_checksum')},
            'assignment_execution': execution, 'as_preparation': preparation_prompts}}, role_ids=[role_id], publisher_user_id=publisher)
    return {'program_id': program['id'], 'program_version': program['version'],
            'configuration_id': config['id'], 'catalog_db_id': catalog['catalog_db_id'],
            'catalog_version': '1.4.7', 'package_db_id': package_id}
