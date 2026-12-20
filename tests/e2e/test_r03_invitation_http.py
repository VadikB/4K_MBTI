from __future__ import annotations

import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from types import SimpleNamespace
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from Api import routes
from Api.org_access import AdminScope


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class _Result:
    def __init__(self, one=None, many=None):
        self.one = one
        self.many = many or []

    def fetchone(self):
        return self.one

    def fetchall(self):
        return self.many


class _InvitationConnection:
    def __init__(self):
        self.rows: list[dict] = []
        self.program_connection = None

    def execute(self, query, params=()):
        if "FROM organization_assessment_program_connections c" in query:
            return _Result(one=self.program_connection)
        if '/* invitation-command */' in query:
            return _Result(many=[row for row in self.rows if row['organization_id'] == params[0] and row['request_id'] == params[1]])
        if "JOIN user_platform_roles assignment" in query:
            return _Result(one=None)
        if "FROM organization_memberships om" in query:
            return _Result(one={"id": 18})
        if "INSERT INTO organization_invitations" in query:
            request_id = params[5]
            duplicate = next(
                (
                    row
                    for row in self.rows
                    if row["organization_id"] == params[0]
                    and row["recipient_email"] == params[4]
                    and row["request_id"] == request_id
                    and request_id is not None
                ),
                None,
            )
            if duplicate is not None:
                return _Result(one=None)
            row = {
                "id": len(self.rows) + 1,
                "organization_id": params[0],
                "token_hash": params[1],
                "expires_at": params[2],
                "recipient_email": params[4],
                "request_id": request_id,
                "created_by_user_id": params[3],
                "assignment_ref": params[6],
                "delivery_status": "queued",
                "delivery_error": params[7],
                "used_at": None,
                "revoked_at": None,
                "name": "Organization A",
                "invitation_intro": "Welcome",
                "is_active": True,
                "purpose": "personal_registration",
            }
            self.rows.append(row)
            return _Result(one=row)
        if "AND request_id = %s" in query:
            organization_id, email, request_id = params
            row = next(
                row
                for row in self.rows
                if row["organization_id"] == organization_id
                and row["recipient_email"] == email
                and row["request_id"] == request_id
            )
            return _Result(one=row)
        if "created_by_user_id=%s" in query and "FROM organization_invitations" in query:
            organization_id, actor_id, request_id, assignment_ref = params
            return _Result(many=[row for row in reversed(self.rows)
                if row["organization_id"] == organization_id and actor_id == 18
                and row["request_id"] == request_id and row["assignment_ref"] == assignment_ref])
        if "WHERE id = %s FOR UPDATE" in query:
            return _Result(one=next(row for row in self.rows if row["id"] == params[0]))
        if "SET delivery_status = 'accepted'" in query:
            row = next(row for row in self.rows if row["id"] == params[-1])
            row["delivery_error"] = params[0]
            if row["used_at"] is not None or row["revoked_at"] is not None or row["expires_at"] <= _utcnow():
                return _Result(one=None)
            row["delivery_status"] = "accepted"
            return _Result(one=row)
        if "SET delivery_status = 'sending'" in query:
            row = next(row for row in self.rows if row["id"] == params[0])
            row["delivery_status"] = "sending"
            return _Result(one=row)
        if "SET delivery_error = %s" in query:
            row = next(row for row in self.rows if row['id'] == params[1])
            row['delivery_error'] = params[0]
            return _Result(one=row)
        if "SET delivery_status = 'error'" in query:
            row = next(row for row in self.rows if row["id"] == params[1])
            if row["delivery_status"] in {"queued", "sending"} and row["used_at"] is None and row["revoked_at"] is None:
                row["delivery_status"] = "error"
                row["delivery_error"] = params[0]
            return _Result(one=row)
        if "FROM organization_invitations" in query:
            invitation_id = params[0]
            return _Result(one=next(row for row in self.rows if row["id"] == invitation_id))
        return _Result(one={"id": 18})

    def commit(self):
        return None

    def rollback(self):
        return None


