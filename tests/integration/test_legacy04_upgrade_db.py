"""Upgrade the exact accepted v1 writer schema in a dedicated guard cluster."""

import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
import pytest

from Api import schema_bootstrap
from Api.assessment import legacy_cleanup


pytestmark = pytest.mark.integration
LEGACY_SHA = '4d3032e7504ce34c69beef13b0d0f1ed19c76c0e'


def _prepare_source(test_database_url):
    root = Path(__file__).resolve().parents[2]
    tree = root.parent.parent / 'p4k-legacy-03' / root.name
    if not tree.is_dir():
        pytest.skip('Upgrade proof requires the preserved LEGACY-03 checkout in the native LEGACY-04 guard run')
    git = ['git', '-C', str(tree)]
    assert subprocess.check_output([*git, 'rev-parse', 'HEAD'], text=True).strip() == LEGACY_SHA
    assert not subprocess.check_output([*git, 'status', '--porcelain'], text=True).strip()
    params = conninfo_to_dict(test_database_url)
    if (params.get('user') != 'p4k_guard' or '/tmp/mac-09/guard/pg-' not in params.get('host', '')
            or not params.get('dbname', '').startswith('legacy04_upgrade_test_') or params.get('port') != '54904'):
        pytest.skip('Use a dedicated native guard cluster for the authentic v1 upgrade')
    env = {key: os.environ[key] for key in ('PATH', 'TMPDIR') if key in os.environ}
    env.update(PYTHON_DOTENV_DISABLED='1', PYTHONDONTWRITEBYTECODE='1', DB_POOL_MIN_SIZE='0',
               DB_HOST=params['host'], DB_PORT=params['port'], DB_NAME=params['dbname'], DB_USER=params['user'],
               DB_PASSWORD='synthetic-local')
    subprocess.run([sys.executable, '-B', '-c', '''
from Api import telegram_channel
from Api.auth_service import auth_service
from Api.database import get_connection, ensure_core_schema
from Api.m5_generation_lab import ensure_lab_schema
from Api.schema_bootstrap import bootstrap_base, fingerprint
from Api.web_session_service import web_session_service
from Api.agent import interviewer_agent

with get_connection() as connection:
    bootstrap_base(connection)
ensure_core_schema()
with get_connection() as connection:
    ensure_lab_schema(connection)
    telegram_channel.ensure_schema(connection)
web_session_service.ensure_schema()
auth_service.ensure_schema()
interviewer_agent._ensure_session_schema()
with get_connection() as connection:
    connection.execute('UPDATE app_bootstrap SET schema_hash=%s', (fingerprint(connection),))
'''], cwd=tree, env=env, check=True, timeout=110)
    return root, env


def _upgrade_target(test_database_url):
    params = conninfo_to_dict(test_database_url)
    if (params.get('user') != 'p4k_guard' or '/tmp/mac-09/guard/pg-' not in params.get('host', '')
            or not params.get('dbname', '').startswith('p4k_guard_pytest_') or params.get('port') != '54904'):
        pytest.skip('Use a dedicated native guard cluster for the authentic v1 upgrade')
    database_name = 'legacy04_upgrade_test_' + uuid4().hex
    with psycopg.connect(test_database_url, autocommit=True) as administration:
        administration.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(database_name)))
    return make_conninfo(test_database_url, dbname=database_name)


