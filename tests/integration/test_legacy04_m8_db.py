"""Переход смешанного M8 и атомарность, PostgreSQL изоляция тестовой оснастки."""

from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from Api.assessment import legacy_cleanup_m8, results
from tests.assessment_assignment_fixtures import release_db  # noqa: F401
from tests.assessment_report_fixture import insert_legacy_crosslinks
from tests.integration.test_assessment_recovery_db import scenario, s02_open_first  # noqa: F401
from tests.integration.test_completed_assessment_cabinets_db import published_report  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.fixture
def mixed_m8(scenario, published_report):
    saved, report = published_report
    with scenario.connect() as connection:
        legacy_report = insert_legacy_crosslinks(connection, scenario, saved, report)
        for relation in ('m8_report_correction_candidates', 'm8_report_corrections'):
            connection.execute(sql.SQL('''CREATE TRIGGER {} BEFORE UPDATE OR DELETE ON {}
                FOR EACH ROW EXECUTE FUNCTION prevent_m8_correction_history_change()''').format(
                    sql.Identifier('immutable_' + relation), sql.Identifier(relation),
                ))
    return scenario, saved, report, legacy_report


def _repair_fixture_links(connection, legacy_report):
    revision = connection.execute('SELECT result_revision_id FROM m8_reports WHERE id=%s',
                                  (legacy_report,)).fetchone()['result_revision_id']
    connection.execute('UPDATE m8_result_keys SET result_revision_id=%s', (revision,))
    connection.execute('UPDATE m8_published_reports SET report_id=%s', (legacy_report,))
    for relation, column in (('m8_report_correction_candidates', 'expected_report_id'),
                             ('m8_report_corrections', 'report_id')):
        table, trigger = sql.Identifier(relation), sql.Identifier('immutable_' + relation)
        connection.execute(sql.SQL('ALTER TABLE {} DISABLE TRIGGER {}').format(table, trigger))
        connection.execute(sql.SQL('UPDATE {} SET {}=%s').format(table, sql.Identifier(column)), (legacy_report,))
        connection.execute(sql.SQL('ALTER TABLE {} ENABLE TRIGGER {}').format(table, trigger))


def _report02_fixture(connection, archived):
    connection.execute('''
        ALTER TABLE questionnaire_response_revisions ADD COLUMN recipient_mapping_json JSONB;
        CREATE TABLE m8_report_access_revisions (
            id BIGSERIAL PRIMARY KEY, organization_id BIGINT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
            assignment_ref TEXT NOT NULL,
            questionnaire_revision_id BIGINT NOT NULL REFERENCES questionnaire_response_revisions(id) ON DELETE RESTRICT,
            confirmed_by_user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE RESTRICT);
        CREATE TABLE m8_report_access_recipients (
            access_revision_id BIGINT NOT NULL REFERENCES m8_report_access_revisions(id) ON DELETE RESTRICT,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE RESTRICT, PRIMARY KEY(access_revision_id,user_id));
        CREATE TABLE m8_cycle_report_access (
            cycle_db_id BIGINT PRIMARY KEY REFERENCES m5_cycles(id) ON DELETE RESTRICT,
            access_revision_id BIGINT REFERENCES m8_report_access_revisions(id) ON DELETE RESTRICT,
            participant_user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            organization_id BIGINT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
            assignment_ref TEXT);
        CREATE TABLE m8_cycle_report_recipients (
            cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id) ON DELETE RESTRICT,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
            PRIMARY KEY(cycle_db_id,user_id));
        INSERT INTO questionnaire_response_revisions
            (organization_id,assignment_ref,template_variant,template_version,channel,status,answers_json,
             source_checksum,source_author,idempotency_key,request_hash,recipient_mapping_json)
            SELECT organization_id,'historical-fixture',template_variant,template_version,channel,'confirmed','{}',
                   source_checksum,source_author,'historical-fixture',request_hash,'{}'
            FROM questionnaire_response_revisions ORDER BY id LIMIT 1;
        INSERT INTO m8_report_access_revisions(organization_id,assignment_ref,questionnaire_revision_id,confirmed_by_user_id)
            SELECT q.organization_id,q.assignment_ref,q.id,c.created_by FROM questionnaire_response_revisions q
            JOIN m5_cycles c ON c.organization_id=q.organization_id WHERE q.assignment_ref='historical-fixture';
        INSERT INTO m8_cycle_report_access
            SELECT c.id,a.id,c.owner_user_id,c.organization_id,a.assignment_ref
            FROM m5_cycles c JOIN m8_report_access_revisions a ON a.organization_id=c.organization_id;
        INSERT INTO m8_cycle_report_recipients SELECT cycle_db_id,participant_user_id FROM m8_cycle_report_access;
        INSERT INTO m8_report_access_recipients SELECT access_revision_id,participant_user_id FROM m8_cycle_report_access;
    ''')
    for relation in legacy_cleanup_m8._ACCESS_TABLES:
        connection.execute(sql.SQL('''CREATE TRIGGER {} BEFORE UPDATE OR DELETE ON {}
            FOR EACH ROW EXECUTE FUNCTION prevent_m8_report_access_history_change()''').format(
                sql.Identifier('immutable_' + relation), sql.Identifier(relation),
            ))
    if archived:
        script = Path(__file__).resolve().parents[2] / 'scripts/migrations/p4k_report_02_archive_access.sql'
        connection.execute(script.read_text(encoding='utf-8'))


