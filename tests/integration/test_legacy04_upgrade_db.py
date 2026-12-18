"""Exercise the LEGACY-04 transition from the pinned LEGACY-03 writer."""

from datetime import timedelta
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from threading import current_thread
from time import monotonic, sleep
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest

from Api import schema_bootstrap
from Api.assessment import legacy_cleanup, legacy_cleanup_catalog
from tests.integration.test_assessment_assignment_db import guard_assessment_sql  # noqa: F401
from tests.legacy04_rehearsal import (ROOT, bootstrap_legacy03, disposable_database, legacy03_tree,
                                      migration_cli, rehearsal_database, start_application)


pytestmark = pytest.mark.integration
_RETIRED_OPERATIONS = frozenset({'m5_equivalent_generation_operations', 'm7_return_presence_clients'})
_RETIRED_OPERATIONS_DDL = ROOT / 'tests/fixtures/legacy04/retired_operations.ddl'
_ORIGINAL_REPORT02_DDL = ROOT / 'tests/fixtures/legacy04/report02_original.ddl'


def _connect(target):
    return psycopg.connect(target, row_factory=dict_row)


def _stamp_v1(connection):
    connection.execute('UPDATE app_bootstrap SET schema_hash=%s',
                       (schema_bootstrap.fingerprint(connection, version=1),))


def _apply(connection):
    return legacy_cleanup.migrate(connection, approved_plan=legacy_cleanup.inspect(connection))


def _assert_absent(connection):
    assert not legacy_cleanup._tables(connection) & (
        legacy_cleanup.RETIRED_TABLES | legacy_cleanup.M8_RETIRED_TABLES | _RETIRED_OPERATIONS)


@pytest.mark.parametrize('pre_362', [False, True])
def test_legacy04_full_schema_upgrade_and_restarts(rehearsal_database, legacy03_tree, pre_362):
    bootstrap_legacy03(legacy03_tree, rehearsal_database)
    with _connect(rehearsal_database) as connection:
        with connection.transaction():
            assert not legacy_cleanup._tables(connection) & _RETIRED_OPERATIONS
            if pre_362:
                connection.execute('DROP INDEX telegram_current_context_scope')
                connection.execute('ALTER TABLE external_educational_contexts DROP COLUMN archived_at')
                connection.execute('''ALTER TABLE external_educational_contexts
                    ADD CONSTRAINT external_educational_contexts_organization_id_recipient_use_key
                    UNIQUE (organization_id,recipient_user_id,runtime_assignment_ref)''')
            user = connection.execute("INSERT INTO users(email) VALUES('legacy04-upgrade@example.test') RETURNING id").fetchone()['id']
            connection.execute("INSERT INTO user_sessions (session_code,user_id) VALUES('legacy04',%s)", (user,))
            _stamp_v1(connection)
        plan = legacy_cleanup.inspect(connection)
        assert plan['status'] == 'ready'
        assert not _RETIRED_OPERATIONS.intersection(plan['retired_tables'])
        assert not _RETIRED_OPERATIONS.intersection(plan['deletions'])
        if not pre_362:
            with connection.transaction():
                connection.execute("INSERT INTO user_sessions (session_code,user_id) VALUES('legacy04-stale',%s)", (user,))
            with pytest.raises(ValueError, match='LEGACY04_PLAN_CHANGED'):
                legacy_cleanup.migrate(connection, approved_plan=plan)
            with connection.transaction():
                assert connection.execute('SELECT count(*) AS total FROM user_sessions').fetchone()['total'] == 2
                assert connection.execute('SELECT version FROM app_bootstrap').fetchone()['version'] == 1
            plan = legacy_cleanup.inspect(connection)
        migrated = legacy_cleanup.migrate(connection, approved_plan=plan)
        assert migrated['state'] == 'migrated' and 'user_sessions' in migrated['removed_tables']
        assert not _RETIRED_OPERATIONS.intersection(migrated['removed_tables'])
        assert legacy_cleanup.migrate(connection) == {'state': 'already_current'}

    for _ in range(2):
        start_application(rehearsal_database)
        with _connect(rehearsal_database) as connection:
            schema_bootstrap.check_schema(connection)
            assert connection.execute('SELECT 1 FROM users WHERE id=%s', (user,)).fetchone()
            for name in ('assessments', 'm8_reports', 'web_user_sessions', 'educational_channel_operations',
                         'external_educational_contexts', 'telegram_assessment_subjects', 'telegram_current_context_scope'):
                assert connection.execute('SELECT to_regclass(%s) AS object', (name,)).fetchone()['object']
            _assert_absent(connection)


