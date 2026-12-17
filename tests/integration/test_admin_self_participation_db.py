"""Org-admin self-enrollment through the regular member HTTP endpoint."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from time import monotonic, sleep

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from Api import auth_service, org_access, routes, web_session_service
from Api.config import settings
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from tests.assessment_assignment_fixtures import payload, release_db

pytestmark = pytest.mark.integration
EMAIL = "path05-admin@example.test"
COLLEAGUE = "path05-participant@example.test"


def test_self_participation_preserves_account_and_admin_admission(release_db, monkeypatch):
    for module in (auth_service, routes, web_session_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    monkeypatch.setattr(settings, "superadmin_emails_raw", LOCAL_SUPERADMIN_EMAIL)
    monkeypatch.setattr(settings, "org_admin_emails_raw", "")
    auth_service.auth_service.ensure_schema()
    web_session_service.web_session_service.ensure_schema()
    app = FastAPI()
    app.include_router(routes.router)
    with release_db() as connection:
        org, foreign = [row["id"] for row in connection.execute(
            "INSERT INTO organizations(code,name) VALUES ('path05','PATH05'), ('path05-foreign','Foreign') RETURNING id"
        ).fetchall()]
        publisher, participant = [row["id"] for row in connection.execute(
            "INSERT INTO users(email,full_name) VALUES (%s,'Publisher'), (%s,'Colleague') RETURNING id",
            (LOCAL_SUPERADMIN_EMAIL, COLLEAGUE),
        ).fetchall()]
        connection.execute("INSERT INTO organization_memberships(organization_id,user_id,admission_source) VALUES (%s,%s,'admin_add')",
                           (org, participant))

    def signin(client, user_id):
        token = web_session_service.web_session_service.create_session(user_id)
        client.cookies.set(routes.SESSION_COOKIE_NAME, token)

    url = f"/users/admin/organizations/{org}"
    command = {"self_participation": True, "email": EMAIL}

    def snapshot(admin):
        with release_db() as connection:
            return dict(
                membership=connection.execute(
                    "SELECT * FROM organization_memberships WHERE user_id=%s", (admin,)
                ).fetchall(),
                account=connection.execute("SELECT * FROM users WHERE id=%s", (admin,)).fetchone(),
                identity=connection.execute("SELECT * FROM user_identities WHERE user_id=%s", (admin,)).fetchall(),
                profile=connection.execute("SELECT * FROM user_role_profiles WHERE user_id=%s", (admin,)).fetchall(),
                invitations=connection.execute("SELECT COUNT(*) AS n FROM organization_invitations").fetchone()["n"],
                assignments=connection.execute(
                    "SELECT COUNT(*) AS n FROM organization_assessment_assignments"
                ).fetchone()["n"],
            )

    with TestClient(app) as platform, TestClient(app) as http, TestClient(app) as colleague:
        signin(platform, publisher)
        created = payload(platform.post(url + "/admins", json={"email": EMAIL, "full_name": "PATH05 Admin"}))
        organization = next(item for item in created["items"] if item["id"] == org)
        admin = organization["admins"][0]["user_id"]
        assert organization["admins"][0]["is_participant"] is False
        assert admin not in [member["user_id"] for member in organization["members"]]
        with release_db() as connection:
            connection.execute(
                "UPDATE user_identities SET is_verified=TRUE, verified_at=NOW() WHERE user_id=%s", (admin,)
            )
            routes._upsert_org_member_profile(connection, user_id=admin, role_description="Инженер")
        signin(http, admin)
        signin(colleague, participant)
        baseline = snapshot(admin)

        enrolled = payload(http.post(url + "/members", json=command))
        organization = next(item for item in enrolled["items"] if item["id"] == org)
        assert organization["admins"][0]["is_participant"] is True
        assert [member["user_id"] for member in organization["members"]].count(admin) == 1
        after = snapshot(admin)
        before_membership, = baseline.pop("membership")
        after_membership, = after.pop("membership")
        assert after == baseline
        assert before_membership["admitted_by_user_id"] == publisher
        assert after_membership == {
            **before_membership, "is_participant": True, "updated_at": after_membership["updated_at"],
        }

        with ThreadPoolExecutor(max_workers=2) as pool:
            repeated = list(pool.map(lambda _: http.post(url + "/members", json=command), range(2)))
        assert [reply.status_code for reply in repeated] == [200, 200]
        assert snapshot(admin) == {**after, "membership": [after_membership]}

        assert colleague.post(url + "/members", json={**command, "email": COLLEAGUE}).status_code == 403
        assert platform.post(url + "/members", json={**command, "email": LOCAL_SUPERADMIN_EMAIL}).status_code == 403
        assert http.post(url + "/members", json={**command, "email": COLLEAGUE}).status_code == 403
        assert http.post(f"/users/admin/organizations/{foreign}/members", json=command).status_code == 403
        ordinary = http.post(url + "/members", json={"email": COLLEAGUE, "full_name": "Colleague"})
        assert ordinary.status_code == 422 and ordinary.json()["detail"] == "Укажите должность участника."

        blocked = http.post(url + "/assessment-assignments", json={
            "user_ids": [admin], "assignment_ref": "path05", "operation_id": "path05-unready-org",
        })
        assert blocked.status_code == 409
        assert blocked.json()["detail"] == "PROGRAM_NOT_CONNECTED"
        assert snapshot(admin) == {**after, "membership": [after_membership]}

        promoted = payload(platform.post(url + "/admins", json={"email": COLLEAGUE}))
        organization = next(item for item in promoted["items"] if item["id"] == org)
        assert any(row["user_id"] == participant and row["is_participant"] for row in organization["admins"])
        existing = snapshot(participant)
        assert colleague.post(url + "/members", json={**command, "email": COLLEAGUE}).status_code == 200
        assert snapshot(participant) == existing


@pytest.fixture
def own_membership(release_db, monkeypatch):
    for module in (auth_service, routes, web_session_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    monkeypatch.setattr(settings, "superadmin_emails_raw", LOCAL_SUPERADMIN_EMAIL)
    monkeypatch.setattr(settings, "org_admin_emails_raw", "")
    auth_service.auth_service.ensure_schema()
    web_session_service.web_session_service.ensure_schema()
    with release_db() as connection:
        org = connection.execute(
            "INSERT INTO organizations(code,name) VALUES ('path05','PATH05') RETURNING id"
        ).fetchone()["id"]
        publisher = connection.execute(
            "INSERT INTO users(email) VALUES (%s) RETURNING id", (LOCAL_SUPERADMIN_EMAIL,)
        ).fetchone()["id"]
        admin = routes._ensure_org_admin_user(connection, email=EMAIL)
        connection.execute("""INSERT INTO organization_memberships
            (organization_id,user_id,role,is_participant,admission_source,admitted_by_user_id,admitted_at)
            VALUES (%s,%s,'admin',FALSE,'admin_add',%s,NOW())""", (org, admin, publisher))
        connection.execute(
            "UPDATE user_identities SET is_verified=TRUE, verified_at=NOW() WHERE user_id=%s", (admin,)
        )
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as http:
        http.cookies.set(routes.SESSION_COOKIE_NAME, web_session_service.web_session_service.create_session(admin))
        yield http, f"/users/admin/organizations/{org}", org, admin


def read_own(release_db, admin):
    with release_db() as connection:
        return (
            connection.execute("SELECT * FROM organization_memberships WHERE user_id=%s", (admin,)).fetchone(),
            connection.execute("SELECT * FROM users WHERE id=%s", (admin,)).fetchone(),
            connection.execute("SELECT * FROM user_role_profiles WHERE user_id=%s", (admin,)).fetchall(),
            connection.execute("SELECT * FROM user_identities WHERE user_id=%s", (admin,)).fetchall(),
        )


@pytest.mark.parametrize("student", [False, True])
def test_self_participation_fills_missing_details(own_membership, release_db, monkeypatch, student):
    http, url, _, admin = own_membership
    if student:
        from Api import questionnaire_sources

        role = {"code": "student", "version_id": 1, "is_available": True}
        program = {"program_status": "published", "roles": [role], "role_capabilities": [role],
                   "source_refs_json": {questionnaire_sources.STUDENT_QUESTIONNAIRE_REF:
                                        questionnaire_sources.student_participant_context_ref()}}
        # Substitute the program projection, while exercising the actual Student predicate and write.
        monkeypatch.setattr(routes.assessment_programs, "current_connection", lambda *_args, **_kw: program)
        monkeypatch.setattr(routes.assessment_programs, "public_program", lambda program: program)
    command = {"self_participation": True, "email": EMAIL}
    before = read_own(release_db, admin)
    assert http.post(url + "/members", json=command).status_code == 422
    assert read_own(release_db, admin) == before
    details = {"full_name": "Александра Соколова"}
    if not student:
        issue = http.post(url + "/members", json={**command, "missing_details": details})
        assert issue.status_code == 422 and issue.json()["detail"] == "Укажите должность участника."
        details["role_description"] = "Инженер"
    enrolled = payload(http.post(url + "/members", json={**command, "missing_details": details}))
    assert enrolled["items"][0]["admins"][0]["is_participant"] is True
    membership, account, profile, identity = read_own(release_db, admin)
    assert account["full_name"] == "Александра Соколова"
    assert account["role_id"] == before[1]["role_id"]
    assert account["job_description"] == details.get("role_description")
    assert [row["raw_position"] for row in profile] == ([] if student else ["Инженер"])
    assert identity == before[3]
    assert membership == {**before[0], "is_participant": True, "updated_at": membership["updated_at"]}


def set_known_details(release_db, admin):
    with release_db() as connection:
        connection.execute("UPDATE users SET full_name='Александра Соколова', job_description='Ранее указанная должность' WHERE id=%s",
                           (admin,))
        routes._upsert_org_member_profile(connection, user_id=admin, role_description="Должность из профиля")


def test_legacy_add_self_and_concurrent_retry_preserve_admission(own_membership, release_db):
    http, url, _, admin = own_membership
    set_known_details(release_db, admin)
    before = read_own(release_db, admin)
    commands = [
        {"email": EMAIL, "full_name": "Случайная замена", "role_description": "Случайная должность",
         "job_instructions": "Случайная инструкция"},
        {"email": EMAIL, "self_participation": True},
    ]
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda command: http.post(url + "/members", json=command), commands))
    assert [reply.status_code for reply in replies] == [200, 200]
    membership, account, profile, identity = read_own(release_db, admin)
    assert membership == {**before[0], "is_participant": True, "updated_at": membership["updated_at"]}
    assert (account, profile, identity) == before[1:]



@pytest.mark.parametrize("channel", ["form", "csv"])
@pytest.mark.parametrize("self_first", [True, False], ids=["self-first", "colleague-first"])
def test_concurrent_self_and_colleague_admission_preserve_admin_access(
    own_membership, release_db, monkeypatch, channel, self_first,
):
    http, url, org, admin = own_membership
    set_known_details(release_db, admin)
    with release_db() as connection:
        colleague = routes._ensure_org_admin_user(connection, email=COLLEAGUE)
        connection.execute("""INSERT INTO organization_memberships
            (organization_id,user_id,role,is_participant,admission_source)
            VALUES (%s,%s,'admin',FALSE,'admin_add')""", (org, colleague))
    before = read_own(release_db, admin)
    first_before_user = Event()
    proceed = Event()
    first_pid = []

    class GateBeforeUserLock:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def execute(self, query, *args, **kwargs):
            if (not first_before_user.is_set() and isinstance(query, str) and
                    "FOR UPDATE OF u" in query and args[0] == (admin, EMAIL)):
                first_pid.append(self.connection.info.backend_pid)
                first_before_user.set()
                assert proceed.wait(10)
            return self.connection.execute(query, *args, **kwargs)

    @contextmanager
    def gated_connection():
        with release_db() as connection:
            connection.execute("SET LOCAL statement_timeout = '12s'")
            yield GateBeforeUserLock(connection)

    monkeypatch.setattr(routes, "get_connection", gated_connection)
    self_command = {"email": EMAIL, "self_participation": True}
    ordinary = {"email": EMAIL.upper(), "full_name": "Другое ФИО", "role_description": "Другая должность"}
    endpoint, command = ("/members", ordinary) if channel == "form" else (
        "/members/import", {"csv_text": "Email,ФИО,Должность\n" + EMAIL.upper() + ",Другое ФИО,Другая должность"},
    )
    with TestClient(http.app, raise_server_exceptions=False) as colleague_http, ThreadPoolExecutor(2) as pool:
        colleague_http.cookies.set(routes.SESSION_COOKIE_NAME, web_session_service.web_session_service.create_session(colleague))
        commands = [(http, "/members", self_command), (colleague_http, endpoint, command)]
        if not self_first:
            commands.reverse()
        (first, first_path, first_body), (second, second_path, second_body) = commands
        pending_first = pool.submit(first.post, url + first_path, json=first_body)
        try:
            assert first_before_user.wait(10)
            pending_second = pool.submit(second.post, url + second_path, json=second_body)
            # The contender waits at the email lock, before taking account or membership locks.
            with release_db() as connection:
                deadline = monotonic() + 8
                waiting = None
                while monotonic() < deadline:
                    connection.execute("SELECT pg_stat_clear_snapshot()")
                    waiting = connection.execute("""
                        SELECT wait_event, query FROM pg_stat_activity
                        WHERE %s=ANY(pg_blocking_pids(pid))
                    """, (first_pid[0],)).fetchone()
                    if waiting:
                        break
                    if pending_second.done():
                        response = pending_second.result()
                        pytest.fail(f"the competing request finished before contention: {response.status_code} {response.text}")
                    sleep(.02)
                assert waiting, "the second request must actually contend with the first"
        finally:
            proceed.set()
        first_response, second_response = pending_first.result(15), pending_second.result(15)
    added, imported = (first_response, second_response) if self_first else (second_response, first_response)
    assert added.status_code == imported.status_code == 200, (added.text, imported.text)
    assert waiting["wait_event"] == "advisory" and "pg_advisory_xact_lock" in waiting["query"]
    if channel == "csv":
        assert imported.json()["imported_count"] == 1 and imported.json()["errors"] == []
    membership, account, profile, identity = read_own(release_db, admin)
    assert membership == {**before[0], "is_participant": True, "updated_at": membership["updated_at"]}
    assert (account, profile, identity) == before[1:]
    with release_db() as connection:
        assert connection.execute("SELECT count(*) AS n FROM organization_memberships WHERE user_id=%s",
                                  (admin,)).fetchone()["n"] == 1


@pytest.mark.parametrize("grant_first", [True, False], ids=["configured-grant-first", "ordinary-add-first"])
def test_concurrent_configured_grant_preserves_membership_and_account(
    own_membership, release_db, monkeypatch, grant_first,
):
    http, url, org, actor = own_membership
    with release_db() as connection:
        target = routes._ensure_org_admin_user(connection, email=COLLEAGUE)
        connection.execute("UPDATE user_identities SET is_verified=TRUE, verified_at=NOW() WHERE user_id=%s", (target,))
    set_known_details(release_db, target)
    before = read_own(release_db, target)
    assert before[0] is None
    monkeypatch.setattr(settings, "org_admin_emails_raw", f"path05:{COLLEAGUE}")

    ready = Event()
    release_first = Event()
    first = {}

    def grants(connection):
        return connection.execute(
            "SELECT * FROM organization_admin_grants WHERE organization_id=%s AND user_id=%s", (org, target),
        ).fetchall()

    def hold_first(connection, *, role):
        first["pid"] = connection.info.backend_pid
        first["grants"] = grants(connection)
        first["membership"] = connection.execute(
            "SELECT * FROM organization_memberships WHERE organization_id=%s AND user_id=%s",
            (org, target),
        ).fetchone()
        assert first["membership"]["role"] == role
        ready.set()
        assert release_first.wait(12)

    def grant():
        with release_db() as connection:
            connection.execute("SET LOCAL statement_timeout = '15s'")
            org_access.assign_user_organization_from_email(connection, user_id=target, email=COLLEAGUE)
            if grant_first:
                hold_first(connection, role="admin")

    class GateAfterOrdinaryWrite:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def execute(self, query, *args, **kwargs):
            result = self.connection.execute(query, *args, **kwargs)
            if not grant_first and query == "RELEASE SAVEPOINT org_member_profile":
                first["account"] = (
                    self.connection.execute("SELECT * FROM users WHERE id=%s", (target,)).fetchone(),
                    self.connection.execute("SELECT * FROM user_role_profiles WHERE user_id=%s", (target,)).fetchall(),
                    self.connection.execute("SELECT * FROM user_identities WHERE user_id=%s", (target,)).fetchall(),
                )
                hold_first(self.connection, role="member")
            return result

    @contextmanager
    def gated_connection():
        with release_db() as connection:
            connection.execute("SET LOCAL statement_timeout = '15s'")
            yield GateAfterOrdinaryWrite(connection)

    monkeypatch.setattr(routes, "get_connection", gated_connection)
    command = {"email": COLLEAGUE, "full_name": "Другое ФИО", "role_description": "Другая должность",
               "job_instructions": "Другая инструкция"}
    with ThreadPoolExecutor(2) as pool:
        if grant_first:
            grant_request = pool.submit(grant)
        else:
            add_request = pool.submit(http.post, url + "/members", json=command)
        try:
            assert ready.wait(12)
            if grant_first:
                add_request = pool.submit(http.post, url + "/members", json=command)
            else:
                grant_request = pool.submit(grant)
            # Observe the second transaction waiting for the first one's organization lock.
            with release_db() as connection:
                deadline = monotonic() + 8
                waiting = None
                while monotonic() < deadline:
                    connection.execute("SELECT pg_stat_clear_snapshot()")
                    waiting = connection.execute("""
                        SELECT query FROM pg_stat_activity WHERE %s=ANY(pg_blocking_pids(pid))
                    """, (first["pid"],)).fetchone()
                    if waiting:
                        break
                    sleep(.02)
                assert waiting and "FROM organizations WHERE" in waiting["query"]
        finally:
            release_first.set()
        grant_request.result(15)
        assert add_request.result(15).status_code == 200

    admission = first["membership"]
    membership, *account = read_own(release_db, target)
    assert membership == {**admission, "role": "admin", "is_participant": True,
                          "updated_at": membership["updated_at"]}
    assert admission["admission_source"] == ("configured_admin" if grant_first else "admin_add")
    assert admission["admitted_by_user_id"] == (None if grant_first else actor)
    assert admission["admitted_at"] == admission["created_at"]
    assert tuple(account) == (before[1:] if grant_first else first["account"])
    assert account[0]["id"] == target
    assert account[2][0]["is_verified"] is True
    with release_db() as connection:
        (grant,) = grants(connection)
        assert grant["granted_by_user_id"] is None
        assert first["grants"] == ([grant] if grant_first else [])
        org_access.assign_user_organization_from_email(connection, user_id=target, email=COLLEAGUE)
        assert grants(connection) == [grant]
        operator_id = connection.execute(
            "SELECT id FROM users WHERE email=%s", (LOCAL_SUPERADMIN_EMAIL,),
        ).fetchone()["id"]
    assert read_own(release_db, target) == (membership, *account)
    with TestClient(http.app) as operator:
        token = web_session_service.web_session_service.create_session(operator_id)
        operator.cookies.set(routes.SESSION_COOKIE_NAME, token)
        history = payload(operator.get(url + "/history"))
    assert history["organization_id"] == org
    (event,) = [row for row in history["events"] if row["kind"] == "administrator_added"]
    assert (event["source_id"], event["occurred_at"], event["subject"], event["actor"]) == (
        grant["id"], grant["occurred_at"].isoformat(), account[0]["full_name"], None,
    )


@pytest.mark.parametrize(("gate", "expected"), [("paused", 401), ("revoked", 403)])
def test_self_participation_requires_active_admin_membership(own_membership, release_db, gate, expected):
    http, url, org, admin = own_membership
    set_known_details(release_db, admin)
    with release_db() as connection:
        if gate == "paused":
            connection.execute("UPDATE organizations SET is_active=FALSE WHERE id=%s", (org,))
        else:
            connection.execute("UPDATE organization_memberships SET role='member' WHERE user_id=%s", (admin,))
    before = read_own(release_db, admin)
    assert http.post(url + "/members", json={"email": EMAIL, "self_participation": True}).status_code == expected
    assert read_own(release_db, admin) == before


def test_missing_position_does_not_replace_an_existing_profile(own_membership, release_db):
    http, url, _, admin = own_membership
    with release_db() as connection:
        connection.execute("UPDATE users SET full_name='Александра Соколова' WHERE id=%s", (admin,))
        routes._upsert_org_member_profile(connection, user_id=admin, job_instructions="Сверять условия")
    _, user, profile, identity = read_own(release_db, admin)
    enrolled = payload(http.post(url + "/members", json={
        "self_participation": True, "email": EMAIL, "missing_details": {"role_description": "Инженер"},
    }))
    assert enrolled["items"][0]["admins"][0]["participant_position"] == "Инженер"
    _, updated, after_profile, after_identity = read_own(release_db, admin)
    assert updated == {**user, "job_description": "Инженер"}
    assert (after_profile, after_identity) == (profile, identity)


def test_importing_own_email_preserves_provenance(own_membership, release_db):
    http, url, _, admin = own_membership
    set_known_details(release_db, admin)
    before = read_own(release_db, admin)
    imported = payload(http.post(url + "/members/import", json={
        "csv_text": "Email,ФИО,Должность\n" + EMAIL + ",Другое имя,Другая должность",
    }))
    assert imported["imported_count"] == 1
    membership, account, profile, identity = read_own(release_db, admin)
    assert membership == {**before[0], "is_participant": True, "updated_at": membership["updated_at"]}
    assert (account, profile, identity) == before[1:]


@pytest.mark.parametrize("marker", [True, False, None, 1, "true"])
def test_mixed_self_participation_is_rejected(own_membership, release_db, marker):
    http, url, _, admin = own_membership
    before = read_own(release_db, admin)
    reply = http.post(url + "/members", json={
        "self_participation": marker, "email": EMAIL, "full_name": "Смешанный запрос",
        "role_description": "Смешанная должность", "job_instructions": "Лишнее поле",
    })
    assert reply.status_code == 422
    assert read_own(release_db, admin) == before


def test_self_member_is_available_with_bounded_collection(own_membership, release_db):
    http, url, organization_id, admin = own_membership
    set_known_details(release_db, admin)
    with release_db() as connection:
        connection.execute("""WITH fillers AS (
            INSERT INTO users(email, full_name)
            SELECT 'a-path05-' || value || '@example.test', 'Участник ' || value
            FROM generate_series(1, 501) value RETURNING id
        ) INSERT INTO organization_memberships(organization_id,user_id)
            SELECT %s,id FROM fillers""", (organization_id,))
    enrolled = payload(http.post(url + "/members", json={"self_participation": True, "email": EMAIL}))
    assert enrolled["items"][0]["admins"][0]["is_participant"] is True
    for organization in (enrolled["items"][0], payload(http.get("/users/admin/organizations"))["items"][0]):
        assert len(organization["members"]) == 500
        assert organization["members_count"] == 502
        assert sum(member["user_id"] == admin for member in organization["members"]) == 1
