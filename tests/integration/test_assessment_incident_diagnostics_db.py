"""Синтетические отказы и диагностика через штатные HTTP-входы."""
from datetime import timedelta
import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from Api import routes, support_preparation
from Api.assessment import incidents, problems, routes as runtime_routes, runtime, storage as db, worker
from Api.preparation_observation import reference
from tests.integration.test_assessment_runtime_db import T, assigned, command, drain, fake, open_first, release_db

pytestmark = pytest.mark.integration

_DIALOGUE_CODE = 'AS_UNADDRESSED_RESPONSE'
_REVIEW_CODE = 'AS_SOURCE_POINTER_UNRESOLVED'
_PROTECTED = 'P4K_SYNTHETIC_PROTECTED_RESPONSE'


def _failure_provider(request, job):
    response = fake(request, job) if job['kind'] in {'prepare', 'review'} else {}
    if job['kind'] == 'review':
        candidate = json.loads(request[0]['content'])['candidate']
        if 'M06' not in candidate['items']:
            return response
        content = json.loads(response['content'])
        content['issues'] = [{
            'cause_key': 'synthetic-review', 'kind': 'technical_defect', 'requirement': 'Требование',
            'premise': _PROTECTED, 'consequence': 'Синтетическое последствие',
            'sources_checked': ['passport'],
            'evidence': [{'source': 'passport', 'pointer': '/Материалы/0/Условия подготовки', 'quote': _PROTECTED}],
        }]
    elif job['kind'] == 'dialogue':
        content = {'intent': 'continue', 'basis': [], 'events': [], 'respondents': ['unaddressed'], 'state': {}}
    else:
        return response
    return {'content': json.dumps(content), 'provider': {'http_status': 200, 'private': _PROTECTED},
            'sent': {'messages': request}}


