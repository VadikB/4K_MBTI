"""Проверка старого запроса после замены одной редакции Student другой."""
from copy import deepcopy
from dataclasses import replace

import pytest

from Api.pilot_plan_admission import checksum
from tests.integration.test_assessment_program_assignment_http_db import (
    assignment_context, assessment_programs, release_db, pytestmark,
    TestClient, sign_in, connect_program, confirm_questionnaire, assignment_pins,
    receipt, payload, table_snapshot, reject_stale_assignment,
)


def publish_earlier_student(connection, current, *, role_id, publisher):
    """Опубликовать синтетическую 0.9 со снимком именно этой редакции."""
    previous = deepcopy(current)
    previous["version"] = "0.9"
    snap = previous["source_refs_json"]["pilot_plan_admission"]
    snapshot_review = snap["review"]
    snapshot_review["payload"]["release_program"]["version"] = previous["version"]
    snapshot_review["proposal_payload_checksum"] = checksum(snapshot_review["payload"])
    snap["snapshot_checksum"] = checksum({k: v for k, v in snap.items() if k != "snapshot_checksum"})
    return assessment_programs.publish_definition(
        connection, program=previous, role_ids=[role_id], publisher_user_id=publisher,
    )


@pytest.mark.parametrize('assignment_context', ['student'], indirect=True)
@pytest.mark.parametrize('retire', [True, False])
def test_stale_student_form_after_switch(assignment_context, release_db, retire):
    ctx = assignment_context
    current = ctx.program
    with release_db() as db:
        earlier = publish_earlier_student(db, current, role_id=ctx.role_id, publisher=ctx.publisher)
        other_org = db.execute("""INSERT INTO organizations(code,name)
            VALUES('student-other', 'Синтетический соседний университет') RETURNING id""").fetchone()["id"]
    with TestClient(ctx.app) as admin, TestClient(ctx.app) as root:
        sign_in(admin, ctx.administrator)
        sign_in(root, ctx.publisher)
        # Выбор 1.0 в другой организации не делает первую выдачу 0.9 неоднозначной.
        connect_program(root, replace(ctx, organization=other_org), current["id"], "choose-other-stud")
        connect_program(root, ctx, earlier["id"], "choose-initial-stud")
        confirm_questionnaire(admin, ctx)
        initial = {"assignment_ref": current["assignment_ref"], "role_profile_version_id": ctx.role_id,
                   "user_ids": [ctx.participants[0]], "operation_id": "initial-study-form"}
        saved = payload(admin.post(ctx.assign_path, json=initial))
        assert saved["items"][0]["status"] == "assigned"
        pins = assignment_pins(release_db, ctx.organization, initial["operation_id"])
        assert [row["program_definition_id"] for row in pins] == [earlier["id"]]
        cmd = {**initial, "user_ids": [ctx.participants[1]], "operation_id": "old-study-form"}
        connect_program(root, ctx, current["id"], "choose-new-stud")
        if retire:
            with release_db() as db:
                db.execute("UPDATE assessment_program_definitions SET status='retired' WHERE id=%s", (earlier['id'],))
        # Квитанция относится к исходной выдаче, в том числе после снятия 0.9.
        before = table_snapshot(release_db)
        assert payload(admin.post(ctx.assign_path, json=initial)) == saved
        assert payload(receipt(admin, ctx, initial)) == saved
        assert assignment_pins(release_db, ctx.organization, initial["operation_id"]) == pins
        assert table_snapshot(release_db) == before
        reject_stale_assignment(admin, ctx, cmd, release_db)
        reject_stale_assignment(admin, ctx, {**cmd, "program_definition_id": earlier["id"]}, release_db)
        corrected = {**cmd, "program_definition_id": current["id"]}
        accepted = payload(admin.post(ctx.assign_path, json=corrected))
        assert accepted["items"][0]["status"] == "assigned"
        accepted_rows = assignment_pins(release_db, ctx.organization, cmd["operation_id"])
        assert [r["program_definition_id"] for r in accepted_rows] == [current["id"]]
        committed = table_snapshot(release_db)
        assert payload(admin.post(ctx.assign_path, json=corrected)) == accepted
        assert payload(receipt(admin, ctx, corrected)) == accepted
        assert assignment_pins(release_db, ctx.organization, cmd["operation_id"]) == accepted_rows
        assert table_snapshot(release_db) == committed
