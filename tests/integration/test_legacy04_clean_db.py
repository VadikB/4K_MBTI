"""The clean installation never needs the historical bootstrap or tables."""

import os
import subprocess
import sys

import pytest

from Api import auth_service, database, schema_bootstrap, telegram_channel, web_session_service
from Api.assessment.legacy_cleanup import M8_RETIRED_TABLES, RETIRED_TABLES
from Api.m5_generation_lab import ensure_lab_schema
from tests.assessment_assignment_fixtures import release_db  # noqa: F401


pytestmark = pytest.mark.integration


def test_fresh_assessment_schema_restarts_without_retired_relations(release_db, monkeypatch):
    monkeypatch.setattr(auth_service, 'get_connection', release_db)
    monkeypatch.setattr(web_session_service, 'get_connection', release_db)
    auth_service.auth_service.ensure_schema()
    web_session_service.web_session_service.ensure_schema()
    with release_db() as connection:
        telegram_channel.ensure_schema(connection)
        ensure_lab_schema(connection)
        connection.execute('UPDATE app_bootstrap SET schema_hash=%s', (schema_bootstrap.fingerprint(connection),))
        target = connection.info.get_parameters()
    for _ in range(2):
        database.ensure_core_schema()
        with release_db() as connection:
            telegram_channel.ensure_schema(connection)
            schema_bootstrap.check_schema(connection)
            relations = {row['tablename'] for row in connection.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")}
            assert not relations & (RETIRED_TABLES | M8_RETIRED_TABLES)
            assert {'assessments', 'm8_results'} <= relations
            assert {'web_user_sessions', 'educational_channel_operations', 'external_educational_contexts',
                    'telegram_assessment_subjects', 'm8_result_revisions', 'm8_reports', 'm8_report_access_events'} <= relations
    # Guard uses peer trust on its private socket. Other isolation modes use
    # their existing test_stand suite and don't pass credentials through libpq.
    if target.get('host', '').startswith('/') and target.get('user') == 'p4k_guard':
        env = {key: os.environ[key] for key in ('PATH', 'TMPDIR') if key in os.environ}
        env.update(PYTHON_DOTENV_DISABLED='1', TG_STUDENT_CHANNEL_ENABLED='true', LOG_TO_FILE='false',
                   DB_HOST=target['host'], DB_PORT=target['port'], DB_NAME=target['dbname'], DB_USER=target['user'],
                   DB_PASSWORD='synthetic-local', DB_POOL_MIN_SIZE='0')
        for _ in range(2):
            subprocess.run([sys.executable, '-B', '-c', '''
from fastapi.testclient import TestClient
from main import app

with TestClient(app) as client:
    response = client.get('/health/ready')
    assert response.status_code == 200 and response.json()['database'] == 'ready', response.text
'''], env=env, check=True, timeout=45)
