"""Отмена штатного назначения Specialist через HTTP на изолированной PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import pytest

from Api import assessment_assignment_cancellation
from Api.assessment import report, results, runtime, total, worker
from tests.assessment_assignment_fixtures import payload, release_db  # noqa: F401
from tests.assessment_report_fixture import ControlledReportGateway
from tests.integration.test_assessment_assignment_db import _controlled_as, _controlled_m6
from tests.integration.test_assessment_m6_db import fanout, pairs
from tests.integration.test_assessment_recovery_db import scenario  # noqa: F401
from tests.integration.test_assessment_runtime_db import drain
from tests.path_admin_browser_inputs import seed_cabinet_cycle

pytestmark = pytest.mark.integration
START = {"request_id": "adm-path-start", "kind": "start", "expected_position": 0}
DRAFT = {"expected_version": 0, "text": "Сохранённый синтетический черновик", "recipients": ["participant"]}
DIAGNOSTIC = (Path(__file__).resolve().parents[2] /
              "docs/evc/tasks/p4k-adm-path-01/revoked-started-assessments.sql")


@pytest.fixture
def s02_open_first():
    return False


def _cancel(scenario, operation_id, *, client=None, organization=None, assignment=None):
    client = scenario.admin if client is None else client
    organization = scenario.organization if organization is None else organization
    assignment = scenario.assignment if assignment is None else assignment
    return client.post(
        f"/users/admin/organizations/{organization}/assessment-assignments/{assignment}/cancel",
        json={"operation_id": operation_id},
    )


def _member(scenario, client=None):
    client = scenario.admin if client is None else client
    organizations = payload(client.get("/users/admin/organizations"))["items"]
    org, = (org for org in organizations if org["id"] == scenario.organization)
    member, = (member for member in org["members"] if member["user_id"] == scenario.participant)
    return member


def _assessment_stage(scenario, client=None):
    return _member(scenario, client)["assessment_stages"]["specialist-pilot"]


def _assignment_snapshot(scenario):
    with scenario.connect() as connection:
        return connection.execute("""
            SELECT assignment.status, assignment.revoked_at,
                   (SELECT count(*) FROM organization_assessment_cancellation_operations op
                    WHERE op.assignment_id=assignment.id) AS operations,
                   (SELECT count(*) FROM organization_assessment_assignment_audit audit
                    WHERE audit.assignment_id=assignment.id) AS audit
            FROM organization_assessment_assignments assignment WHERE assignment.id=%s
        """, (scenario.assignment,)).fetchone()


def _diagnostic_rows(scenario):
    with scenario.connect() as connection:
        connection.autocommit = True
        cursor = connection.execute(DIAGNOSTIC.read_text(encoding="utf-8"))
        assert cursor.nextset()
        return cursor.fetchall()


def _simulate_historical_revocation(scenario):
    with scenario.connect() as connection:
        # Состояние, которое оставляла прежняя успешная отмена.
        connection.execute("""
            UPDATE organization_assessment_assignments
            SET status='revoked', revoked_at=(clock_timestamp() AT TIME ZONE 'UTC') WHERE id=%s
        """, (scenario.assignment,))


def _close_revoked_preparation(scenario):
    with scenario.connect() as connection:
        work, = connection.execute("""
            SELECT id FROM assessment_work
            WHERE assessment_id=%s AND kind='prepare' AND state='queued'
        """, (scenario.identity,)).fetchall()
        scenario.clock.now = connection.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
        job = worker.claim(connection, work["id"], at=scenario.clock.now)
    assert job is not None

    def unexpected_provider(*_):
        pytest.fail("Воркер обратился к провайдеру после отзыва")

    worker.process(scenario.connect, job, unexpected_provider, at=scenario.clock.now)
    with scenario.connect() as connection:
        closed = connection.execute("""
            SELECT status, started_at, closed_at, close_reason, continue_requested, collection_json
            FROM assessments WHERE assessment_id=%s
        """, (scenario.identity,)).fetchone()
        assert connection.execute("SELECT state FROM assessment_work WHERE id=%s",
                                  (job["id"],)).fetchone()["state"] == "cancelled"
    assert closed["status"] == "collection_closed" and closed["close_reason"] == "assignment_revoked"
    assert closed["started_at"] is None and closed["continue_requested"] is False
    assert closed["collection_json"]["presented"] == []


def _prepare_first(scenario):
    assert drain(scenario.connect, provider=_controlled_as, at=scenario.clock.now) == 2
    ready = payload(scenario.owner.get(scenario.url + "/runtime"))
    assert ready["state"] == "ready" and "start" in ready["allowed_actions"]


def _send_command(scenario, command):
    return scenario.owner.post(scenario.url + "/runtime/commands", json=command)


def _start(scenario):
    started = payload(_send_command(scenario, START))
    assert started["state"] == "active" and started["assessment_id"] == scenario.identity
    return started


def _draft_request(started):
    return {**DRAFT, "expected_revision": started["current_situation"]["revision"], "edit_id": str(uuid4())}


def _assert_protected(scenario, expected_state, operation_id, *, actor=None):
    previous = _assignment_snapshot(scenario)
    stage = _assessment_stage(scenario, actor)
    assert stage["assignment_id"] == scenario.assignment
    result = _cancel(scenario, operation_id, client=actor)
    runtime = scenario.owner.get(scenario.url + "/runtime")
    current = _assignment_snapshot(scenario)
    assert (stage["can_cancel"], result.status_code, result.json().get("detail"),
            runtime.status_code, runtime.json().get("detail"), current) == (
        False, 409, "ASSIGNMENT_ALREADY_STARTED", 200, None, previous,
    )
    view = payload(runtime)
    assert view["state"] == expected_state and view["assessment_id"] == scenario.identity
    return view


def _organization_admin(scenario, acts_on_self):
    if not acts_on_self:
        return scenario.admin
    with scenario.connect() as connection:
        connection.execute("""
            UPDATE organization_memberships SET role='admin'
            WHERE organization_id=%s AND user_id=%s
        """, (scenario.organization, scenario.participant))
    return scenario.owner


@pytest.mark.parametrize("acts_on_self", [False, True], ids=["other", "self"])
def test_started_specialist_cannot_be_cancelled(scenario, acts_on_self):
    actor = _organization_admin(scenario, acts_on_self)
    _prepare_first(scenario)
    assert _assessment_stage(scenario, actor)["can_cancel"] is True
    started = _start(scenario)
    situation = started["current_situation"]["situation_id"]
    edit = _draft_request(started)
    draft = payload(scenario.owner.put(scenario.url + f"/runtime/{situation}/draft", json=edit))
    scenario.clock.now += timedelta(seconds=43)
    owner_before = payload(scenario.owner.get(scenario.url + "/runtime"))
    owner_after = _assert_protected(scenario, "active", "adm-path-after-start", actor=actor)
    assert owner_after == owner_before
    assert owner_after["current_situation"]["draft"] == draft and draft["edit_id"] == edit["edit_id"]
    assert owner_after["elapsed_seconds"] == 43
    assert datetime.fromisoformat(owner_after["calendar_deadline"]) == datetime.fromisoformat(started["calendar_deadline"])


@pytest.mark.parametrize("acts_on_self", [False, True], ids=["other", "self"])
def test_before_start_cancellation_replays_only_one_transition(scenario, acts_on_self):
    actor = _organization_admin(scenario, acts_on_self)
    if not acts_on_self:
        with scenario.connect() as connection:
            foreign = connection.execute("""
                INSERT INTO organizations(code,name) VALUES('foreign','Чужая организация') RETURNING id
            """).fetchone()["id"]
        before = _assignment_snapshot(scenario)
        assert payload(_cancel(scenario, "adm-path-foreign", organization=foreign), 403) == {
            "detail": "Organization admin access required",
        }
        assert payload(_cancel(scenario, "adm-path-wrong-scope", client=scenario.platform, organization=foreign), 404) == {
            "detail": "ASSIGNMENT_NOT_FOUND",
        }
        assert _assignment_snapshot(scenario) == before

    assert _assessment_stage(scenario, actor)["can_cancel"] is True
    receipt = payload(_cancel(scenario, "adm-path-before-start", client=actor))
    assert receipt == payload(_cancel(scenario, "adm-path-before-start", client=actor))
    assert receipt["assignment_id"] == scenario.assignment and receipt["status"] == "revoked"
    assert _assessment_stage(scenario, actor)["can_cancel"] is False
    snapshot = _assignment_snapshot(scenario)
    assert snapshot["audit"] == snapshot["operations"] == 1
    assert payload(_send_command(scenario, START), 404) == {"detail": "ASSESSMENT_NOT_AVAILABLE"}


def test_diagnostic_excludes_pre_start_cancellation_after_worker_closes_preparation(scenario):
    refused = _send_command(scenario, {**START, "expected_revision": 9})
    assert payload(refused, 409) == {"detail": "ASSESSMENT_REVISION_CONFLICT"}
    assert _assessment_stage(scenario)["can_cancel"] is True
    operation_id = "adm-path-ac4-cancel-preparation"
    receipt = payload(_cancel(scenario, operation_id))
    assert receipt["status"] == "revoked" and receipt["assignment_id"] == scenario.assignment
    before_worker = _assignment_snapshot(scenario)

    _close_revoked_preparation(scenario)

    assert payload(_cancel(scenario, operation_id)) == receipt
    assert _assignment_snapshot(scenario) == before_worker
    assert before_worker["operations"] == before_worker["audit"] == 1
    with scenario.connect() as connection:
        assert connection.execute("SELECT 1 FROM assessment_actions WHERE assessment_id=%s",
                                  (scenario.identity,)).fetchone() is None
    assert _diagnostic_rows(scenario) == []


def test_accepted_start_is_protected_while_first_situation_is_preparing(scenario):
    waiting = payload(_send_command(scenario, START))
    assert waiting["state"] == "waiting" and waiting["calendar_deadline"] is None
    _assert_protected(scenario, "waiting", "adm-path-before-presentation")
    drain(scenario.connect, provider=_controlled_as, at=scenario.clock.now)
    opened = payload(scenario.owner.get(scenario.url + "/runtime"))
    assert opened["state"] == "active" and opened["assessment_id"] == scenario.identity


@pytest.mark.parametrize("kind", ["start", "next"])
def test_diagnostic_reads_accepted_first_transition_after_preparation_is_closed(scenario, kind):
    waiting = payload(_send_command(scenario, {**START, "kind": kind}))
    assert waiting["state"] == "waiting" and waiting["calendar_deadline"] is None
    receipt = payload(scenario.owner.get(scenario.url + "/runtime/receipt",
                                         params={"request_id": START["request_id"]}))
    assert receipt["accepted"] is True and receipt["kind"] == kind

    _simulate_historical_revocation(scenario)
    _close_revoked_preparation(scenario)

    row, = _diagnostic_rows(scenario)
    assert row["runtime_id"] == scenario.identity
    assert row["revocation_phase"] == "start_accepted_before_presentation"
    assert row["runtime_status"] == "collection_closed" and row["close_reason"] == "assignment_revoked"
    assert row["started_at_utc"] is None
    assert row["start_accepted_at_utc"] < row["revoked_at_utc"] <= row["closed_at_utc"]


def test_cancellation_between_situations_processing_and_after_report(scenario):
    _prepare_first(scenario)
    started = _start(scenario)
    first = started["current_situation"]
    scenario.clock.now += timedelta(seconds=30)
    between = payload(_send_command(scenario, {
        "request_id": "adm-path-submit", "kind": "submit", "expected_position": 0,
        "situation_id": first["situation_id"], "expected_revision": first["revision"],
        "text": "Проверю условия и зафиксирую результат сверки.", "recipients": ["participant"],
    }))
    assert between["state"] == "between" and between["position"] == 1
    _assert_protected(scenario, "between", "adm-path-between")
    closed = payload(_send_command(scenario, {
        "request_id": "adm-path-finish", "kind": "finish", "expected_position": 1,
    }))
    assert closed["waiting_for_result"] and closed["close_reason"] == "participant_finished"
    with scenario.connect() as connection:
        assert results.status(connection, scenario.identity)["results_status"] == "processing"
        collection_checksum = connection.execute("""
            SELECT collection_checksum FROM assessments WHERE assessment_id=%s
        """, (scenario.identity,)).fetchone()["collection_checksum"]
    _assert_protected(scenario, "collection_closed", "adm-path-processing")

    fanout(scenario.connect)
    assert pairs(scenario.connect, _controlled_m6) > 0
    with scenario.connect() as connection:
        result = total.register(connection, scenario.identity)
        work = connection.execute("""
            SELECT id FROM assessment_work WHERE assessment_id=%s AND kind='report'
        """, (scenario.identity,)).fetchone()
        job = worker.claim(connection, work["id"], at=scenario.clock.now)
    report.process(scenario.connect, job, gateway=ControlledReportGateway())
    with scenario.connect() as connection:
        saved = results.latest_report(connection, scenario.identity)
        assert saved["results_revision_id"] == result["revision_id"]
    owned_url = f"/users/assessment/m8/reports/{saved['id']}"
    admin_url = f"/users/admin/m8-access/reports/{saved['id']}"
    before = (payload(scenario.owner.get(owned_url)), payload(scenario.admin.get(admin_url)))
    assert all(view["c67"]["skills"] for view in before)
    _assert_protected(scenario, "collection_closed", "adm-path-reported")
    assert (payload(scenario.owner.get(owned_url)), payload(scenario.admin.get(admin_url))) == before
    with scenario.connect() as connection:
        assert results.latest_report(connection, scenario.identity) == saved
        assert connection.execute("""
            SELECT collection_checksum FROM assessments WHERE assessment_id=%s
        """, (scenario.identity,)).fetchone()["collection_checksum"] == collection_checksum


def test_historical_started_generation_does_not_block_new_assignment(scenario):
    _prepare_first(scenario)
    _start(scenario)
    _simulate_historical_revocation(scenario)
    new = payload(scenario.admin.post(
        f"/users/admin/organizations/{scenario.organization}/assessment-assignments", json={
            "user_ids": [scenario.participant], "assignment_ref": "specialist-pilot",
            "operation_id": "adm-path-new-generation",
        },
    ))["items"][0]["assignment_id"]
    assert new != scenario.assignment
    member = _member(scenario)
    assert member["assessment_stages"]["specialist-pilot"]["assignment_id"] == new
    assert member["assessment_stages"]["specialist-pilot"]["can_cancel"] is True
    assert {row["assignment_id"]: row["assignment_status"] for row in member["assessment_history"]} == {
        scenario.assignment: "revoked", new: "active",
    }
    before = _assignment_snapshot(scenario)
    assert payload(_cancel(scenario, "adm-path-old-generation"), 409) == {"detail": "ASSIGNMENT_ALREADY_STARTED"}
    assert _assignment_snapshot(scenario) == before
    assert payload(_cancel(scenario, "adm-path-cancel-new", assignment=new))["assignment_id"] == new

    row, = _diagnostic_rows(scenario)
    assert (row["assignment_id"], row["runtime_id"], row["runtime_kind"]) == (
        scenario.assignment, scenario.identity, "assessment",
    )
    assert row["revocation_phase"] == "started_before_revocation"
    assert row["started_at_utc"] < row["revoked_at_utc"] and row["closed_at_utc"] is None
    assert _assignment_snapshot(scenario) == before


def test_diagnostic_distinguishes_completion_before_revocation(scenario):
    _prepare_first(scenario)
    _start(scenario)
    with scenario.connect() as connection:
        scenario.clock.now = connection.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
    closed = payload(_send_command(scenario, {**START, "request_id": "adm-path-ac4-finish", "kind": "finish"}))
    assert closed["state"] == "collection_closed" and closed["close_reason"] == "participant_finished"

    _simulate_historical_revocation(scenario)

    row, = _diagnostic_rows(scenario)
    assert row["runtime_id"] == scenario.identity and row["revocation_phase"] == "completed_before_revocation"
    assert row["started_at_utc"] <= row["closed_at_utc"] < row["revoked_at_utc"]


def test_diagnostic_marks_closed_history_without_start_evidence_as_ambiguous(scenario):
    with scenario.connect() as connection:
        # Неполная историческая запись с датой закрытия и без свидетельств начала.
        connection.execute("""
            UPDATE assessments SET status='collection_closed', closed_at=clock_timestamp()
            WHERE assessment_id=%s
        """, (scenario.identity,))
    _simulate_historical_revocation(scenario)
    row, = _diagnostic_rows(scenario)
    assert row["runtime_id"] == scenario.identity and row["revocation_phase"] == "ambiguous_history"
    assert row["closed_at_utc"] < row["revoked_at_utc"]
    assert row["started_at_utc"] is row["start_accepted_at_utc"] is None


def test_diagnostic_uses_legacy_cycle_evidence_and_requires_exact_link(scenario):
    with scenario.connect() as connection:
        profile_id = connection.execute("SELECT profile_id FROM assessments WHERE assessment_id=%s",
                                        (scenario.identity,)).fetchone()["profile_id"]
        scope = {"org": scenario.organization}
        cycle_args = (connection, scope, scenario.participant, scenario.assignment, profile_id)
        begun, _ = seed_cabinet_cycle(*cycle_args, "active")
        completed, _ = seed_cabinet_cycle(*cycle_args, "calculated")
        ambiguous, legacy_id = seed_cabinet_cycle(*cycle_args, "active")
        connection.execute("UPDATE m5_cycles SET started_at=NULL WHERE id=%s", (legacy_id,))
        seed_cabinet_cycle(*cycle_args, "prepared")
        seed_cabinet_cycle(connection, scope, scenario.participant, None, profile_id, "active")
    _simulate_historical_revocation(scenario)

    rows = _diagnostic_rows(scenario)
    assert {row["runtime_id"]: row["revocation_phase"] for row in rows} == {
        str(begun): "started_before_revocation",
        str(completed): "completed_before_revocation",
        str(ambiguous): "ambiguous_history",
    }
    assert all(row["runtime_kind"] == "legacy_cycle" and row["assignment_id"] == scenario.assignment for row in rows)


def _wait_for_assignment_lock(scenario, blocker_pid, concurrent_call):
    deadline = monotonic() + 10
    with scenario.connect() as observer:
        observer.autocommit = True
        while monotonic() < deadline:
            if observer.execute("""
                SELECT 1 FROM pg_stat_activity WHERE %s=ANY(pg_blocking_pids(pid))
            """, (blocker_pid,)).fetchone():
                return
            if concurrent_call.done():
                pytest.fail(f"Вторая операция не дождалась освобождения блокировки: {concurrent_call.result()!r}")
            sleep(0.02)
    pytest.fail("PostgreSQL не показала ожидания блокировки назначения")


@pytest.mark.parametrize("winner", ["start", "cancel"])
def test_start_and_cancel_serialize_on_the_same_assignment(scenario, winner):
    _prepare_first(scenario)
    receipt_url = scenario.url + "/runtime/receipt"
    receipt_params = {"request_id": START["request_id"]}
    with ThreadPoolExecutor(max_workers=1) as pool:
        with scenario.connect() as first:
            if winner == "start":
                command = {key: value for key, value in START.items() if key != "request_id"}
                started = runtime.command(first, scenario.identity, scenario.participant, START["request_id"],
                                          command, at=scenario.clock.now)
                assert started["state"] == "active"
                situation = started["current_situation"]["situation_id"]
                draft = runtime.draft(first, scenario.identity, scenario.participant, situation,
                                      value=_draft_request(started), at=scenario.clock.now)
                second = pool.submit(_cancel, scenario, "adm-path-race")
            else:
                cancelled = assessment_assignment_cancellation.cancel(
                    first, organization_id=scenario.organization, assignment_id=scenario.assignment,
                    actor_user_id=scenario.operator,
                    operation_id="adm-path-race",
                )
                assert cancelled["status"] == "revoked"
                second = pool.submit(_send_command, scenario, START)
            _wait_for_assignment_lock(scenario, first.info.backend_pid, second)
        rejected = second.result(timeout=10)

    if winner == "start":
        assert payload(rejected, 409) == {"detail": "ASSIGNMENT_ALREADY_STARTED"}
        assert payload(scenario.owner.get(receipt_url, params=receipt_params)) == {
            **receipt_params, "kind": "start", "accepted": True,
        }
        scenario.clock.now += timedelta(seconds=12)
        resumed = payload(scenario.owner.get(scenario.url + "/runtime"))
        assert resumed["assessment_id"] == scenario.identity and resumed["state"] == "active"
        assert resumed["current_situation"]["situation_id"] == situation
        assert resumed["current_situation"]["draft"] == draft
        assert resumed["elapsed_seconds"] == 12
        assert datetime.fromisoformat(resumed["calendar_deadline"]) == datetime.fromisoformat(started["calendar_deadline"])
        assert _assignment_snapshot(scenario) == {"status": "active", "revoked_at": None, "operations": 0, "audit": 0}
    else:
        assert payload(rejected, 404) == {"detail": "ASSESSMENT_NOT_AVAILABLE"}
        assert payload(scenario.owner.get(scenario.url + "/runtime"), 404) == {"detail": "ASSESSMENT_NOT_AVAILABLE"}
        assert payload(scenario.owner.get(receipt_url, params=receipt_params), 404) == {
            "detail": "ASSESSMENT_NOT_AVAILABLE",
        }
        snapshot = _assignment_snapshot(scenario)
        assert snapshot["revoked_at"] and snapshot["status"] == "revoked"
        assert snapshot["operations"] == snapshot["audit"] == 1
        with scenario.connect() as connection:
            assert connection.execute("""
                SELECT started_at FROM assessments WHERE assessment_id=%s
            """, (scenario.identity,)).fetchone()["started_at"] is None
            assert connection.execute("""
                SELECT 1 FROM assessment_actions WHERE assessment_id=%s AND request_id=%s
            """, (scenario.identity, START["request_id"])).fetchone() is None