def _client(monkeypatch, connection, sent):
    @contextmanager
    def get_connection():
        yield connection

    monkeypatch.setattr(routes, "get_connection", get_connection)
    monkeypatch.setattr(
        routes.web_session_service,
        "get_user_by_token",
        lambda _token: SimpleNamespace(id=18, email="admin@example.test"),
    )
    monkeypatch.setattr(
        routes,
        "get_admin_scope",
        lambda _connection, _user: AdminScope(organization_ids=(3,)),
    )
    monkeypatch.setattr(routes.settings, "auth_magic_link_dev_mode", False)
    monkeypatch.setattr(routes.settings, "email_provider", "postmark")
    monkeypatch.setattr(routes.settings, "auth_invitation_token_secret", "r03-test-secret-that-is-at-least-32-characters")
    monkeypatch.setattr(routes, "send_auth_action_email", lambda **payload: sent.append(payload))
    monkeypatch.setattr(
        routes.questionnaire_sources, "assignment_readiness",
        lambda *_args, **_kwargs: {"status": "ready"},
    )
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def _operation_token_hash(operation: str, email: str = "person@example.test") -> str:
    secret = "r03-test-secret-that-is-at-least-32-characters"
    material = f"3:competencies_4k:{email}:{operation}".encode("utf-8")
    raw_token = base64.urlsafe_b64encode(
        hmac.new(secret.encode("utf-8"), material, hashlib.sha256).digest()
    ).decode("ascii").rstrip("=")
    return routes.hash_invitation_token(raw_token)


def test_personal_invitation_repeated_operation_has_one_effect(monkeypatch) -> None:
    connection = _InvitationConnection()
    sent = []
    client = _client(monkeypatch, connection, sent)
    headers = {"Idempotency-Key": "r03-same-operation"}
    payload = {"emails": [" Person@Example.Test "], "operation_id": "r03-same-operation"}

    first = client.post("/users/admin/organizations/3/personal-invitations", json=payload, headers=headers)
    second = client.post("/users/admin/organizations/3/personal-invitations", json=payload, headers=headers)

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["items"][0]["invitation_id"] == second.json()["items"][0]["invitation_id"]
    assert len(connection.rows) == 1
    assert len(sent) == 1
    expires_at = datetime.fromisoformat(first.json()["items"][0]["expires_at"])
    assert expires_at.tzinfo == timezone.utc
    assert timedelta(hours=71, minutes=59) < expires_at - datetime.now(timezone.utc) <= timedelta(hours=72)


def test_invitation_readback_separates_delivery_link_and_registration(monkeypatch) -> None:
    connection = _InvitationConnection()
    sent = []
    client = _client(monkeypatch, connection, sent)
    operation = "readback-lifecycle-operation"
    created = client.post("/users/admin/organizations/3/personal-invitations",
        json={"emails": ["person@example.test"], "operation_id": operation})
    assert created.status_code == 200
    path = f"/users/admin/organizations/3/personal-invitations/operations/{operation}?assignment_ref=competencies_4k"
    active = client.get(path)
    assert active.status_code == 200
    assert active.json()["items"][0]["delivery_status"] == "accepted"
    assert active.json()["items"][0]["link_status"] == "active"
    assert active.json()["items"][0]["expires_at"].endswith("Z")
    connection.rows[0]["used_at"] = _utcnow()
    used = client.get(path).json()["items"][0]
    assert (used["status"], used["delivery_status"], used["link_status"]) == (
        "already_registered", "accepted", "used")
    connection.rows[0]["used_at"] = None
    connection.rows[0]["revoked_at"] = _utcnow()
    revoked = client.get(path).json()["items"][0]
    assert (revoked["status"], revoked["delivery_status"], revoked["link_status"]) == (
        "accepted", "accepted", "revoked")
    connection.rows[0]["revoked_at"] = None
    connection.rows[0]["expires_at"] = _utcnow() - timedelta(seconds=1)
    expired = client.get(path).json()["items"][0]
    assert (expired["status"], expired["delivery_status"], expired["link_status"]) == (
        "accepted", "accepted", "expired")
    assert client.get(path.replace("competencies_4k", "foreign-ref")).status_code == 404
    assert client.get(path.replace("organizations/3", "organizations/4")).status_code in {403, 404}
    missing = client.get(path + "&email=person@example.test&email=missing@example.test").json()["items"]
    assert [(item["email"], item["status"]) for item in missing] == [
        ("person@example.test", "accepted"), ("missing@example.test", "uncertain")]


def test_replayed_invitation_cannot_claim_another_actor_operation(monkeypatch) -> None:
    connection = _InvitationConnection()
    sent = []
    client = _client(monkeypatch, connection, sent)
    payload = {"emails": ["person@example.test"], "operation_id": "owner-bound-operation"}
    assert client.post("/users/admin/organizations/3/personal-invitations", json=payload).json()["items"][0]["status"] == "accepted"
    monkeypatch.setattr(routes.web_session_service, "get_user_by_token",
        lambda _token: SimpleNamespace(id=19, email="other-admin@example.test"))
    replay = client.post("/users/admin/organizations/3/personal-invitations", json=payload)
    assert replay.status_code == 200
    assert replay.json()["items"][0]["status"] == "error"
    assert len(sent) == 1
    assert len(connection.rows) == 1