def _snapshots(connection):
    return {
        relation: connection.execute(sql.SQL('SELECT to_jsonb(row) AS value FROM {} AS row ORDER BY id').format(
            sql.Identifier(relation),
        )).fetchall()
        for relation, _ in legacy_cleanup_m8._SHARED
    }


@pytest.mark.parametrize('archived', [False, True])
def test_legacy_m8_is_physically_removed_and_current_results_are_unchanged(mixed_m8, archived):
    scenario, saved, report, legacy_report = mixed_m8
    with scenario.connect() as connection:
        _repair_fixture_links(connection, legacy_report)
        _report02_fixture(connection, archived)
        before = results.read(connection, saved['revision_id']), results.read_report(connection, report['id'])
        event = connection.execute('SELECT * FROM m8_report_access_events WHERE report_id=%s', (report['id'],)).fetchone()
        plan = legacy_cleanup_m8.plan(connection)
        assert not plan['issues'] and not plan['cross_references']
        assert plan['tables']['m8_reports']['delete_keys'] == [str(legacy_report)]
        assert plan['tables']['m8_reports']['keep_keys'] == [report['id']]
        assert plan['tables']['m8_reports']['rows'] == 2
        assert legacy_cleanup_m8.migrate(connection, approved_plan=plan) == dict.fromkeys(
            (name for name, _ in legacy_cleanup_m8._SHARED), 1,
        )
        assert legacy_cleanup_m8.migrate(connection) == {}
        assert (results.read(connection, saved['revision_id']), results.read_report(connection, report['id'])) == before
        current_event = connection.execute('SELECT * FROM m8_report_access_events').fetchone()
        assert current_event == event
        assert not connection.execute('SELECT 1 FROM m8_reports WHERE id=%s', (legacy_report,)).fetchone()
        assert not connection.execute('''SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema()
            AND column_name IN ('cycle_db_id','calculation_id','c46_revision_id')
            AND table_name IN ('m8_results','m8_result_revisions')''').fetchone()
        for name in legacy_cleanup_m8._ACCESS_TABLES:
            assert connection.execute('SELECT to_regclass(%s) AS name', (name,)).fetchone()['name'] is None
            assert connection.execute('SELECT to_regclass(%s) AS name', (name + '_legacy_audit',)).fetchone()['name'] is None
        with pytest.raises(psycopg.errors.RaiseException, match='M8 history is immutable'):
            with connection.transaction():
                connection.execute('UPDATE m8_reports SET status=status WHERE id=%s', (report['id'],))
        with pytest.raises(psycopg.errors.RaiseException, match='M8 report access history is immutable'):
            with connection.transaction():
                connection.execute('DELETE FROM m8_report_access_events WHERE id=%s', (event['id'],))


def test_foreign_m8_references_and_schema_dependency_leave_original_graph(mixed_m8):
    scenario, _, _, legacy_report = mixed_m8
    with scenario.connect() as connection:
        before = _snapshots(connection)
        with pytest.raises(ValueError, match='legacy_(correction|publish|result)'):
            with connection.transaction():
                legacy_cleanup_m8.migrate(connection)
        assert _snapshots(connection) == before
        _repair_fixture_links(connection, legacy_report)
        alternate = connection.execute('''INSERT INTO m5_cycles
            (cycle_id,owner_user_id,organization_id,assignment_id,personalized_profile_id,profile_ref_json,
             selected_role_ref_json,target_set_json,target_set_checksum,time_budget_seconds,calendar_window_seconds,
             parameter_sources_json,usage_scope,status,created_by)
            SELECT %s,owner_user_id,organization_id,assignment_id,personalized_profile_id,profile_ref_json,
                   selected_role_ref_json,target_set_json,target_set_checksum,time_budget_seconds,calendar_window_seconds,
                   parameter_sources_json,usage_scope,status,created_by FROM m5_cycles RETURNING id''', (uuid4(),),
        ).fetchone()['id']
        with pytest.raises(ValueError, match='m8_result_revisions'):
            with connection.transaction():
                connection.execute('UPDATE m6_cycle_calculations SET cycle_db_id=%s', (alternate,))
                connection.execute('UPDATE m7_c46_revisions SET cycle_db_id=%s', (alternate,))
                legacy_cleanup_m8.migrate(connection)
        connection.execute('CREATE VIEW unexpected_m8_dependency AS SELECT cycle_db_id FROM m8_results')
        with pytest.raises(ValueError, match='LEGACY04_M8_UNEXPECTED_SCHEMA_DEPENDENCY'):
            with connection.transaction():
                legacy_cleanup_m8.migrate(connection)
        assert _snapshots(connection) == before
        assert connection.execute("SELECT 1 FROM m8_result_keys WHERE request_key='cross-result'").fetchone()