@pytest.mark.parametrize('pre_362', [False, True])
def test_legacy04_full_schema_upgrade_rolls_back_unexpected_dependency_and_restarts(
    test_database_url, monkeypatch, pre_362,
):
    from Api import database

    target_url = _upgrade_target(test_database_url)
    root, env = _prepare_source(target_url)
    with psycopg.connect(target_url, row_factory=dict_row) as connection:
        with connection.transaction():
            if pre_362:
                # The older Telegram contract had the exact unconditional scope key.
                connection.execute('DROP INDEX telegram_current_context_scope')
                connection.execute('ALTER TABLE external_educational_contexts DROP COLUMN archived_at')
                connection.execute('''ALTER TABLE external_educational_contexts
                    ADD CONSTRAINT external_educational_contexts_organization_id_recipient_use_key
                    UNIQUE (organization_id,recipient_user_id,runtime_assignment_ref)''')
            user = connection.execute("INSERT INTO users(email) VALUES('legacy04-upgrade@example.test') RETURNING id").fetchone()['id']
            session = connection.execute("INSERT INTO user_sessions (session_code,user_id) VALUES('legacy04',%s) RETURNING id", (user,)).fetchone()['id']
            connection.execute('CREATE TABLE legacy04_test_unexpected (session_id integer REFERENCES user_sessions(id))')
            connection.execute('INSERT INTO legacy04_test_unexpected VALUES(%s)', (session,))
            connection.execute('UPDATE app_bootstrap SET schema_hash=%s',
                               (schema_bootstrap.fingerprint(connection, version=1),))
        before = legacy_cleanup.inspect(connection)
        with connection.transaction():
            connection.execute('ALTER TABLE assessments DISABLE TRIGGER assessment_plan_immutable')
        with pytest.raises(ValueError, match='LEGACY04_SOURCE_TRIGGER_NOT_ENABLED'):
            legacy_cleanup.migrate(connection)
        with connection.transaction():
            connection.execute('ALTER TABLE assessments ENABLE TRIGGER assessment_plan_immutable')
        with pytest.raises(ValueError, match='LEGACY04_UNEXPECTED_FOREIGN_KEY'):
            legacy_cleanup.migrate(connection)
        assert legacy_cleanup.inspect(connection) == before
        with connection.transaction():
            assert connection.execute('SELECT session_id FROM legacy04_test_unexpected').fetchone()['session_id'] == session
            assert connection.execute('SELECT id FROM user_sessions').fetchone()['id'] == session
            assert connection.execute("SELECT 1 FROM pg_attribute WHERE attrelid='m8_results'::regclass "
                                      "AND attname='cycle_db_id' AND NOT attisdropped").fetchone()
            connection.execute('DROP TABLE legacy04_test_unexpected RESTRICT')
            connection.execute('UPDATE app_bootstrap SET schema_hash=%s',
                               (schema_bootstrap.fingerprint(connection, version=1),))
        migrated = legacy_cleanup.migrate(connection)
        assert migrated['state'] == 'migrated' and 'user_sessions' in migrated['removed_tables']
        assert legacy_cleanup.migrate(connection) == {'state': 'already_current'}

    def connect():
        return psycopg.connect(target_url, row_factory=dict_row)

    monkeypatch.setattr(database, 'get_connection', connect)
    database.ensure_core_schema()
    with connect() as connection:
        assert schema_bootstrap.require_schema_version(connection)['version'] == 2
        assert connection.execute('SELECT 1 FROM users WHERE id=%s', (user,)).fetchone()
        for name in ('assessments', 'm8_reports', 'web_user_sessions', 'educational_channel_operations',
                     'external_educational_contexts', 'telegram_assessment_subjects'):
            assert connection.execute('SELECT to_regclass(%s) AS object', (name,)).fetchone()['object']
        relations = {row['tablename'] for row in connection.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")}
        assert not relations & (legacy_cleanup.RETIRED_TABLES | legacy_cleanup.M8_RETIRED_TABLES)
        assert connection.execute("SELECT to_regclass('telegram_current_context_scope') AS object").fetchone()['object']
    subprocess.run([sys.executable, '-B', '-c', '''
from fastapi.testclient import TestClient
from main import app

with TestClient(app) as client:
    response = client.get('/health/ready')
    assert response.status_code == 200 and response.json()['database'] == 'ready', response.text
'''], cwd=root, env={**env, 'TG_STUDENT_CHANNEL_ENABLED': 'true', 'LOG_TO_FILE': 'false'}, check=True, timeout=45)


@pytest.mark.parametrize(('program', 'case_count', 'owner_role'), [('specialist', 9, 'admin'), ('student', 5, 'member')])
def test_full_assessment_route_to_saved_report_on_upgraded_schema(test_database_url, monkeypatch,
                                                                program, case_count, owner_role):
    from Api import database
    from tests.assessment_assignment_fixtures import payload
    from tests.assessment_report_fixture import publish_controlled_result
    from tests.integration.test_assessment_assignment_db import _controlled_as
    from tests.integration.test_assessment_recovery_db import recovery_scenario
    from tests.integration.test_assessment_runtime_db import drain

    target_url = _upgrade_target(test_database_url)
    _prepare_source(target_url)

    def connect():
        return psycopg.connect(target_url, row_factory=dict_row)

    with connect() as connection:
        assert legacy_cleanup.migrate(connection)['state'] == 'migrated'
    monkeypatch.setattr(database, 'get_connection', connect)
    with recovery_scenario(connect, monkeypatch, program=program, owner_role=owner_role) as scenario:
        current = scenario.current
        endpoint = scenario.url + '/runtime/commands'
        for position in range(case_count):
            assert current is not None
            closed = payload(scenario.owner.post(endpoint, json={
                'request_id': f'legacy04-submit-{position}', 'kind': 'submit', 'expected_position': position,
                'situation_id': current['situation_id'], 'expected_revision': current['revision'],
                'text': 'Сопоставлю условия, запишу расхождения и уточню решение.', 'recipients': ['participant'],
            }))
            drain(connect, provider=_controlled_as, at=scenario.clock.now)
            if position + 1 < case_count:
                payload(scenario.owner.post(endpoint, json={
                    'request_id': f'legacy04-next-{position}', 'kind': 'next', 'expected_position': position + 1,
                }))
                drain(connect, provider=_controlled_as, at=scenario.clock.now)
                current = payload(scenario.owner.get(scenario.url + '/runtime'))['current_situation']
        assert closed['state'] == 'collection_closed'
        saved, report = publish_controlled_result(connect, scenario.identity, at=scenario.clock.now)
        route = f"/users/assessment/m8/reports/{report['id']}"
        assert payload(scenario.owner.get(route))['results_revision_id'] == saved['revision_id']
        assert scenario.owner.get(route + '/pdf').content.startswith(b'%PDF')
        assert scenario.admin.get(route).status_code == 403
        assert payload(scenario.admin.get(f"/users/admin/m8-access/reports/{report['id']}"))['assessment_id'] == scenario.identity
        with connect() as connection:
            assert connection.execute("""SELECT count(*) AS total FROM assessment_situations
                WHERE assessment_id=%s AND state='closed'""", (scenario.identity,)).fetchone()['total'] == case_count
            assert not legacy_cleanup._tables(connection) & (legacy_cleanup.RETIRED_TABLES | legacy_cleanup.M8_RETIRED_TABLES)
