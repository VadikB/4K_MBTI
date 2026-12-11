"""Обезличенная read-only сверка перед переключением общего TEST.

No users, answers, context JSON, raw dialogue or credential values are selected.
Cycle UUIDs and hashed assignment IDs are technical references for an owner decision.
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
    names=('organization_assessment_assignments','m5_cycles','m5_cycle_sessions','m5_assessment_situations',
        'user_sessions','assessment_answers','assessment_answer_drafts','m6_assessments','m8_results','m8_reports',
        'assessments','assessment_situations','assessment_m6_results','assessment_totals',
        'assessment_program_definitions','organization_assessment_source_bindings')
    columns={name:{r['column_name'] for r in c.execute('''SELECT column_name FROM information_schema.columns
        WHERE table_schema=current_schema() AND table_name=%s''',(name,)).fetchall()} for name in names}
    counts={name:c.execute(f'SELECT count(*) AS n FROM {name}').fetchone()['n'] for name in names if columns[name]}
    cycles=[]
    if columns['m5_cycles']:
        for row in c.execute('''SELECT cycle_id,status,assignment_id,usage_scope,
            target_set_checksum,execution_manifest_checksum FROM m5_cycles ORDER BY cycle_id''').fetchall():
            cycles.append({'cycle_ref':str(row['cycle_id']),'status':row['status'],'usage_scope':row['usage_scope'],
                'assignment_ref':reference('assignment',row['assignment_id']) if row['assignment_id'] else None,
                'target_set_checksum':row['target_set_checksum'],'execution_manifest_checksum':row['execution_manifest_checksum']})
    assignments=[]
    if columns['organization_assessment_assignments']:
        for row in c.execute('SELECT id,status FROM organization_assessment_assignments ORDER BY id').fetchall():
            assignments.append({'ref':reference('assignment',row['id']),'status':row['status']})
    sessions=[]
    if 'status' in columns['user_sessions']:
        for row in c.execute('SELECT status,count(*) AS n FROM user_sessions GROUP BY status ORDER BY status').fetchall():sessions.append(dict(row))
    programs=[];bindings=[];new_refs=set()
    if columns['assessment_program_definitions']:
        programs=[dict(r) for r in c.execute('''SELECT id,code,version,status,definition_checksum
            FROM assessment_program_definitions ORDER BY id''').fetchall()]
    if columns['organization_assessment_source_bindings']:
        bindings=[{'assignment_ref':reference('assignment',r['assignment_id']),
            'configuration_id':r['assessment_configuration_id'],'role_version_id':r['role_profile_version_id']}
            for r in c.execute('''SELECT assignment_id,assessment_configuration_id,role_profile_version_id
                FROM organization_assessment_source_bindings ORDER BY id''').fetchall()]
    if columns['assessments']:
        new_refs={reference('assignment',r['assignment_id']) for r in c.execute('SELECT assignment_id FROM assessments').fetchall()}
    # A closed collection without a completed calculation still needs an explicit
    # disposition; this command neither classifies it as migrated nor restarts it.
    terminal={'calculated'}
    pending=[x for x in cycles if x['usage_scope']=='assessment' and x['status'] not in terminal]
    finished_refs={x['assignment_ref'] for x in cycles if x['usage_scope']=='assessment' and x['status'] in terminal}
    unmapped=[x['ref'] for x in assignments if x['status']=='active' and x['ref'] not in new_refs|finished_refs]
    return {'contract':'assessment-test-inventory/1','mode':'READ_ONLY_ANONYMIZED','table_counts':counts,
        'legacy_cycles':cycles,'assignments':assignments,'legacy_session_statuses':sessions,
        'programs':programs,'source_bindings':bindings,'unmapped_active_assignment_refs':unmapped,
        'unfinished_legacy_assessments':pending,
        'switch_gate':'OWNER_DECISION_REQUIRED' if pending or unmapped else 'NO_UNFINISHED_LEGACY_ASSIGNMENTS',
        'migration_applied':False}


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
