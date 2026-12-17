from __future__ import annotations

from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest

from Api import assessment_programs


pytestmark = pytest.mark.integration
_SOURCE_REFS = {
    'methodology_version_id': 1,
    'scenario_version_id': 1,
    'assessment_execution': {
        'schema_version': 1,
        'route': [{'id': 'CASE.FIXTURE.01', 'version': '1.0', 'checksum': 'fixture-case'}],
        'timing': {'time_budget_seconds': 600, 'calendar_window_seconds': 3600},
        'catalog_checksum': 'fixture-catalog',
    },
}


@pytest.fixture
def program_db(test_database_url):
    schema = 'arch30_program_pytest_' + uuid4().hex
    with psycopg.connect(test_database_url, row_factory=dict_row) as connection:
        connection.execute(psycopg.sql.SQL('CREATE SCHEMA {}').format(psycopg.sql.Identifier(schema)))
        connection.execute(psycopg.sql.SQL('SET search_path TO {}').format(psycopg.sql.Identifier(schema)))
        connection.execute('CREATE TABLE users(id BIGINT PRIMARY KEY)')
        connection.execute('CREATE TABLE organizations(id BIGINT PRIMARY KEY)')
        connection.execute("""CREATE TABLE assessment_configurations(
            id BIGINT PRIMARY KEY,code TEXT,status TEXT,catalog_version_id BIGINT,
            methodology_version_id BIGINT,scenario_version_id BIGINT,prompt_bundle_checksum TEXT,name TEXT)""")
        connection.execute("""CREATE TABLE m5_catalogs(
            id BIGINT PRIMARY KEY,status TEXT,usage_scope TEXT,organization_id BIGINT)""")
        connection.execute("""CREATE TABLE assessment_role_profiles(
            id BIGINT PRIMARY KEY,code TEXT,scope TEXT DEFAULT 'base',organization_id BIGINT)""")
        connection.execute("""CREATE TABLE assessment_role_profile_versions(
            id BIGINT PRIMARY KEY,role_profile_id BIGINT REFERENCES assessment_role_profiles(id),
            version TEXT,status TEXT,methodology_version TEXT,definition_json JSONB,published_at TIMESTAMP)""")
        assessment_programs.ensure_schema(connection)
        connection.execute('INSERT INTO users VALUES(1),(2)')
        connection.execute('INSERT INTO organizations VALUES(10)')
        connection.execute("INSERT INTO m5_catalogs VALUES(20,'published','assessment',NULL)")
        connection.execute("INSERT INTO assessment_configurations VALUES(30,'nine-cases','published',20,1,1,'prompt-checksum','Synthetic configuration')")
        connection.execute("INSERT INTO assessment_role_profiles VALUES(40,'specialist_expert')")
        connection.execute("""INSERT INTO assessment_role_profile_versions
            VALUES(50,40,'1.0','published','1.1','{"description":{"name":"Специалист"}}')""")
        checksum = assessment_programs.definition_checksum(code='4k-pilot', version='1.0',
            name='4K Pilot', assignment_ref='competencies_4k', mode='dialogue',
            configuration_id=30, role_version_ids=[50], catalog_version_id=20,
            source_refs=_SOURCE_REFS)
        program_id = connection.execute("""INSERT INTO assessment_program_definitions
            (code,version,name,assignment_ref,mode,status,assessment_configuration_id,
             catalog_version_id,source_refs_json,definition_checksum,published_by_user_id,published_at)
            VALUES('4k-pilot','1.0','4K Pilot','competencies_4k','dialogue','draft',30,20,
                %s,%s,1,NOW())
            RETURNING id""", (Jsonb(_SOURCE_REFS), checksum)).fetchone()['id']
        connection.execute('INSERT INTO assessment_program_allowed_roles VALUES(%s,50,0)', (program_id,))
        connection.execute("UPDATE assessment_program_definitions SET status='published' WHERE id=%s", (program_id,))
        connection.commit()
    try:
        connection = psycopg.connect(test_database_url, row_factory=dict_row)
        connection.execute(psycopg.sql.SQL('SET search_path TO {}').format(psycopg.sql.Identifier(schema)))
        connection.commit()
        yield connection, int(program_id)
        connection.close()
    finally:
        with psycopg.connect(test_database_url) as connection:
            connection.execute(psycopg.sql.SQL('DROP SCHEMA {} CASCADE').format(psycopg.sql.Identifier(schema)))