def test_personal_invitation_retry_rechecks_newly_protected_email(monkeypatch) -> None:
    connection = _InvitationConnection()
    sent = []
    client = _client(monkeypatch, connection, sent)
    payload = {"emails": ["person@example.test"], "operation_id": "f01-delayed-repeat"}
    first = client.post("/users/admin/organizations/3/personal-invitations", json=payload)
    assert first.json()["items"][0]["status"] == "accepted"
    monkeypatch.setattr(routes.settings, "superadmin_emails_raw", "person@example.test")

    repeated = client.post("/users/admin/organizations/3/personal-invitations", json=payload)
    assert repeated.status_code == 200
    assert repeated.json()["items"][0]["status"] == "error"
    assert "супер" not in repeated.text.lower()
    assert len(connection.rows) == 1
    assert len(sent) == 1


def test_personal_delivery_and_explicit_resend_ignore_attacker_host(monkeypatch) -> None:
    connection = _InvitationConnection()
    sent = []
    client = _client(monkeypatch, connection, sent)
    monkeypatch.setattr(routes.settings, "app_origin_mode", "public")
    for index, origin in enumerate(("https://test.example.com", "https://next.example.com")):
        monkeypatch.setattr(routes.settings, "app_base_url", origin)
        response = client.post(
            "/users/admin/organizations/3/personal-invitations",
            json={"emails": ["person@example.test"], "operation_id": f"origin-send-{index}"},
            headers={"Host": "attacker.example", "X-Forwarded-Host": "attacker.example",
                     "X-Forwarded-Proto": "http"},
        )
        assert response.status_code == 200
        assert response.json()["items"][0]["status"] == "accepted"
        assert sent[-1]["action_url"].startswith(origin + "/?invite=")
        assert urlsplit(sent[-1]["action_url"]).hostname != "attacker.example"
        assert sent[-1]["purpose"] == "organization_invitation"
    assert len(sent) == 2
    assert len(connection.rows) == 2


def test_personal_invitation_without_provider_is_not_accepted(monkeypatch) -> None:
    connection = _InvitationConnection()
    sent = []
    client = _client(monkeypatch, connection, sent)
    monkeypatch.setattr(routes.settings, "email_provider", "")

    response = client.post(
        "/users/admin/organizations/3/personal-invitations",
        json={"emails": ["person@example.test"], "operation_id": "r03-no-provider"},
    )

    assert response.status_code == 200
    assert response.json()["items"][0]["status"] == "error"
    assert "не настроен" in response.json()["items"][0]["error"]
    assert sent == []
    assert connection.rows == []


def test_personal_invitation_is_blocked_without_confirmed_assessment_context(monkeypatch) -> None:
    connection = _InvitationConnection()
    sent = []
    client = _client(monkeypatch, connection, sent)
    monkeypatch.setattr(
        routes.questionnaire_sources, "assignment_readiness",
        lambda *_args, **_kwargs: {"status": "draft", "missing": ["confirmation"]},
    )

    response = client.post(
        "/users/admin/organizations/3/personal-invitations",
        json={"emails": ["person@example.test"], "assignment_ref": "assessment-a",
              "operation_id": "adm01-missing-context"},
    )

    assert response.status_code == 200
    assert response.json()["items"][0]["status"] == "error"
    assert "заполните и подтвердите" in response.json()["items"][0]["error"]
    assert connection.rows == []
    assert sent == []


def test_consumed_personal_invitation_keeps_public_organization_context(monkeypatch) -> None:
    connection = _InvitationConnection()
    connection.rows.append(
        {
            "id": 7,
            "organization_id": 3,
            "expires_at": _utcnow() + timedelta(hours=70),
            "recipient_email": "person@example.test",
            "request_id": "r03-consumed",
            "delivery_status": "accepted",
            "used_at": _utcnow(),
            "revoked_at": None,
            "name": "Organization A",
            "invitation_intro": "Welcome",
            "is_active": True,
            "purpose": "personal_registration",
        }
    )

    @contextmanager
    def get_connection():
        yield connection

    monkeypatch.setattr(routes, "get_connection", get_connection)

    result = routes._public_invitation_by_id(7)

    assert result is not None
    assert result.organization_id == 3
    assert result.recipient_email == "person@example.test"


