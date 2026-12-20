"""Verify that a saved Specialist 2.4 draft and plan survive addressed retirement."""
from uuid import uuid4

import pytest

from Api import assessment_program_retirement as retirement, assessment_programs as programs
from Api import m5_one_reply_catalog as bank
from Api.assessment import one_reply, storage
from scripts.release_specialist_test import publish_test_one_reply
from tests.assessment_assignment_fixtures import payload
from tests.historical_specialist import before_retirement
from tests.integration import test_one_reply_journey_db as journey
from tests.integration.test_one_reply_pr388_review_db import _confirm, w02
from tests.integration.test_one_reply_program_db import old, student
from tests.one_reply_stand import ANSWERS, controlled_as, or_db


pytestmark = pytest.mark.integration
_BASIS = "Изолированный сценарий L4"


def _retire_historical_programs(session, monkeypatch):
    with session.connect() as connection:
        one_reply.require_stand(connection)
        # Seed the historical definitions before exercising normal admission and retirement.
        with monkeypatch.context() as legacy:
            before_retirement(legacy)
            legacy.setattr(one_reply, "admission", lambda: "synthetic_only")
            ordinary_id = old(connection, session.operator)["program_id"]
            definition = connection.execute(
                "SELECT * FROM assessment_program_definitions WHERE id=%s", (ordinary_id,)
            ).fetchone()
            roles = connection.execute(
                """SELECT role_profile_version_id AS id FROM assessment_program_allowed_roles
                   WHERE program_definition_id=%s ORDER BY display_order""", (ordinary_id,)
            ).fetchall()
            programs.publish_definition(
                connection,
                program={**definition, "version": "2.3-edu", "name": "Синтетическая учебная программа"},
                role_ids=[role["id"] for role in roles],
                publisher_user_id=session.operator,
            )
        student(connection, session.operator)
        publish_test_one_reply(connection, publisher=session.operator, principal="synthetic-l4")
        decisions = {
            (bank.PROGRAM_CODE, bank.RELEASE_PROGRAM_VERSION): "keep_specialist",
            (bank.PROGRAM_CODE, "2.3-edu"): "keep_specialist_edu",
            ("student_pilot", "1.0"): "keep_student",
            (bank.PROGRAM_CODE, bank.PROGRAM_VERSION): "retire_early_specialist_24",
            (bank.PROGRAM_CODE, "2.3"): "retire_pre_24_specialist",
            (bank.PROGRAM_CODE, "1.2"): "retire_pre_24_specialist",
        }
        scope, approved = [], {}
        for row in retirement.inventory(connection)["programs"]:
            action = decisions.get((row["code"], row["version"]))
            if action is None:
                continue
            scope.append({**retirement._identity(row), "action": action, "basis": _BASIS})
            if action.startswith("keep_"):
                approved[action] = retirement._approved_identity(row)
        reviewed = retirement.preview(connection, scope=scope, approved=approved)
        assert reviewed["blockers"] == [] and reviewed["deferred"] == []

    with session.connect() as connection:
        applied = retirement.apply(connection, reviewed=reviewed, approved=approved, actor_user_id=session.operator)
        assert {session.program["program_id"], ordinary_id} <= set(applied["changed"])
    with session.connect() as connection:
        assert {row["id"] for row in programs.list_assignable(connection)} == {
            definition["id"] for definition in approved.values()
        }


def test_24_draft_and_report_across_retirement(w02, monkeypatch):
    session = w02
    _confirm(session, session.consent, ANSWERS)
    prepared = payload(session.owner.post(f"/users/assessment/assignments/{session.assignment}/prepare"))
    session.identity = prepared["assessment_id"]
    session.url = f"/users/assessment/{session.identity}"
    assert payload(session.owner.post(session.url + "/runtime/prepare"))["state"] == "preparing"
    with session.connect() as connection:
        original = storage.assessment(connection, session.identity)
        assert original["program_definition_id"] == session.program["program_id"]
        assert original["plan_json"]["program"]["version"] == bank.PROGRAM_VERSION == "2.4"

    draft_text = "Сначала проверю ограничения и подтвержу условия."
    submit = journey.submit

    def submit_after_retirement(session, current):
        if current["position"] != 0:
            return submit(session, current)
        saved = payload(session.owner.put(f"{session.url}/runtime/{current['situation_id']}/draft", json={
            "text": draft_text,
            "expected_version": current["draft"]["version"],
            "expected_revision": current["revision"],
            "edit_id": str(uuid4()),
        }))
        _retire_historical_programs(session, monkeypatch)
        session.owner = session.signed_in(session.participant)
        restored = journey.read(session)["current_situation"]
        assert restored["situation_id"] == current["situation_id"]
        assert (restored["draft"]["text"], restored["draft"]["version"]) == (draft_text, saved["version"])
        return journey.step(
            session, "submit", restored["position"], situation_id=restored["situation_id"],
            expected_revision=restored["revision"], text=restored["draft"]["text"],
        )

    # Use the shared journey's eight submissions, 40 M6 pairs and M8 publication.
    with monkeypatch.context() as opening:
        opening.setattr(journey, "submit", submit_after_retirement)
        url, report = journey.written(session, controlled_as)

    with session.connect() as connection:
        completed = storage.assessment(connection, session.identity)
        assert completed["status"] == "collection_closed"
        for field in ("assignment_id", "program_definition_id", "program_checksum", "plan_checksum", "plan_json"):
            assert completed[field] == original[field], field
        withdrawn = connection.execute(
            "SELECT status FROM assessment_program_definitions WHERE id=%s", (original["program_definition_id"],)
        ).fetchone()
        assert withdrawn["status"] == "retired"
        first_answer, = connection.execute(
            """SELECT h.text FROM assessment_history h JOIN assessment_situations s USING (situation_id)
               WHERE s.assessment_id=%s AND s.position=0 AND h.kind='turn'""", (session.identity,)
        ).fetchall()
        assert first_answer["text"] == draft_text

    assert report["assessment_id"] == session.identity
    expected_report = (report["id"], report["assessment_id"], report["results_revision_id"])
    admin_url = f"/users/admin/m8-access/reports/{report['id']}"
    for client, path in ((session.owner, url), (session.admin, admin_url)):
        saved = payload(client.get(path))
        assert (saved["id"], saved["assessment_id"], saved["results_revision_id"]) == expected_report
        pdf = client.get(path + "/pdf")
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