def test_program_connect_resolve_and_immutability(program_db):
    connection, program_id = program_db
    connected = assessment_programs.connect(connection, organization_id=10,
        program_definition_id=program_id, actor_user_id=1, operation_id='connect-program-0001')
    connection.commit()
    assert connected['program_version'] == '1.0'
    assert [program['id'] for program in assessment_programs.list_assignable(connection)] == [program_id]
    options = assessment_programs.assignment_options(connection, organization_id=10)
    assert [item['id'] for item in options['configurations']] == [30]
    assert [item['version_id'] for item in options['roles']] == [50]
    assert [item['code'] for item in connected['role_capabilities']] == [
        'operational_employee', 'specialist_expert', 'team_lead',
        'project_product_process_manager', 'direction_system_leader', 'student',
    ]
    specialist = connected['role_capabilities'][1]
    assert specialist == {
        'version_id': 50, 'code': 'specialist_expert', 'version': '1.0',
        'name': 'Специалист / эксперт', 'is_available': True, 'unavailable_reason': None,
    }
    assert all(item['version_id'] is None and item['is_available'] is False
               and item['unavailable_reason'] == 'Недоступно в пилоте'
               for item in connected['role_capabilities'] if item['code'] != 'specialist_expert')
    resolved = assessment_programs.resolve(connection, organization_id=10,
        assignment_ref='competencies_4k')
    assert resolved['assessment_configuration_id'] == 30
    assert resolved['role_profile_version_id'] == 50
    with pytest.raises(ValueError, match='PROGRAM_ROLE_NOT_AVAILABLE'):
        assessment_programs.resolve(connection, organization_id=10,
            assignment_ref='competencies_4k', role_profile_version_id=999)
    questionnaire_program = assessment_programs.validate_questionnaire_assignment(
        connection, organization_id=10, assignment_ref='competencies_4k')
    assert questionnaire_program['program_definition_id'] == program_id
    with pytest.raises(ValueError, match='PROGRAM_ASSIGNMENT_REF_MISMATCH'):
        assessment_programs.validate_questionnaire_assignment(
            connection, organization_id=10, assignment_ref='same-visible-name-wrong-key')
    assert assessment_programs.connect(connection, organization_id=10,
        program_definition_id=program_id, actor_user_id=1,
        operation_id='connect-program-0001')['connection_id'] == connected['connection_id']
    with pytest.raises(psycopg.errors.RaiseException):
        connection.execute("UPDATE assessment_program_definitions SET name='changed' WHERE id=%s", (program_id,))
    connection.rollback()


def test_capability_projection_prefers_program_pinned_role_version(program_db):
    connection, program_id = program_db
    connection.execute("""INSERT INTO assessment_role_profile_versions
        VALUES(51,40,'1.1','published','1.1','{"description":{"name":"Специалист новый"}}',NOW())""")
    connection.commit()

    connected = assessment_programs.connect(connection, organization_id=10,
        program_definition_id=program_id, actor_user_id=1, operation_id='connect-program-pinned-role')

    specialist = next(item for item in connected['role_capabilities']
                      if item['code'] == 'specialist_expert')
    assert specialist['version_id'] == 50
    assert specialist['name'] == 'Специалист / эксперт'
    assert specialist['is_available'] is True