@pytest.mark.parametrize('through_binding', [False, True])
def test_report02_mapping_shared_with_unassessed_assignment_requires_exact_historical_scope(mixed_m8, through_binding):
    scenario, _, _, legacy_report = mixed_m8
    with scenario.connect() as connection:
        _repair_fixture_links(connection, legacy_report)
        _report02_fixture(connection, archived=False)
        approved = legacy_cleanup_m8.plan(connection)
        assert not approved['issues']
        scope = connection.execute('''
            INSERT INTO organization_assessment_assignments
                (organization_id, recipient_user_id, assignment_ref, created_by_user_id, questionnaire_revision_id,
                 status, revoked_at, operation_id, request_fingerprint)
            SELECT organization_id, %s, assignment_ref, %s, CASE WHEN %s THEN NULL ELSE id END,
                   'revoked', NOW(), 'report02-unassessed-assignment', 'synthetic-request'
            FROM questionnaire_response_revisions WHERE assignment_ref='historical-fixture'
            RETURNING id
        ''', (scenario.participant, scenario.operator, through_binding)).fetchone()['id']
        binding = None
        if through_binding:
            binding = connection.execute('''
                INSERT INTO organization_assessment_source_bindings
                    (assignment_id, questionnaire_revision_id, assessment_configuration_id, role_profile_version_id,
                     assigned_by_user_id, operation_id)
                SELECT %s, q.id, profile.assessment_configuration_id, profile.role_profile_version_id,
                       %s, 'report02-shared-binding'
                FROM questionnaire_response_revisions q CROSS JOIN m5_cycles cycle
                JOIN assessment_personalized_profiles profile ON profile.id=cycle.personalized_profile_id
                WHERE q.assignment_ref='historical-fixture' RETURNING id
            ''', (scope, scenario.operator)).fetchone()['id']
        before = _snapshots(connection)
        evidence = legacy_cleanup_m8.plan(connection)
        assert evidence['issues'] == ['LEGACY04_REPORT02_UNPROVEN_SHARED_ASSIGNMENT']
        [reference] = evidence['cross_references']
        assert reference['assignment_id'] == str(scope)
        assert reference['binding_id'] == (str(binding) if through_binding else None)
        assert reference['row_key'] in evidence['tables']['m8_report_access_revisions']['unknown_keys']
        with pytest.raises(ValueError, match='LEGACY04_REPORT02_UNPROVEN_SHARED_ASSIGNMENT'):
            with connection.transaction():
                legacy_cleanup_m8.migrate(connection, approved_plan=approved)
        assert _snapshots(connection) == before
        assert legacy_cleanup_m8.plan(connection) == evidence

        connection.execute('''UPDATE m5_cycles cycle SET assignment_id=%s,
            profile_ref_json=jsonb_build_object('id', 'assessment_personalized_profiles:' || profile.id::text,
                 'checksum', profile.checksum, 'version', '1')
            FROM assessment_personalized_profiles profile WHERE profile.id=cycle.personalized_profile_id
        ''', (scope,))
        matched = legacy_cleanup_m8.plan(connection)
        assert not matched['issues'] and not matched['cross_references']


