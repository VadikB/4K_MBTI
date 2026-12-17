from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import Api.routes as routes

pytestmark=pytest.mark.e2e


@pytest.fixture
def client(monkeypatch):
    @contextmanager
    def connection():
        yield SimpleNamespace(commit=lambda:None)
    def authorize(c,user):
        if user is None:raise HTTPException(401)
        if user.id!=7:raise HTTPException(403)
    monkeypatch.setattr(routes,'get_connection',connection)
    monkeypatch.setattr(routes,'_require_superadmin',authorize)
    monkeypatch.setattr(routes.web_session_service,'get_user_by_token',lambda token:SimpleNamespace(id=7 if token=='admin' else 8))
    app=FastAPI();app.include_router(routes.router)
    with TestClient(app) as client:yield client,monkeypatch


def test_old_m6_and_m7_admin_endpoints_are_retired(client):
    http, monkeypatch = client

    def forbidden(*args, **kwargs):
        pytest.fail('A retired M6/M7 endpoint accessed storage')

    monkeypatch.setattr(routes, 'get_connection', forbidden)
    identity = uuid4()
    for token in ('member', 'admin'):
        http.cookies.set(routes.SESSION_COOKIE_NAME, token)
        for path in (
            f'm6-evidence/requests/{identity}', f'm6-evidence/analyses/{identity}',
            f'm6-assessments/requests/{identity}', f'm6-assessments/results/{identity}',
            f'm6-cycles/{identity}/calculations/latest', f'm7-plans/{identity}',
            f'm7-clarifications/{identity}', f'm7-cycles/{identity}/c46',
        ):
            assert http.get(f'/users/admin/{path}').status_code == 404
        for path in ('m6-evidence/requests', 'm6-assessments/requests', f'm6-cycles/{identity}/calculations'):
            assert http.post(f'/users/admin/{path}', json={}).status_code == 404


@pytest.mark.parametrize(('token', 'expected'), [(None, 401), ('member', 403)])
def test_m8_admin_reports_remain_authorized(client, token, expected):
    http, monkeypatch = client

    def forbidden(*args, **kwargs):
        pytest.fail('M8 storage accessed before authorization')

    monkeypatch.setattr(routes.m8_results, 'read_report', forbidden)
    if token:
        http.cookies.set(routes.SESSION_COOKIE_NAME, token)
    identity = uuid4()
    assert http.get(f'/users/admin/m8-reports/{identity}').status_code == expected
    assert http.get(f'/users/admin/m8-reports/{identity}/pdf').status_code == expected


def test_admin_cannot_start_m8_generation_outside_the_assessment_worker(client):
    http, monkeypatch = client
    http.cookies.set(routes.SESSION_COOKIE_NAME, 'admin')

    def forbidden(*args, **kwargs):
        pytest.fail('A retired M8 writer accessed storage')

    monkeypatch.setattr(routes, 'get_connection', forbidden)
    identity = str(uuid4())
    assert http.post(f'/users/admin/m8-cycles/{identity}/results', json={}).status_code == 404
    assert http.post('/users/admin/m8-reports', json={}).status_code == 404


def test_owner_regeneration_is_not_available(client):
    http,monkeypatch=client;http.cookies.set(routes.SESSION_COOKIE_NAME,'admin')
    cycle_id=str(uuid4());results_revision=str(uuid4());report_id=str(uuid4());calls=[]
    monkeypatch.setattr(routes,'_m8_owned_cycle',lambda request,cycle:False)
    monkeypatch.setattr(routes.m8_results,'read_latest_results',lambda *_args:{'revision_id':results_revision})
    monkeypatch.setattr(routes.m8_results,'read_latest_report',lambda *_args:{'c67':{'target_profile':None}})
    def create(*_args,**kwargs):
        calls.append(kwargs);return {'id':report_id,'revision_no':2,'c67':{'recommendations':[]}}
    monkeypatch.setattr(routes.m8_results,'create_report_detached',create)
    response=http.post(f'/users/assessment/m8/cycles/{cycle_id}/reports/regenerate',json={'idempotency_key':'regen-1'})
    assert response.status_code==404
    assert not calls
