"""Pinned historical bootstrap and owned database for LEGACY-04 rehearsals."""

from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tarfile
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
import pytest

from Api.assessment.legacy_cleanup_target import require_synthetic_cluster, require_synthetic_connection, target_marker


ROOT = Path(__file__).resolve().parents[1]
# Accepted tree merged in #381. The test only materializes the runtime inputs it uses.
LEGACY_SHA = '2734d5f4513f4164b14f750d5dbd61a18b617384'
_BOOTSTRAP = '''
import sys

from Api import educational_project_organizations, telegram_channel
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
    if 'telegram' in sys.argv:
        telegram_channel.ensure_schema(connection)
    if 'project_registration' in sys.argv:
        educational_project_organizations.ensure_schema(connection)
web_session_service.ensure_schema()
auth_service.ensure_schema()
if 'acquaintance' in sys.argv:
    interviewer_agent._ensure_session_schema()
with get_connection() as connection:
    connection.execute('UPDATE app_bootstrap SET schema_hash=%s', (fingerprint(connection),))
'''
_APP_START = '''
from fastapi.testclient import TestClient
from main import app

with TestClient(app) as client:
    response = client.get('/health/ready')
    assert response.status_code == 200 and response.json()['database'] == 'ready', response.text
'''


def subprocess_env(database_url):
    params = conninfo_to_dict(database_url)
    env = {key: os.environ[key] for key in ('PATH', 'TMPDIR') if key in os.environ}
    return {**env, 'PYTHON_DOTENV_DISABLED': '1', 'PYTHONDONTWRITEBYTECODE': '1', 'DB_POOL_MIN_SIZE': '0',
            'DB_HOST': params['host'], 'DB_PORT': params.get('port', '5432'), 'DB_NAME': params['dbname'],
            'DB_USER': params['user'], 'DB_PASSWORD': params.get('password', 'synthetic-local'),
            'TG_STUDENT_CHANNEL_ENABLED': 'true', 'LOG_TO_FILE': 'false'}


def start_application(database_url, *, expect_incompatible=False):
    with psycopg.connect(database_url, row_factory=dict_row) as connection:
        require_synthetic_connection(connection)
    result = subprocess.run([sys.executable, '-B', '-c', _APP_START], cwd=ROOT, env=subprocess_env(database_url),
                            capture_output=True, text=True, timeout=45)
    if expect_incompatible:
        assert result.returncode != 0 and 'BOOTSTRAP_VERSION_MISMATCH' in result.stderr, result.stderr
    else:
        assert result.returncode == 0, result.stderr


def extract_legacy03(tree, *paths):
    # Stream the immutable bundle into the test directory without another checkout or archive on disk.
    with subprocess.Popen(['git', '-C', str(ROOT), 'archive', LEGACY_SHA, '--', *paths],
                          stdout=subprocess.PIPE) as archive:
        with tarfile.open(fileobj=archive.stdout, mode='r|*') as tar:
            tar.extractall(tree, filter='data')
        if archive.wait(timeout=45):
            raise RuntimeError(f'Cannot materialize {LEGACY_SHA}. Fetch the pinned LEGACY-03 history.')


@pytest.fixture(scope='session')
def legacy03_tree(tmp_path_factory):
    tree = tmp_path_factory.mktemp('legacy03-writer')
    extract_legacy03(tree, 'Api', 'database', 'assessment_definitions', 'docs/methodology', 'scripts')
    return tree


@contextmanager
def disposable_database(test_database_url, monkeypatch):
    params = conninfo_to_dict(test_database_url)
    if (set(params) - {'host', 'port', 'user', 'password', 'dbname', 'connect_timeout'}
            or not params.get('host') or not params.get('user')
            or not params.get('dbname') or 'test' not in params['dbname']):
        raise ValueError('LEGACY04_SYNTHETIC_GUARD_DATABASE_REQUIRED')
    name = 'legacy04_upgrade_test_' + uuid4().hex
    token = secrets.token_hex(32)
    marker = target_marker(token)
    with psycopg.connect(test_database_url, row_factory=dict_row, autocommit=True) as administration:
        require_synthetic_cluster(administration)
        administration.execute(sql.SQL('CREATE DATABASE {} TEMPLATE template0').format(sql.Identifier(name)))
        try:
            administration.execute(sql.SQL('COMMENT ON DATABASE {} IS {}').format(sql.Identifier(name),
                                                                                   sql.Literal(marker)))
            with monkeypatch.context() as settings:
                settings.setenv('P4K_LEGACY04_TARGET_TOKEN', token)
                yield make_conninfo(test_database_url, dbname=name)
        finally:
            # Refuse to drop a database if the expected identity was replaced.
            row = administration.execute("SELECT shobj_description(oid, 'pg_database') AS marker "
                                         'FROM pg_database WHERE datname=%s', (name,)).fetchone()
            if row is None or row['marker'] != marker:
                raise RuntimeError('LEGACY04_REHEARSAL_DATABASE_IDENTITY_CHANGED')
            administration.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(name)))


@pytest.fixture
def rehearsal_database(monkeypatch):
    target = os.getenv('TEST_DATABASE_URL', '').strip()
    if not target:
        pytest.fail('LEGACY-04 requires a disposable PostgreSQL 16 target from the guard or CI workflow.')
    with disposable_database(target, monkeypatch) as database_url:
        yield database_url


def bootstrap_legacy03(tree, database_url, *, telegram=True, project_registration=False, acquaintance=True):
    with psycopg.connect(database_url, row_factory=dict_row) as connection:
        require_synthetic_connection(connection)
    features = [name for name, enabled in (('telegram', telegram), ('project_registration', project_registration),
                                           ('acquaintance', acquaintance)) if enabled]
    subprocess.run([sys.executable, '-B', '-c', _BOOTSTRAP, *features], cwd=tree, env=subprocess_env(database_url),
                   check=True, timeout=110)


def bootstrap_current(database_url):
    with psycopg.connect(database_url, row_factory=dict_row) as connection:
        require_synthetic_connection(connection)
    subprocess.run([sys.executable, '-B', '-c', 'from scripts.test_stand import prepare\nprepare()'],
                   cwd=ROOT, env=subprocess_env(database_url), check=True, timeout=110)


def migration_cli(database_url, *arguments):
    with psycopg.connect(database_url, row_factory=dict_row) as connection:
        require_synthetic_connection(connection)
    env = subprocess_env(database_url)
    for key in ('P4K_LEGACY04_TARGET_TOKEN', 'GITHUB_ACTIONS', 'P4K_LEGACY04_CI_CLUSTER_TOKEN'):
        if key in os.environ:
            env[key] = os.environ[key]
    return subprocess.check_output([sys.executable, '-B', '-m', 'scripts.update_deployed_db', *arguments],
                                   cwd=ROOT, env=env, encoding='utf-8', timeout=70)
