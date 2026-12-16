"""Organization administrator grant history through HTTP and PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.errors import CheckViolation
import pytest

from Api import auth_service, routes, telegram_channel, telegram_subjects, web_session_service
from Api.database import ensure_organization_admin_grant_history_schema
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from tests.assessment_assignment_fixtures import payload, release_db  # noqa: F401


pytestmark = pytest.mark.integration
SECOND_OPERATOR = "operator@example.test"
FIRST_ADMIN = {"email": "first@example.test", "full_name": "Первый администратор"}
SECOND_ADMIN = {"email": "second@example.test", "full_name": "Второй администратор"}
PARTICIPANT = {"email": "participant@example.test", "full_name": "Участник"}


@pytest.fixture
def organization_http(release_db, monkeypatch):
    for module in (routes, auth_service, web_session_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    monkeypatch.setattr(routes.settings, "superadmin_emails_raw", f"{LOCAL_SUPERADMIN_EMAIL},{SECOND_OPERATOR}")
    for setting in ("org_names_raw", "org_admin_emails_raw", "org_member_domains_raw"):
        monkeypatch.setattr(routes.settings, setting, "")
    auth_service.auth_service.ensure_schema()
    sessions = web_session_service.web_session_service
    sessions.ensure_schema()

    with release_db() as connection:
        connection.execute(
            "INSERT INTO users(email, full_name) VALUES (%s, 'Оператор А'), (%s, 'Оператор Б')",
            (LOCAL_SUPERADMIN_EMAIL, SECOND_OPERATOR),
        )
        organizations = connection.execute(
            "INSERT INTO organizations(code, name) VALUES ('history-a', 'Организация А'), "
            "('history-b', 'Организация Б') RETURNING id"
        ).fetchall()

    app = FastAPI()
    app.include_router(routes.router)
    with ExitStack() as stack:
        def sign_in(email):
            with release_db() as connection:
                user = connection.execute("SELECT id FROM users WHERE email=%s", (email,)).fetchone()
            client = stack.enter_context(TestClient(app))
            client.cookies.set(routes.SESSION_COOKIE_NAME, sessions.create_session(user["id"]))
            return client

        yield sign_in, [row["id"] for row in organizations]


def organization_url(org_id):
    return f"/users/admin/organizations/{org_id}"


def grant_events(client, org_id):
    events = payload(client.get(organization_url(org_id) + "/history"))["events"]
    return [event for event in events if event["kind"] == "administrator_added"]


def membership(database, org_id, email):
    with database() as connection:
        return connection.execute(
            """SELECT m.* FROM organization_memberships m
            JOIN users u ON u.id=m.user_id WHERE m.organization_id=%s AND u.email=%s""",
            (org_id, email),
        ).fetchone()


@pytest.mark.parametrize("channel", ["manual", "csv"])
def test_grant_survives_admin_adding_self_as_participant(organization_http, release_db, channel):
    sign_in, (org_id, other_org_id) = organization_http
    operator = sign_in(LOCAL_SUPERADMIN_EMAIL)
    url = organization_url(org_id)
    payload(operator.post(url + "/admins", json=FIRST_ADMIN))
    payload(operator.post(url + "/admins", json=SECOND_ADMIN))
    payload(operator.post(url + "/members", json={**PARTICIPANT, "role_description": "Специалист"}))

    before = grant_events(operator, org_id)
    assert [(event["subject"], event["actor"]) for event in before] == [
        (SECOND_ADMIN["full_name"], "Оператор А"), (FIRST_ADMIN["full_name"], "Оператор А"),
    ]

    admin = sign_in(FIRST_ADMIN["email"])
    if channel == "manual":
        registry = payload(admin.post(url + "/members", json={**FIRST_ADMIN, "role_description": "Специалист"}))
    else:
        imported = payload(admin.post(url + "/members/import", json={
            "csv_text": "email,full_name,position\nfirst@example.test,Первый администратор,Специалист",
        }))
        assert (imported["imported_count"], imported["skipped_count"], imported["errors"]) == (1, 0, [])
        registry = imported["organizations"]

    updated = membership(release_db, org_id, FIRST_ADMIN["email"])
    assert updated["role"] == "admin" and updated["is_participant"] is True

    assert [row["id"] for row in registry["items"]] == [org_id]
    own_admin = next(row for row in registry["items"][0]["admins"] if row["email"] == FIRST_ADMIN["email"])
    own_member = next(row for row in registry["items"][0]["members"] if row["email"] == FIRST_ADMIN["email"])
    assert own_admin["is_participant"] is True
    assert own_member["role"] == "admin"
    assert "Оператор А" not in str(registry)
    for client, target in (
        (admin, org_id), (admin, other_org_id), (sign_in(PARTICIPANT["email"]), org_id),
    ):
        denied = payload(client.get(organization_url(target) + "/history"), 403)
        assert set(denied) == {"detail"}
    assert grant_events(operator, other_org_id) == []
    assert grant_events(operator, org_id) == before


def test_grant_survives_synthetic_legacy_membership_rewrite(organization_http, release_db):
    sign_in, (org_id, _) = organization_http
    operator = sign_in(LOCAL_SUPERADMIN_EMAIL)
    payload(operator.post(organization_url(org_id) + "/admins", json=FIRST_ADMIN))
    before = membership(release_db, org_id, FIRST_ADMIN["email"])
    grant, = grant_events(operator, org_id)

    with release_db() as connection:
        connection.execute(
            """UPDATE organization_memberships
            SET is_participant=TRUE, admission_source='csv_import',
                admitted_by_user_id=user_id, admitted_at=admitted_at + INTERVAL '1 day'
            WHERE id=%s""",
            (before["id"],),
        )

    assert grant_events(operator, org_id) == [grant]


@pytest.mark.parametrize("existing_participant", [False, True], ids=["new-admin", "existing-participant"])
def test_configured_grant_is_logged_once_without_an_author(
    organization_http, release_db, monkeypatch, existing_participant,
):
    sign_in, (org_id, _) = organization_http
    operator = sign_in(LOCAL_SUPERADMIN_EMAIL)
    url = organization_url(org_id)
    if existing_participant:
        payload(operator.post(url + "/members", json={**PARTICIPANT, "role_description": "Специалист"}))
    else:
        with release_db() as connection:
            connection.execute(
                "INSERT INTO users (email, full_name) VALUES (%s, %s)",
                (PARTICIPANT["email"], PARTICIPANT["full_name"]),
            )
    before = membership(release_db, org_id, PARTICIPANT["email"])
    assert grant_events(operator, org_id) == []
    monkeypatch.setattr(routes.settings, "org_admin_emails_raw", f"history-a:{PARTICIPANT['email']}")
    clients = [sign_in(PARTICIPANT["email"]), sign_in(PARTICIPANT["email"])]

    with ThreadPoolExecutor(max_workers=2) as executor:
        requests = [executor.submit(client.get, "/users/admin/organizations") for client in clients]
        for request in requests:
            assert [item["id"] for item in payload(request.result(timeout=10))["items"]] == [org_id]

    after = membership(release_db, org_id, PARTICIPANT["email"])
    assert after["role"] == "admin"
    assert after["is_participant"] is existing_participant
    if existing_participant:
        for field in ("admission_source", "admitted_at", "admitted_by_user_id"):
            assert after[field] == before[field]
    else:
        assert after["admission_source"] == "configured_admin"

    grant, = grant_events(operator, org_id)
    assert (grant["subject"], grant["actor"]) == (PARTICIPANT["full_name"], None)
    if existing_participant:
        assert grant["occurred_at"] > before["admitted_at"].isoformat()
    payload(clients[0].get("/users/admin/organizations"))
    assert grant_events(operator, org_id) == [grant]


def test_telegram_service_actor_does_not_create_grant_history(organization_http, release_db):
    sign_in, (org_id, _) = organization_http
    with release_db() as connection:
        telegram_subjects.ensure_schema(connection)
        actor_id = telegram_channel.service_actor(connection, org_id)
        actor = connection.execute(
            """SELECT m.role, m.is_participant, u.email FROM organization_memberships m
            JOIN users u ON u.id=m.user_id WHERE m.organization_id=%s AND m.user_id=%s""",
            (org_id, actor_id),
        ).fetchone()
        assert actor == {"role": "admin", "is_participant": False, "email": None}

    assert grant_events(sign_in(LOCAL_SUPERADMIN_EMAIL), org_id) == []


def test_purging_only_the_grant_operator_clears_the_actor(organization_http, release_db, monkeypatch):
    sign_in, (org_id, _) = organization_http
    operator = sign_in(SECOND_OPERATOR)
    superadmin = sign_in(LOCAL_SUPERADMIN_EMAIL)
    payload(operator.post(organization_url(org_id) + "/admins", json=FIRST_ADMIN))
    grant, = grant_events(superadmin, org_id)
    assert grant["actor"] == "Оператор Б"
    with release_db() as connection:
        actor = connection.execute("SELECT id FROM users WHERE email=%s", (SECOND_OPERATOR,)).fetchone()

    monkeypatch.setattr(routes.settings, "superadmin_emails_raw", LOCAL_SUPERADMIN_EMAIL)
    monkeypatch.setattr(routes.settings, "db_name", "product4k_pytest_adm_path_06")
    monkeypatch.setattr(routes.settings, "deletion_ledger_path", "")
    target = f"/users/admin/users/{actor['id']}"
    preview = payload(superadmin.get(target + "/purge-preview"))
    result = payload(superadmin.post(target + "/purge", json={
        "operation_id": "adm-path-06-purge-grant-author",
        "preview_fingerprint": preview["fingerprint"],
        "confirmation_email": SECOND_OPERATOR,
        "acknowledge_irreversible": True,
    }))
    assert result["ok"] is True

    assert grant_events(superadmin, org_id) == [{**grant, "actor": None}]
    assert membership(release_db, org_id, FIRST_ADMIN["email"])["role"] == "admin"
    payload(superadmin.get(target + "/purge-preview"), 404)


def test_grant_to_existing_participant_retries_and_regrant(organization_http, release_db):
    sign_in, (org_id, _) = organization_http
    operator_a = sign_in(LOCAL_SUPERADMIN_EMAIL)
    operator_b = sign_in(SECOND_OPERATOR)
    url = organization_url(org_id)
    payload(operator_a.post(url + "/members", json={**PARTICIPANT, "role_description": "Специалист"}))
    before = membership(release_db, org_id, PARTICIPANT["email"])

    payload(operator_b.post(url + "/admins", json=PARTICIPANT))
    promoted = membership(release_db, org_id, PARTICIPANT["email"])
    assert promoted["role"] == "admin" and promoted["is_participant"] is True
    assert (promoted["admitted_at"], promoted["admitted_by_user_id"]) == (
        before["admitted_at"], before["admitted_by_user_id"],
    )
    first, = grant_events(operator_a, org_id)
    assert (first["subject"], first["actor"]) == (PARTICIPANT["full_name"], "Оператор Б")
    assert first["occurred_at"] > before["admitted_at"].isoformat()

    payload(operator_a.post(url + "/admins", json=PARTICIPANT))
    assert grant_events(operator_a, org_id) == [first]
    payload(operator_a.delete(url + "/admins", params={"email": PARTICIPANT["email"]}))
    revoked = membership(release_db, org_id, PARTICIPANT["email"])
    assert revoked["role"] == "member" and revoked["is_participant"] is True
    assert grant_events(operator_a, org_id) == [first]

    payload(operator_a.post(url + "/admins", json=PARTICIPANT))
    newest, earlier = grant_events(operator_b, org_id)
    assert earlier == first
    assert newest["source_id"] != first["source_id"]
    assert newest["occurred_at"] > first["occurred_at"]
    assert (newest["subject"], newest["actor"]) == (PARTICIPANT["full_name"], "Оператор А")


def test_schema_upgrade_copies_only_confirmed_legacy_grants(organization_http, release_db):
    sign_in, (org_id, _) = organization_http
    with release_db() as connection:
        connection.execute("DROP TABLE organization_admin_grants")
        connection.execute(
            """INSERT INTO users (email, full_name) VALUES
            ('confirmed@example.test', 'Подтверждённый администратор'),
            ('overwritten@example.test', 'Участник и администратор'),
            ('no-actor@example.test', 'Автор утрачен'),
            ('configured@example.test', 'Администратор из конфигурации'),
            ('changed-date@example.test', 'Дата перезаписана'),
            ('former-participant@example.test', 'Участие снято')"""
        )
        connection.execute(
            """INSERT INTO organization_memberships
            (organization_id, user_id, role, is_participant, admission_source,
             admitted_by_user_id, admitted_at, created_at, updated_at)
            SELECT %s, u.id, 'admin', u.email='overwritten@example.test',
                   CASE u.email WHEN 'configured@example.test' THEN 'configured_admin'
                                WHEN 'overwritten@example.test' THEN 'csv_import' ELSE 'admin_add' END,
                   CASE u.email WHEN 'no-actor@example.test' THEN NULL
                                WHEN 'overwritten@example.test' THEN u.id ELSE actor.id END,
                   CASE WHEN u.email IN ('overwritten@example.test', 'changed-date@example.test')
                        THEN TIMESTAMP '2026-11-20 10:30' ELSE TIMESTAMP '2026-11-19 10:30' END,
                   TIMESTAMP '2026-11-19 10:30',
                   CASE u.email WHEN 'former-participant@example.test' THEN TIMESTAMP '2026-11-21 10:30'
                                ELSE TIMESTAMP '2026-11-19 10:30' END
            FROM users u CROSS JOIN (SELECT id FROM users WHERE email=%s) actor
            WHERE u.email IN ('confirmed@example.test', 'overwritten@example.test', 'no-actor@example.test',
                              'configured@example.test', 'changed-date@example.test',
                              'former-participant@example.test')""",
            (org_id, LOCAL_SUPERADMIN_EMAIL),
        )
        original_memberships = connection.execute(
            "SELECT * FROM organization_memberships ORDER BY id"
        ).fetchall()

    for _ in range(2):
        with release_db() as connection:
            ensure_organization_admin_grant_history_schema(connection)

    operator = sign_in(LOCAL_SUPERADMIN_EMAIL)
    confirmed = membership(release_db, org_id, "confirmed@example.test")
    event, = grant_events(operator, org_id)
    assert event == {
        "kind": "administrator_added", "occurred_at": "2026-11-19T10:30:00",
        "source_id": confirmed["id"], "subject": "Подтверждённый администратор", "actor": "Оператор А",
    }
    with release_db() as connection:
        assert connection.execute("SELECT * FROM organization_memberships ORDER BY id").fetchall() == original_memberships

    url = organization_url(org_id)
    payload(operator.post(url + "/admins", json=FIRST_ADMIN))
    new_event, preserved = grant_events(operator, org_id)
    assert preserved == event
    assert new_event["source_id"] > preserved["source_id"]

    payload(operator.delete(url + "/admins", params={"email": "confirmed@example.test"}))
    assert membership(release_db, org_id, "confirmed@example.test") is None
    assert grant_events(operator, org_id) == [new_event, event]


def test_grant_rolls_back_if_event_cannot_be_written(organization_http, release_db):
    sign_in, (org_id, _) = organization_http
    operator = sign_in(LOCAL_SUPERADMIN_EMAIL)
    url = organization_url(org_id)
    payload(operator.post(url + "/members", json={**PARTICIPANT, "role_description": "Специалист"}))
    before = membership(release_db, org_id, PARTICIPANT["email"])
    with release_db() as connection:
        connection.execute("ALTER TABLE organization_admin_grants ADD CHECK (FALSE)")

    with pytest.raises(CheckViolation):
        operator.post(url + "/admins", json=PARTICIPANT)
    assert membership(release_db, org_id, PARTICIPANT["email"]) == before
    assert grant_events(operator, org_id) == []


def test_concurrent_grant_requests_write_one_event(organization_http):
    sign_in, (org_id, _) = organization_http
    operator_a = sign_in(LOCAL_SUPERADMIN_EMAIL)
    operator_b = sign_in(SECOND_OPERATOR)
    url = organization_url(org_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        requests = [executor.submit(client.post, url + "/admins", json=FIRST_ADMIN)
                    for client in (operator_a, operator_b)]
        for response in requests:
            payload(response.result(timeout=10))

    event, = grant_events(operator_a, org_id)
    assert event["subject"] == FIRST_ADMIN["full_name"]
    assert event["actor"] in {"Оператор А", "Оператор Б"}
