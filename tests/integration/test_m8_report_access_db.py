from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.rows import dict_row

from Api import m8_report_access, routes

pytestmark = pytest.mark.integration
MIGRATIONS = Path('scripts/migrations')


def _schema(connection):
    name = 'm8_access_pytest_' + uuid4().hex
    connection.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(name)))
    connection.execute(sql.SQL('SET LOCAL search_path TO {}').format(sql.Identifier(name)))
    return name


def _report(report_id, cycle_id):
    return {'id': str(report_id), 'revision_no': 1, 'status': 'ready', 'owner_user_id': 10,
            'cycle_id': str(cycle_id), 'results_revision_id': str(uuid4()),
            'program_name': 'Программа A', 'participant_name': 'Участник',
            'c67': {'contract': 'C-67', 'skills': [{'skill_id': 'S1', 'outcome': 'full_score',
                                'score': {'value': 0, 'numerator': 0, 'denominator': 1},
                                'components': [{'private': 'hidden'}], 'validator_trace': {'private': True}}],
                    'limitations': ['Ограничение'], 'coverage': {},
                    'competencies': [{'competency_id': 'C1', 'skill_ids': ['S1'],
                                      'score': {'value': 0, 'validator_trace': 'hidden'}}],
                    'descriptive': {'status': 'ready', 'summary': ['Факт'], 'validator_trace': {'secret': 'hidden'},
                                    'claims': [{'kind': 'quote', 'skill_ids': ['S1'], 'text': 'Допустимая цитата',
                                                'basis_refs': ['internal'], 'limitations': []}]},
                    'profile_ref': {'private': 'hidden'}, 'assessment_situations': [{'dialogue': 'hidden'}],
                    'provenance': {'prompt': 'hidden'},
                    'report_mechanism': {'id': 'm8', 'version': '1', 'checksum': 'hidden'}}}


def test_legacy_rows_are_excluded_from_all_current_m8_http_reads(test_database_url, monkeypatch):
    with psycopg.connect(test_database_url, row_factory=dict_row) as connection:
        _schema(connection)
        connection.execute('CREATE TABLE organizations(id bigint PRIMARY KEY,name text,is_active boolean)')
        connection.execute('CREATE TABLE organization_memberships(organization_id bigint,user_id bigint,role text)')
        connection.execute('CREATE TABLE m5_cycles(id bigint PRIMARY KEY,cycle_id uuid,owner_user_id bigint)')
        connection.execute('CREATE TABLE m8_results(id uuid PRIMARY KEY,cycle_db_id bigint REFERENCES m5_cycles(id))')
        connection.execute('CREATE TABLE m8_result_revisions(id uuid PRIMARY KEY,results_id uuid REFERENCES m8_results(id))')
        connection.execute('CREATE TABLE m8_reports(id uuid PRIMARY KEY,result_revision_id uuid REFERENCES m8_result_revisions(id))')
        cycle_id, result_id, revision_id, report_id = (uuid4() for _ in range(4))
        connection.execute('INSERT INTO m5_cycles VALUES (1,%s,10)', (cycle_id,))
        connection.execute('INSERT INTO m8_results VALUES (%s,1)', (result_id,))
        connection.execute('INSERT INTO m8_result_revisions VALUES (%s,%s)', (revision_id, result_id))
        connection.execute('INSERT INTO m8_reports VALUES (%s,%s)', (report_id, revision_id))
        connection.execute("INSERT INTO organizations VALUES (1,'Синтетическая организация',TRUE)")
        connection.execute("INSERT INTO organization_memberships VALUES (1,20,'admin')")
        trace = []

        class TracedConnection:
            def execute(self, query, *args):
                trace.append(query)
                return connection.execute(query, *args)

        @contextmanager
        def get_connection():
            yield TracedConnection()

        monkeypatch.setattr(routes, 'get_connection', get_connection)
        monkeypatch.setattr(routes.web_session_service, 'get_user_by_token',
            lambda token: SimpleNamespace(id=int(token)) if token else None)
        monkeypatch.setattr(routes, '_m5_superadmin', lambda _request: None)
        monkeypatch.setattr(routes, 'has_superadmin_access', lambda _connection, user: user.id == 30)
        app = FastAPI()
        app.include_router(routes.router)
        with TestClient(app) as client:
            owner_report = f'/users/assessment/m8/reports/{report_id}'
            admin_report = f'/users/admin/m8-access/reports/{report_id}'
            assert client.get(owner_report).status_code == client.get(admin_report).status_code == 401
            client.cookies.set(routes.SESSION_COOKIE_NAME, '10')
            for params in ({}, {'assessment_only': 'false'}, {'assessment_only': 'true'}):
                history = client.get('/users/assessment/m8/history', params=params).json()
                assert history['assessments'] == history['cycles'] == []
                assert history['reports_total'] == 0
            for noun in ('assessments', 'cycles'):
                for path in ('status', 'results', 'reports/latest'):
                    assert client.get(f'/users/assessment/m8/{noun}/{cycle_id}/{path}').status_code == 404
            assert client.get(owner_report).status_code == client.get(owner_report + '/pdf').status_code == 404
            client.cookies.set(routes.SESSION_COOKIE_NAME, '20')
            assert client.get('/users/admin/m8-access/reports').json()['items'] == []
            for noun in ('assessments', 'cycles'):
                assert client.get(f'/users/admin/m8-access/{noun}/{cycle_id}/reports/latest').status_code == 403
            assert client.get(admin_report).status_code == client.get(admin_report + '/pdf').status_code == 403
            assert client.get(f'/users/admin/support/reports/{cycle_id}').status_code == 403
            client.cookies.set(routes.SESSION_COOKIE_NAME, '30')
            assert client.get('/users/admin/support/reports').status_code == 410
            assert client.get(f'/users/admin/support/reports/{cycle_id}').status_code == 410
            assert client.get(f'/users/admin/m8-reports/{report_id}').status_code == 404
            assert client.get(f'/users/admin/m8-reports/{report_id}/pdf').status_code == 404
        assert not any('m5_cycles' in query or 'm8_published_reports' in query for query in trace)
        assert connection.execute('SELECT cycle_id FROM m5_cycles').fetchone()['cycle_id'] == cycle_id
        assert connection.execute('SELECT cycle_db_id FROM m8_results WHERE id=%s', (result_id,)).fetchone()['cycle_db_id'] == 1
        assert connection.execute('SELECT results_id FROM m8_result_revisions WHERE id=%s', (revision_id,)).fetchone()['results_id'] == result_id
        assert connection.execute('SELECT result_revision_id FROM m8_reports WHERE id=%s', (report_id,)).fetchone()['result_revision_id'] == revision_id
        connection.rollback()


