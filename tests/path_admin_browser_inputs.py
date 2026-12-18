"""Synthetic browser setup/readback using the SAME real HTTP/PG test inputs."""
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


def allow_second_organization(connection, admin_id):
    from Api.schema_bootstrap import fingerprint
    from psycopg import sql

    # Only the synthetic administrator can belong to two organizations in this owned stand.
    connection.execute('DROP INDEX uq_organization_memberships_user')
    connection.execute(sql.SQL('CREATE UNIQUE INDEX uq_organization_memberships_user '
                               'ON organization_memberships(user_id) WHERE user_id <> {}').format(sql.Literal(admin_id)))
    connection.execute('UPDATE app_bootstrap SET schema_hash=%s', (fingerprint(connection),))


def seed_participants(scope):
    from Api.auth_service import _hash_password
    from Api.database import get_connection

    with get_connection() as c:
        empty = c.execute("""INSERT INTO organizations(code,name)
            VALUES('adm-vis-03-empty','Синтетическая организация без программы') RETURNING id""").fetchone()['id']
        allow_second_organization(c, scope['admin'])
        c.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,is_participant)
            VALUES(%s,%s,'admin',FALSE)""", (empty, scope['admin']))
        for key, name in [('member', 'Синтетический новый участник'), ('second', 'Синтетический автор обращения')]:
            c.execute('UPDATE users SET full_name=%s WHERE id=%s', (name, scope[key]))
        registered_email = 'registered-adm-vis-03@example.test'
        registered = c.execute("""INSERT INTO users(email,full_name,job_description)
            VALUES(%s,'Синтетический зарегистрированный участник','Аналитик') RETURNING id""",
            (registered_email,)).fetchone()['id']
        c.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source,admitted_at)
            VALUES(%s,%s,'member','admin_add',NOW())""", (scope['org'], registered))
        salt, digest = _hash_password('Synthetic!' + uuid4().hex)
        c.execute("""INSERT INTO auth_password_credentials(user_id,email,password_hash,password_salt)
            VALUES(%s,%s,%s,%s)""", (registered, registered_email, digest, salt))
        c.commit()
    return {'empty_organization_id': empty, 'foreign_organization_id': scope['foreign'],
            'member_id': scope['member'], 'appeal_member_id': scope['second'], 'registered_id': registered,
            'ref': scope['ref'], 'role': scope['role'], 'unavailable_role': scope['student']}


def prepare_participant_appeal(scope):
    from Api import acquaintance
    from Api.database import get_connection
    from tests.path_admin_contract_checks import payload, ready, session

    with session(scope['admin']) as client:
        revision = ready(client, scope)['id']
        result = client.post(f"/users/admin/organizations/{scope['org']}/assessment-assignments",
                             json=payload(scope, user_ids=[scope['second']], role_profile_version_id=scope['role']))
        assert result.status_code == 200, result.text
    assignment = result.json()['items'][0]['assignment_id']
    with get_connection() as c:
        issue = acquaintance.report_issue(c, user_id=scope['second'], message='Синтетическое обращение о должности',
                                          operation_id=uuid4(), assignment_id=assignment, questionnaire_revision_id=revision)
        c.commit()
    return issue['id']


def serve_participants(state):
    import uvicorn
    from Api import routes
    from main import app

    def synthetic_delivery(*, email, purpose, **_):
        assert email.endswith('@example.test') and purpose == 'organization_invitation'

    # Call the real HTTP handler and database transaction, with an isolated mail sink.
    routes.settings.auth_invitation_token_secret = uuid4().hex + uuid4().hex
    routes.settings.email_provider = 'postmark'
    routes.send_auth_action_email = synthetic_delivery
    uvicorn.run(app, host='127.0.0.1', port=state['port'], lifespan='off', access_log=False)


def seed_appeals_reentry(scope):
    from Api.auth_service import _hash_password, auth_service
    from Api.database import get_connection
    from tests.path_admin_contract_checks import payload, session

    with session(scope['admin']) as client:
        assigned = client.post(f"/users/admin/organizations/{scope['org']}/assessment-assignments",
                               json=payload(scope, role_profile_version_id=scope['role']))
        assert assigned.status_code == 200, assigned.text
    auth_service.ensure_schema()
    accounts = {}
    with get_connection() as c:
        for role, name in [('admin', 'Синтетический автор ответа'),
                           ('member', 'Синтетический участник обращений')]:
            user_id = scope[role]
            password = 'SyntheticAppeal!2-' + uuid4().hex
            salt, digest = _hash_password(password)
            email = c.execute('UPDATE users SET full_name=%s WHERE id=%s RETURNING email',
                              (name, user_id)).fetchone()['email']
            c.execute("""INSERT INTO auth_password_credentials
                (user_id,email,password_hash,password_salt) VALUES(%s,%s,%s,%s)""",
                (user_id, email, digest, salt))
            accounts[role] = {'id': user_id, 'email': email, 'name': name, 'password': password}
        c.commit()
    return {'organization_id': scope['org'], 'assessment_name': scope['config']['name'],
            'assignment_id': assigned.json()['items'][0]['assignment_id'], **accounts}