def test_personal_invitation_retry_does_not_duplicate_uncertain_delivery(monkeypatch) -> None:
    connection = _InvitationConnection()
    sent = []
    client = _client(monkeypatch, connection, sent)
    operation = "r03-interrupted-operation"
    monkeypatch.setattr(routes, "send_auth_action_email", lambda **_payload: (_ for _ in ()).throw(RuntimeError("controlled stop")))

    with pytest.raises(RuntimeError, match="controlled stop"):
        client.post(
            "/users/admin/organizations/3/personal-invitations",
            json={"emails": ["person@example.test"], "operation_id": operation},
            headers={"Idempotency-Key": operation},
        )

    monkeypatch.setattr(routes, "send_auth_action_email", lambda **payload: sent.append(payload))
    response = client.post(
        "/users/admin/organizations/3/personal-invitations",
        json={"emails": ["PERSON@EXAMPLE.TEST"], "operation_id": operation},
        headers={"Idempotency-Key": operation},
    )

    assert response.status_code == 200
    assert response.json()["items"][0]["status"] == "uncertain"
    assert len(connection.rows) == 1
    assert len(sent) == 0


@pytest.mark.parametrize(
    ("used_at", "revoked_at", "expires_at"),
    [
        (_utcnow(), None, _utcnow() + timedelta(hours=70)),
        (None, _utcnow(), _utcnow() + timedelta(hours=70)),
        (None, None, _utcnow() - timedelta(seconds=1)),
    ],
)
def test_personal_invitation_does_not_recover_inactive_accepted_operation(
    monkeypatch, used_at, revoked_at, expires_at
) -> None:
    operation = "r03-inactive-accepted"
    connection = _InvitationConnection()
    connection.rows.append({
        "id": 1, "organization_id": 3, "token_hash": _operation_token_hash(operation),
        "expires_at": expires_at, "recipient_email": "person@example.test",
        "request_id": operation, "delivery_status": "accepted", "delivery_error": None,
        "created_by_user_id": 18,
        "used_at": used_at, "revoked_at": revoked_at, "name": "Organization A",
        "invitation_intro": "Welcome", "is_active": True, "purpose": "personal_registration",
    })
    sent = []
    client = _client(monkeypatch, connection, sent)

    response = client.post(
        "/users/admin/organizations/3/personal-invitations",
        json={"emails": ["person@example.test"], "operation_id": operation},
    )

    assert response.status_code == 200
    assert response.json()["items"][0]["status"] == "error"
    assert connection.rows[0]["delivery_status"] == "accepted"
    assert sent == []


def test_personal_invitation_rejects_legacy_operation_without_reconstructable_token(monkeypatch) -> None:
    operation = "r03-legacy-operation"
    connection = _InvitationConnection()
    connection.rows.append({
        "id": 1, "organization_id": 3, "token_hash": "legacy-random-token-hash",
        "expires_at": _utcnow() + timedelta(hours=70), "recipient_email": "person@example.test",
        "request_id": operation, "delivery_status": "queued", "delivery_error": None,
        "created_by_user_id": 18,
        "used_at": None, "revoked_at": None, "name": "Organization A",
        "invitation_intro": "Welcome", "is_active": True, "purpose": "personal_registration",
    })
    sent = []
    client = _client(monkeypatch, connection, sent)

    response = client.post(
        "/users/admin/organizations/3/personal-invitations",
        json={"emails": ["person@example.test"], "operation_id": operation},
    )

    assert response.status_code == 200
    assert response.json()["items"][0]["status"] == "error"
    assert response.json()["items"][0]["reason_code"] == "operation_mismatch"
    assert sent == []


def test_personal_invitation_requires_operation_identifier(monkeypatch) -> None:
    client = _client(monkeypatch, _InvitationConnection(), [])
    response = client.post(
        "/users/admin/organizations/3/personal-invitations",
        json={"emails": ["person@example.test"]},
    )
    assert response.status_code == 400


def test_consumed_invitation_context_survives_expiry_boundary(monkeypatch) -> None:
    connection = _InvitationConnection()
    connection.rows.append({
        "id": 8, "organization_id": 3, "expires_at": _utcnow() - timedelta(seconds=1),
        "recipient_email": "person@example.test", "request_id": "r03-consumed-expired",
        "delivery_status": "accepted", "used_at": _utcnow(), "revoked_at": None,
        "name": "Organization A", "invitation_intro": "Welcome", "is_active": True,
        "purpose": "personal_registration",
    })

    @contextmanager
    def get_connection():
        yield connection

    monkeypatch.setattr(routes, "get_connection", get_connection)
    assert routes._public_invitation_by_id(8).organization_id == 3
