"""Org-admin self-enrollment through the regular member HTTP endpoint."""

from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from Api import auth_service, routes, web_session_service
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
        assert blocked.json()["detail"] == "ASSIGNMENT_QUESTIONNAIRE_NOT_CONFIRMED"
        assert snapshot(admin) == {**after, "membership": [after_membership]}

        promoted = payload(platform.post(url + "/admins", json={"email": COLLEAGUE}))
        organization = next(item for item in promoted["items"] if item["id"] == org)
        assert any(row["user_id"] == participant and row["is_participant"] for row in organization["admins"])
        existing = snapshot(participant)
        assert colleague.post(url + "/members", json={**command, "email": COLLEAGUE}).status_code == 200
        assert snapshot(participant) == existing
