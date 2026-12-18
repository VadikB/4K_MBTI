"""LEGACY-03 feature variants and runtime stability of the migrated v2 schema."""

import json
import subprocess
import sys
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
import pytest

from Api import schema_bootstrap
from Api.assessment import legacy_cleanup, legacy_cleanup_catalog
from Api.assessment.legacy_cleanup_target import require_synthetic_connection
from tests.legacy04_rehearsal import ROOT, bootstrap_legacy03, legacy03_tree, rehearsal_database, subprocess_env


pytestmark = pytest.mark.integration
TELEGRAM_TABLES = {'educational_channel_operations', 'external_educational_contexts', 'telegram_assessment_subjects'}
PROJECT_TABLE = 'educational_project_organizations'
INTERVIEW_TABLE = 'agent_conversation_sessions'
FEATURE_TABLES = TELEGRAM_TABLES | {PROJECT_TABLE, INTERVIEW_TABLE}
PROJECT = {'project_ref': 'project:421', 'project_code': 'PRJ-421A00000000'}
SUBJECT = 'c0d6598f-b899-4818-b47d-5e981a80335b'
INTEGRATION_TOKEN = 'synthetic-legacy04-runtime-schema-integration-token'
ASSIGNMENT_REF = 'legacy04-runtime-schema-context'
USER_EMAIL = 'legacy04-runtime-schema@example.test'
ACTION = {'schema_version': 1, 'action_id': 'synthetic-already-committed', 'expected_revision': 1,
          'input': {'kind': 'confirm'}}


def _feature_tables(connection):
    tables = connection.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'").fetchall()
    return {table['tablename'] for table in tables} & FEATURE_TABLES


def _migrate(connection, installed):
    plan = legacy_cleanup.inspect(connection)
    assert plan['status'] == 'ready', plan['issues']
    assert plan['create_active_feature_tables'] == sorted(FEATURE_TABLES - installed)
    assert legacy_cleanup.migrate(connection, approved_plan=plan)['state'] == 'migrated'


