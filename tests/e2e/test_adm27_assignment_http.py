from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import routes


pytestmark = pytest.mark.e2e


class Result:
    def __init__(self, one=None, many=None):
        self.one = one
        self.many = many or []

    def fetchone(self):
        return self.one

    def fetchall(self):
        return self.many


class Connection:
    def __init__(self, members=(18, 19)):
        self.members = set(members)
        self.rows = []
        self.next_id = 1
        self.operations = {}
        self.results = {}
        self.bound_assignment_ids = []

    def execute(self, sql, params=()):
        if "to_regclass(current_schema()||'.retired_assessment_operations')" in sql:
            return Result(one={'relation': None})
        if 'INSERT INTO organization_assessment_assignment_operation_results' in sql:
            import json
            self.results[tuple(params[:3])] = {'request_json':json.loads(params[3]),
                'result_json':json.loads(params[4]), 'request_fingerprint':params[5]}
            return Result()
        if 'SELECT request_json,result_json' in sql:
            return Result(one=self.results.get(tuple(params)))
        if "to_regclass(current_schema()||'.organization_assessment_assignment_operation_results')" in sql:
            return Result(one={'relation':'organization_assessment_assignment_operation_results'})
        if 'INSERT INTO organization_assessment_assignment_operations' in sql:
            key = tuple(params[:3])
            if key in self.operations:
                return Result()
            self.operations[key] = params[3]
            return Result(one={'operation_id': params[2]})
        if 'SELECT request_fingerprint FROM organization_assessment_assignment_operations' in sql:
            fingerprint = self.operations.get(tuple(params))
            return Result(one={'request_fingerprint': fingerprint} if fingerprint else None)
        if 'SELECT recipient_user_id,id FROM organization_assessment_assignments' in sql:
            organization_id, actor_id, operation_id, fingerprints, assignment_ref, recipients = params
            return Result(many=[{'recipient_user_id': row['user_id'], 'id': row['id']} for row in self.rows
                                if row['organization_id'] == organization_id
                                and row['assignment_ref'] == assignment_ref and row['user_id'] in recipients
                                and row['actor_id'] == actor_id and row['operation_id'] == operation_id
                                and row['fingerprint'] in fingerprints])
        if "SELECT DISTINCT request_fingerprint" in sql:
            return Result(many=[{"request_fingerprint": row["fingerprint"]} for row in self.rows
                                if row["organization_id"] == params[0]
                                and row["actor_id"] == params[1] and row["operation_id"] == params[2]])
        if "FROM organization_memberships om" in sql:
            return Result(one={"user_id": params[1]} if params[1] in self.members else None)
        if "INSERT INTO organization_assessment_assignments" in sql:
            organization_id, user_id, assignment_ref, actor_id, revision_id, operation_id, fingerprint = params
            existing = next((row for row in self.rows if row["organization_id"] == organization_id
                             and row["user_id"] == user_id and row["assignment_ref"] == assignment_ref), None)
            if existing:
                return Result(one=None)
            row = {"id": self.next_id, "organization_id": organization_id, "user_id": user_id,
                   "assignment_ref": assignment_ref, "actor_id": actor_id, "revision_id": revision_id,
                   "operation_id": operation_id, "fingerprint": fingerprint}
            self.next_id += 1
            self.rows.append(row)
            return Result(one={"id": row["id"]})
        if "SELECT id FROM organization_assessment_assignments" in sql:
            row = next((row for row in self.rows if row["organization_id"] == params[0]
                        and row["user_id"] == params[1] and row["assignment_ref"] == params[2]), None)
            return Result(one={"id": row["id"]} if row else None)
        return Result()

    def commit(self):
        return None


@pytest.fixture
def client(monkeypatch):
    connection = Connection()

    @contextmanager
    def get_connection():
        yield connection

    monkeypatch.setattr(routes, "get_connection", get_connection)
    monkeypatch.setattr(routes, "_require_organization_admin", lambda *_args: None)
    monkeypatch.setattr(routes.web_session_service, "get_user_by_token", lambda _token: SimpleNamespace(id=18))
    monkeypatch.setattr(routes.questionnaire_sources, "assignment_readiness", lambda *_args, **_kwargs: {
        "status": "ready", "questionnaire_revision_id": 71,
    })
    monkeypatch.setattr(routes.assessment_programs, "resolve", lambda *_args, **_kwargs: {
        "program_definition_id": 3, "assessment_configuration_id": 81, "role_profile_version_id": 91,
    })
    def bind(_connection, **kwargs):
        connection.bound_assignment_ids.append(kwargs["assignment_id"])
        return {"id": 1}

    monkeypatch.setattr(routes.assessment_assignment_sources, "bind", bind)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as http:
        yield http, connection


