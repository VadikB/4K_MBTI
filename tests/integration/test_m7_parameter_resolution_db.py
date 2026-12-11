import json
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from Api.database import ensure_m5_runtime_schema
from Api.m7_parameter_resolution import resolve, save_revision
from Api.acquaintance import _prepared_plan_snapshot, resolve_display_timing
from Api.m7_planning_package import load_rules
from Api import m7_planning_repository as repo

pytestmark = pytest.mark.integration


@pytest.fixture
def db(test_database_url):
    schema = 'm7_parameters_pytest_' + uuid4().hex
    with psycopg.connect(test_database_url, row_factory=dict_row) as connection:
        connection.execute(psycopg.sql.SQL('CREATE SCHEMA {}').format(psycopg.sql.Identifier(schema)))
    connection = psycopg.connect(test_database_url, row_factory=dict_row)
    connection.execute(psycopg.sql.SQL('SET search_path TO {}').format(psycopg.sql.Identifier(schema)))
    connection.execute('CREATE TABLE users(id BIGINT PRIMARY KEY)')
    connection.execute('CREATE TABLE organizations(id BIGINT PRIMARY KEY,is_active BOOLEAN NOT NULL)')
    connection.execute("CREATE TABLE assessment_configurations(id BIGINT PRIMARY KEY,name TEXT NOT NULL,status TEXT NOT NULL)")
    connection.execute('''CREATE TABLE assessment_personalized_profiles(
        id BIGINT PRIMARY KEY,user_id BIGINT,organization_id BIGINT,assessment_configuration_id BIGINT,
        status TEXT,content_json JSONB,provenance_json JSONB,checksum TEXT)''')
    connection.execute("INSERT INTO users VALUES(7),(99)")
    connection.execute("INSERT INTO organizations VALUES(10,TRUE),(20,TRUE)")
    connection.execute("INSERT INTO assessment_configurations VALUES(100,'Программа 100','published'),(200,'Программа 200','published')")
    connection.execute("""INSERT INTO assessment_personalized_profiles VALUES
        (1,7,10,100,'ready','{}','{}',%s)""", ('p'*64,))
    ensure_m5_runtime_schema(connection)
    connection.commit()
    try:
        yield connection
    finally:
        connection.close()
        with psycopg.connect(test_database_url) as cleanup:
            cleanup.execute(psycopg.sql.SQL('DROP SCHEMA {} CASCADE').format(psycopg.sql.Identifier(schema)))


def test_identical_published_program_revision_is_idempotent(db):
    first=save_revision(db,source_scope='program',organization_id=10,assessment_configuration_id=100,
                        values={'time_budget_seconds':7200,'calendar_window_seconds':259200},created_by=99)
    second=save_revision(db,source_scope='program',organization_id=10,assessment_configuration_id=100,
                         values={'time_budget_seconds':7200,'calendar_window_seconds':259200},created_by=99)
    assert second['id']==first['id']
    assert db.execute("SELECT count(*) AS n FROM m7_parameter_revisions WHERE source_scope='program'").fetchone()['n']==1


def test_invalid_values_and_client_override_are_not_defaults(db):
    assert resolve(db,personalized_profile_id=1,usage_scope='assessment')['values']['time_budget_seconds']==3600
    for value in (0,-1,'3600',True):
        with pytest.raises(ValueError,match='M7_PARAMETER_VALUE_INVALID'):
            save_revision(db,source_scope='organization',organization_id=10,assessment_configuration_id=None,
                          values={'time_budget_seconds':value},created_by=99)
    with pytest.raises(ValueError,match='M7_PARAMETER_OVERRIDE_NOT_ALLOWED'):
        resolve(db,personalized_profile_id=1,usage_scope='assessment',qa_overrides={'time_budget_seconds':10})
    qa=resolve(db,personalized_profile_id=1,usage_scope='qa',qa_overrides={'time_budget_seconds':10})
    assert qa['values']['time_budget_seconds']==10
    assert qa['sources']['time_budget_seconds']['kind']=='qa_explicit_override'
    db.execute("""INSERT INTO m7_parameter_revisions VALUES
        (%s,'organization',10,NULL,1,'published',%s::jsonb,%s,99,NOW(),NOW())""",
        (uuid4(),json.dumps({'time_budget_seconds':3700}),'broken'))
    with pytest.raises(ValueError,match='M7_PARAMETER_CONFIGURATION_CHECKSUM_MISMATCH'):
        resolve(db,personalized_profile_id=1,usage_scope='assessment')


def test_w02_timing_readback_is_read_only_while_preparation_resolves(db, test_database_url):
    """W02 GET timing and plan worker must not recreate the same SQL trigger."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    schema = db.execute('SELECT current_schema() AS name').fetchone()['name']
    db.commit()
    barrier = Barrier(2)

    def read(display):
        with psycopg.connect(test_database_url, row_factory=dict_row) as connection:
            connection.execute(psycopg.sql.SQL('SET search_path TO {}').format(psycopg.sql.Identifier(schema)))
            connection.commit()
            connection.execute('SET TRANSACTION READ ONLY')
            connection.execute("SET LOCAL statement_timeout='5s'")
            barrier.wait(timeout=5)
            if display:
                return resolve_display_timing(connection, personalized_profile_id=1)
            return resolve(connection, personalized_profile_id=1, usage_scope='assessment')

    with ThreadPoolExecutor(max_workers=2) as executor:
        display, preparation = list(executor.map(read, [True, False]))
    assert display['status'] == 'resolved'
    assert {key: display[key] for key in preparation['values']} == preparation['values']
    assert display['resolved_checksum'] == preparation['resolved_checksum']