def test_two_failure_cards_show_specific_causes_and_keep_diagnosis_in_superadmin_scope(assigned, monkeypatch):
    connect, identity, owner, platform = assigned
    monkeypatch.setattr(worker.dispatcher, 'notify', lambda: None)
    open_first(assigned)
    with connect() as connection:
        assert connection.execute("SELECT to_regclass('product_cycle_preparation_operations') AS name").fetchone()['name'] is None
        accepted = command(connection, identity, owner, 'synthetic-turn', {
            'kind': 'turn', 'text': 'Сохранённая синтетическая реплика', 'expected_revision': 0,
            'recipients': ['participant'],
        }, at=T)
        organization = db.assessment(connection, identity)['organization_id']
        other_organization = connection.execute("""INSERT INTO organizations (code, name)
            VALUES ('s01-foreign', 'Синтетическая другая организация') RETURNING id""").fetchone()['id']
        admin = connection.execute("INSERT INTO users (email) VALUES ('s01-admin@example.test') RETURNING id").fetchone()['id']
        connection.execute("""INSERT INTO organization_memberships (organization_id, user_id, role, admission_source)
            VALUES (%s, %s, 'admin', 'admin_add')""", (organization, admin))
    assert drain(connect, provider=_failure_provider) == 7

    monkeypatch.setattr(routes, 'get_connection', connect)
    users = {'platform': SimpleNamespace(id=platform, email=routes.ADMIN_EMAIL),
             'admin': SimpleNamespace(id=admin, email='s01-admin@example.test'),
             'owner': SimpleNamespace(id=owner, email='participant@example.test')}
    monkeypatch.setattr(routes.web_session_service, 'get_user_by_token', users.get)
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(runtime_routes.router)
    support_path = '/users/admin/support/preparation'
    organization_path = f'/users/admin/organizations/{organization}/assessment-problems'
    runtime_path = f'/users/assessment/{identity}/runtime'
    with TestClient(app) as client:
        client.cookies.set(routes.SESSION_COOKIE_NAME, 'platform')
        listed = client.get(support_path, params={'organization_id': organization})
        assert listed.status_code == 200 and _PROTECTED not in listed.text
        by_code = {item['diagnosis']['error_code']: item for item in listed.json()['items']}
        assert set(by_code) == {_DIALOGUE_CODE, _REVIEW_CODE}
        for code, position, case_id, work_scope in (
            (_DIALOGUE_CODE, 1, 'CASE.SPEC.01', 'current'),
            (_REVIEW_CODE, 2, 'CASE.SPEC.02', 'background'),
        ):
            item = by_code[code]
            assert (item['position'], item['position_number'], item['route_length']) == (position - 1, position, 9)
            assert item['case_id'] == case_id and item['current_position_number'] == 1
            diagnosis = item['diagnosis']
            assert diagnosis['work_scope'] == work_scope and diagnosis['work_id']
            assert diagnosis['attempts'] == {'number': 3, 'limit': 3}
            assert diagnosis['http_status'] == 200 and diagnosis['package']['version'] == '1.1.0'
            assert diagnosis['occurred_at'] == T.isoformat()
            response = client.get(f"{support_path}/{item['reference']}")
            assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
            assert _PROTECTED not in response.text and 'Сохранённая синтетическая реплика' not in response.text
            detail = response.json()
            assert detail['diagnosis'] == diagnosis and detail['history'][0]['diagnosis'] == diagnosis
            assert code in detail['handoff_text'] and item['reference'] in detail['handoff_text']
            action, = detail['operator_actions']
            assert action['path'] == f"/users/assessment/{identity}/work/{diagnosis['work_id']}/retry"
            assert action['target'] == {
                'problem_reference': item['reference'], 'work_id': diagnosis['work_id'],
                'situation_id': detail['situation_id'],
                'action_id': accepted['action_id'] if code == _DIALOGUE_CODE else None,
                'failure_version': 3,
            }

        assert 'сохранён' in by_code[_DIALOGUE_CODE]['diagnosis']['saved'].lower()
        assert 'персонаж' in by_code[_DIALOGUE_CODE]['diagnosis']['reason'].lower()
        assert 'допуск' in by_code[_REVIEW_CODE]['diagnosis']['consequence'].lower()
        assert 'отсутствующий' in by_code[_REVIEW_CODE]['diagnosis']['reason'].lower()
        assert client.get(support_path, params={'organization_id': other_organization}).json()['items'] == []

        for role in ('admin', 'owner'):
            client.cookies.set(routes.SESSION_COOKIE_NAME, role)
            assert client.get(support_path).status_code == 403
            assert client.get(f"{support_path}/{by_code[_DIALOGUE_CODE]['reference']}").status_code == 403
        participant = client.get(runtime_path)
        assert participant.status_code == 200
        assert participant.json()['pending_action']['state'] == 'failed'
        assert all('retry_saved_step' in item['allowed_actions'] for item in participant.json()['problems'])
        assert all(code not in participant.text for code in (_DIALOGUE_CODE, _REVIEW_CODE, _PROTECTED))

        client.cookies.set(routes.SESSION_COOKIE_NAME, 'admin')
        admin_response = client.get(organization_path)
        assert admin_response.status_code == 200
        assert all(item['allowed_actions'] == ['escalate_to_platform_support'] for item in admin_response.json()['items'])
        assert all(code not in admin_response.text for code in (_DIALOGUE_CODE, _REVIEW_CODE, _PROTECTED))
        assert client.get(f'/users/admin/organizations/{other_organization}/assessment-problems').status_code == 403

    with connect() as connection:
        assert connection.execute("SELECT to_regclass('product_cycle_preparation_operations') AS name").fetchone()['name'] is None