def test_org_admin_assigns_self_and_colleague_idempotently(client):
    http, connection = client
    payload = {"user_ids": [18, 19], "assignment_ref": "assessment-a", "operation_id": "adm27-operation-a"}
    first = http.post("/users/admin/organizations/3/assessment-assignments", json=payload)
    second = http.post("/users/admin/organizations/3/assessment-assignments", json=payload)
    assert first.status_code == 200
    assert [item["status"] for item in first.json()["items"]] == ["assigned", "assigned"]
    assert second.json() == first.json()
    assert {(row["user_id"], row["assignment_ref"]) for row in connection.rows} == {(18, "assessment-a"), (19, "assessment-a")}
    assert connection.bound_assignment_ids == [1, 2]


def test_assignment_rejects_operation_payload_substitution(client):
    http, _connection = client
    operation = "adm27-operation-conflict"
    assert http.post("/users/admin/organizations/3/assessment-assignments", json={
        "user_ids": [18], "assignment_ref": "assessment-a", "operation_id": operation,
    }).status_code == 200
    response = http.post("/users/admin/organizations/3/assessment-assignments", json={
        "user_ids": [19], "assignment_ref": "assessment-a", "operation_id": operation,
    })
    assert response.status_code == 409


def test_assignment_exact_operation_readback_rejects_stale_state(client):
    http, connection = client
    connection.rows.append({"id": 91, "organization_id": 3, "user_id": 18,
                            "assignment_ref": "assessment-a", "actor_id": 18,
                            "operation_id": "older-operation", "fingerprint": "older"})
    response = http.get(
        "/users/admin/organizations/3/assessment-assignments/operations/missing-operation",
        params={"assignment_ref": "assessment-a", "user_ids": "18"},
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "ASSIGNMENT_OPERATION_NOT_FOUND"


def test_assignment_exact_operation_readback_confirms_committed_scope(client):
    http, _connection = client
    payload = {"user_ids": [18, 19], "assignment_ref": "assessment-a",
               "operation_id": "adm1c-readback-operation"}
    assert http.post("/users/admin/organizations/3/assessment-assignments", json=payload).status_code == 200
    response = http.get(
        "/users/admin/organizations/3/assessment-assignments/operations/adm1c-readback-operation",
        params={"assignment_ref": "assessment-a", "user_ids": "19,18"},
    )
    assert response.status_code == 200
    assert [(item["user_id"], item["status"]) for item in response.json()["items"]] == [
        (18, "assigned"), (19, "assigned")]


def test_assignment_reports_foreign_recipient_without_side_effect(client):
    http, connection = client
    response = http.post("/users/admin/organizations/3/assessment-assignments", json={
        "user_ids": [999], "assignment_ref": "assessment-a", "operation_id": "adm27-foreign-user",
    })
    assert response.status_code == 200
    assert response.json()["items"][0]["status"] == "not_assigned"
    assert connection.rows == []


def test_assignment_receipt_matches_explicit_configuration_selector(client):
    http, connection = client
    base = '/users/admin/organizations/3/assessment-assignments'
    command = {'user_ids':[18], 'assignment_ref':'assessment-a', 'operation_id':'exact-source-selector',
               'assessment_configuration_id':81, 'role_profile_version_id':91}
    first = http.post(base, json=command)
    assert first.status_code == 200, first.text
    params = {'user_ids':'18', 'assignment_ref':'assessment-a', 'role_profile_version_id':91,
              'assessment_configuration_id':81}
    read = http.get(base+'/operations/'+command['operation_id'], params=params)
    assert read.status_code == 200
    assert read.json() == first.json()
    assert http.post(base, json={**command,'assessment_configuration_id':82}).status_code == 409
    assert http.get(base+'/operations/'+command['operation_id'], params={**params,'assessment_configuration_id':82}).status_code == 409
    assert len(connection.rows) == 1


def test_org_admin_cancels_exact_assignment_generation(client, monkeypatch):
    http, _connection = client
    observed = {}

    def cancel(_connection, **kwargs):
        observed.update(kwargs)
        return {"assignment_id": kwargs["assignment_id"], "organization_id": kwargs["organization_id"],
                "recipient_user_id": 19, "assignment_ref": "assessment-a", "status": "revoked",
                "operation_id": kwargs["operation_id"], "cancelled_at": "2026-10-31T08:00:00"}

    monkeypatch.setattr("Api.assessment_assignment_cancellation.cancel", cancel)
    response = http.post("/users/admin/organizations/3/assessment-assignments/41/cancel", json={
        "operation_id": "adm31-cancel-operation",
    })
    assert response.status_code == 200
    assert response.json()["status"] == "revoked"
    assert observed == {"organization_id": 3, "assignment_id": 41,
                        "actor_user_id": 18, "operation_id": "adm31-cancel-operation"}


def test_assignment_cancel_rechecks_current_scope_before_replay(client, monkeypatch):
    http, _connection = client
    monkeypatch.setattr(routes, "_require_organization_admin", lambda *_args: (_ for _ in ()).throw(
        routes.HTTPException(status_code=403, detail="Недостаточно прав.")))
    monkeypatch.setattr("Api.assessment_assignment_cancellation.cancel", lambda *_args, **_kwargs: pytest.fail(
        "cancellation must not run after scope revocation"))
    response = http.post("/users/admin/organizations/3/assessment-assignments/41/cancel", json={
        "operation_id": "adm31-revoked-scope",
    })
    assert response.status_code == 403


def test_assignment_cancel_exposes_machine_state_conflict(client, monkeypatch):
    http, _connection = client

    def reject(*_args, **_kwargs):
        from Api.assessment_assignment_cancellation import CancellationError
        raise CancellationError("ASSIGNMENT_ALREADY_STARTED")

    monkeypatch.setattr("Api.assessment_assignment_cancellation.cancel", reject)
    response = http.post("/users/admin/organizations/3/assessment-assignments/41/cancel", json={
        "operation_id": "adm31-started-conflict",
    })
    assert response.status_code == 409
    assert response.json()["detail"] == "ASSIGNMENT_ALREADY_STARTED"


def test_assignment_rejects_attempt_to_override_pilot_sources(client):
    http, connection = client
    response = http.post("/users/admin/organizations/3/assessment-assignments", json={
        "user_ids": [18], "assignment_ref": "assessment-a", "operation_id": "adm29-source-override",
        "assessment_configuration_id": 82, "role_profile_version_id": 92,
    })
    assert response.status_code == 409
    assert response.json()["detail"] == "PROGRAM_SOURCE_SELECTION_STALE"
    assert connection.rows == []


def test_connected_program_without_selected_role_returns_exact_action_code(client, monkeypatch):
    http, connection = client

    def require_role(*_args, **_kwargs):
        raise ValueError("PROGRAM_ROLE_SELECTION_REQUIRED")

    monkeypatch.setattr(routes.assessment_programs, "resolve", require_role)
    response = http.post("/users/admin/organizations/3/assessment-assignments", json={
        "user_ids": [18], "assignment_ref": "assessment-a", "operation_id": "adm42-role-required",
    })

    assert response.status_code == 409
    assert response.json()["detail"] == "PROGRAM_ROLE_SELECTION_REQUIRED"
    assert connection.rows == []


@pytest.mark.parametrize("error_code", [
    "PROGRAM_ASSIGNMENT_REF_MISMATCH",
    "PROGRAM_NOT_CONNECTED",
    "PROGRAM_NOT_AVAILABLE_FOR_NEW_ASSIGNMENTS",
    "PROGRAM_ROLE_NOT_AVAILABLE",
    "PROGRAM_CONFIGURATION_NOT_AVAILABLE",
    "PROGRAM_CATALOG_NOT_AVAILABLE",
    "PROGRAM_CATALOG_VERSION_MISMATCH",
    "PROGRAM_CATALOG_SCOPE_MISMATCH",
])
def test_assignment_preserves_public_program_blocker(client, monkeypatch, error_code):
    http, connection = client

    def reject(*_args, **_kwargs):
        raise ValueError(error_code)

    monkeypatch.setattr(routes.assessment_programs, "resolve", reject)
    response = http.post("/users/admin/organizations/3/assessment-assignments", json={
        "user_ids": [18], "assignment_ref": "assessment-a",
        "operation_id": "pilot31-public-blocker-" + error_code.lower(),
    })

    assert response.status_code == 409
    assert response.json()["detail"] == error_code
    assert connection.rows == []


def test_assignment_requires_confirmed_questionnaire_with_stable_code(client, monkeypatch):
    http, connection = client
    monkeypatch.setattr(routes.questionnaire_sources, "assignment_readiness", lambda *_args, **_kwargs: {
        "status": "draft", "reason": "confirmed_questionnaire", "missing": ["confirmation"],
    })

    response = http.post("/users/admin/organizations/3/assessment-assignments", json={
        "user_ids": [18], "assignment_ref": "assessment-a",
        "operation_id": "pilot31-questionnaire-not-confirmed",
    })

    assert response.status_code == 409
    assert response.json()["detail"] == "ASSIGNMENT_QUESTIONNAIRE_NOT_CONFIRMED"
    assert connection.rows == []