def test_questionnaire_assignment_keeps_legacy_organization_compatible(program_db):
    connection, _ = program_db
    assert assessment_programs.validate_questionnaire_assignment(
        connection, organization_id=10, assignment_ref='legacy-assessment') is None


def test_retired_program_stops_new_resolution_without_rewriting_connection(program_db):
    connection, program_id = program_db
    assessment_programs.connect(connection, organization_id=10, program_definition_id=program_id,
        actor_user_id=1, operation_id='connect-program-0002')
    connection.execute("UPDATE assessment_program_definitions SET status='retired' WHERE id=%s", (program_id,))
    connection.commit()
    assert assessment_programs.current_connection(connection, organization_id=10)['program_status'] == 'retired'
    with pytest.raises(ValueError, match='PROGRAM_NOT_AVAILABLE_FOR_NEW_ASSIGNMENTS'):
        assessment_programs.resolve(connection, organization_id=10, assignment_ref='competencies_4k')


def test_existing_program_connection_actor_fk_migrates_without_rewriting_business_data(program_db):
    connection, program_id = program_db
    connected = assessment_programs.connect(connection, organization_id=10,
        program_definition_id=program_id, actor_user_id=2, operation_id='connect-program-migration')
    constraint = connection.execute("""SELECT constraint_row.conname
        FROM pg_constraint constraint_row JOIN pg_attribute attribute
          ON attribute.attrelid=constraint_row.conrelid AND attribute.attnum=ANY(constraint_row.conkey)
        WHERE constraint_row.conrelid='organization_assessment_program_connections'::regclass
          AND constraint_row.confrelid='users'::regclass
          AND attribute.attname='connected_by_user_id'""").fetchone()['conname']
    connection.execute(psycopg.sql.SQL("ALTER TABLE organization_assessment_program_connections DROP CONSTRAINT {}")
        .format(psycopg.sql.Identifier(constraint)))
    connection.execute("ALTER TABLE organization_assessment_program_connections ALTER COLUMN connected_by_user_id SET NOT NULL")
    connection.execute("""ALTER TABLE organization_assessment_program_connections
        ADD CONSTRAINT legacy_connected_by_fk FOREIGN KEY(connected_by_user_id)
        REFERENCES users(id) ON DELETE RESTRICT""")
    connection.commit()

    assessment_programs.ensure_schema(connection)
    connection.execute('DELETE FROM users WHERE id=2')
    row = connection.execute("""SELECT id,organization_id,program_definition_id,is_current,
        operation_id,connected_by_user_id FROM organization_assessment_program_connections
        WHERE id=%s""", (connected['connection_id'],)).fetchone()

    assert row == {
        'id': connected['connection_id'], 'organization_id': 10,
        'program_definition_id': program_id, 'is_current': True,
        'operation_id': 'connect-program-migration', 'connected_by_user_id': None,
    }