def _legacy_incident(connection, identity, *, ambiguous):
    row = db.assessment(connection, identity)
    situation = db.current(connection, row)
    work = db.enqueue(connection, row, kind='dialogue', key='synthetic-legacy-work', payload={},
                      situation_id=situation['situation_id'])
    failed_at = T + timedelta(minutes=1)
    retry_at = failed_at + timedelta(minutes=1)
    synthetic_exception = 'AS_PRIVATE_' + _PROTECTED
    recorded = [(failed_at - timedelta(seconds=2), _DIALOGUE_CODE),
                (failed_at - timedelta(seconds=1), _DIALOGUE_CODE),
                (failed_at + timedelta(milliseconds=10), _DIALOGUE_CODE),
                (retry_at + timedelta(seconds=2), synthetic_exception)]
    if ambiguous:
        recorded.append((failed_at + timedelta(seconds=1), 'AS_REVIEW_SCHEMA_INVALID'))
    for when, code in recorded:
        connection.execute("""INSERT INTO assessment_llm_attempts
            (id, work_id, attempt_token, messages_json, response_json, error_code, disposition, created_at)
            VALUES (%s, %s, %s, %s::jsonb, %s::jsonb, %s, 'rejected', %s)""",
            (uuid4(), work['id'], uuid4(), db.dump([_PROTECTED]), db.dump({'content': _PROTECTED}), code, when))
    generic_code = 'ASSESSMENT_DIALOGUE_FAILED'
    scope = {field: row[field] for field in ('assessment_id', 'assignment_id', 'organization_id', 'plan_checksum')}
    scope.update({field: situation[field] for field in ('situation_id', 'case_id', 'case_version', 'position')})
    scope.update(phase='dialogue', incident_version=1, outcome='failed', source_checksum=row['plan_checksum'],
                 finding={'premise': _PROTECTED, 'evidence': {'operation': str(work['id']), 'error_code': generic_code}},
                 history=[{'outcome': 'failed', 'occurred_at': failed_at, 'error_code': generic_code},
                          {'outcome': 'recovering', 'occurred_at': retry_at, 'error_code': generic_code},
                          {'outcome': 'failed', 'occurred_at': retry_at + timedelta(seconds=1),
                           'error_code': generic_code, 'private': _PROTECTED}])
    operation = str(uuid4())
    connection.execute("""INSERT INTO preparation_observations
        (source, operation_id, attempt_token, kind, stage, scope_json, status)
        VALUES ('alarm', %s, 'alarm', 'assessment_case', 'dialogue', %s::jsonb, 'alarm')""",
        (operation, db.dump(scope)))
    return operation, db.encoded(scope)


@pytest.mark.parametrize('ambiguous', [False, True])
def test_legacy_reconstruction_is_event_bound_and_never_uses_a_later_attempt(assigned, ambiguous):
    connect, identity, _, _ = assigned
    open_first(assigned)
    with connect() as connection:
        operation, original = _legacy_incident(connection, identity, ambiguous=ambiguous)
        detail = support_preparation.read(connection, reference('alarm', operation))
        first, retry, latest = detail['history']
        assert retry['outcome'] == 'recovering'
        assert 'diagnosis' not in retry
        assert latest['diagnosis']['error_code'] is None
        assert 'установить не удалось' in latest['diagnosis']['reason']
        assert first['diagnosis']['error_code'] == (None if ambiguous else _DIALOGUE_CODE)
        assert first['diagnosis']['attempts'] == (None if ambiguous else {'number': 3, 'limit': 3})
        assert _PROTECTED not in json.dumps(detail)
        stored = connection.execute("""SELECT scope_json FROM preparation_observations
            WHERE source='alarm' AND operation_id=%s""", (operation,)).fetchone()['scope_json']
        assert stored == original


def test_unknown_position_does_not_inherit_the_current_situation_number(assigned):
    connect, identity, _, _ = assigned
    open_first(assigned)
    with connect() as connection:
        scope = incidents.assessment_scope(connection, identity)
        incidents.transition(connection, scope, 'clock', 'synthetic-missing-position', 'failed', code=_PROTECTED, at=T)
        problems.reconcile(connection)
        issue, = support_preparation.list_failures(connection, organization_id=scope['organization_id'])['items']
        detail = support_preparation.read(connection, issue['reference'])
        assert detail['position'] is None and detail['position_number'] is None
        assert detail['current_position_number'] == 1 and detail['route_length'] == 9
        assert detail['diagnosis']['error_code'] is None and detail['diagnosis']['work_scope'] == 'unknown'
        assert detail['diagnosis']['http_status'] is None and _PROTECTED not in json.dumps(detail)


