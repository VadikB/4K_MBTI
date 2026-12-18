"""REPORT-09 authorization and public projection over HTTP."""
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import routes
from Api.assessment import assignment, incidents

pytestmark = pytest.mark.e2e


def test_historical_correction_writers_do_not_dispatch(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('A retired report correction endpoint accessed storage')

    monkeypatch.setattr(routes, 'get_connection', forbidden)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        client.cookies.set(routes.SESSION_COOKIE_NAME, 'service')
        assert client.post('/users/admin/m8-report-corrections/candidates', json={}).status_code == 404
        assert client.post('/users/admin/m8-report-corrections', json={}).status_code == 404


def test_assessment_report_excludes_legacy_correction_and_internal_fields(monkeypatch):
    report_id, assessment_id = uuid4(), uuid4()
    report = {'id': str(report_id), 'assessment_id': str(assessment_id), 'owner_user_id': 7,
              'c67': {'contract': 'C-67', 'skills': [], 'competencies': [], 'coverage': {},
                      'descriptive': {'status': 'ready', 'summary': ['Сохранённый вывод'], 'claims': []},
                      'limitations': [], 'provenance': {'secret': 'private'},
                      'report_mechanism': {'id': 'm8', 'version': '1', 'checksum': 'private'}}}
    from contextlib import nullcontext

    @contextmanager
    def connection():
        yield SimpleNamespace(transaction=nullcontext)

    monkeypatch.setattr(routes, 'get_connection', connection)
    monkeypatch.setattr(routes.web_session_service, 'get_user_by_token', lambda _token: SimpleNamespace(id=7))
    monkeypatch.setattr(routes.assessment_results, 'report_scope', lambda *_args: {'owner_user_id': 7, 'publishable': True})
    monkeypatch.setattr(routes.assessment_results, 'read_report', lambda *_args: report)
    monkeypatch.setattr(incidents, 'report_delivery', lambda *_args: None)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        result = client.get(f'/users/assessment/m8/reports/{report_id}')
    assert result.status_code == 200
    assert result.json()['correction'] is None
    assert result.json()['c67']['descriptive']['summary'] == ['Сохранённый вывод']
    assert 'secret' not in result.text


def test_customer_freshness_checks_current_membership(monkeypatch):
    assessment_id = uuid4()
    report_id = str(uuid4())
    class Result:
        def fetchone(self):
            return {'id': 5}
    class Connection:
        def execute(self, *_args):
            return Result()
    @contextmanager
    def connection():
        yield Connection()
    monkeypatch.setattr(routes, 'get_connection', connection)
    monkeypatch.setattr(routes.web_session_service, 'get_user_by_token',
                        lambda token: SimpleNamespace(id=20 if token == 'selected' else 21) if token else None)
    monkeypatch.setattr(assignment, 'schema_available', lambda *_args: True)
    monkeypatch.setattr(routes.assessment_results, 'latest_report_id', lambda *_args: report_id)
    monkeypatch.setattr(routes.m8_report_access, 'customer_can_read_report',
                        lambda _connection, report_id, user_id: user_id == 20)
    app = FastAPI(); app.include_router(routes.router)
    with TestClient(app) as client:
        url = f'/users/admin/m8-access/assessments/{assessment_id}/reports/latest'
        assert client.get(url).status_code == 401
        client.cookies.set(routes.SESSION_COOKIE_NAME, 'other')
        assert client.get(url).status_code == 403
        client.cookies.set(routes.SESSION_COOKIE_NAME, 'selected')
        assert client.get(url).json() == {'assessment_id': str(assessment_id), 'id': report_id}