def seed_cabinet(scope, *, visual_states=False):
    from Api.database import get_connection
    from Api.invitation_outcomes import encode_reason
    from Api.m5_case_runtime import checksum
    from psycopg.types.json import Jsonb
    from tests.path_admin_contract_checks import confirm_participant_profile, payload, session

    names = {
        'sent': 'Письмо отправлено',
        'running': 'Подготовка идёт',
        'first_failed': 'Сбой до старта',
        'failed': 'Сбой подготовки',
        'active': 'Проходит оценку',
        'ready': 'Полный результат',
        'limited': 'Ограниченный результат',
        'no_result': 'Результат без балла',
        'without_score': 'Наблюдения без балла',
        'unavailable': 'Публикация недоступна',
        'old_edition': 'Отчёт прежней версии программы',
        'legacy_report': 'Исторический отчёт без привязки',
        'old_batch': 'Участник прежней рассылки',
        'unverified_invitation': 'Приглашение без подтверждённой привязки',
        'profile_ready': 'Участник с закреплённым профилем',
        'profile_pending': 'Участник с общим профилем',
    }
    if visual_states:
        names.update(stale='Устаревшее состояние подготовки',
                     unknown_failure='Сбой без сведений об этапе', processing_failed='Сбой обработки результата',
                     assessment_failed='Карточка подготовки Assessment')
    members = {'assign': scope['member'], 'unknown': scope['second']}
    invitations = {}
    with get_connection() as c:
        c.execute("UPDATE users SET full_name='Участник для назначения' WHERE id=%s", (members['assign'],))
        c.execute("UPDATE users SET full_name='Отправка не подтверждена' WHERE id=%s", (members['unknown'],))
        for key, name in names.items():
            email = f'{key}-{uuid4().hex[:12]}@example.test'
            members[key] = c.execute(
                "INSERT INTO users(email,full_name,job_description) VALUES(%s,%s,'Синтетическая должность') RETURNING id",
                (email, name)).fetchone()['id']
            c.execute("INSERT INTO organization_memberships(organization_id,user_id,role,admission_source,admitted_at) "
                      "VALUES(%s,%s,'member','admin_add',NOW())", (scope['org'], members[key]))
        current, previous, peer_org = seed_cabinet_programs(c, scope)
        c.execute("""UPDATE organization_assessment_program_connections SET is_current=FALSE,superseded_at=NOW()
            WHERE organization_id=%s AND is_current=TRUE""", (scope['org'],))
        c.execute("""UPDATE organization_assessment_program_connections SET is_current=TRUE,superseded_at=NULL
            WHERE id=%s""", (current['connection_id'],))
        emails = {row['id']: row['email'] for row in c.execute(
            'SELECT id,email FROM users WHERE id=ANY(%s)', (list(members.values()),)).fetchall()}
        general_profile = c.execute("""INSERT INTO user_role_profiles(user_id,normalized_duties)
            VALUES(%s,'Синтетические обязанности') RETURNING id""", (members['profile_pending'],)).fetchone()['id']
        general_role = c.execute("""INSERT INTO roles(code,name)
            VALUES('cabinet-profile-fixture','Синтетическая роль') RETURNING id""").fetchone()['id']
        c.execute("""UPDATE users SET active_profile_id=%s, company_industry='Синтетический контекст',
            role_id=%s WHERE id=%s""", (general_profile, general_role, members['profile_pending']))
        c.commit()
    scoped_members = {key: member for key, member in members.items()
                      if key not in {'assign', 'unknown', 'sent', 'old_batch', 'unverified_invitation'}}
    with session(scope['admin']) as client:
        response = client.post(f"/users/admin/organizations/{scope['org']}/assessment-assignments",
                               json=payload(scope, user_ids=list(scoped_members.values()), role_profile_version_id=scope['role']))
        assert response.status_code == 200, response.text
        assignments = {item['user_id']: item['assignment_id'] for item in response.json()['items']}
    reports = {}
    assessments = {}
    profiles = {}
    for key, member_id in scoped_members.items():
        assignment_id = assignments[member_id]
        if key == 'profile_pending':
            profiles[key] = {'assignment_id': assignment_id, 'profile_id': None}
            continue
        profile_id = confirm_participant_profile({**scope, 'member': member_id})
        with get_connection() as c:
            assessment = c.execute("""SELECT assessment_id,plan_json FROM assessments
                WHERE assignment_id=%s AND owner_user_id=%s AND program_definition_id=%s AND profile_id=%s""",
                (assignment_id, member_id, current['program_definition_id'], profile_id)).fetchone()
            assert assessment is not None, key
            assert assessment['plan_json']['profile']['id'] == profile_id, key
            assessments[key] = str(assessment['assessment_id'])
            if key in {'running', 'stale', 'first_failed', 'unknown_failure', 'assessment_failed'}:
                # The old preparation records are negative controls for the current cabinet.
                seed_cabinet_assessment_stage(c, assessment, 'preparing', failed=key != 'running')
                status = 'running' if key in {'running', 'stale'} else 'failed'
                operation = 'cabinet-' + uuid4().hex
                request = {'kind': 'assessment', 'organization_id': scope['org'], 'assignment_ref': scope['ref'],
                           'assignment_id': assignment_id, 'personalized_profile_id': profile_id,
                           'questionnaire_revision_id': c.execute(
                               'SELECT questionnaire_revision_id FROM organization_assessment_source_bindings WHERE assignment_id=%s',
                               (assignment_id,)).fetchone()['questionnaire_revision_id']}
                c.execute("""INSERT INTO product_cycle_preparation_operations
                    (operation_id,user_id,request_json,request_checksum,status)
                    VALUES(%s,%s,%s,%s,%s)""",
                    (operation, member_id, Jsonb(request), checksum(request), status))
                if key != 'unknown_failure':
                    c.execute("""INSERT INTO preparation_observations
                        (source,operation_id,attempt_token,kind,stage,status,heartbeat_at)
                        VALUES('cycle',%s,'cabinet-fixture','assessment','checking',%s,
                               NOW()-CASE WHEN %s THEN INTERVAL '3 minutes' ELSE INTERVAL '0 seconds' END)""",
                        (operation, status, key == 'stale'))
                if key == 'first_failed':
                    _, cycle = seed_cabinet_cycle(c, scope, member_id, assignment_id, profile_id, 'prepared')
                    seed_preparation_plan(c, member_id, cycle, planned=8)
            elif key in {'ready', 'limited', 'no_result', 'without_score', 'unavailable', 'old_edition', 'processing_failed'}:
                program = previous if key == 'old_edition' else current
                if key == 'old_edition':
                    operation = 'cabinet-' + uuid4().hex
                    assignment_id = c.execute("""INSERT INTO organization_assessment_assignments
                        (organization_id,recipient_user_id,assignment_ref,operation_id,request_fingerprint)
                        VALUES(%s,%s,%s,%s,%s) RETURNING id""",
                        (scope['org'], member_id, program['assignment_ref'], operation, operation)).fetchone()['id']
                    identity = seed_completed_cabinet_assessment(c, member_id, assignment_id, profile_id, program)
                else:
                    identity = assessment['assessment_id']
                    close_cabinet_assessment(c, identity)
                if key == 'processing_failed':
                    c.execute("""INSERT INTO assessment_work(id,assessment_id,kind,work_key,priority,state,payload,error_code)
                        VALUES(%s,%s,'report','cabinet-processing-failed',3,'failed','{}','SYNTHETIC_PROCESSING_FAILURE')""",
                        (uuid4(), identity))
                else:
                    reports[key] = seed_cabinet_report(
                        c, member_id, None, identity, 'ready' if key == 'old_edition' else key,
                        newer_unpublished=key == 'ready', is_assessment=True)
            else:
                cycle_status = {'failed': 'paused', 'active': 'active', 'profile_ready': 'prepared'}.get(key, 'calculated')
                cycle_id, cycle = seed_cabinet_cycle(c, scope, member_id, assignment_id, profile_id, cycle_status)
                if key == 'legacy_report':
                    reports[key] = seed_cabinet_report(c, member_id, cycle, cycle_id, 'ready')
                    seed_cabinet_plan(c, member_id, cycle, None)
                elif key == 'failed':
                    seed_next_failure(c, member_id, cycle, cycle_id, profile_id,
                        planned=8 if visual_states else 2, completed=2 if visual_states else 0)
                    seed_cabinet_assessment_stage(c, assessment, 'waiting', failed=True, completed=1)
                elif key == 'active':
                    seed_cabinet_assessment_stage(c, assessment, 'active')
                elif key == 'profile_ready':
                    profiles[key] = {'assignment_id': assignment_id, 'profile_id': profile_id}
            c.commit()
    with get_connection() as c:
        batch = 'cabinet-batch-' + uuid4().hex
        recipients = [emails[members[key]] for key in ('unknown', 'old_batch')]
        invitation_fixtures = [
            ('sent', 'accepted', scope['ref'], 'cabinet-' + uuid4().hex),
            ('unknown', 'sending', previous['assignment_ref'], batch),
            ('old_batch', 'accepted', previous['assignment_ref'], batch),
            ('unverified_invitation', 'sending', '', 'cabinet-legacy-' + uuid4().hex),
        ]
        if visual_states:
            # Seed the invitation history after profile confirmation.
            invitation_fixtures.append(('first_failed', 'sending', previous['assignment_ref'], 'cabinet-prior-' + uuid4().hex))
            invitation_fixtures.append(('unknown_failure', 'accepted', '', 'cabinet-unbound-' + uuid4().hex))
        for key, delivery, ref, operation in invitation_fixtures:
            email = emails[members[key]]
            invitation = c.execute("""INSERT INTO organization_invitations
                (organization_id,token_hash,expires_at,created_by_user_id,recipient_email,purpose,
                 delivery_status,request_id,assignment_ref,delivery_error)
                VALUES(%s,%s,NOW()+INTERVAL '2 days',%s,%s,'personal_registration',%s,%s,%s,%s) RETURNING id""",
                (scope['org'], checksum([operation, email]), scope['admin'], email, delivery, operation, ref,
                 encode_reason(delivery, delivery, recipients=recipients if operation == batch else [email]))).fetchone()
            invitations[key] = {'id': invitation['id'], 'operation': operation, 'email': email, 'ref': ref}
        if visual_states:
            # A consumed link and a completed registration are independent facts.
            c.execute("UPDATE organization_invitations SET used_at=NOW() WHERE id=%s",
                      (invitations['unknown_failure']['id'],))
        catalog_case_count = c.execute("""SELECT COUNT(*) AS n FROM m5_catalog_case_versions cases
            JOIN assessment_program_definitions program ON program.catalog_version_id=cases.catalog_db_id
            WHERE program.id=%s""", (current['program_definition_id'],)).fetchone()['n']
        c.commit()
    return {'members': members, 'assignments': {key: assignments[member] for key, member in scoped_members.items()},
            'invitations': invitations, 'assessments': assessments, 'reports': reports,
            'profiles': profiles, 'ref': scope['ref'], 'role': scope['second_role'], 'catalog_case_count': catalog_case_count,
            'program_id': current['program_definition_id'], 'ordinary_program_id': scope['program'],
            'other_org': scope['foreign'], 'peer_org': peer_org, 'peer_ref': previous['assignment_ref'],
            'peer_program_id': previous['program_definition_id']}


