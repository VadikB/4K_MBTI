from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from Api import routes
from Api.schemas import AdminOrganizationPurgeRequest, AdminOrganizationsResponse


class FakeConnection:
    def __init__(self, organization=None, protected_accounts=None, verified_aliases=()):
        self.organization = organization
        self.protected_accounts = protected_accounts or []
        self.verified_aliases = set(verified_aliases)
        self.committed = False
        self.rolled_back = False
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, query, _params=()):
        self.statements.append((str(query), _params))
        if "SELECT pg_advisory_xact_lock" in str(query):
            return SimpleNamespace()
        if "SELECT 1 FROM user_identities" in str(query):
            return SimpleNamespace(fetchone=lambda: {'protected': 1}
                if self.verified_aliases.intersection(_params[1]) else None)
        if "SELECT id, code, is_active FROM organizations" in str(query):
            return SimpleNamespace(fetchone=lambda: self.organization)
        if "FROM organization_purge_members member JOIN users" in str(query):
            return SimpleNamespace(fetchall=lambda: [
                {"will_delete_account": True, **account} for account in self.protected_accounts])
        if "INSERT INTO configured_access_suppressions" in str(query):
            return SimpleNamespace(rowcount=1)
        raise AssertionError(str(query))

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True


def payload(**overrides):
    return AdminOrganizationPurgeRequest(
        confirmation_code=overrides.get("confirmation_code", "test-org"),
        preview_fingerprint=overrides.get("preview_fingerprint", "a" * 64),
        operation_id=overrides.get("operation_id", "purge-operation-1"),
        acknowledge_irreversible=overrides.get("acknowledge_irreversible", True),
    )


