"""Прежние drafts доступны владельцу только для исторического чтения."""
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
import Api.routes as routes
from Api import assessment_drafts

pytestmark = pytest.mark.e2e

@pytest.fixture
def client(monkeypatch):
    calls = []
    class Connection:
        def execute(self, query, params):
            assert 'FROM m5_assessment_situations' in query
            return SimpleNamespace(fetchone=lambda: {'user_id': 7, 'usage_scope': 'assessment'})
    @contextmanager
    def connection(): yield Connection()
    monkeypatch.setattr(routes, 'get_connection', connection)
    monkeypatch.setattr(routes.web_session_service, 'get_user_by_token',
        lambda token: SimpleNamespace(id=7 if token == 'owner' else 8) if token else None)
    for method in ['read']:
        def service(_connection, _method=method, **data):
            calls.append((_method, data)); return {'version': 1, 'text': data.get('text', '')}
        monkeypatch.setattr(assessment_drafts, method, service)
    app = FastAPI(); app.include_router(routes.router)
    with TestClient(app) as http: yield http, calls, monkeypatch


def path(): return f'/users/assessment/m5/situations/{uuid4()}/draft'

def body(**extra): return {'slot_id': 'dialogue:q', 'expected_version': 0, 'revision': 'r1', 'text': '  raw\ntext  ', **extra}


def test_owner_only_even_for_an_organization_administrator(client):
    http, calls, _ = client
    assert http.get(path()).status_code == 401
    http.cookies.set(routes.SESSION_COOKIE_NAME, 'administrator')
    assert http.get(path()).status_code == 403
    assert calls == []


def test_old_draft_writers_are_removed(client):
    http,_,_=client
    for token in ('owner','administrator'):
        http.cookies.set(routes.SESSION_COOKIE_NAME,token)
        assert http.put(path(),json=body()).status_code==405
        assert http.post(path()+'/accepted',json={}).status_code==404


def test_historical_read_remains_owner_scoped_and_no_store(client):
    http,calls,_=client;http.cookies.set(routes.SESSION_COOKIE_NAME,'owner')
    response=http.get(path())
    assert response.status_code==200
    assert response.headers['cache-control']=='no-store'
    assert calls[0][1]['owner_user_id']==7