@pytest.mark.parametrize("historical_limit", [True, False], ids=["historical-limit", "temporary"])
def test_m8_report_worker_retry_and_superadmin_diagnostics(assigned, monkeypatch, historical_limit):
    from datetime import UTC, datetime
    from pathlib import Path

    from Api import m8_descriptive_report, m8_report_package
    from Api.assessment import report, results

    connect, identity, owner, platform = assigned
    revision = str(uuid4())
    frozen = {"id": str(uuid4()), "revision_id": revision, "assessment_id": str(identity), "results": {}}
    source_set = Path.cwd() / "docs/methodology/source-sets/2026-10-01"
    monkeypatch.setattr(results, "read", lambda c, revision_id: frozen)
    monkeypatch.setattr(results, "report_packages", lambda c, identity, result: (
        result, m8_report_package.PACKAGE, m8_descriptive_report.PACKAGE, source_set))
    monkeypatch.setattr(results, "resolve_basis", lambda c, result: {})
    monkeypatch.setattr(results, "report_wire_package", lambda result, path: None)
    generation_attempts = []
    error_code = "M8_DESCRIPTION_INPUT_TOO_LARGE"
    size = {"stage": "semantic_validation", "actual_bytes": 160_001, "limit_bytes": 160_000}

    def describe(*args, **kwargs):
        generation_attempts.append(True)
        return {"status": "failed", "failure_code": "LlmGatewayError", "summary": [], "claims": []}

    monkeypatch.setattr(m8_descriptive_report, "generate", describe)
    with connect() as connection:
        row = db.assessment(connection, identity)
        organization = row["organization_id"]
        work = db.enqueue(connection, row, kind="report", key=f"synthetic-report:{revision}",
                          payload={"results_revision_id": revision})
    states = ("failed",) if historical_limit else ("queued", "queued", "failed")
    for number, expected in enumerate(states, 1):
        with connect() as connection:
            claimed = worker.claim(connection, work["id"], at=datetime.now(UTC))
        assert claimed is not None
        if historical_limit:
            with connect() as connection:
                connection.execute("UPDATE assessment_work SET state='failed',error_code=%s,lease_until=NULL WHERE id=%s",
                                   (error_code, work["id"]))
                incidents.work_state(connection, claimed, "failed", code=error_code, request_size=size)
        else:
            report.process(connect, claimed)
        with connect() as connection:
            row = connection.execute("SELECT state, attempt, error_code FROM assessment_work WHERE id=%s",
                                     (work["id"],)).fetchone()
            expected_error = error_code if historical_limit else "M8_REPORT_CONTENT_NOT_PUBLISHABLE"
            assert row == {"state": expected, "attempt": number, "error_code": expected_error}
    with connect() as connection:
        assert worker.claim(connection, work["id"], at=datetime.now(UTC)) is None
        assert connection.execute("SELECT count(*) AS n FROM m8_reports").fetchone()["n"] == 0
        incidents.deliver(connection)
    assert len(generation_attempts) == (0 if historical_limit else len(states))

    monkeypatch.setattr(routes, "get_connection", connect)
    users = {"platform": SimpleNamespace(id=platform, email=routes.ADMIN_EMAIL),
             "owner": SimpleNamespace(id=owner, email="participant@example.test")}
    monkeypatch.setattr(routes.web_session_service, "get_user_by_token", users.get)
    app = FastAPI()
    app.include_router(routes.router)
    support = "/users/admin/support/preparation"
    with TestClient(app) as client:
        client.cookies.set(routes.SESSION_COOKIE_NAME, "platform")
        listing = client.get(support, params={"organization_id": organization})
        assert listing.status_code == 200
        item, = listing.json()["items"]
        detail = client.get(f"{support}/{item['reference']}")
        assert detail.status_code == 200 and _PROTECTED not in detail.text
        display = detail.json()
        diagnosis = display["diagnosis"]
        if historical_limit:
            assert diagnosis["error_code"] == error_code
            assert diagnosis["request_size"] == size
            assert "рецензирование" in diagnosis["reason"]
            assert "160001" in diagnosis["reason"] and "160000" in diagnosis["reason"]
            assert display["history"][0]["diagnosis"]["request_size"] == size
        else:
            assert "request_size" not in diagnosis
        client.cookies.set(routes.SESSION_COOKIE_NAME, "owner")
        assert client.get(f"{support}/{item['reference']}").status_code == 403