def setup_route(monkeypatch, connection):
    user = SimpleNamespace(id=99)
    monkeypatch.setattr(routes, "_physical_organization_purge_available", lambda: True)
    monkeypatch.setattr(routes.web_session_service, "get_user_by_token", lambda _token: user)
    monkeypatch.setattr(routes, "_require_superadmin", lambda _connection, _user: None)
    monkeypatch.setattr(routes, "get_connection", lambda: connection)
    monkeypatch.setattr(routes, "purge_plan_fingerprint", lambda _connection, **_kwargs: "a" * 64)
    monkeypatch.setattr(routes, "is_platform_protected_account", lambda *_args, **_kwargs: False)
    def purge(_connection, *, validate_accounts, **_kwargs):
        validate_accounts()
        return {"public.organizations": 1}
    monkeypatch.setattr(routes, "purge_organization", purge)
    monkeypatch.setattr(routes, "record_receipt", lambda *_args: None)
    monkeypatch.setattr(routes, "read_receipt", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(routes, "append_intent", lambda _path, **kwargs: {
        "operation_id": kwargs["operation_id"], "target_type": kwargs["target_type"],
        "target_id": kwargs["target_id"], "preview_fingerprint": kwargs["fingerprint"]})
    monkeypatch.setattr(
        routes,
        "_build_admin_organizations",
        lambda _connection: AdminOrganizationsResponse(
            title="Организации", subtitle="", is_superadmin=True,
            physical_purge_available=True, items=[],
        ),
    )
    return SimpleNamespace(cookies={routes.SESSION_COOKIE_NAME: "session"})


def test_purge_is_hidden_outside_test_database(monkeypatch):
    monkeypatch.setattr(routes, "_physical_organization_purge_available", lambda: False)
    with pytest.raises(HTTPException) as failure:
        routes.purge_admin_organization(1, payload(), SimpleNamespace(cookies={}))
    assert failure.value.status_code == 404


@pytest.mark.parametrize(
    ("organization", "request_payload", "detail"),
    [
        ({"id": 1, "code": "test-org", "is_active": False}, payload(confirmation_code="wrong"), "does not match"),
        ({"id": 1, "code": "test-org", "is_active": False}, payload(acknowledge_irreversible=False), "acknowledgement"),
    ],
)
def test_purge_rejects_missing_preconditions(monkeypatch, organization, request_payload, detail):
    connection = FakeConnection(organization)
    request = setup_route(monkeypatch, connection)
    with pytest.raises(HTTPException) as failure:
        routes.purge_admin_organization(1, request_payload, request)
    assert failure.value.status_code in {400, 409}
    assert detail.lower() in str(failure.value.detail).lower()
    assert not connection.committed


def test_purge_commits_with_exact_fingerprint_and_authenticated_actor(monkeypatch):
    connection = FakeConnection({"id": 1, "code": "test-org", "is_active": False})
    request = setup_route(monkeypatch, connection)
    captured = {}

    def purge(_connection, *, organization_id, confirm_code, expected_fingerprint, actor_user_id, validate_accounts):
        captured.update(organization_id=organization_id, confirm_code=confirm_code, actor_user_id=actor_user_id)
        assert expected_fingerprint == "a" * 64
        validate_accounts()
        return {"public.organizations": 1, "public.organization_memberships": 2}

    monkeypatch.setattr(routes, "purge_organization", purge)
    response = routes.purge_admin_organization(1, payload(confirmation_code=None), request)
    assert captured == {"organization_id": 1, "confirm_code": None, "actor_user_id": 99}
    assert connection.committed and not connection.rolled_back
    assert response.items == []


def test_purge_lost_response_replays_receipt_without_target_lookup(monkeypatch):
    connection = FakeConnection(None)
    request = setup_route(monkeypatch, connection)
    monkeypatch.setattr(routes, "read_receipt", lambda *_args, **_kwargs: {"operation_id": "purge-operation-1"})

    response = routes.purge_admin_organization(1, payload(), request)

    assert response.items == []
    assert not connection.rolled_back


def test_purge_rejects_organization_that_would_delete_current_account(monkeypatch):
    connection = FakeConnection(
        {"id": 1, "code": "test-org", "is_active": False},
        [{"id": 99, "email": "admin@example.test"}],
    )
    request = setup_route(monkeypatch, connection)

    with pytest.raises(HTTPException) as failure:
        routes.purge_admin_organization(1, payload(), request)

    assert failure.value.status_code == 409
    assert failure.value.detail == "CANNOT_PURGE_ORGANIZATION_WITH_CURRENT_ACCOUNT"


def test_purge_blocks_configured_account_without_blacklist_or_commit(monkeypatch):
    connection = FakeConnection(
        {"id": 1, "code": "test-org", "is_active": False},
        [{"id": 12, "email": "configured@example.test"}],
    )
    request = setup_route(monkeypatch, connection)
    monkeypatch.setattr(routes, "configured_superadmin_emails", lambda: {"configured@example.test"})
    monkeypatch.setattr(routes, "configured_org_admin_emails", lambda: {})
    with pytest.raises(HTTPException) as failure:
        routes.purge_admin_organization(1, payload(), request)
    assert failure.value.status_code == 409
    assert failure.value.detail == "CANNOT_PURGE_ORGANIZATION_WITH_CONFIGURED_ACCOUNT"
    assert not connection.committed
    assert not any("INSERT INTO configured_access_suppressions" in query for query, _ in connection.statements)


def test_organization_preview_exposes_configured_target_as_execution_blocker(monkeypatch):
    connection = FakeConnection(protected_accounts=[{
        'id': 12, 'email': 'configured@example.test', 'will_delete_account': True}])
    request = setup_route(monkeypatch, connection)
    monkeypatch.setattr(routes, 'configured_superadmin_emails', lambda: {'configured@example.test'})
    monkeypatch.setattr(routes, 'configured_org_admin_emails', lambda: {})
    monkeypatch.setattr(routes, 'build_purge_plan', lambda *_args: ({'public.users': 1}, {}, []))
    result = routes.preview_admin_organization_purge(1, request)
    assert result['accounts'][0]['will_delete_account'] is False
    assert result['execution_blockers'] == [{
        'user_id': 12, 'email': 'configured@example.test', 'reason': 'configured_account'}]


def test_organization_purge_preview_and_execute_protect_verified_configured_alias(monkeypatch):
    connection = FakeConnection(
        organization={'id': 1, 'code': 'test-org', 'is_active': False},
        protected_accounts=[{'id': 12, 'email': None, 'will_delete_account': True}],
        verified_aliases=['configured@example.test'])
    request = setup_route(monkeypatch, connection)
    monkeypatch.setattr(routes, 'configured_superadmin_emails', lambda: {'configured@example.test'})
    monkeypatch.setattr(routes, 'configured_org_admin_emails', lambda: {})
    monkeypatch.setattr(routes, 'build_purge_plan', lambda *_args: ({'public.users': 1}, {}, []))
    preview = routes.preview_admin_organization_purge(1, request)
    assert preview['execution_blockers'][0]['reason'] == 'configured_account'
    with pytest.raises(HTTPException) as failure:
        routes.purge_admin_organization(1, payload(), request)
    assert failure.value.detail == 'CANNOT_PURGE_ORGANIZATION_WITH_CONFIGURED_ACCOUNT'
    assert not connection.committed


def test_organization_preview_maps_changed_physical_rows_to_explicit_stale_refusal(monkeypatch):
    connection = FakeConnection()
    request = setup_route(monkeypatch, connection)
    def stale(*_args):
        raise ValueError('PURGE_PREVIEW_STALE')
    monkeypatch.setattr(routes, 'build_purge_plan', stale)
    with pytest.raises(HTTPException) as failure:
        routes.preview_admin_organization_purge(1, request)
    assert (failure.value.status_code, failure.value.detail) == (409, 'PURGE_PREVIEW_STALE')
