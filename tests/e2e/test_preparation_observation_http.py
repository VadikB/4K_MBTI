"""Штатная диагностика Assessment доступна только суперадминистратору."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from Api import routes

pytestmark=pytest.mark.e2e


def test_platform_preparation_endpoints_use_exact_reference_and_reject_other_roles(monkeypatch):
    from contextlib import nullcontext
    from Api import org_access

    reference = 'P4K-1234567890ABCDEF12345678'
    accounts = {
        'platform': SimpleNamespace(id=1, email=routes.ADMIN_EMAIL),
        'org-admin': SimpleNamespace(id=2, email='synthetic-admin@example.invalid'),
        'participant': SimpleNamespace(id=3, email='synthetic-participant@example.invalid'),
        'revoked': SimpleNamespace(id=4, email='synthetic-revoked@example.invalid'),
    }
    reads = []
    monkeypatch.setattr(routes.web_session_service, 'get_user_by_token', accounts.get)
    monkeypatch.setattr(routes, 'get_connection', lambda: nullcontext(object()))
    monkeypatch.setattr(org_access, 'configured_superadmin_emails', lambda: {accounts['revoked'].email})
    monkeypatch.setattr(org_access, 'configured_access_suppressed', lambda *args, **kwargs: True)

    def find(_connection, code):
        reads.append(code)
        if code != reference:
            return None
        return {'reference': code, 'assignment_id': 41, 'organization_id': 10, 'kind': 'assessment_case',
                'stage_label': 'Допуск', 'assessment_id': None, 'situation_id': None, 'case_id': None,
                'route_length': None, 'position_number': None, 'current_position_number': None,
                'outcome_label': 'Требуется внимание', 'diagnosis': {'reason': 'Материалы не прошли проверку'}}

    def listed(_connection, *, before, organization_id, history):
        reads.append((before, organization_id, history))
        return {'items': [], 'next_before': None}

    monkeypatch.setattr(routes.support_preparation, 'read', find)
    monkeypatch.setattr(routes.support_preparation, 'list_failures', listed)
    app = FastAPI()
    app.include_router(routes.router)
    path = '/users/admin/support/preparation'
    with TestClient(app) as client:
        assert client.get(path).status_code == 401
        assert client.get(f'{path}/{reference}').status_code == 401
        for role in ('org-admin', 'participant', 'revoked'):
            client.cookies.set(routes.SESSION_COOKIE_NAME, role)
            assert client.get(path).status_code == 403
            assert client.get(f'{path}/{reference}').status_code == 403
        assert reads == []
        client.cookies.set(routes.SESSION_COOKIE_NAME, 'platform')
        listed_response = client.get(path, params={'before': 20, 'organization_id': 10})
        assert listed_response.status_code == 200
        assert listed_response.headers['Cache-Control'] == 'no-store'
        assert client.get(path, params={'history': 'true', 'organization_id': 10}).status_code == 200
        assert client.get(path, params={'before': 2**63}).status_code == 422
        assert client.get(f'{path}/wrong-format').status_code == 404
        absent = 'P4K-' + '0' * 24
        assert client.get(f'{path}/{absent}').status_code == 404
        for _ in range(2):
            response = client.get(f'{path}/{reference}')
            assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
            body = response.json()
            assert body['reference'] == reference and body['assignment_id'] == 41
            assert f'Номер: {reference}' in body['handoff_text']
            assert 'Назначение: #41' in body['handoff_text']
            assert '/?screen=admin-organizations&org=10' in body['handoff_text']
            assert body['environment'] == {'mode': routes.settings.app_origin_mode,
                'origin': routes.settings.public_app_origin, 'version': routes.get_app_version()}
        assert client.post(f'{path}/{reference}').status_code == 405
    assert reads == [(20, 10, False), (None, 10, True), absent, reference, reference]


def test_unknown_assessment_incident_is_projected_and_copied_without_protected_fields(monkeypatch):
    from contextlib import nullcontext
    from uuid import uuid4

    from Api.assessment import incidents, problems
    from Api.preparation_observation import reference

    at = datetime(2026, 12, 15, 15, tzinfo=timezone.utc)
    source_operation = str(uuid4())
    card_reference = reference('alarm', source_operation)
    protected = 'SYNTHETIC_PROTECTED_EVIDENCE'
    later_code = 'ASSESSMENT_PLAN_NOT_READY_OR_CHANGED'
    row = {'kind': 'assessment_case', 'operation_id': source_operation, 'updated_at': at, 'scope_json': {
        'assessment_id': str(uuid4()), 'organization_id': 10, 'assignment_id': 41, 'situation_id': None,
        'incident_version': 1, 'phase': 'clock', 'outcome': 'failed', 'position': None,
        'finding': {'premise': protected, 'evidence': {'error_code': protected, 'operation': protected}},
        'history': [
            {'outcome': 'failed', 'occurred_at': at.isoformat(), 'error_code': protected,
             'model_response': protected, 'diagnostic': {'http_status': protected, 'private': protected}},
            {'outcome': 'recovering', 'occurred_at': (at + timedelta(minutes=1)).isoformat()},
            {'outcome': 'failed', 'occurred_at': (at + timedelta(minutes=2)).isoformat(), 'error_code': later_code,
             'diagnostic': {'http_status': 409}},
        ],
    }}
    platform = SimpleNamespace(id=1, email=routes.ADMIN_EMAIL)
    monkeypatch.setattr(routes.web_session_service, 'get_user_by_token', lambda token: platform if token == 'platform' else None)
    monkeypatch.setattr(routes, 'get_connection', lambda: nullcontext(object()))
    monkeypatch.setattr(problems, 'read', lambda _connection, key: row if key == card_reference else None)
    monkeypatch.setattr(incidents, '_route_details', lambda _connection, _scope: {
        'route_length': 5, 'position': 1, 'status': 'active',
    })

    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        client.cookies.set(routes.SESSION_COOKIE_NAME, 'platform')
        response = client.get(f'/users/admin/support/preparation/{card_reference}')

    assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
    assert protected not in response.text
    body = response.json()
    assert body['position_number'] is None and body['current_position_number'] == 2 and body['route_length'] == 5
    diagnosis = body['diagnosis']
    assert diagnosis['error_code'] is None and diagnosis['http_status'] is None
    assert diagnosis['reason'] == 'Точную причину сбоя установить не удалось'
    original, recovering, later = body['history']
    assert original == {'outcome': 'failed', 'outcome_label': 'Требуется внимание',
                        'occurred_at': at.isoformat(), 'position_number': None, 'diagnosis': diagnosis}
    assert recovering['outcome'] == 'recovering' and 'diagnosis' not in recovering
    assert later['diagnosis']['error_code'] == later_code and later['diagnosis']['http_status'] == 409
    assert diagnosis['reason'] in body['handoff_text'] and card_reference in body['handoff_text']