@pytest.mark.parametrize('referential_action', ['CASCADE', 'SET NULL'])
def test_incoming_fk_to_legacy_stage_blocks_before_first_delete(rehearsal_database, legacy03_tree, referential_action):
    bootstrap_legacy03(legacy03_tree, rehearsal_database)
    with _connect(rehearsal_database) as connection:
        with connection.transaction():
            user = connection.execute("INSERT INTO users(email) VALUES('stage-fixture@example.test') RETURNING id").fetchone()['id']
            session = connection.execute("INSERT INTO user_sessions(session_code,user_id) VALUES ('old-stage',%s) RETURNING id", (user,)).fetchone()['id']
            stage = connection.execute("""INSERT INTO assessment_stage_runs
                (session_id,stage_id,component_code,component_version,status)
                VALUES(%s,'historical','fixture',1,'completed') RETURNING id""", (session,)).fetchone()['id']
            connection.execute(sql.SQL('''CREATE TABLE legacy04_test_unexpected
                (stage_id bigint REFERENCES assessment_stage_runs(id) ON DELETE {})''').format(
                    sql.SQL(referential_action)))
            connection.execute('INSERT INTO legacy04_test_unexpected VALUES(%s)', (stage,))
            _stamp_v1(connection)
        before = legacy_cleanup.inspect(connection)
        assert before['status'] == 'blocked' and any('FOREIGN_KEY' in issue for issue in before['issues'])
        edge, = before['catalog']['differences']['foreign_keys']['unexpected']
        assert (edge['child'], edge['columns'], edge['parent'], edge['target_columns'], edge['on_delete']) == (
            'legacy04_test_unexpected', ['stage_id'], 'assessment_stage_runs', ['id'],
            {'CASCADE': 'c', 'SET NULL': 'n'}[referential_action],
        )
        with pytest.raises(ValueError, match='FOREIGN_KEY'):
            legacy_cleanup.migrate(connection, approved_plan=before)
        assert legacy_cleanup.inspect(connection) == before
        with connection.transaction():
            assert connection.execute('SELECT stage_id FROM legacy04_test_unexpected').fetchone()['stage_id'] == stage
            assert connection.execute('SELECT id FROM assessment_stage_runs').fetchone()['id'] == stage
            assert connection.execute('SELECT version FROM app_bootstrap').fetchone()['version'] == 1


def test_trigger_mutation_rejected_with_unchanged_historical_marker(rehearsal_database, legacy03_tree):
    bootstrap_legacy03(legacy03_tree, rehearsal_database)
    with _connect(rehearsal_database) as connection:
        original = legacy_cleanup.inspect(connection)
        assert original['status'] == 'ready'
        with connection.transaction():
            internal = connection.execute("""SELECT t.tgname AS name FROM pg_trigger t
                JOIN pg_constraint k ON k.oid=t.tgconstraint AND k.contype='f'
                WHERE t.tgrelid='assessment_work'::regclass AND t.tgisinternal
                ORDER BY t.tgname LIMIT 1""").fetchone()['name']
            connection.execute(sql.SQL('ALTER TABLE assessment_work DISABLE TRIGGER {}').format(sql.Identifier(internal)))
        guard_disabled = legacy_cleanup.inspect(connection)
        assert guard_disabled['status'] == 'blocked'
        assert 'LEGACY04_SOURCE_FOREIGN_KEY_TRIGGER_CONTRACT' in guard_disabled['issues']
        assert guard_disabled['marker'] == original['marker']
        assert guard_disabled['data_digest'] == original['data_digest']
        with pytest.raises(ValueError, match='LEGACY04_SOURCE_FOREIGN_KEY_TRIGGER_CONTRACT'):
            legacy_cleanup.migrate(connection, approved_plan=original)
        with connection.transaction():
            connection.execute(sql.SQL('ALTER TABLE assessment_work ENABLE TRIGGER {}').format(sql.Identifier(internal)))
            connection.execute('ALTER TABLE assessments DISABLE TRIGGER assessment_plan_immutable')
        with pytest.raises(ValueError, match='TRIGGER'):
            legacy_cleanup.migrate(connection, approved_plan=original)
        with connection.transaction():
            connection.execute('ALTER TABLE assessments ENABLE TRIGGER assessment_plan_immutable')
            connection.execute('''CREATE OR REPLACE FUNCTION prevent_assessment_plan_change()
                RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$''')
        tampered = legacy_cleanup.inspect(connection)
        assert tampered['status'] == 'blocked' and any('TRIGGER' in issue for issue in tampered['issues'])
        with pytest.raises(ValueError, match='TRIGGER'):
            legacy_cleanup.migrate(connection, approved_plan=original)
        with connection.transaction():
            assert connection.execute('SELECT version FROM app_bootstrap').fetchone()['version'] == 1


