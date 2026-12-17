from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import regression_tests, routes

pytestmark = pytest.mark.e2e


def test_retired_regression_cleanup_does_not_dispatch(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('A retired cleanup endpoint accessed storage')

    monkeypatch.setattr(routes, 'get_connection', forbidden)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        assert client.post('/users/admin/regression-tests/cleanup').status_code == 404


def test_superadmin_technical_checks_use_current_tables_without_writes(monkeypatch):
    checked = []

    def execute(query, params=()):
        assert query.strip().startswith('SELECT ')
        if 'to_regclass' in query:
            name, = params
            assert name not in {'user_sessions', 'session_cases', 'assessment_level_weights'}
            checked.append(name)
            row = {'reg': name}
        else:
            row = {'count': 1}
        return SimpleNamespace(fetchone=lambda: row)

    connection = SimpleNamespace(execute=execute)
    monkeypatch.setattr(routes, 'get_connection', lambda: nullcontext(connection))
    monkeypatch.setattr(regression_tests, 'get_connection', lambda: nullcontext(connection))
    monkeypatch.setattr(regression_tests, '_last_run', None)
    monkeypatch.setattr(routes, '_require_superadmin', lambda db, user: None)
    monkeypatch.setattr(routes.web_session_service, 'get_user_by_token', lambda token: SimpleNamespace(id=1))
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        response = client.post('/users/admin/regression-tests/run-technical')
    assert response.status_code == 200
    assert {'web_user_sessions', 'assessments', 'assessment_situations', 'assessment_work'} <= set(checked)
    assert not any(step['name'] == 'technical_failure' for step in response.json()['steps'])