def _run_application(database_url, phase, state=None):
    with psycopg.connect(database_url, row_factory=dict_row) as connection:
        require_synthetic_connection(connection)
    feature_setting = 'false' if phase == 'disabled' else 'true'
    env = {
        **subprocess_env(database_url),
        'APP_BASE_URL': 'https://test.4k-assistant.ru', 'APP_ORIGIN_MODE': 'public',
        'TG_STUDENT_CHANNEL_ENABLED': feature_setting,
        'TG_PROJECT_ORGANIZATION_REGISTRATION_ENABLED': feature_setting,
        'TG_STUDENT_REGISTERED_PROJECT_CODES': json.dumps([PROJECT['project_code']]),
        'TG_BOT_INTEGRATION_TOKEN': INTEGRATION_TOKEN,
    }
    result = subprocess.run([sys.executable, '-B', '-m', 'tests.integration.test_legacy04_runtime_schema_db', phase],
                            cwd=ROOT, env=env, input=json.dumps(state), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, (result.stderr or result.stdout)[-3000:]
    return json.loads(result.stdout.split('LEGACY04_RUNTIME_SCHEMA_RESULT=')[-1])


def test_missing_feature_tables_are_provisioned_before_use_and_two_restarts(legacy03_tree, rehearsal_database):
    bootstrap_legacy03(legacy03_tree, rehearsal_database, telegram=False, project_registration=False, acquaintance=False)
    with psycopg.connect(rehearsal_database, row_factory=dict_row) as connection:
        with connection.transaction():
            assert _feature_tables(connection) == set()
        _migrate(connection, set())
        with connection.transaction():
            assert _feature_tables(connection) == FEATURE_TABLES
            schema_bootstrap.check_schema(connection)
            marker = schema_bootstrap.schema_marker(connection)

    state = None
    for phase in ('use', 'disabled', 'resume'):
        state = _run_application(rehearsal_database, phase, state)
        with psycopg.connect(rehearsal_database, row_factory=dict_row) as connection:
            assert _feature_tables(connection) == FEATURE_TABLES
            legacy_cleanup_catalog.verify_target(connection)
            schema_bootstrap.check_schema(connection)
            assert schema_bootstrap.schema_marker(connection) == marker
    with psycopg.connect(rehearsal_database, row_factory=dict_row) as connection:
        assert connection.execute('SELECT external_subject_ref FROM telegram_assessment_subjects').fetchone() == {
            'external_subject_ref': UUID(SUBJECT),
        }
        assert connection.execute('SELECT assignment_ref,status FROM educational_channel_operations').fetchone() == {
            'assignment_ref': ASSIGNMENT_REF, 'status': 'completed',
        }
        assert connection.execute('SELECT stage FROM agent_conversation_sessions WHERE session_id=%s',
                                  (state['session'],)).fetchone() == {'stage': 'ask_telegram'}


@pytest.mark.parametrize(('telegram', 'projects', 'acquaintance'), [
    pytest.param(True, False, False, id='telegram-only'),
    pytest.param(False, True, False, id='project-registration-only'),
    pytest.param(False, False, True, id='acquaintance-only'),
    pytest.param(True, True, True, id='all-enabled'),
])
def test_installed_legacy_feature_variants_are_preserved(legacy03_tree, rehearsal_database, telegram, projects, acquaintance):
    from Api import educational_project_organizations, telegram_subjects

    bootstrap_legacy03(legacy03_tree, rehearsal_database, telegram=telegram, project_registration=projects,
                       acquaintance=acquaintance)
    with psycopg.connect(rehearsal_database, row_factory=dict_row) as connection:
        with connection.transaction():
            expected = (TELEGRAM_TABLES if telegram else set()) | ({PROJECT_TABLE} if projects else set()) | (
                {INTERVIEW_TABLE} if acquaintance else set())
            assert _feature_tables(connection) == expected
            if projects:
                org, _ = educational_project_organizations.register(connection, **PROJECT)
            else:
                org = connection.execute("INSERT INTO organizations(code,name) VALUES('r21-org','Synthetic') RETURNING id").fetchone()['id']
            if telegram:
                telegram_subjects.resolve(connection, external_subject_ref=SUBJECT, organization_id=org)
            if acquaintance:
                connection.execute("""INSERT INTO agent_conversation_sessions(session_id,mode,stage)
                    VALUES('existing-acquaintance','new_user','ask_full_name')""")
            before = _feature_rows(connection, expected)
        _migrate(connection, expected)
        with connection.transaction():
            assert _feature_tables(connection) == FEATURE_TABLES
            schema_bootstrap.check_schema(connection)
            assert _feature_rows(connection, expected) == before


def _feature_rows(connection, tables):
    from psycopg import sql

    return {table: connection.execute(sql.SQL('SELECT to_jsonb(row) AS data FROM {} row ORDER BY data').format(
        sql.Identifier('public', table))).fetchall() for table in tables}


def _telegram_request(organization_ref):
    return {**PROJECT, 'source_system': 'telegram_student_bot', 'external_subject_ref': SUBJECT,
            'organization_ref': organization_ref}


def _start_features(client):
    from Api import telegram_channel as telegram
    from Api.agent import interviewer_agent
    from Api.database import get_connection
    from Api.web_session_service import web_session_service
    from scripts.student_pilot_test_bundle import load_test_release, publish_test_release
    from tests.assessment_assignment_fixtures import payload, seed_baseline

    with get_connection() as connection:
        publisher, _, organization, _, _ = seed_baseline(connection)
        program = publish_test_release(connection, load_test_release(), publisher=publisher, principal='r21-owned-test')
        program_scope = connection.execute("""SELECT p.assessment_configuration_id, r.role_profile_version_id
            FROM assessment_program_definitions p JOIN assessment_program_allowed_roles r ON p.id=r.program_definition_id
            WHERE p.id=%s""", (program['program_id'],)).fetchone()
        role_id = program_scope['role_profile_version_id']
        configuration = next(cfg for cfg in telegram.list_published_configurations(connection)
                             if cfg['id'] == program_scope['assessment_configuration_id'])
        role = telegram.load_published_role_profile(connection, role_id)
        user = connection.execute('INSERT INTO users(email) VALUES(%s) RETURNING id', (USER_EMAIL,)).fetchone()['id']
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
            VALUES (%s,%s,'member','admin_add')""", (organization, user))
    dialogue = interviewer_agent.start(USER_EMAIL, user=None, bootstrap_user_id=user)
    assert dialogue.stage == 'ask_personal_data_consent'
    session_cookie = web_session_service.create_session(user)

    project = payload(client.post('/integration/v1/educational-project-organizations', json=PROJECT))
    assert project['status'] == 'created'
    subject = payload(client.post('/integration/v1/subjects/resolve', json=_telegram_request(project['organization_ref'])))
    assert subject == {'external_subject_ref': SUBJECT, 'status': 'provisioned'}
    snapshot = {
        'schema_version': 1, 'kind': 'educational_project_assessment_context', 'assignment_ref': ASSIGNMENT_REF,
        'project': {'code': PROJECT['project_code'], 'local_ref': PROJECT['project_ref']},
        'participant': {'external_subject_ref': SUBJECT},
        'role': {'agent4k_role_profile_version_id': role_id, 'agent4k_role_profile_checksum': role['checksum']},
        'assessment_spec': {'assessment_configuration_ref': configuration['ref'],
                            'assessment_configuration_checksum': configuration['reference_checksum']},
    }
    context = payload(client.post('/integration/v1/educational-contexts/prepare',
                                  json={'snapshot': snapshot, 'checksum': telegram.checksum(snapshot)}))
    assert context['assignment_ref'] == ASSIGNMENT_REF
    state = payload(client.get(f'/integration/v1/educational-assignments/{ASSIGNMENT_REF}/channel-state'))
    assert state['state'] == 'awaiting_admission'
    # Install one completed transport receipt through its normal persistence
    # functions. The actual HTTP replay below consumes it without another Assessment.
    with get_connection() as connection:
        request, request_hash = telegram._channel_request(assignment_ref=ASSIGNMENT_REF, action_id=ACTION['action_id'],
                                                          expected_revision=1, action_input=ACTION['input'])
        operation = telegram._reserve_channel_operation(connection, assignment_ref=ASSIGNMENT_REF,
            idempotency_key='r21-addressed-replay', request=request, request_checksum=request_hash, execution={})
        telegram._complete_channel_operation(connection, operation_id=operation['id'], result=state)
    return {'session': dialogue.session_id, 'cookie': session_cookie, 'organization': project['organization_ref'],
            'telegram_state': state}


def _check_features_after_restart(client, phase, state):
    from Api.routes import SESSION_COOKIE_NAME
    from tests.assessment_assignment_fixtures import payload

    client.cookies.set(SESSION_COOKIE_NAME, state['cookie'])
    project = client.post('/integration/v1/educational-project-organizations', json=PROJECT)
    subject = client.post('/integration/v1/subjects/resolve', json=_telegram_request(state['organization']))
    if phase == 'disabled':
        assert payload(project, 503)['detail'] == 'PROJECT_ORGANIZATION_REGISTRATION_DISABLED'
        assert payload(subject, 503)['detail'] == 'TELEGRAM_CHANNEL_DISABLED'
        message, stage = 'Согласен', 'ask_full_name'
    else:
        assert payload(project)['organization_ref'] == state['organization']
        assert payload(project)['status'] == 'existing'
        assert payload(subject)['status'] == 'existing'
        replay = client.post(f'/integration/v1/educational-assignments/{ASSIGNMENT_REF}/channel-actions',
                             headers={'Idempotency-Key': 'r21-addressed-replay'}, json=ACTION)
        assert payload(replay) == state['telegram_state']
        message, stage = 'Алексей Тестов', 'ask_telegram'
    reply = payload(client.post('/users/agent/message', json={'session_id': state['session'], 'message': message}))
    assert reply['session_id'] == state['session'] and reply['stage'] == stage
    return state


if __name__ == '__main__':
    from fastapi.testclient import TestClient
    from main import app
    from tests.assessment_assignment_fixtures import payload

    with TestClient(app, base_url='https://testserver', headers={'Authorization': 'Bearer ' + INTEGRATION_TOKEN}) as client:
        assert payload(client.get('/health/ready'))['database'] == 'ready'
        phase = sys.argv[1]
        result = _start_features(client) if phase == 'use' else _check_features_after_restart(client, phase, json.load(sys.stdin))
    print('LEGACY04_RUNTIME_SCHEMA_RESULT=' + json.dumps(result))