@pytest.mark.parametrize(('action', 'code'), [('CASCADE', 'c'), ('SET NULL', 'n')])
def test_unexpected_m8_fk_action_is_reported_read_only_and_preserves_every_row(mixed_m8, action, code):
    scenario, _, report, legacy_report = mixed_m8
    with scenario.connect() as connection:
        _repair_fixture_links(connection, legacy_report)
        approved = legacy_cleanup_m8.plan(connection)
        assert not approved['issues']
        connection.execute('CREATE SCHEMA m8_fk_regression')
        connection.execute(sql.SQL('''CREATE TABLE m8_fk_regression.current_customer_copy (
            id INTEGER PRIMARY KEY, report_id UUID,
            CONSTRAINT unexpected_report_link FOREIGN KEY (report_id) REFERENCES public.m8_reports(id) ON DELETE {})
        ''').format(sql.SQL(action)))
        connection.execute('INSERT INTO m8_fk_regression.current_customer_copy VALUES (1,%s), (2,%s)',
                           (legacy_report, report['id']))
    with scenario.connect() as connection:
        connection.execute('SET TRANSACTION READ ONLY')
        evidence = legacy_cleanup_m8.plan(connection)
        assert len(evidence['issues']) == 1 and 'LEGACY04_M8_UNEXPECTED_FOREIGN_KEY' in evidence['issues'][0]
        [edge] = [row for row in evidence['foreign_keys'] if row['name'] == 'unexpected_report_link']
        assert (edge['child_schema'], edge['columns'], edge['target_columns'], edge['on_delete']) == (
            'm8_fk_regression', ['report_id'], ['id'], code,
        )
    with scenario.connect() as connection:
        before = _snapshots(connection)
        query = 'SELECT * FROM m8_fk_regression.current_customer_copy ORDER BY id'
        referenced = connection.execute(query).fetchall()
        with pytest.raises(ValueError, match='LEGACY04_M8_UNEXPECTED_FOREIGN_KEY'):
            with connection.transaction():
                legacy_cleanup_m8.migrate(connection, approved_plan=approved)
        assert _snapshots(connection) == before
        assert connection.execute(query).fetchall() == referenced
        assert connection.execute("SELECT 1 FROM m8_result_keys WHERE request_key='cross-result'").fetchone()


def test_m8_reconfirms_approved_pks_and_checks_the_immutable_function_body(mixed_m8):
    scenario, _, _, legacy_report = mixed_m8
    with scenario.connect() as connection:
        _repair_fixture_links(connection, legacy_report)
        approved = legacy_cleanup_m8.plan(connection)
        assert not approved['issues']
        connection.execute('''INSERT INTO m8_report_access_events(report_id,user_id,channel,contract_version)
            SELECT report_id,user_id,channel,contract_version FROM m8_report_access_events WHERE report_id=%s''',
                           (legacy_report,))
        before = _snapshots(connection)
        with pytest.raises(ValueError, match='LEGACY04_M8_PLAN_CHANGED'):
            with connection.transaction():
                legacy_cleanup_m8.migrate(connection, approved_plan=approved)
        assert _snapshots(connection) == before
        connection.execute('''CREATE OR REPLACE FUNCTION prevent_m8_history_change() RETURNS trigger AS $$
            BEGIN RETURN NEW; END; $$ LANGUAGE plpgsql''')
        check = legacy_cleanup_m8.plan(connection)
        assert any('LEGACY04_M8_UNEXPECTED_TRIGGER' in issue for issue in check['issues'])
        with pytest.raises(ValueError, match='LEGACY04_M8_UNEXPECTED_TRIGGER'):
            with connection.transaction():
                legacy_cleanup_m8.migrate(connection)
        assert _snapshots(connection) == before


def test_failed_final_validation_rolls_back_m8_data_ddl_and_guards(mixed_m8, monkeypatch):
    scenario, _, report, legacy_report = mixed_m8
    with scenario.connect() as connection:
        _repair_fixture_links(connection, legacy_report)
        before = _snapshots(connection)
        approved = legacy_cleanup_m8.plan(connection)
        validate = legacy_cleanup_m8._validate_target_graph

        def late_failure(target, schema):
            validate(target, schema)
            assert not target.execute('SELECT 1 FROM m8_reports WHERE id=%s', (legacy_report,)).fetchone()
            assert target.execute("SELECT to_regclass('m8_result_keys') AS name").fetchone()['name'] is None
            raise RuntimeError('m8_final_check_injected_failure')

        monkeypatch.setattr(legacy_cleanup_m8, '_validate_target_graph', late_failure)
        with pytest.raises(RuntimeError, match='m8_final_check_injected_failure'):
            with connection.transaction():
                legacy_cleanup_m8.migrate(connection, approved_plan=approved)
        assert _snapshots(connection) == before
        assert legacy_cleanup_m8.plan(connection) == approved
        with pytest.raises(psycopg.errors.RaiseException, match='M8 history is immutable'):
            with connection.transaction():
                connection.execute('UPDATE m8_reports SET status=status WHERE id=%s', (report['id'],))