def test_a_to_b_connection_replay_keeps_exact_history_and_other_organization(program_db):
    connection, program_a = program_db
    connection.execute('INSERT INTO organizations VALUES(11)')
    checksum = assessment_programs.definition_checksum(code='4k-pilot', version='2.0',
        name='4K Pilot B', assignment_ref='competencies_4k', mode='dialogue',
        configuration_id=30, role_version_ids=[50], catalog_version_id=20,
        source_refs=_SOURCE_REFS)
    program_b = connection.execute("""INSERT INTO assessment_program_definitions
        (code,version,name,assignment_ref,mode,status,assessment_configuration_id,
         catalog_version_id,source_refs_json,definition_checksum,published_by_user_id)
        VALUES('4k-pilot','2.0','4K Pilot B','competencies_4k','dialogue','draft',30,20,
            %s,%s,1) RETURNING id""",
        (Jsonb(_SOURCE_REFS), checksum)).fetchone()['id']
    connection.execute('INSERT INTO assessment_program_allowed_roles VALUES(%s,50,0)', (program_b,))
    connection.execute("UPDATE assessment_program_definitions SET status='published' WHERE id=%s", (program_b,))
    unavailable_checksum = assessment_programs.definition_checksum(code='4k-pilot', version='3.0',
        name='4K Pilot C', assignment_ref='competencies_4k', mode='dialogue',
        configuration_id=30, role_version_ids=[50], catalog_version_id=20,
        source_refs=_SOURCE_REFS)
    unavailable = connection.execute("""INSERT INTO assessment_program_definitions
        (code,version,name,assignment_ref,mode,status,assessment_configuration_id,
         catalog_version_id,source_refs_json,definition_checksum,published_by_user_id)
        VALUES('4k-pilot','3.0','4K Pilot C','competencies_4k','dialogue','draft',30,20,
            %s,%s,1) RETURNING id""",
        (Jsonb(_SOURCE_REFS), unavailable_checksum)).fetchone()['id']
    connection.execute('INSERT INTO assessment_program_allowed_roles VALUES(%s,50,0)', (unavailable,))
    connection.commit()

    with pytest.raises(ValueError, match='PROGRAM_NOT_AVAILABLE'):
        assessment_programs.connect(connection, organization_id=10,
            program_definition_id=unavailable, actor_user_id=1, operation_id='draft-denied')
    connection.execute("UPDATE assessment_program_definitions SET status='published' WHERE id=%s", (unavailable,))
    connection.execute("UPDATE assessment_program_definitions SET status='retired' WHERE id=%s", (unavailable,))
    connection.commit()
    with pytest.raises(ValueError, match='PROGRAM_NOT_AVAILABLE'):
        assessment_programs.connect(connection, organization_id=10,
            program_definition_id=unavailable, actor_user_id=1, operation_id='retired-denied')
    assert connection.execute("SELECT COUNT(*) AS n FROM organization_assessment_program_connections"
                              ).fetchone()['n'] == 0

    # A transport loss before commit has no effect; the same operation can be retried.
    assessment_programs.connect(connection, organization_id=10,
        program_definition_id=program_a, actor_user_id=1, operation_id='lost-before-commit')
    connection.rollback()
    assert assessment_programs.current_connection(connection, organization_id=10) is None

    first = assessment_programs.connect(connection, organization_id=10,
        program_definition_id=program_a, actor_user_id=1, operation_id='connect-a')
    assessment_programs.connect(connection, organization_id=11,
        program_definition_id=program_a, actor_user_id=1, operation_id='control-a')
    connection.commit()
    second = assessment_programs.connect(connection, organization_id=10,
        program_definition_id=program_b, actor_user_id=1, operation_id='connect-b')
    connection.commit()

    # A lost response after commit replays the exact earlier receipt, never rebinds A.
    replay = assessment_programs.connect(connection, organization_id=10,
        program_definition_id=program_a, actor_user_id=1, operation_id='connect-a')
    assert replay['connection_id'] == first['connection_id']
    assert assessment_programs.connect(connection, organization_id=10,
        program_definition_id=program_b, actor_user_id=1,
        operation_id='connect-b')['connection_id'] == second['connection_id']
    with pytest.raises(ValueError, match='PROGRAM_CONNECTION_IDEMPOTENCY_CONFLICT'):
        assessment_programs.connect(connection, organization_id=10,
            program_definition_id=program_b, actor_user_id=1, operation_id='connect-a')
    history = [dict(row) for row in connection.execute("""SELECT program_definition_id,is_current,
        operation_id,superseded_at FROM organization_assessment_program_connections
        WHERE organization_id=10 ORDER BY id""").fetchall()]
    assert len(history) == 2
    assert history[0]['program_definition_id'] == program_a
    assert history[0]['is_current'] is False and history[0]['superseded_at'] is not None
    assert history[1]['program_definition_id'] == program_b
    assert history[1]['is_current'] is True and history[1]['superseded_at'] is None
    assert assessment_programs.current_connection(connection, organization_id=11)['program_definition_id'] == program_a
