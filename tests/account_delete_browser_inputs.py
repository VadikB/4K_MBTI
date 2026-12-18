"""F02: synthetic graph and independent SQL readback on a marker-owned stand."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.test_stand import environment, owned


def _publish_program(c, source, publisher):
    from Api.assessment_programs import publish_definition
    from tests.assessment_assignment_fixtures import synthetic_catalog_execution

    row = c.execute("""SELECT configuration.catalog_version_id, role.code
        FROM assessment_configurations configuration
        JOIN assessment_role_profile_versions version ON version.id=%s
        JOIN assessment_role_profiles role ON role.id=version.role_profile_id
        WHERE configuration.id=%s""", (source['role_profile_version_id'], source['assessment_configuration_id'])).fetchone()
    return publish_definition(c, program={
        'code': 'f02-synthetic', 'version': '1.0', 'name': 'Synthetic F02',
        'assignment_ref': 'f02-synthetic', 'mode': 'dialogue',
        'assessment_configuration_id': source['assessment_configuration_id'],
        'catalog_version_id': row['catalog_version_id'],
        'source_refs_json': {'assessment_execution': synthetic_catalog_execution(
            c, row['catalog_version_id'], role_code=row['code'],
        )},
    }, role_ids=[source['role_profile_version_id']], publisher_user_id=publisher)


def history(c, user_id, org, program):
    """Сохранить синтетическую Assessment для проверки полного удаления аккаунта."""
    from Api.m5_case_runtime import checksum
    from psycopg.types.json import Jsonb
    from tests.path_admin_browser_inputs import close_cabinet_assessment, seed_cabinet_report

    profile = c.execute("""SELECT p.id, p.checksum, p.content_json, r.id AS role_id, r.checksum AS role_checksum
        FROM assessment_personalized_profiles p JOIN assessment_role_profile_versions r ON r.id=p.role_profile_version_id
        WHERE p.user_id=%s AND p.organization_id=%s AND p.assessment_configuration_id=%s""",
        (user_id, org, program['assessment_configuration_id']),).fetchone()
    assignment = c.execute("""INSERT INTO organization_assessment_assignments
        (organization_id,recipient_user_id,assignment_ref,operation_id,request_fingerprint)
        VALUES(%s,%s,%s,%s,'synthetic-f02') RETURNING id""",
        (org, user_id, program['assignment_ref'], str(uuid4())),).fetchone()['id']
    identity, situation, turn, work = (uuid4() for _ in range(4))
    case = program['source_refs_json']['assessment_execution']['route'][0]
    plan = {
        'program': {'id': program['id'], 'code': program['code'], 'version': program['version'],
                    'checksum': program['definition_checksum']},
        'catalog': {'db_id': program['catalog_version_id']},
        'profile': {'id': profile['id'], 'checksum': profile['checksum'], 'content': profile['content_json']},
        'role': {'id': profile['role_id'], 'checksum': profile['role_checksum']},
        'route': [{'case': case}],
    }
    c.execute("""INSERT INTO assessments
        (assessment_id,assignment_id,owner_user_id,program_definition_id,program_checksum,
         catalog_version_id,profile_id,plan_json,plan_checksum,status,started_at)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,'active',NOW())""",
        (identity, assignment, user_id, program['id'], program['definition_checksum'], program['catalog_version_id'],
         profile['id'], Jsonb(plan), checksum(plan)))
    case_input = {'case': case, 'fixture': 'F02'}
    c.execute("""INSERT INTO assessment_situations
        (situation_id,assessment_id,position,case_id,case_version,state,input_json,input_checksum,presented_at)
        VALUES(%s,%s,0,%s,%s,'active',%s,%s,NOW())""",
        (situation, identity, case['id'], case['version'], Jsonb(case_input), checksum(case_input)))
    c.execute("""INSERT INTO assessment_history(id,situation_id,sequence_no,kind,author,text,occurred_at)
        VALUES(%s,%s,1,'turn','assessee','Synthetic deletion fixture',NOW())""", (turn, situation))
    final = {'fixture': 'F02', 'history_id': str(turn)}
    c.execute("""UPDATE assessment_situations SET state='closed',closed_at=NOW(),close_reason='submitted',
        final_json=%s,final_checksum=%s WHERE situation_id=%s""", (Jsonb(final), checksum(final), situation))
    c.execute("""INSERT INTO assessment_work(id,assessment_id,situation_id,kind,work_key,priority,state,payload,finished_at)
        VALUES(%s,%s,%s,'m6',%s,3,'completed','{}',NOW())""", (work, identity, situation, 'f02:' + str(work)))
    close_cabinet_assessment(c, identity)
    report = seed_cabinet_report(c, user_id, identity, 'ready')
    result = c.execute('SELECT id FROM m8_results WHERE assessment_id=%s', (identity,)).fetchone()['id']
    access = c.execute("""INSERT INTO m8_report_access_events(report_id,user_id,channel,contract_version)
        VALUES(%s,%s,'api','m8-report-access/1.1.0') RETURNING id""", (report['report_id'], user_id)).fetchone()['id']
    job = c.execute("""INSERT INTO assessment_preparation_jobs(operation_id,user_id,user_payload_json,personalized_profile_id)
        VALUES(%s,%s,'{}',%s) RETURNING id""", (str(uuid4()), user_id, profile['id'])).fetchone()['id']
    # Capture exact keys independently of the purge plan. Later readback uses these keys.
    return {
        'organization_assessment_assignments': assignment, 'assessment_personalized_profiles': profile['id'],
        'assessments': identity, 'assessment_situations': situation, 'assessment_history': turn,
        'assessment_work': work, 'm8_results': result, 'm8_result_revisions': report['results_revision_id'],
        'm8_reports': report['report_id'], 'm8_report_access_events': access, 'assessment_preparation_jobs': job,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'readback'])
    parser.add_argument('--state', required=True, type=Path)
    parser.add_argument('--internal', action='store_true')
    args = parser.parse_args()
    state = json.loads(args.state.read_text())
    with owned(state):
        pass
    if not args.internal:
        result = subprocess.run([sys.executable, __file__, args.action, '--state', str(args.state), '--internal'],
            env=environment(state), cwd=ROOT, capture_output=True, text=True, timeout=90)
        if result.returncode:
            raise RuntimeError(result.stderr)
        print(result.stdout.strip().split('\n')[-1])
        return
    assert os.getenv('AGENT4K_ISOLATED_STAND') == '1'
    from psycopg import sql
    from Api.database import close_connection_pool, get_connection
    from Api.web_session_service import web_session_service
    from Api.routes import SESSION_COOKIE_NAME
    try:
        with get_connection() as c:
            if args.action == 'prepare':
                org = c.execute("SELECT id FROM organizations WHERE code='e102_synthetic'").fetchone()['id']
                other_org = c.execute("INSERT INTO organizations(code,name) VALUES('f02_control','Synthetic F02 control') RETURNING id").fetchone()['id']
                users = {}
                for label, email in [('super', 'superadmin@example.test')]:
                    users[label] = dict(c.execute('SELECT id,email FROM users WHERE email=%s', (email,)).fetchone())
                for label in ['member', 'dual', 'admin', 'foreign', 'last_admin', 'scope', 'legacy']:
                    email = f'f02-{label}@example.test'
                    uid = c.execute('INSERT INTO users(email,full_name) VALUES(%s,%s) RETURNING id',
                        (email, 'Synthetic F02 '+label)).fetchone()['id']
                    c.execute("INSERT INTO user_identities(user_id,provider,email,is_primary,is_verified,verified_at) VALUES(%s,'email_magic_link',%s,TRUE,TRUE,NOW())", (uid, email))
                    users[label] = {'id': uid, 'email': email}
                    c.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,is_participant,admission_source,admitted_at)
                        VALUES(%s,%s,%s,%s,'admin_add',NOW())""", (other_org if label in ['foreign', 'last_admin'] else org,
                            uid, 'admin' if label in ['admin', 'last_admin'] else 'member', label != 'legacy'))
                from Api.assessment_contexts import create_user_context_draft, confirm_user_context, create_personalized_profile
                from Api.assessment_role_profiles import select_role_profile_for_user
                from Api.auth_service import _hash_password
                source = c.execute('SELECT * FROM assessment_personalized_profiles ORDER BY id LIMIT 1').fetchone()
                for label in ['member', 'dual']:
                    uid = users[label]['id']
                    select_role_profile_for_user(c, user_id=uid, version_id=source['role_profile_version_id'])
                    version = create_user_context_draft(c, user_id=uid, identity={'full_name': 'Synthetic F02'},
                        professional={'position_or_status': 'Synthetic specialist'})
                    confirm_user_context(c, version_id=version, user_id=uid)
                    create_personalized_profile(c, user_id=uid, assessment_configuration_id=source['assessment_configuration_id'],
                        organization_context_version_id=source['organization_context_version_id'],
                        role_profile_version_id=source['role_profile_version_id'], user_context_version_id=version)
                    profile = c.execute("INSERT INTO user_role_profiles(user_id,raw_position) VALUES(%s,'Synthetic F02') RETURNING id", (uid,)).fetchone()['id']
                    c.execute('UPDATE users SET active_profile_id=%s WHERE id=%s', (profile, uid))
                    salt, digest = _hash_password(state['password'])
                    c.execute('INSERT INTO auth_password_credentials(user_id,email,password_hash,password_salt) VALUES(%s,%s,%s,%s)',
                        (uid, users[label]['email'], digest, salt))
                c.execute("UPDATE organization_memberships SET role='admin' WHERE user_id=%s", (users['dual']['id'],))
                c.execute("""INSERT INTO organization_invitations(organization_id,created_by_user_id,token_hash,expires_at)
                    VALUES(%s,%s,%s,NOW()+INTERVAL '1 day')""", (other_org, users['scope']['id'], str(uuid4())))
                program = _publish_program(c, source, users['super']['id'])
                for label in ['member', 'dual']:
                    users[label]['rows'] = history(c, users[label]['id'], org, program)
                state['f02'] = {'organization_id': org, 'other_organization_id': other_org, 'users': users}
                c.commit()
                args.state.write_text(json.dumps(state, default=str))
                # Synthetic sessions are returned privately to Playwright, never exported as evidence.
                print(json.dumps({**state['f02'], 'cookie_name': SESSION_COOKIE_NAME,
                    'sessions': {label: web_session_service.create_session(users[label]['id'])
                        for label in ['super', 'admin', 'member']}}, default=str))
            else:
                result = {}
                for label, user in state['f02']['users'].items():
                    uid = user['id']
                    keys = {'assessments': 'assessment_id', 'assessment_situations': 'situation_id'}
                    checks = {table: c.execute(sql.SQL('SELECT count(*) AS n FROM {} WHERE {}=%s').format(
                        sql.Identifier(table), sql.Identifier(keys.get(table, 'id'))),
                        (key,)).fetchone()['n'] for table, key in user.get('rows', {}).items()}
                    for table, column in [('users', 'id'), ('organization_memberships', 'user_id'),
                            ('auth_password_credentials', 'user_id'), ('user_identities', 'user_id'),
                            ('user_role_profiles', 'user_id'), ('web_user_sessions', 'user_id')]:
                        checks[table] = c.execute(sql.SQL('SELECT count(*) AS n FROM {} WHERE {}=%s').format(
                            sql.Identifier(table), sql.Identifier(column)), (uid,)).fetchone()['n']
                    result[label] = {'counts': checks, 'receipts': [dict(row) for row in c.execute(
                        "SELECT operation_id,target_id,actor_user_id FROM data_deletion_receipts WHERE target_type='account' AND target_id=%s", (uid,)).fetchall()]}
                result['organizations'] = [dict(row) for row in c.execute('SELECT id,code,name,is_active FROM organizations ORDER BY id').fetchall()]
                print(json.dumps(result, default=str))
    finally:
        close_connection_pool()


if __name__ == '__main__':
    main()
