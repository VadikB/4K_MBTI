"""Приёмка чтения текущей Assessment через два кабинета и штатный HTTP."""

from uuid import uuid4

import pytest

from Api.assessment import current, storage
from tests.assessment_assignment_fixtures import payload, publish_cabinet_program_successor, release_db  # noqa: F401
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


def test_assignment_read_and_prepare_require_membership_in_its_organization(scenario):
    path = f"/users/assessment/assignments/{scenario.assignment}"
    assert payload(scenario.owner.get(path + "/assessment"))["assessment_id"] == scenario.identity
    with scenario.connect() as connection:
        other = connection.execute("""INSERT INTO organizations (code,name)
            VALUES('legacy02-other','Другая организация') RETURNING id""").fetchone()["id"]
        connection.execute("""UPDATE organization_memberships SET organization_id=%s
            WHERE organization_id=%s AND user_id=%s""", (other, scenario.organization, scenario.participant))
    owner = scenario.signed_in(scenario.participant)
    assert owner.get(path + "/assessment").status_code == 404
    assert owner.post(path + "/prepare").status_code == 404
    assert owner.get(scenario.url + "/runtime").status_code == 404


def test_admin_history_keeps_old_assignment_metadata_without_an_execution_stage(scenario):
    with scenario.connect() as connection:
        historical = connection.execute("""
            INSERT INTO organization_assessment_assignments
                (organization_id, recipient_user_id, assignment_ref, created_by_user_id,
                 questionnaire_revision_id, status, operation_id, request_fingerprint, revoked_at)
            SELECT organization_id, recipient_user_id, assignment_ref, created_by_user_id,
                   questionnaire_revision_id, 'revoked', 'historical-assignment', 'synthetic', NOW()
            FROM organization_assessment_assignments WHERE id=%s
            RETURNING id
        """, (scenario.assignment,)).fetchone()["id"]
        connection.execute("""
            INSERT INTO organization_assessment_source_bindings
                (assignment_id, questionnaire_revision_id, assessment_configuration_id,
                 role_profile_version_id, assigned_by_user_id, operation_id)
            SELECT %s, questionnaire_revision_id, assessment_configuration_id, role_profile_version_id,
                   assigned_by_user_id, 'historical-binding'
            FROM organization_assessment_source_bindings WHERE assignment_id=%s ORDER BY id DESC LIMIT 1
        """, (historical, scenario.assignment))

    organizations = payload(scenario.admin.get("/users/admin/organizations"))["items"]
    org = next(item for item in organizations if item["id"] == scenario.organization)
    member = next(item for item in org["members"] if item["user_id"] == scenario.participant)
    history = {item["assignment_id"]: item for item in member["assessment_history"]}
    assert history[historical]["assignment_status"] == "revoked"
    assert history[historical]["cycle_id"] is None
    assert history[scenario.assignment]["assessment_id"] == scenario.identity
    stage = member["assessment_stages"]["specialist-pilot"]
    assert (stage["assessment_id"], stage["assignment_id"]) == (scenario.identity, scenario.assignment)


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


@pytest.mark.parametrize("scenario", ["specialist", "student"], indirect=True)
def test_connected_successor_never_uses_another_program_versions_assessment(scenario):
    initial, alternate = publish_cabinet_program_successor(scenario)
    assert (alternate["name"], alternate["assignment_ref"]) == (initial["name"], initial["assignment_ref"])
    ref = initial["assignment_ref"]
    base = f"/users/admin/organizations/{scenario.organization}"

    def organizations():
        data = payload(scenario.admin.get("/users/admin/organizations"))
        org = next(item for item in data["items"] if item["id"] == scenario.organization)
        return org, next(member for member in org["members"] if member["user_id"] == scenario.participant)

    def readiness():
        return next(item["readiness"] for item in payload(scenario.admin.get(base + "/questionnaire"))["items"]
                    if item["assignment_ref"] == ref)

    org, member = organizations()
    assert org["assessment_program"]["program_definition_id"] == initial["id"]
    stage = member["assessment_stages"][ref]
    assert (stage["assessment_id"], stage["program_definition_id"], stage["program_version"]) == (
        scenario.identity, initial["id"], initial["version"],
    )
    assert readiness()["roles"]["ready"] == 1

    changed = payload(scenario.platform.put(base + "/assessment-program", json={
        "program_definition_id": alternate["id"], "operation_id": "adm03-version-switch",
    }))
    assert changed["connection"]["program_definition_id"] == alternate["id"]
    [card] = _cabinet(scenario)["current_assessments"]
    assert (card["assessment_id"], card["assignment_id"], card["status"]) == (
        scenario.identity, scenario.assignment, "active",
    )
    assert (card["program_definition_id"], card["program_version"]) == (initial["id"], initial["version"])
    assert payload(scenario.owner.get(scenario.url + "/runtime"))["assessment_id"] == scenario.identity
    org, member = organizations()
    assert org["assessment_program"]["program_definition_id"] == alternate["id"]
    assert ref not in member["assessment_stages"], member["assessment_stages"]
    assert ref in member["assessment_assignments"]
    [history] = member["assessment_history"]
    assert (history["program_definition_id"], history["program_version"], history["assignment_id"]) == (
        initial["id"], initial["version"], scenario.assignment,
    )
    selected = readiness()
    assert selected["program_definition_id"] == alternate["id"]
    assert selected["program_version"] == alternate["version"]
    assert selected["assessment_states"] == {}
    assert selected["roles"]["total"] == selected["roles"]["ready"] == 0

    blocked = scenario.admin.post(base + "/assessment-assignments", json={
        "assignment_ref": ref, "user_ids": [scenario.participant], "program_definition_id": alternate["id"],
        "operation_id": "adm03-version-block-existing",
    })
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"] == "ASSESSMENT_ASSIGNMENT_PROGRAM_FROZEN"

    with scenario.connect() as connection:
        assert connection.execute("""SELECT program_definition_id FROM assessments WHERE assessment_id=%s""",
                                  (scenario.identity,)).fetchone()["program_definition_id"] == initial["id"]
        new_participant = connection.execute(
            "INSERT INTO users(email) VALUES('adm03-version-new@example.test') RETURNING id"
        ).fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships
            (organization_id,user_id,role,admission_source) VALUES(%s,%s,'member','admin_add')""",
            (scenario.organization, new_participant))
    [assigned_b] = payload(scenario.admin.post(base + "/assessment-assignments", json={
        "assignment_ref": ref, "user_ids": [new_participant], "program_definition_id": alternate["id"],
        "operation_id": "adm03-version-new-participant",
    }))["items"]
    assert assigned_b["status"] == "assigned" and assigned_b["assignment_id"] != scenario.assignment
    org, member = organizations()
    assert ref not in member["assessment_stages"]
    new_member = next(item for item in org["members"] if item["user_id"] == new_participant)
    new_stage = new_member["assessment_stages"][ref]
    assert (new_stage["program_definition_id"], new_stage["assignment_id"]) == (
        alternate["id"], assigned_b["assignment_id"],
    )
    assert readiness()["assessment_states"] == {"awaiting_profile": 1}
