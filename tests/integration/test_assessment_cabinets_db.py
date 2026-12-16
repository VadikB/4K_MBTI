"""Приёмка чтения текущей Assessment через два кабинета и штатный HTTP."""

from uuid import uuid4

import pytest

from Api.assessment import current, storage
from tests.assessment_assignment_fixtures import payload, release_db  # noqa: F401
from tests.integration.test_assessment_recovery_db import recovery_scenario, scenario, s02_open_first  # noqa: F401


pytestmark = pytest.mark.integration


def _stage(client, assigned):
    organizations = payload(client.get("/users/admin/organizations"))["items"]
    org = next(item for item in organizations if item["id"] == assigned.organization)
    member = next(item for item in org["members"] if item["user_id"] == assigned.participant)
    return member["assessment_stages"]["specialist-pilot"]


def _cabinet(assigned):
    return payload(assigned.owner.get(f"/users/{assigned.participant}/session-bootstrap"))["dashboard"]


def test_cabinet_projection_ignores_legacy_runtime_and_rechecks_membership(scenario):
    class AssessmentOnly:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, query, params=()):
            assert not any(table in query.lower() for table in (
                "m5_cycles", "m5_cycle_sessions", "m5_assessment_situations", "m7_route_positions",
            )), query
            return self.connection.execute(query, params)

    with scenario.connect() as connection:
        assert connection.execute("SELECT count(*) AS total FROM m5_cycles").fetchone()["total"] == 0
        expected = current.owned(AssessmentOnly(connection), scenario.participant)
        assert len(expected) == 1
        assert expected[0]["assessment_id"] == scenario.identity
        assert expected[0]["status"] == "active"
        assert expected[0]["progress"] == {"completed": 0, "closed": 0, "presented": 1, "planned": 9}
        row = storage.assessment(connection, scenario.identity, lock=False)
        connection.execute("""INSERT INTO m5_cycles
            (cycle_id,owner_user_id,organization_id,assignment_id,personalized_profile_id,
             profile_ref_json,selected_role_ref_json,target_set_json,target_set_checksum,time_budget_seconds,
             calendar_window_seconds,parameter_sources_json,usage_scope,status,created_by)
            VALUES(%s,%s,%s,%s,%s,'{}','{}','{}','synthetic',1,1,'{}','assessment','prepared',%s)""",
            (uuid4(), scenario.participant, scenario.organization, scenario.assignment, row["profile_id"], scenario.participant))
        assert current.owned(AssessmentOnly(connection), scenario.participant) == expected
        assert current.owned(AssessmentOnly(connection), scenario.operator) == []

    [card] = _cabinet(scenario)["current_assessments"]
    assert (card["assessment_id"], card["assignment_id"], card["status"]) == (
        scenario.identity, scenario.assignment, "active",
    )
    for key in ("assessment_id", "assignment_id", "status"):
        assert _stage(scenario.admin, scenario)[key] == card[key]
    assert scenario.admin.get(scenario.url + "/runtime").status_code == 404
    assert scenario.admin.get(f"/users/{scenario.participant}/journey-state").status_code == 403
    with scenario.connect() as connection:
        connection.execute("UPDATE organizations SET is_active=FALSE WHERE id=%s", (scenario.organization,))
    with scenario.connect() as connection:
        assert current.owned(AssessmentOnly(connection), scenario.participant) == []
    assert scenario.owner.get(f"/users/{scenario.participant}/session-bootstrap").status_code == 401
    assert scenario.owner.get(scenario.url + "/runtime").status_code == 401
    assert scenario.owner.get(scenario.url + "/runtime/receipt", params={"request_id": "s02-start"}).status_code == 401


def test_start_accepted_before_first_presentation_is_not_between(release_db, monkeypatch):
    with recovery_scenario(release_db, monkeypatch, open_first=False) as assigned:
        [card] = _cabinet(assigned)["current_assessments"]
        assert card["status"] == "preparing" and card["calendar_deadline"] is None
        assert _stage(assigned.admin, assigned)["can_cancel"] is True
        started = payload(assigned.owner.post(assigned.url + "/runtime/commands", json={
            "request_id": "adm03-start-before-admission", "kind": "start", "expected_position": 0,
        }))
        assert started["state"] == "waiting"
        [card] = _cabinet(assigned)["current_assessments"]
        assert card["status"] == "waiting" and not card["between_situations"]
        assert card["presented_cases"] == 0 and card["calendar_deadline"] is None
        stage = _stage(assigned.admin, assigned)
        assert stage["code"] == "starting" and stage["start_accepted"] and not stage["can_cancel"]
        cancelled = assigned.admin.post(
            f"/users/admin/organizations/{assigned.organization}/assessment-assignments/{assigned.assignment}/cancel",
            json={"operation_id": "adm03-after-accepted-start"},
        )
        assert cancelled.status_code == 409, cancelled.text
        assert assigned.owner.get(assigned.url + "/runtime").json()["state"] == "waiting"