def test_target_contract_failure_rolls_back_deletions_and_marker(rehearsal_database, legacy03_tree, monkeypatch):
    bootstrap_legacy03(legacy03_tree, rehearsal_database)
    with _connect(rehearsal_database) as connection:
        with connection.transaction():
            user = connection.execute("INSERT INTO users(email) VALUES('target-invalid@example.test') RETURNING id").fetchone()['id']
            session = connection.execute("INSERT INTO user_sessions(session_code,user_id) VALUES('removed-only-in-transaction',%s) RETURNING id", (user,)).fetchone()['id']
        before = legacy_cleanup.inspect(connection)
        assert before['status'] == 'ready'
        verify_target = legacy_cleanup_catalog.verify_target

        def verify_damaged_target(current):
            _assert_absent(current)
            current.execute('ALTER TABLE assessments DISABLE TRIGGER assessment_plan_immutable')
            verify_target(current)

        monkeypatch.setattr(legacy_cleanup_catalog, 'verify_target', verify_damaged_target)
        with pytest.raises(ValueError, match='TARGET'):
            legacy_cleanup.migrate(connection, approved_plan=before)
        assert legacy_cleanup.inspect(connection) == before
        with connection.transaction():
            assert connection.execute('SELECT user_id FROM user_sessions WHERE id=%s', (session,)).fetchone()['user_id'] == user
            assert connection.execute('SELECT version FROM app_bootstrap').fetchone()['version'] == 1


def test_application_rejects_v1_until_explicit_migration(rehearsal_database, legacy03_tree):
    bootstrap_legacy03(legacy03_tree, rehearsal_database)
    start_application(rehearsal_database, expect_incompatible=True)
    with _connect(rehearsal_database) as connection:
        with connection.transaction():
            assert connection.execute('SELECT version FROM app_bootstrap').fetchone()['version'] == 1
        _apply(connection)
    start_application(rehearsal_database)


def _pg_maintenance(tool, target, args, *, capture_output=False):
    from Api.assessment.legacy_cleanup_target import require_synthetic_connection

    with _connect(target) as connection:
        require_synthetic_connection(connection)
    executable = shutil.which(tool, path=os.getenv('P4K_LEGACY04_PG16_BIN') or None)
    assert executable is not None, f'Missing PostgreSQL 16 maintenance tool {tool}'
    version = subprocess.check_output([executable, '--version'], text=True)
    assert re.search(r'\(PostgreSQL\) 16(?:\.|\s|$)', version), version
    params = conninfo_to_dict(target)
    env = {key: os.environ[key] for key in ('PATH', 'TMPDIR') if key in os.environ}
    for key in ('host', 'port', 'dbname', 'user', 'password'):
        if key in params:
            env['PGDATABASE' if key == 'dbname' else 'PG' + key.upper()] = params[key]
    return subprocess.run([executable, *args], env=env, check=True, timeout=70,
                          capture_output=capture_output, encoding='utf-8').stdout


def _assert_read_only_inventory(database_url, marker):
    report = _pg_maintenance('psql', database_url, ['-XAt', '-f', str(
        ROOT / 'docs/evc/tasks/p4k-legacy-04/test-inventory.sql')], capture_output=True)
    name = re.escape(conninfo_to_dict(database_url)['dbname'])
    assert re.search(rf'^{name}\|16\.[^|]+\|160\d{{3}}\|repeatable read\|on\|origin$', report, re.MULTILINE)
    assert f"1|{marker['source_hash']}|{marker['schema_hash']}|t|t|1" in report.splitlines()
    assert ('public|assessment_stage_runs|assessment_stage_runs_session_id_fkey|{session_id}|'
            'public|user_sessions|{id}|CASCADE|') in report
    assert 'public|assessments|assessment_plan_immutable|ORIGIN|public|prevent_assessment_plan_change|' in report
    assert report.rstrip().endswith('ROLLBACK')