def seed_cabinet_cycle(c, scope, member_id, assignment_id, profile_id, status):
    cycle_id = uuid4()
    cycle = c.execute("""INSERT INTO m5_cycles
        (cycle_id,owner_user_id,organization_id,assignment_id,personalized_profile_id,
         profile_ref_json,selected_role_ref_json,target_set_json,target_set_checksum,
         time_budget_seconds,calendar_window_seconds,parameter_sources_json,
         usage_scope,status,created_by,started_at,collection_closed_at)
        VALUES(%s,%s,%s,%s,%s,'{}','{}','[]','synthetic',600,3600,'{}',
        'assessment',%s,%s,CASE WHEN %s THEN NULL ELSE NOW() END,
        CASE WHEN %s THEN NOW() END) RETURNING id""",
        (cycle_id, member_id, scope['org'], assignment_id, profile_id, status, member_id,
         status == 'prepared', status in {'calculation_pending', 'calculated'})).fetchone()['id']
    return cycle_id, cycle


def seed_cabinet_programs(c, scope):
    from Api.assessment_programs import current_connection, definition_checksum
    from Api.m5_case_runtime import checksum
    from Api.pilot_plan_admission import CONTRACT
    from psycopg.types.json import Jsonb

    ordinary = current_connection(c, organization_id=scope['org'])
    assert 'pilot_plan_admission' not in ordinary['source_refs_json']
    roles = [role['version_id'] for role in ordinary['roles']]

    def pilot_version(version, ref):
        # The cabinet reads saved reports and a program reference. It does not run pilot admission.
        pilot = {'contract': CONTRACT, 'artifact_id': 'synthetic-cabinet', 'artifact_version': version}
        sources = {**ordinary['source_refs_json'], 'pilot_plan_admission': {
            **pilot, 'snapshot_checksum': checksum(pilot)}}
        digest = definition_checksum(code=ordinary['program_code'], version=version, name=ordinary['program_name'],
            assignment_ref=ref, mode=ordinary['mode'], configuration_id=ordinary['assessment_configuration_id'],
            catalog_version_id=ordinary['catalog_version_id'], role_version_ids=roles, source_refs=sources)
        program_id = c.execute("""INSERT INTO assessment_program_definitions
            (code,version,name,assignment_ref,mode,status,assessment_configuration_id,catalog_version_id,
             source_refs_json,definition_checksum,published_by_user_id,published_at)
            SELECT code,%s,name,%s,mode,'draft',assessment_configuration_id,catalog_version_id,
                   %s,%s,published_by_user_id,NOW()
            FROM assessment_program_definitions WHERE id=%s RETURNING id""",
            (version, ref, Jsonb(sources), digest, scope['program'])).fetchone()['id']
        c.execute("""INSERT INTO assessment_program_allowed_roles
            (program_definition_id,role_profile_version_id,display_order)
            SELECT %s,role_profile_version_id,display_order FROM assessment_program_allowed_roles
            WHERE program_definition_id=%s""", (program_id, scope['program']))
        c.execute("UPDATE assessment_program_definitions SET status='published' WHERE id=%s", (program_id,))
        connection_id = c.execute("""INSERT INTO organization_assessment_program_connections
            (organization_id,program_definition_id,connected_by_user_id,operation_id,request_fingerprint,is_current,superseded_at)
            VALUES(%s,%s,%s,%s,'synthetic',FALSE,NOW()) RETURNING id""",
            (scope['org'], program_id, scope['super'], 'cabinet-' + version)).fetchone()['id']
        return {**ordinary, 'connection_id': connection_id, 'program_definition_id': program_id,
                'program_version': version, 'assignment_ref': ref, 'definition_checksum': digest}

    previous = pilot_version('test.0', 'previous-' + scope['ref'])
    current = pilot_version('test.2', scope['ref'])
    peer_org = c.execute("""INSERT INTO organizations(code,name)
        VALUES('cabinet-peer','Вторая организация') RETURNING id""").fetchone()['id']
    allow_second_organization(c, scope['admin'])
    c.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
        VALUES(%s,%s,'admin','admin_add')""", (peer_org, scope['admin']))
    c.execute("""INSERT INTO organization_assessment_program_connections
        (organization_id,program_definition_id,connected_by_user_id,operation_id,request_fingerprint)
        VALUES(%s,%s,%s,'cabinet-peer','synthetic')""", (peer_org, previous['program_definition_id'], scope['super']))
    return current, previous, peer_org


def seed_cabinet_plan(c, member_id, cycle, program):
    from tests.historical_assessment_fixture import insert_original_plan

    content = {'status': 'READY', 'route': []}
    if program:
        content['pilot_plan_binding'] = {
            'contract': 'm7_pilot_plan_binding/1',
            'program_ref': {'id': program['program_definition_id'], 'code': program['program_code'],
                            'version': program['program_version'], 'checksum': program['definition_checksum'],
                            'connection_id': program['connection_id']}}
    insert_original_plan(c, cycle={'id': cycle}, profile_ref={}, full_targets=[], planned_targets=[], requirements=[],
              rules={'snapshot_checksum': 'synthetic'}, content=content, created_by=member_id,
              key=f'cabinet-report-{cycle}', request_hash='synthetic')


def seed_preparation_plan(c, member_id, cycle, *, planned):
    from Api.m5_case_runtime import checksum
    from psycopg.types.json import Jsonb

    plan, revision = uuid4(), uuid4()
    rules = {'algorithm_version': 'synthetic'}
    content = {'route': [{'position_no': number} for number in range(1, planned + 1)]}
    c.execute("""INSERT INTO m7_cycle_plans
        (id,cycle_db_id,profile_ref_json,full_target_set_json,planned_target_set_json,
         observation_requirements_json,rules_json,rules_checksum,status,created_by)
        VALUES(%s,%s,'{}','[]','[]','[]',%s,%s,'READY',%s)""",
        (plan, cycle, Jsonb(rules), checksum(rules), member_id))
    c.execute("""INSERT INTO m7_plan_revisions
        (id,plan_id,cycle_db_id,revision_no,content_json,content_checksum,reason)
        VALUES(%s,%s,%s,1,%s,%s,'synthetic')""", (revision, plan, cycle, Jsonb(content), checksum(content)))
    return revision


def seed_next_failure(c, member_id, cycle, cycle_id, profile_id, *, planned, completed):
    from Api.m5_case_runtime import checksum
    from psycopg.types.json import Jsonb

    revision = seed_preparation_plan(c, member_id, cycle, planned=planned)
    if completed:
        seed_completed_positions(c, member_id, cycle, profile_id, revision, completed)
    operation = 'cabinet-next-' + uuid4().hex
    request = {'kind': 'next', 'cycle_id': str(cycle_id), 'historical_record': True}
    c.execute("""INSERT INTO product_cycle_preparation_operations
        (operation_id,user_id,request_json,request_checksum,status) VALUES(%s,%s,%s,%s,'failed')""",
        (operation, member_id, Jsonb(request), checksum(request)))
    c.execute("""INSERT INTO preparation_observations
        (source,operation_id,attempt_token,kind,stage,status)
        VALUES('cycle',%s,'cabinet-fixture','next','checking','failed')""", (operation,))


def seed_completed_positions(c, member_id, cycle, profile_id, revision, completed):
    session_id = c.execute("""INSERT INTO m5_cycle_sessions(session_id,cycle_db_id,ordinal,status,created_by)
        VALUES(%s,%s,1,'paused',%s) RETURNING id""", (uuid4(), cycle, member_id)).fetchone()['id']
    case_version = c.execute('SELECT id FROM m5_case_versions ORDER BY id LIMIT 1').fetchone()['id']
    for position in range(1, completed + 1):
        situation = uuid4()
        situation_id = c.execute("""INSERT INTO m5_assessment_situations
            (assessment_situation_id,case_version_id,personalized_profile_id,cycle_db_id,session_db_id,
             status,snapshot_json,execution_payload_json,snapshot_checksum,closed_at)
            VALUES(%s,%s,%s,%s,%s,'closed','{}','{}',%s,NOW()) RETURNING id""",
            (situation, case_version, profile_id, cycle, session_id, str(situation))).fetchone()['id']
        c.execute("""INSERT INTO m7_route_positions
            (id,cycle_db_id,plan_revision_id,position_no,case_id,case_version,expected_targets_json,state,current_as_db_id)
            VALUES(%s,%s,%s,%s,'synthetic','1','[]','completed',%s)""",
            (uuid4(), cycle, revision, position, situation_id))


def seed_completed_cabinet_assessment(c, member_id, assignment_id, profile_id, program):
    """Historical report control with an assignment from the previous program edition."""
    from Api.m5_case_runtime import checksum
    from psycopg.types.json import Jsonb

    profile = c.execute("""SELECT p.checksum,p.frozen_at,p.content_json,
        jsonb_build_object('id',version.id,'version',version.version,'checksum',version.checksum,
                           'code',role.code,'name',version.definition_json->'description'->>'name') AS role
        FROM assessment_personalized_profiles p
        JOIN assessment_role_profile_versions version ON version.id=p.role_profile_version_id
        JOIN assessment_role_profiles role ON role.id=version.role_profile_id WHERE p.id=%s""",
        (profile_id,)).fetchone()
    assert profile["frozen_at"] is not None
    identity = uuid4()
    plan = {
        "program": {"id": program["program_definition_id"], "version": program["program_version"],
                    "code": program["program_code"], "checksum": program["definition_checksum"]},
        "catalog": {"db_id": program["catalog_version_id"]},
        "profile": {"id": profile_id, "checksum": profile["checksum"], "content": profile["content_json"]},
        "role": profile["role"],
        "route": [{"case": {"id": "CASE.SYNTHETIC", "version": "1"}}],
    }
    c.execute("""INSERT INTO assessments
        (assessment_id,assignment_id,owner_user_id,program_definition_id,program_checksum,
         catalog_version_id,profile_id,plan_json,plan_checksum,status)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,'planned')""",
        (identity, assignment_id, member_id, program["program_definition_id"], program["definition_checksum"],
         program["catalog_version_id"], profile_id, Jsonb(plan), checksum(plan)))
    close_cabinet_assessment(c, identity)
    return identity


def close_cabinet_assessment(c, identity):
    """Freeze the synthetic collection used by browser reader fixtures."""
    from Api.assessment import storage
    from Api.m5_case_runtime import checksum
    from psycopg.types.json import Jsonb

    frozen = storage.assessment(c, identity)
    closed_at = storage.now(c)
    presented = c.execute("""SELECT situation_id,position,case_id,case_version,presented_at,closed_at,close_reason,final_checksum
        FROM assessment_situations WHERE assessment_id=%s AND presented_at IS NOT NULL ORDER BY position""",
        (identity,)).fetchall()
    collection = storage.encoded({'plan': frozen['plan_json'], 'plan_checksum': frozen['plan_checksum'],
                                  'presented': presented, 'closed_at': closed_at, 'reason': 'route_completed'})
    c.execute("""UPDATE assessments SET status='collection_closed',
        started_at=COALESCE(started_at,%s-INTERVAL '1 minute'),closed_at=%s,close_reason='route_completed',
        collection_json=%s,collection_checksum=%s WHERE assessment_id=%s""",
        (closed_at, closed_at, Jsonb(collection), checksum(collection), identity))


def seed_cabinet_assessment_stage(c, assessment, status, *, failed=False, completed=0):
    identity = assessment['assessment_id']
    c.execute("""UPDATE assessments SET status=%s,position=%s,
        started_at=CASE WHEN %s THEN NOW()-INTERVAL '1 minute' END
        WHERE assessment_id=%s""", (status, completed, status in {'active', 'waiting'}, identity))
    route = assessment['plan_json']['route']
    for position in range(completed + int(failed)):
        case = route[position]['case']
        closed = position < completed
        c.execute("""INSERT INTO assessment_situations
            (situation_id,assessment_id,position,case_id,case_version,state,input_json,input_checksum,
             presented_at,closed_at,close_reason)
            VALUES(%s,%s,%s,%s,%s,%s,'{}','synthetic',
              CASE WHEN %s THEN NOW()-INTERVAL '1 minute' END,
              CASE WHEN %s THEN NOW() END, %s)""",
            (uuid4(), identity, position, case['id'], case['version'], 'closed' if closed else 'failed',
             closed, closed, 'explicit_submission' if closed else None))


def seed_cabinet_report(c, member_id, cycle, cycle_id, status, *,
                        newer_unpublished=False, is_assessment=False, pdf_ready=False):
    # Saved synthetic result inputs. The real customer API still checks the
    # published ID, status, organization membership and exact Assessment.
    from Api.assessment import storage
    from Api.m5_case_runtime import checksum
    from psycopg.types.json import Jsonb

    c46, calculation, result, revision, report, alternate = (uuid4() for _ in range(6))
    if is_assessment:
        c46 = calculation = None
        c.execute('INSERT INTO m8_results(id,assessment_id) VALUES(%s,%s)', (result, cycle_id))
    else:
        c.execute("""INSERT INTO m7_c46_revisions
            (id,cycle_db_id,revision_no,status,composition_checksum,payload_json,payload_checksum)
            VALUES(%s,%s,1,'collection_snapshot','synthetic','{}','synthetic')""", (c46, cycle))
        c.execute("""INSERT INTO m6_cycle_calculations
            (id,cycle_db_id,revision_no,request_key,request_hash,composition_checksum,
             input_json,input_hash,result_json,result_hash,c56_json,c56_hash,created_by)
            VALUES(%s,%s,1,'cabinet','synthetic','synthetic','{}','synthetic','{}','synthetic','{}','synthetic',%s)""",
            (calculation, cycle, member_id))
        c.execute('INSERT INTO m8_results(id,cycle_db_id) VALUES(%s,%s)', (result, cycle))
    outcomes = {'ready': 'full_score', 'limited': 'partial_score',
                'without_score': 'result_without_score', 'no_result': 'no_result'}
    payload = {'assessed_skill_profile': [{'outcome': outcomes[status]}]} if status in outcomes else {}
    composition_checksum = 'synthetic'
    if is_assessment:
        frozen = storage.assessment(c, cycle_id, owner=member_id, lock=False)
        plan = frozen['plan_json']
        composition_checksum = frozen['collection_checksum']
        assert frozen['collection_json'] and checksum(frozen['collection_json']) == composition_checksum
        profile_ref = {name: plan['profile'][name] for name in ('id', 'checksum')}
        payload.update(results_version='assessment-results/1.0.0', assessment_id=str(cycle_id),
                       subject_user_id=member_id, organization_id=frozen['organization_id'],
                       plan=plan, plan_checksum=frozen['plan_checksum'], role_ref=plan['role'],
                       profile_ref=profile_ref,
                       personalized_profile_snapshot={'ref': profile_ref, 'content': plan['profile']['content']},
                       collection_snapshot=frozen['collection_json'], composition_checksum=composition_checksum,
                       result_ref={'id': str(revision), 'assessment_id': str(cycle_id)}, processing={'status': 'completed'})
    c.execute("""INSERT INTO m8_result_revisions
        (id,results_id,revision_no,calculation_id,c46_revision_id,composition_checksum,payload_json,payload_checksum,reason,created_by)
        VALUES(%s,%s,1,%s,%s,%s,%s,%s,'synthetic',%s)""",
        (revision, result, calculation, c46, composition_checksum, Jsonb(payload), checksum(payload), member_id))
    content = {'contract': 'C-67', 'display': {'program_name': 'Имя программы в отчёте'}, 'skills': [],
               'descriptive': {'status': 'ready', 'summary': ['Синтетический результат для проверки кабинета.']}}
    template_version = 'synthetic'
    if pdf_ready:
        assert is_assessment
        template_version = 'm8-basic-report/1.5.0'
        content.update(template_version=template_version, limitations=[])
        content['descriptive']['claims'] = []
    if is_assessment:
        content.update(cycle_id=str(cycle_id), report_id=str(report), report_revision_no=1,
                       results_id=str(result), results_revision_id=str(revision), results_revision_no=1,
                       template_version=template_version, audience='assessee',
                       profile_ref=payload['profile_ref'], role_ref=payload['role_ref'], processing=payload['processing'],
                       provenance={'result_ref': payload['result_ref'], 'composition_checksum': composition_checksum})
    saved_status = {'unavailable': 'draft', 'without_score': 'limited'}.get(status, status)
    if is_assessment and status in outcomes:
        outcome = outcomes[status]
        content["skills"] = [{"skill_id": "SYNTHETIC", "outcome": outcome,
                              "score": {"value": 0} if outcome in {"full_score", "partial_score"} else None}]
    editions = [(1, report)] if is_assessment else [(1, report), (2, alternate)]
    for rn, report_id in editions:
        c.execute("""INSERT INTO m8_reports
            (id,result_revision_id,revision_no,audience,template_version,c67_json,c67_checksum,status,request_key,request_hash,created_by)
            VALUES(%s,%s,%s,'assessee',%s,%s,%s,%s,%s,'synthetic',%s)""",
            (report_id, revision, rn, template_version, Jsonb(content), checksum(content),
             saved_status, f'cabinet-{rn}', member_id))
    if status != 'unavailable' and not is_assessment:
        c.execute('INSERT INTO m8_published_reports(cycle_db_id,report_id) VALUES(%s,%s)', (cycle, report))
    if newer_unpublished:
        new_calculation, new_revision = uuid4(), uuid4()
        if is_assessment:
            new_calculation = None
        else:
            c.execute("""INSERT INTO m6_cycle_calculations
                (id,cycle_db_id,revision_no,request_key,request_hash,composition_checksum,
                 input_json,input_hash,result_json,result_hash,c56_json,c56_hash,created_by)
                VALUES(%s,%s,2,'cabinet-new','synthetic','synthetic','{}','synthetic','{}','synthetic','{}','synthetic',%s)""",
                (new_calculation, cycle, member_id))
        new_payload = {**payload, 'assessed_skill_profile': [{'outcome': 'result_without_score'}]}
        if is_assessment:
            new_payload['result_ref'] = {**payload['result_ref'], 'id': str(new_revision)}
        c.execute("""INSERT INTO m8_result_revisions
            (id,results_id,revision_no,calculation_id,c46_revision_id,composition_checksum,
             payload_json,payload_checksum,reason,created_by)
            VALUES(%s,%s,2,%s,%s,%s,%s,%s,'synthetic',%s)""",
            (new_revision, result, new_calculation, c46, composition_checksum, Jsonb(new_payload), checksum(new_payload), member_id))
    return {'report_id': str(report), 'cycle_id': str(cycle_id), 'results_revision_id': str(revision)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'cabinet', 'visual-states', 'readback', 'appeals-reentry',
                                           'cabinet-state', 'cabinet-race-start', 'cabinet-unconfirmed-closure', 'participants',
                                           'prepare-participant-appeal', 'serve-participants'])
    parser.add_argument('--state', required=True, type=Path)
    parser.add_argument('--internal', action='store_true')
    args = parser.parse_args()
    state = json.loads(args.state.read_text())
    with owned(state):
        pass
    if not args.internal:
        command = [sys.executable, __file__, args.action, '--state', str(args.state), '--internal']
        if args.action == 'serve-participants':
            os.execve(sys.executable, command, environment(state))
        subprocess.run(command, env=environment(state), cwd=ROOT, check=True, timeout=60)
        return
    if os.getenv('AGENT4K_ISOLATED_STAND') != '1':
        raise RuntimeError('ISOLATED_STAND_REQUIRED')
    from tests.path_admin_contract_checks import create_scope, session, ready, assignment_counts, snapshot
    from Api.database import get_connection, close_connection_pool
    from Api.web_session_service import web_session_service
    from Api.routes import SESSION_COOKIE_NAME
    try:
        if args.action == 'serve-participants':
            serve_participants(state)
        elif args.action == 'prepare-participant-appeal':
            print(json.dumps({'issue_id': prepare_participant_appeal(state['path_admin'])}))
        elif args.action == 'participants':
            scope = create_scope()
            fixture = seed_participants(scope)
            state['path_admin'] = scope
            args.state.write_text(json.dumps(state, default=str))
            print(json.dumps({**fixture, 'organization_id': scope['org'], 'cookie_name': SESSION_COOKIE_NAME,
                              'session': web_session_service.create_session(scope['admin'])}))
        elif args.action in {'prepare', 'cabinet', 'visual-states', 'appeals-reentry'}:
            with_cabinet = args.action in {'cabinet', 'visual-states'}
            scope = create_scope(include_second_role=with_cabinet)
            with session(scope['admin']) as client:
                ready(client, scope)
            if args.action == 'appeals-reentry':
                print(json.dumps(seed_appeals_reentry(scope)))
                return
            with get_connection() as c:
                emails = {str(row['id']): row['email'] for row in c.execute(
                    'SELECT id,email FROM users WHERE id=ANY(%s)', ([scope['member'], scope['second']],)).fetchall()}
            cabinet = seed_cabinet(scope, visual_states=args.action == 'visual-states') if with_cabinet else {}
            state['path_admin'] = scope
            if args.action == 'visual-states':
                state['cabinet_assignments'] = cabinet['assignments']
            args.state.write_text(json.dumps(state, default=str))
            # Short-lived synthetic session goes via private child stdout only;
            # caller never writes it into evidence or browser trace.
            print(json.dumps({'organization_id': scope['org'], 'member_emails': emails,
                'cookie_name': SESSION_COOKIE_NAME,
                'super_session': web_session_service.create_session(scope['super']),
                'program_id': scope['program'],
                'session': web_session_service.create_session(scope['admin']),
                **({'foreign_session': web_session_service.create_session(scope['foreign_admin']), **cabinet}
                   if with_cabinet else {})}))
        elif args.action == 'cabinet-race-start':
            with get_connection() as c:
                started = c.execute("""UPDATE assessments SET status='active',started_at=NOW()
                    WHERE assignment_id=%s AND status='preparing' AND started_at IS NULL
                    RETURNING assessment_id,position""", (state['cabinet_assignments']['first_failed'],)).fetchone()
                assert started is not None
                situation = c.execute("""UPDATE assessment_situations SET state='active',presented_at=NOW()
                    WHERE assessment_id=%s AND position=%s AND state='failed'""",
                    (started['assessment_id'], started['position']))
                assert situation.rowcount == 1
                c.commit()
        elif args.action == 'cabinet-unconfirmed-closure':
            assignments = [state['cabinet_assignments'][key] for key in ('running', 'assessment_failed')]
            # Contradictory closure exercises the fail-closed reader with the real frozen plan intact.
            with get_connection() as c:
                changed = c.execute("""UPDATE assessments SET status='collection_closed',closed_at=NOW(),
                    close_reason='assignment_revoked'
                    WHERE assignment_id=ANY(%s) AND started_at IS NULL AND status='preparing'""", (assignments,))
                assert changed.rowcount == len(assignments)
                c.commit()
        elif args.action == 'cabinet-state':
            saved = snapshot()
            state_tables = {name: saved[name] for name in ('assessment_preparation_jobs',
                'product_cycle_preparation_operations', 'm5_cycles', 'organization_assessment_assignments')}
            with get_connection() as c:
                assessments = c.execute("""SELECT a.assignment_id,a.assessment_id::text AS assessment_id,
                    a.program_definition_id,a.profile_id,a.plan_checksum,a.status
                    FROM assessments a JOIN organization_assessment_assignments aa ON aa.id=a.assignment_id
                    WHERE aa.organization_id=%s ORDER BY a.assignment_id""", (state['path_admin']['org'],)).fetchall()
                cancellations = c.execute("""SELECT assignment_id, COUNT(*) AS count
                    FROM organization_assessment_assignment_audit WHERE organization_id=%s
                    GROUP BY assignment_id ORDER BY assignment_id""", (state['path_admin']['org'],)).fetchall()
            print(json.dumps({'projection_sources': state_tables, 'assessments': assessments, 'cancellations': cancellations}))
        else:
            print(json.dumps(assignment_counts(state['path_admin'])))
    finally:
        close_connection_pool()


if __name__ == '__main__':
    main()
