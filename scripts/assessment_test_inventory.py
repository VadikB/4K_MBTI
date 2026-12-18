"""Обезличенная read-only сверка перед переключением общего TEST.

No users, answers, context JSON, raw dialogue or credential values are selected.
Hashed Assessment and assignment IDs identify technical records for an owner decision.
Run from the established TEST checkout, before deployment; no schema initialization.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import sys

TEST_CHECKOUT=Path('/home/vadim_bogachev/projects/Agent4K-Test')


def reference(kind,value):
    return kind+':'+hashlib.sha256(f'p4k07:{kind}:{value}'.encode()).hexdigest()[:24]


def inventory(c):
    names = ('organization_assessment_assignments', 'organization_assessment_program_connections',
             'assessments', 'assessment_situations', 'assessment_m6_results', 'assessment_work',
             'm8_results', 'm8_result_revisions', 'm8_reports', 'm8_report_access_events',
             'assessment_program_definitions', 'organization_assessment_source_bindings')
    available = {r['name'] for r in c.execute("""
        SELECT name FROM unnest(%s::text[]) names(name)
        WHERE to_regclass(current_schema()||'.'||name) IS NOT NULL
    """, (list(names),))}
    if available != set(names):
        raise ValueError('ASSESSMENT_INVENTORY_SCHEMA_INCOMPLETE')
    counts = {name: c.execute(f'SELECT count(*) AS n FROM {name}').fetchone()['n'] for name in names}
    assessments = [{
        'ref': reference('assessment', row['assessment_id']),
        'assignment_ref': reference('assignment', row['assignment_id']),
        'status': row['status'], 'plan_checksum': row['plan_checksum'],
        'program_checksum': row['program_checksum'],
    } for row in c.execute("""SELECT assessment_id,assignment_id,status,plan_checksum,program_checksum
        FROM assessments ORDER BY assessment_id""")]
    assignments = [{
        'ref': reference('assignment', row['id']), 'status': row['status'], 'active': row['active'],
    } for row in c.execute("""SELECT id,status,status='active' AND revoked_at IS NULL AS active
        FROM organization_assessment_assignments ORDER BY id""")]
    programs = [dict(row) for row in c.execute("""SELECT id,code,version,status,definition_checksum
        FROM assessment_program_definitions ORDER BY id""")]
    binding_rows = c.execute("""SELECT assignment_id,assessment_configuration_id,role_profile_version_id
        FROM organization_assessment_source_bindings ORDER BY id""")
    bindings = [{'assignment_ref': reference('assignment', row['assignment_id']),
                 'configuration_id': row['assessment_configuration_id'],
                 'role_version_id': row['role_profile_version_id']} for row in binding_rows]
    bound = {row['assignment_ref'] for row in assessments}
    unmapped = [row['ref'] for row in assignments if row['active'] and row['ref'] not in bound]
    return {'contract': 'assessment-test-inventory/2', 'mode': 'READ_ONLY_ANONYMIZED', 'table_counts': counts,
            'assessments': assessments, 'assignments': assignments, 'programs': programs, 'source_bindings': bindings,
            'unmapped_active_assignment_refs': unmapped,
            'switch_gate': 'OWNER_DECISION_REQUIRED' if unmapped else 'ALL_ACTIVE_ASSIGNMENTS_BOUND',
            'migration_applied': False}


def main():
    if sys.platform!='linux' or Path.cwd().resolve()!=TEST_CHECKOUT:raise ValueError('TEST_CHECKOUT_REQUIRED')
    # The script may be piped before merge; use only the already installed config/database.
    from Api.config import BASE_DIR,DEPLOYMENT_PUBLIC_ORIGIN,settings
    if (BASE_DIR!=TEST_CHECKOUT or DEPLOYMENT_PUBLIC_ORIGIN!='https://test.4k-assistant.ru'
        or settings.db_name!='agent4k_test' or settings.db_host not in {'localhost','127.0.0.1','::1'}):
        raise ValueError('TEST_TARGET_REQUIRED')
    if os.getenv('PGSERVICE') or os.getenv('PGHOSTADDR','127.0.0.1') not in {'127.0.0.1','::1'}:
        raise ValueError('TEST_LIBPQ_TARGET_REQUIRED')
    from Api.database import get_connection
    with get_connection() as c:
        c.execute('SET TRANSACTION READ ONLY')
        if c.info.dbname!='agent4k_test' or c.info.hostaddr not in {'127.0.0.1','::1'}:raise ValueError('TEST_CONNECTION_REQUIRED')
        result=inventory(c)
    print(json.dumps(result,ensure_ascii=False,default=str))

if __name__=='__main__':main()
