import json
import os

import pytest

from Api import cycle_review_publication as publication, cycle_review_store as store
from Api.product_cycle_preparation_queue import ASSIGNMENT_SCOPE_CHANGED
from tests.integration.test_specialist_pilot_release_db import (
    ROOT,
    _confirm_specialist_profile,
    opened_specialist_pilot,
    release_db,
)


MARKED = {"mode": "advisory", "internal_run": True, "stop_before_claim": True}
UNMARKED = {"mode": "advisory", "stop_before_claim": True}
SOURCES_REQUIRED = "W02_ASSIGNMENT_SOURCES_REQUIRED"
PROFILE_SCOPE_MISMATCH = "W02_PROFILE_ASSIGNMENT_SCOPE_MISMATCH"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("opened_specialist_pilot", "resume_at", "original_message"),
    [
        pytest.param(MARKED, "cancel", ASSIGNMENT_SCOPE_CHANGED, id="after-cancel"),
        pytest.param(MARKED, "assignment", SOURCES_REQUIRED, id="before-new-profile"),
        pytest.param(MARKED, "profile", PROFILE_SCOPE_MISMATCH, id="after-new-profile"),
        pytest.param(UNMARKED, "profile", PROFILE_SCOPE_MISMATCH, id="unmarked-after-new-profile"),
    ],
    indirect=["opened_specialist_pilot"],
)
def test_old_worker_finishes_before_replacement_preparation(
    release_db, opened_specialist_pilot, resume_at, original_message,
):
    pilot = opened_specialist_pilot
    old_job = pilot.worker._claim()
    old_operation = pilot.operation_id
    assert old_job["operation_id"] == old_operation
    old_path = f"/users/assessment/cycles/preparation/{old_operation}"
    assert pilot.client.get(old_path).json()["status"] == "running"

    cancelled = pilot.administrator.post(
        f"{pilot.admin_path}/assessment-assignments/{pilot.assignment_id}/cancel",
        json={"operation_id": "cancel-assignment-before-worker-finishes"},
    )
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "revoked", cancelled.text
    if resume_at == "cancel":
        pilot.worker._process(old_job)

    assigned = pilot.administrator.post(pilot.admin_path + "/assessment-assignments", json={
        **pilot.assignment_payload, "operation_id": "assign-before-old-preparation-finishes",
    })
    assert assigned.status_code == 200, assigned.text
    replacement = assigned.json()["items"][0]
    new_assignment = replacement["assignment_id"]
    assert replacement["status"] == "assigned" and new_assignment != pilot.assignment_id
    if resume_at == "assignment":
        pilot.worker._process(old_job)

    successor_marker = "Контрольная фраза только нового назначения."
    acquaintance = _confirm_specialist_profile(pilot.client, pilot.participant_id, answer_suffix=" " + successor_marker)
    if resume_at == "profile":
        pilot.worker._process(old_job)

    with release_db() as connection:
        old = connection.execute("""SELECT status, error_code, error_message, attempts
            FROM product_cycle_preparation_operations WHERE operation_id=%s""", (old_operation,)).fetchone()
    assert old["status"] == "failed" and old["attempts"] == 1
    assert old["error_message"] == original_message

    new_operation = "prepare-after-old-worker-finishes"
    requested = pilot.client.post("/users/assessment/cycles/prepare", json={
        "idempotency_key": new_operation, "selected_skills": ["K1", "K2", "K3", "K4"],
    })
    assert requested.status_code == 202, requested.text
    new_job = pilot.worker._claim()
    assert new_job["operation_id"] == new_operation
    pilot.worker._process(new_job)
    completed = pilot.client.get(f"/users/assessment/cycles/preparation/{new_operation}")
    assert completed.status_code == 200 and completed.json()["status"] == "completed", completed.text
    visit = pilot.client.get(acquaintance).json()
    assert visit["assignment_id"] == new_assignment
    new_cycle = visit["prepared_plan"]["cycle_id"]
    started = pilot.client.post("/users/assessment/cycles/start", json={
        "cycle_id": new_cycle, "idempotency_key": "start-after-old-worker-finishes",
    })
    assert started.status_code == 201 and started.json()["runtime"]["current_situation"]["status"] == "active", started.text

    assert publication.publish_pending(release_db) == int(pilot.internal_run is not None)
    assert publication.publish_pending(release_db) == 0
    with release_db() as connection:
        files = connection.execute("SELECT run_no, version FROM internal_cycle_review_files").fetchall()
        if not pilot.internal_run:
            assert old["error_code"] == "ValueError"
            assert files == []
            return
        run_no, actor = pilot.internal_run["run_no"], pilot.internal_run["actor"]
        assert files == [{"run_no": run_no, "version": 1}]
        history = publication.history(connection, actor, run_no)
        saved = publication.export(connection, actor, run_no, version=1)
        rebuilt = publication.rebuild(connection, actor, run_no, version=1)
        record = connection.execute("""SELECT c.body FROM internal_cycle_review_files f
            JOIN internal_cycle_review_content c ON c.run_no=f.run_no AND c.sha256=f.snapshot_sha256
            WHERE f.run_no=%s AND f.version=1""", (run_no,)).fetchone()

    assert history["assignment_id"] == pilot.assignment_id and history["cycle_id"] is None
    assert [version["version"] for version in history["versions"]] == [1]
    assert rebuilt["html"] == saved["html"]
    state = history["state"]
    assert state["status"] == "stopped" and state["reason"] == ASSIGNMENT_SCOPE_CHANGED
    assert state["operation_id"] == old_operation and state["operation_attempt"] == 1
    assert old["error_code"] == ASSIGNMENT_SCOPE_CHANGED
    snapshot = json.loads(store.unpack(record["body"]))
    assert snapshot["state"]["reason"] == state["reason"]
    assert snapshot["state"]["attempt_token"] == str(old_job["attempt_token"])
    assert "late_source_read" not in snapshot["state"]
    assert snapshot["registration"]["assignment"]["id"] == pilot.assignment_id
    assert snapshot["report"] is None and snapshot["cycle"] is None
    assert [operation["operation_id"] for operation in snapshot["operations"]] == [old_operation]

    html = saved["html"].decode()
    assert ASSIGNMENT_SCOPE_CHANGED in html and state["explanation"] in html
    assert all(value not in html for value in (successor_marker, new_operation, new_cycle))

    if resume_at != "cancel" and (artifact_dir := os.getenv("P4K_INTERNAL_RUN_ACCEPTANCE_DIR")):
        folder = ROOT.parent / artifact_dir
        folder.mkdir(parents=True, exist_ok=True)
        stem = "replacement-before-profile" if resume_at == "assignment" else "replacement-after-profile"
        (folder / f"{stem}.html").write_bytes(saved["html"])
        receipt = {
            "run_no": run_no, "assignment_id": pilot.assignment_id, "cycle_id": None,
            "state": state, "file_version": saved["version"], "template_version": saved["template_version"],
            "sha256": saved["html_sha256"], "fixture": "synthetic", "old_operation_status": "running",
            "original_error_message": original_message, "new_operation_id": new_operation,
            "new_assignment_id": new_assignment, "replacement_started": True, "rebuilt_matches": True,
        }
        (folder / f"{stem}.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@pytest.mark.integration
@pytest.mark.parametrize("opened_specialist_pilot", [MARKED], indirect=True, ids=["marked-active"])
def test_old_worker_finishes_with_profile_mismatch_on_active_assignment(
    release_db, opened_specialist_pilot, monkeypatch,
):
    pilot = opened_specialist_pilot
    old_job = pilot.worker._claim()
    assert old_job["operation_id"] == pilot.operation_id

    def profile_mismatch(_connection, _request, **_kwargs):
        raise ValueError(PROFILE_SCOPE_MISMATCH)

    with monkeypatch.context() as simulated:
        simulated.setattr(type(pilot.worker), "_guard_request", staticmethod(profile_mismatch))
        pilot.worker._process(old_job)

    assert publication.publish_pending(release_db) == 1
    with release_db() as connection:
        active = connection.execute("""SELECT status, revoked_at
            FROM organization_assessment_assignments WHERE id=%s""", (pilot.assignment_id,)).fetchone()
        old = connection.execute("""SELECT status, error_code, error_message
            FROM product_cycle_preparation_operations WHERE operation_id=%s""", (pilot.operation_id,)).fetchone()
        history = publication.history(connection, pilot.internal_run["actor"], pilot.internal_run["run_no"])

    assert active == {"status": "active", "revoked_at": None}
    assert old == {"status": "failed", "error_code": "ValueError", "error_message": PROFILE_SCOPE_MISMATCH}
    assert [version["version"] for version in history["versions"]] == [1]
    assert history["state"]["reason"] == "ValueError"
    assert "explanation" not in history["state"]
