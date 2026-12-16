"""ADM-PATH-05 v2 compatibility with the deployed ADM-PATH-06 grant schema."""

from fastapi.testclient import TestClient
import pytest

from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from tests.assessment_assignment_fixtures import payload, release_db
from tests.integration.test_organization_admin_history_db import (
    FIRST_ADMIN, grant_events, membership, organization_http, organization_url,
)


pytestmark = pytest.mark.integration


def grant_rows(release_db, org_id):
    with release_db() as connection:
        return connection.execute("""
            SELECT id, occurred_at, granted_by_user_id, organization_id, user_id
            FROM organization_admin_grants WHERE organization_id=%s ORDER BY id
        """, (org_id,)).fetchall()


@pytest.mark.parametrize("channel", ["explicit", "ordinary", "csv"])
def test_self_participation_keeps_original_grant_after_response_loss_and_replay(
    organization_http, release_db, channel,
):
    sign_in, (org_id, _) = organization_http
    operator = sign_in(LOCAL_SUPERADMIN_EMAIL)
    url = organization_url(org_id)
    payload(operator.post(url + "/admins", json=FIRST_ADMIN))
    before = membership(release_db, org_id, FIRST_ADMIN["email"])
    (grant,) = grant_rows(release_db, org_id)
    (event,) = grant_events(operator, org_id)
    assert event["source_id"] == grant["id"]
    assert grant["organization_id"] == org_id
    assert grant["user_id"] == before["user_id"]
    assert grant["granted_by_user_id"] == before["admitted_by_user_id"]
    assert before["is_participant"] is False
    admin = sign_in(FIRST_ADMIN["email"])

    if channel == "explicit":
        path, command = url + "/members", {
            "email": FIRST_ADMIN["email"], "self_participation": True,
            "missing_details": {"role_description": "Специалист"},
        }
    elif channel == "ordinary":
        path, command = url + "/members", {**FIRST_ADMIN, "role_description": "Специалист"}
    else:
        path, command = url + "/members/import", {
            "csv_text": "email,full_name,position\nfirst@example.test,Первый администратор,Специалист",
        }

    sent = []

    async def lose_completed_post(scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != path:
            await admin.app(scope, receive, send)
            return

        async def hold_response(message):
            sent.append(message)

        await admin.app(scope, receive, hold_response)
        raise ConnectionError("Синтетическая потеря ответа после завершения POST")

    with TestClient(lose_completed_post, cookies=admin.cookies) as unreliable:
        with pytest.raises(ConnectionError, match="Синтетическая потеря ответа"):
            unreliable.post(path, json=command)
    assert sent[0]["status"] == 200
    assert sent[-1]["type"] == "http.response.body" and not sent[-1].get("more_body")

    registry = payload(admin.get("/users/admin/organizations"))
    assert [entry["id"] for entry in registry["items"]] == [org_id]
    (own,) = registry["items"][0]["admins"]
    assert own["user_id"] == before["user_id"] and own["is_participant"] is True
    assert grant_rows(release_db, org_id) == [grant]
    assert grant_events(operator, org_id) == [event]

    replay = payload(admin.post(path, json=command))
    if channel == "csv":
        assert (replay["imported_count"], replay["skipped_count"], replay["errors"]) == (1, 0, [])
    updated = membership(release_db, org_id, FIRST_ADMIN["email"])
    assert updated == {**before, "is_participant": True, "updated_at": updated["updated_at"]}
    assert grant_rows(release_db, org_id) == [grant]
    assert grant_events(operator, org_id) == [event]