def test_c132_reproduced_catalog_and_exact_infrastructure_contract(rehearsal_database, legacy03_tree):
    bootstrap_legacy03(legacy03_tree, rehearsal_database, project_registration=True)
    capture_dir = os.getenv('P4K_LEGACY04_CATALOG_DIR')
    if capture_dir:
        Path(capture_dir).mkdir(parents=True, exist_ok=True)

    def capture(name):
        if capture_dir:
            inventory = _pg_maintenance('psql', rehearsal_database, ['-Xq', '--csv', '-f', str(
                ROOT / 'docs/evc/tasks/p4k-legacy-04/test-inventory.sql')], capture_output=True)
            (Path(capture_dir) / name).write_text(inventory, encoding='utf-8')

    with _connect(rehearsal_database) as connection:
        with connection.transaction():
            connection.execute(_RETIRED_OPERATIONS_DDL.read_text(encoding='utf-8'))
            connection.execute(_ORIGINAL_REPORT02_DDL.read_text(encoding='utf-8'))
            # The historical M7 reader used this feed for overlapping Cycle interruption windows.
            connection.execute("""CREATE TABLE m7_return_infrastructure_incidents (
                id UUID PRIMARY KEY,started_at TIMESTAMPTZ NOT NULL,recovered_at TIMESTAMPTZ,
                reason TEXT NOT NULL,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
            incident = connection.execute("""INSERT INTO m7_return_infrastructure_incidents (id,started_at,reason)
                VALUES(%s,NOW(),'synthetic legacy interruption') RETURNING *""", (uuid4(),)).fetchone()
            _stamp_v1(connection)
        capture('synthetic-source-c132.csv')
        approved = legacy_cleanup.inspect(connection)
        assert approved['status'] == 'ready', approved['issues']
        assert approved['primary_keys']['m7_return_infrastructure_incidents'] == ['id']
        assert approved['deletions']['m7_return_infrastructure_incidents'] == [[str(incident['id'])]]

        with connection.transaction():
            connection.execute('ALTER TABLE m7_return_infrastructure_incidents ADD COLUMN unknown_extra TEXT')
            _stamp_v1(connection)
        with pytest.raises(ValueError, match='LEGACY04_SOURCE_RETIRED_RELATION_CONTRACT'):
            legacy_cleanup.migrate(connection, approved_plan=approved)
        with connection.transaction():
            connection.execute('ALTER TABLE m7_return_infrastructure_incidents DROP COLUMN unknown_extra')
            connection.execute('CREATE VIEW external_incident_consumer AS SELECT id FROM m7_return_infrastructure_incidents')
            _stamp_v1(connection)
        with pytest.raises(ValueError, match='LEGACY04_UNEXPECTED_SCHEMA_DEPENDENCY'):
            legacy_cleanup.migrate(connection, approved_plan=approved)
        with connection.transaction():
            assert connection.execute('SELECT * FROM m7_return_infrastructure_incidents').fetchone() == incident
            connection.execute('DROP VIEW external_incident_consumer')
            _stamp_v1(connection)
        assert legacy_cleanup.inspect(connection) == approved
        migrated = legacy_cleanup.migrate(connection, approved_plan=approved)
        assert _RETIRED_OPERATIONS.issubset(migrated['removed_tables'])
        assert migrated['removed_table_rows']['m7_return_infrastructure_incidents'] == 1
        with connection.transaction():
            _assert_absent(connection)
        capture('synthetic-target-v2.csv')


def test_snapshot_restores_v1_in_a_separate_owned_database(rehearsal_database, legacy03_tree, tmp_path, monkeypatch):
    bootstrap_legacy03(legacy03_tree, rehearsal_database)
    with _connect(rehearsal_database) as connection:
        with connection.transaction():
            user = connection.execute("INSERT INTO users(email) VALUES('snapshot@example.test') RETURNING id").fetchone()['id']
            session = connection.execute("INSERT INTO user_sessions(session_code,user_id) VALUES('restore-v1',%s) RETURNING id", (user,)).fetchone()['id']
            marker = schema_bootstrap.schema_marker(connection)
    _assert_read_only_inventory(rehearsal_database, marker)
    dump = tmp_path / 'owned-v1.dump'
    _pg_maintenance('pg_dump', rehearsal_database, ['--format=custom', '--no-owner', '--no-acl', '--file', str(dump)])
    with _connect(rehearsal_database) as connection:
        _apply(connection)
    start_application(rehearsal_database)

    with disposable_database(os.environ['TEST_DATABASE_URL'], monkeypatch) as restored:
        _pg_maintenance('pg_restore', restored, ['--single-transaction', '--exit-on-error', '--no-owner', '--no-acl',
                                               '--dbname', conninfo_to_dict(restored)['dbname'], str(dump)])
        start_application(restored, expect_incompatible=True)
        with _connect(restored) as connection:
            with connection.transaction():
                assert connection.execute('SELECT version FROM app_bootstrap').fetchone()['version'] == 1
                assert connection.execute('SELECT user_id FROM user_sessions WHERE id=%s', (session,)).fetchone()['user_id'] == user
        raw_plan = migration_cli(restored, '--legacy04-preflight')
        assert json.loads(raw_plan)['deletions']['user_sessions'] == [[session]]
        plan = tmp_path / 'approved-plan.json'
        plan.write_text(raw_plan, encoding='utf-8')
        outcome = migration_cli(restored, '--legacy04-apply', '--legacy04-plan', str(plan))
        assert json.loads(outcome)['state'] == 'migrated'
        with _connect(restored) as connection:
            _assert_absent(connection)
        start_application(restored)


def _await_dispatcher(connect, dispatcher, identity, *, report_ready=False):
    from Api.assessment import results

    deadline = monotonic() + 40
    dispatcher.wake.set()
    while monotonic() < deadline:
        with connect() as connection:
            if report_ready:
                report_id = results.latest_report_id(connection, identity)
                if report_id:
                    return results.read_report(connection, report_id)
            else:
                pending = connection.execute("""SELECT 1 FROM assessment_work WHERE assessment_id=%s
                    AND state IN ('queued','running') AND kind NOT IN ('m6','m6_indicator','report') LIMIT 1""",
                    (identity,)).fetchone()
                if pending is None:
                    return
        sleep(.05)
    with connect() as connection:
        jobs = connection.execute('SELECT kind,state,error_code FROM assessment_work WHERE assessment_id=%s',
                                  (identity,)).fetchall()
    pytest.fail(f'Dispatcher did not complete controlled work: {jobs}')


def _persisted_attempt(connection, identity, situation):
    row = connection.execute("""SELECT a.started_at,a.status,a.elapsed_seconds,to_jsonb(s) AS situation
        FROM assessments a JOIN assessment_situations s USING (assessment_id)
        WHERE a.assessment_id=%s AND s.situation_id=%s""", (identity, situation)).fetchone()
    intervals = connection.execute("""SELECT * FROM assessment_clock_intervals WHERE assessment_id=%s
        ORDER BY id""", (identity,)).fetchall()
    return row, intervals


def _seed_retired_operations(connection, scenario, cycle, digest):
    from Api.m5_case_runtime import checksum

    case = connection.execute("""SELECT v.id, a.profile_id, s.case_id, s.case_version
        FROM assessment_situations s JOIN assessments a USING (assessment_id)
        JOIN m5_case_versions v USING (case_id, case_version)
        WHERE s.situation_id=%s ORDER BY v.id LIMIT 1""", (scenario.current['situation_id'],)).fetchone()
    assert case is not None
    old_session = connection.execute("""INSERT INTO m5_cycle_sessions(session_id,cycle_db_id,ordinal,status,created_by)
        VALUES(%s,%s,1,'completed',%s) RETURNING id""", (uuid4(), cycle, scenario.operator)).fetchone()['id']
    old_situation_ref = uuid4()
    snapshot = {'legacy_situation_id': str(old_situation_ref)}
    old_situation = connection.execute("""INSERT INTO m5_assessment_situations
        (assessment_situation_id,case_version_id,personalized_profile_id,cycle_db_id,session_db_id,
         status,snapshot_json,execution_payload_json,snapshot_checksum)
        VALUES(%s,%s,%s,%s,%s,'closed',%s,'{}',%s) RETURNING id""",
        (old_situation_ref, case['id'], case['profile_id'], cycle, old_session,
         Jsonb(snapshot), checksum(snapshot))).fetchone()['id']
    plan_id, revision_id, position, operation, client = (uuid4() for _ in range(5))
    connection.execute("""INSERT INTO m7_cycle_plans
        (id,cycle_db_id,profile_ref_json,full_target_set_json,planned_target_set_json,
         observation_requirements_json,rules_json,rules_checksum,status,created_by)
        VALUES(%s,%s,'{}','[]','[]','[]','{}',%s,'READY',%s)""", (plan_id, cycle, digest, scenario.operator))
    connection.execute("""INSERT INTO m7_plan_revisions
        (id,plan_id,cycle_db_id,revision_no,content_json,content_checksum,reason)
        VALUES(%s,%s,%s,1,'{}',%s,'legacy04-fixture')""", (revision_id, plan_id, cycle, digest))
    connection.execute("""INSERT INTO m7_route_positions
        (id,cycle_db_id,plan_revision_id,position_no,case_id,case_version,expected_targets_json,state,current_as_db_id)
        VALUES(%s,%s,%s,1,%s,%s,'[]','completed',%s)""",
        (position, cycle, revision_id, case['case_id'], case['case_version'], old_situation))

    connection.execute(_RETIRED_OPERATIONS_DDL.read_text(encoding='utf-8'))
    connection.execute("""INSERT INTO m5_equivalent_generation_operations
        (id,request_key,request_checksum,cycle_db_id,position_id,expected_as_db_id,requested_by,
         variability_ref_json,input_json,input_checksum,provider_config_json,status)
        VALUES(%s,'historical-generation',%s,%s,%s,%s,%s,'{}','{}',%s,'{}','pending')""",
        (operation, digest, cycle, position, old_situation, scenario.operator, digest))
    connection.execute("""INSERT INTO m7_return_presence_clients
        (cycle_db_id,client_id,owner_user_id,assessment_situation_db_id,last_seen_at,lease_expires_at)
        VALUES(%s,%s,%s,%s,NOW(),NOW() + INTERVAL '2 minutes')""",
        (cycle, client, scenario.participant, old_situation))
    return {'m5_equivalent_generation_operations': [[str(operation)]],
            'm7_return_presence_clients': [[cycle, str(client)]]}


def _seed_historical_cycle(connection, scenario):
    from Api.m5_case_runtime import checksum

    cycle_id, calculation_id, composition_id, result_id, revision_id = (uuid4() for _ in range(5))
    digest = checksum({})
    with connection.transaction():
        session = connection.execute("""INSERT INTO user_sessions(session_code,user_id)
            VALUES('legacy04-before-transition',%s) RETURNING id""", (scenario.participant,)).fetchone()['id']
        cycle = connection.execute("""INSERT INTO m5_cycles(cycle_id,owner_user_id,organization_id,
            personalized_profile_id,profile_ref_json,selected_role_ref_json,target_set_json,target_set_checksum,
            time_budget_seconds,calendar_window_seconds,parameter_sources_json,usage_scope,status,created_by)
            SELECT %s,%s,%s,profile_id,'{}','{}','[]','synthetic',7200,259200,'{}','assessment','calculated',%s
            FROM assessments WHERE assessment_id=%s RETURNING id""",
            (cycle_id, scenario.participant, scenario.organization, scenario.operator, scenario.identity)).fetchone()['id']
        connection.execute("""INSERT INTO m6_cycle_calculations
            (id,cycle_db_id,revision_no,request_key,request_hash,composition_checksum,input_json,input_hash,
             result_json,result_hash,c56_json,c56_hash,created_by)
            VALUES (%s,%s,1,'legacy04-c56',%s,%s,'{}',%s,'{}',%s,'{}',%s,%s)""",
            (calculation_id, cycle, digest, digest, digest, digest, digest, scenario.operator))
        connection.execute("""INSERT INTO m7_c46_revisions
            (id,cycle_db_id,revision_no,status,composition_checksum,payload_json,payload_checksum)
            VALUES (%s,%s,1,'reconciled',%s,'{}',%s)""", (composition_id, cycle, digest, digest))
        connection.execute('INSERT INTO m8_results(id,cycle_db_id) VALUES (%s,%s)', (result_id, cycle))
        connection.execute("""INSERT INTO m8_result_revisions
            (id,results_id,revision_no,calculation_id,c46_revision_id,composition_checksum,
             payload_json,payload_checksum,reason,created_by)
            VALUES (%s,%s,1,%s,%s,%s,'{}',%s,'synthetic',%s)""",
            (revision_id, result_id, calculation_id, composition_id, digest, digest, scenario.operator))
        operations = _seed_retired_operations(connection, scenario, cycle, digest)
        _stamp_v1(connection)
    return session, cycle, result_id, revision_id, operations


def _retired_operation_rows(connection):
    return {name: connection.execute(sql.SQL('SELECT to_jsonb(t) AS row FROM {} AS t').format(
        sql.Identifier('public', name))).fetchall() for name in sorted(_RETIRED_OPERATIONS)}


def test_retired_operation_shape_dependency_and_late_error_preserve_all_tables(
        rehearsal_database, legacy03_tree, monkeypatch):
    from Api import database
    from tests.integration.test_assessment_recovery_db import recovery_scenario

    def connect():
        return _connect(rehearsal_database)

    bootstrap_legacy03(legacy03_tree, rehearsal_database)
    monkeypatch.setattr(database, 'get_connection', connect)
    with recovery_scenario(connect, monkeypatch, program='student') as scenario, connect() as connection:
        _, _, _, _, operations = _seed_historical_cycle(connection, scenario)
        before = legacy_cleanup.inspect(connection)
        assert before['status'] == 'ready', before['issues']
        with connection.transaction():
            rows_before = _retired_operation_rows(connection)
            marker_before = schema_bootstrap.schema_marker(connection)
            connection.execute('ALTER TABLE m5_equivalent_generation_operations ADD COLUMN unknown_extra TEXT')
            _stamp_v1(connection)
        wrong_shape = legacy_cleanup.inspect(connection)
        assert wrong_shape['status'] == 'blocked'
        assert any(issue.startswith('LEGACY04_SOURCE_RETIRED_RELATION_CONTRACT') for issue in wrong_shape['issues'])
        with pytest.raises(ValueError, match='LEGACY04_SOURCE_RETIRED_RELATION_CONTRACT'):
            legacy_cleanup.migrate(connection, approved_plan=before)

        presence_key, = operations['m7_return_presence_clients']
        with connection.transaction():
            connection.execute('ALTER TABLE m5_equivalent_generation_operations DROP COLUMN unknown_extra')
            _stamp_v1(connection)
            connection.execute('CREATE SCHEMA legacy04_external')
            connection.execute('''CREATE TABLE legacy04_external.presence_reference (
                cycle_id BIGINT NOT NULL, client_id UUID NOT NULL,
                FOREIGN KEY(cycle_id,client_id) REFERENCES public.m7_return_presence_clients(cycle_db_id,client_id)
                  ON DELETE CASCADE)''')
            connection.execute('INSERT INTO legacy04_external.presence_reference VALUES(%s,%s)', presence_key)
        unexpected = legacy_cleanup.inspect(connection)
        assert unexpected['status'] == 'blocked'
        edge, = unexpected['catalog']['differences']['foreign_keys']['unexpected']
        assert (edge['child_schema'], edge['child'], edge['columns'], edge['parent'], edge['target_columns'],
                edge['on_delete']) == ('legacy04_external', 'presence_reference', ['cycle_id', 'client_id'],
                                       'm7_return_presence_clients', ['cycle_db_id', 'client_id'], 'c')
        with pytest.raises(ValueError, match='LEGACY04_UNEXPECTED_FOREIGN_KEY'):
            legacy_cleanup.migrate(connection, approved_plan=before)
        assert legacy_cleanup.inspect(connection) == unexpected
        with connection.transaction():
            external = connection.execute('SELECT cycle_id,client_id FROM legacy04_external.presence_reference').fetchone()
            assert [external['cycle_id'], str(external['client_id'])] == presence_key
            assert _retired_operation_rows(connection) == rows_before
            connection.execute('DROP TABLE legacy04_external.presence_reference')
            connection.execute('DROP SCHEMA legacy04_external')
        assert legacy_cleanup.inspect(connection) == before

        verify_target = legacy_cleanup_catalog.verify_target

        def verify_damaged_target(current):
            _assert_absent(current)
            current.execute('ALTER TABLE assessments DISABLE TRIGGER assessment_plan_immutable')
            verify_target(current)

        monkeypatch.setattr(legacy_cleanup_catalog, 'verify_target', verify_damaged_target)
        with pytest.raises(ValueError, match='LEGACY04_TARGET_SCHEMA_CONTRACT'):
            legacy_cleanup.migrate(connection, approved_plan=before)
        assert legacy_cleanup.inspect(connection) == before
        with connection.transaction():
            assert _retired_operation_rows(connection) == rows_before
            assert schema_bootstrap.schema_marker(connection) == marker_before


@pytest.mark.parametrize(('program', 'case_count', 'owner_role'), [('specialist', 9, 'admin'), ('student', 5, 'member')])
def test_full_assessment_route_to_saved_report_on_upgraded_schema(rehearsal_database, legacy03_tree, monkeypatch,
                                                                program, case_count, owner_role):
    from Api import database, support_preparation
    from Api.assessment import incidents, problems, report as report_worker, worker
    from tests.assessment_assignment_fixtures import payload
    from tests.assessment_report_fixture import ControlledReportGateway
    from tests.integration.test_assessment_assignment_db import _controlled_as, _controlled_m6
    from tests.integration.test_assessment_recovery_db import recovery_scenario

    def connect():
        return _connect(rehearsal_database)

    bootstrap_legacy03(legacy03_tree, rehearsal_database, project_registration=True)
    monkeypatch.setattr(database, 'get_connection', connect)
    with recovery_scenario(connect, monkeypatch, program=program, owner_role=owner_role) as scenario:
        assert scenario.current is not None
        situation = scenario.current['situation_id']
        scenario.clock.now += timedelta(seconds=7)
        payload(scenario.owner.put(f'{scenario.url}/runtime/{situation}/draft', json={
            'expected_version': 0, 'text': 'Сохранённый черновик до миграции', 'recipients': ['participant'],
        }))
        before = payload(scenario.owner.get(scenario.url + '/runtime'))
        with connect() as connection:
            session, cycle, result_id, revision_id, operations = _seed_historical_cycle(connection, scenario)
            with connection.transaction():
                attempt_before = _persisted_attempt(connection, scenario.identity, situation)
                scope = incidents.assessment_scope(connection, scenario.identity)
                incidents.transition(connection, scope, 'transition', 'legacy04-c132', 'failed', at=scenario.clock.now)
                problems.reconcile(connection)
                incident, = incidents.list_active(connection, assessment_id=scenario.identity)
                incident_before = support_preparation.read(connection, incident['reference'])
            plan = legacy_cleanup.inspect(connection)
            assert plan['status'] == 'ready', plan['issues']
            assert plan['deletions']['user_sessions'] == [[session]]
            assert plan['deletions']['m5_cycles'] == [[cycle]]
            assert plan['m8']['tables']['m8_result_revisions']['delete_keys'] == [str(revision_id)]
            assert _RETIRED_OPERATIONS.issubset(plan['retired_tables'])
            assert {name: plan['deletions'][name] for name in operations} == operations
            assert plan['primary_keys']['m5_equivalent_generation_operations'] == ['id']
            assert plan['primary_keys']['m7_return_presence_clients'] == ['cycle_db_id', 'client_id']
            migrated = legacy_cleanup.migrate(connection, approved_plan=plan)
            assert migrated['state'] == 'migrated'
            assert _RETIRED_OPERATIONS.issubset(migrated['removed_tables'])
            assert {name: migrated['removed_table_rows'][name] for name in operations} == dict.fromkeys(operations, 1)
            with connection.transaction():
                assert _persisted_attempt(connection, scenario.identity, situation) == attempt_before
                assert not connection.execute('SELECT 1 FROM m8_results WHERE id=%s', (result_id,)).fetchone()
                _assert_absent(connection)
                assert incidents.list_active(connection, assessment_id=scenario.identity) == [incident]
                assert support_preparation.read(connection, incident['reference']) == incident_before
                incidents.transition(connection, scope, 'transition', 'legacy04-c132', 'resolved', at=scenario.clock.now)
                problems.reconcile(connection)
                assert not incidents.list_active(connection, assessment_id=scenario.identity)
        after = payload(scenario.owner.get(scenario.url + '/runtime'))
        assert after['current_situation']['draft'] == before['current_situation']['draft']
        assert after['current_situation']['draft']['text'] == 'Сохранённый черновик до миграции'
        assert after['elapsed_seconds'] == before['elapsed_seconds'] >= 7
        current = after['current_situation']
        endpoint = scenario.url + '/runtime/commands'
        dispatcher = worker.Dispatcher()
        workers = set()
        run_job = dispatcher.run_job

        def finish_job(job):
            workers.add(current_thread())
            run_job(job)

        monkeypatch.setattr(dispatcher, 'run_job', finish_job)
        monkeypatch.setattr(dispatcher, 'provider', lambda messages, job: (
            _controlled_m6(messages, job) if job['kind'] == 'm6_indicator' else _controlled_as(messages, job)))
        process_report = report_worker.process
        monkeypatch.setattr(report_worker, 'process', lambda conn, job: process_report(
            conn, job, gateway=ControlledReportGateway()))
        dispatcher.start()
        try:
            for position in range(case_count):
                assert current is not None
                closed = payload(scenario.owner.post(endpoint, json={
                    'request_id': f'legacy04-submit-{position}', 'kind': 'submit', 'expected_position': position,
                    'situation_id': current['situation_id'], 'expected_revision': current['revision'],
                    'text': 'Сопоставлю условия, запишу расхождения и уточню решение.', 'recipients': ['participant'],
                }))
                _await_dispatcher(connect, dispatcher, scenario.identity)
                if position + 1 < case_count:
                    payload(scenario.owner.post(endpoint, json={
                        'request_id': f'legacy04-next-{position}', 'kind': 'next', 'expected_position': position + 1,
                    }))
                    _await_dispatcher(connect, dispatcher, scenario.identity)
                    current = payload(scenario.owner.get(scenario.url + '/runtime'))['current_situation']
            assert closed['state'] == 'collection_closed'
            published = _await_dispatcher(connect, dispatcher, scenario.identity, report_ready=True)
        finally:
            dispatcher.stop()
            for thread in workers.copy():
                thread.join(10)
                assert not thread.is_alive()
        route = f"/users/assessment/m8/reports/{published['id']}"
        assert payload(scenario.owner.get(route))['results_revision_id'] == published['results_revision_id']
        assert scenario.owner.get(route + '/pdf').content.startswith(b'%PDF')
        assert scenario.admin.get(route).status_code == 403
        assert payload(scenario.admin.get(f"/users/admin/m8-access/reports/{published['id']}"))['assessment_id'] == scenario.identity
        assert scenario.signed_in(None).get(route).status_code in (401, 403)
        with connect() as connection:
            assert connection.execute("""SELECT count(*) AS total FROM assessment_situations
                WHERE assessment_id=%s AND state='closed'""", (scenario.identity,)).fetchone()['total'] == case_count
            _assert_absent(connection)


def test_real_telegram_repeat_and_comparison_after_mixed_schema_migration(
        rehearsal_database, legacy03_tree, guard_assessment_sql, monkeypatch):
    from tests.integration.test_telegram_subjects_db import assert_telegram_repeat_and_report_rights

    bootstrap_legacy03(legacy03_tree, rehearsal_database)

    def connect():
        return _connect(rehearsal_database)

    def migrate_published():
        with connect() as connection:
            assert _apply(connection)['state'] == 'migrated'
            with connection.transaction():
                _assert_absent(connection)

    assert_telegram_repeat_and_report_rights(connect, guard_assessment_sql, monkeypatch, 'published',
                                              migrate_published=migrate_published)