def test_archive_migration_empty_filled_and_rollback(test_database_url):
    with psycopg.connect(test_database_url, row_factory=dict_row) as connection:
        _schema(connection)
        up = (MIGRATIONS / 'p4k_report_02_archive_access.sql').read_text()
        connection.execute(up)
        assert connection.execute("SELECT to_regclass('m8_cycle_report_recipients') AS value").fetchone()['value'] is None
        connection.execute('CREATE TABLE m8_report_access_revisions(id bigint PRIMARY KEY,customer_enabled boolean)')
        connection.execute('CREATE TABLE m8_report_access_recipients(access_revision_id bigint,user_id bigint)')
        connection.execute('CREATE TABLE m8_cycle_report_access(cycle_db_id bigint,access_revision_id bigint)')
        connection.execute('CREATE TABLE m8_cycle_report_recipients(cycle_db_id bigint,user_id bigint)')
        connection.execute('INSERT INTO m8_report_access_revisions VALUES(7,true)')
        connection.execute('INSERT INTO m8_report_access_recipients VALUES(7,20)')
        connection.execute('INSERT INTO m8_cycle_report_access VALUES(1,7)')
        connection.execute('INSERT INTO m8_cycle_report_recipients VALUES(1,20)')
        connection.execute(up)
        assert connection.execute("SELECT to_regclass('m8_cycle_report_recipients') AS value").fetchone()['value'] is None
        assert connection.execute('SELECT user_id FROM m8_cycle_report_recipients_legacy_audit').fetchone()['user_id'] == 20
        connection.execute(up)
        connection.execute((MIGRATIONS / 'p4k_report_02_restore_access.sql').read_text())
        assert connection.execute('SELECT user_id FROM m8_cycle_report_recipients').fetchone()['user_id'] == 20
        connection.rollback()


def test_public_projection_excludes_nested_private_data():
    report = _report(uuid4(), uuid4())
    assessee = m8_report_access.public_projection(report, audience='assessee')
    customer = m8_report_access.public_projection(report, audience='customer')
    assessee_claims = assessee['c67']['descriptive']['claims']
    assert [claim['text'] for claim in assessee_claims] == ['Допустимая цитата']
    assert customer['c67']['descriptive']['claims'] == []
    for projected in (assessee, customer):
        assert projected['c67']['skills'][0]['score']['value'] == 0
        assert projected['c67']['competencies'][0]['score']['value'] == 0
        for forbidden in ('validator_trace', 'profile_ref', 'assessment_situations', 'provenance',
                          'components', 'basis_refs', 'checksum'):
            assert forbidden not in str(projected)
