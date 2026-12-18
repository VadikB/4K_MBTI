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
    return scenario, saved, report, legacy_report


def _repair_fixture_links(connection, legacy_report):
    revision = connection.execute('SELECT result_revision_id FROM m8_reports WHERE id=%s',
                                  (legacy_report,)).fetchone()['result_revision_id']
    connection.execute('UPDATE m8_result_keys SET result_revision_id=%s', (revision,))
    connection.execute('UPDATE m8_published_reports SET report_id=%s', (legacy_report,))
    connection.execute('UPDATE m8_report_correction_candidates SET expected_report_id=%s', (legacy_report,))
    connection.execute('UPDATE m8_report_corrections SET report_id=%s', (legacy_report,))


def _report02_fixture(connection, archived):
    connection.execute('''
        ALTER TABLE questionnaire_response_revisions ADD COLUMN recipient_mapping_json JSONB;
        CREATE TABLE m8_report_access_revisions (
            id BIGSERIAL PRIMARY KEY, organization_id BIGINT NOT NULL REFERENCES organizations(id),
            assignment_ref TEXT NOT NULL, questionnaire_revision_id BIGINT NOT NULL REFERENCES questionnaire_response_revisions(id),
            confirmed_by_user_id BIGINT NOT NULL REFERENCES users(id));
        CREATE TABLE m8_report_access_recipients (
            access_revision_id BIGINT NOT NULL REFERENCES m8_report_access_revisions(id),
            user_id BIGINT NOT NULL REFERENCES users(id), PRIMARY KEY(access_revision_id,user_id));
        CREATE TABLE m8_cycle_report_access (
            cycle_db_id BIGINT PRIMARY KEY REFERENCES m5_cycles(id),
            access_revision_id BIGINT REFERENCES m8_report_access_revisions(id),
            participant_user_id BIGINT NOT NULL REFERENCES users(id), organization_id BIGINT NOT NULL REFERENCES organizations(id),
            assignment_ref TEXT);
        CREATE TABLE m8_cycle_report_recipients (
            cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id), user_id BIGINT NOT NULL REFERENCES users(id),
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
        assert legacy_cleanup_m8.migrate(connection) == dict.fromkeys((name for name, _ in legacy_cleanup_m8._SHARED), 1)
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


def test_foreign_m8_references_and_late_ddl_failure_leave_original_graph(mixed_m8):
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
        with pytest.raises(psycopg.errors.DependentObjectsStillExist):
            with connection.transaction():
                legacy_cleanup_m8.migrate(connection)
        assert _snapshots(connection) == before
        assert connection.execute("SELECT 1 FROM m8_result_keys WHERE request_key='cross-result'").fetchone()
