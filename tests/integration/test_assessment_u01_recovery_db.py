"""Participant runtime projections and S02 recovery on an ordinary A01 assignment."""

from datetime import timedelta

import pytest

from Api.assessment import incidents, runtime, storage
from tests.assessment_assignment_fixtures import payload, release_db  # noqa: F401
from tests.integration.test_assessment_assignment_db import _controlled_as
from tests.integration.test_assessment_recovery_db import (
    ORIGINAL,
    _accept_turn,
    _current_snapshot,
    _fail,
    _operator_request,
    _process,
    _target,
    _work,
    s02_open_first,  # noqa: F401
    scenario,  # noqa: F401
)
from tests.integration.test_assessment_runtime_db import drain

pytestmark = pytest.mark.integration


def _read(scenario):
    return payload(scenario.owner.get(scenario.url + "/runtime"))


def _command(scenario, body, *, client=None):
    return (client or scenario.owner).post(scenario.url + "/runtime/commands", json=body)


def _scope(view, kind, request_id):
    situation = view["current_situation"]
    return {"request_id": request_id, "kind": kind, "expected_position": view["position"],
            "situation_id": situation["situation_id"], "expected_revision": situation["revision"]}


def _retry_target(work):
    return {"action_id": None, **_target(work)}


def _retry(scenario, view, work, request_id):
    target = _retry_target(work)
    assert view["retry_target"] == target
    assert "retry" in view["allowed_actions"]
    body = {**_scope(view, "retry", request_id), **view["retry_target"]}
    result = payload(_command(scenario, body))
    return body, result


def _verify_receipt(scenario, projection, work, actor, request_id):
    receipt = projection["recovery_receipt"]
    assert {key: receipt[key] for key in _retry_target(work)} == _retry_target(work)
    assert (receipt["assessment_id"], receipt["request_id"], receipt["status"]) == (
        scenario.identity, request_id, "queued",
    )
    with scenario.connect() as connection:
        user = scenario.participant if actor == "participant" else scenario.operator
        saved = storage.recovery_receipt(connection, scenario.identity, actor, user, request_id)
        assert saved["receipt_json"] == receipt
    return receipt


def _read_state(view):
    return tuple(view[key] for key in ("pending_action", "allowed_actions", "status_message", "retry_target"))


def _assert_active(view):
    assert view["state"] == "active"
    assert {"turn", "submit"} <= set(view["allowed_actions"])
    assert "retry" not in view["allowed_actions"]
    assert view["status_message"] == "" and view["retry_target"] is None
    assert view["pending_action"] is None


def _assert_blocked(view, action_id, state, target=None):
    assert view["pending_action"] == {"id": action_id, "state": state}
    assert {"turn", "submit"}.isdisjoint(view["allowed_actions"])
    assert ("retry" in view["allowed_actions"]) == (target is not None)
    assert view["retry_target"] == target
    message = view["status_message"]
    assert "сохран" in message.lower()
    assert "Синтетический временный отказ" not in message
    assert "attempt_token" not in str(view)


def _assert_unpresented(view, position):
    assert view["position"] == position
    situation = view["current_situation"]
    assert situation["scene"] is None and situation["assignment"] is None
    assert situation["materials"] == {} and situation["history"] == []
    assert situation["actors"] == []
    assert {"turn", "submit"}.isdisjoint(view["allowed_actions"])


def _receipt_count(scenario):
    with scenario.connect() as connection:
        return connection.execute("""SELECT count(*) AS count FROM assessment_recovery_receipts
            WHERE assessment_id=%s""", (scenario.identity,)).fetchone()["count"]


def _job_state(scenario, work):
    with scenario.connect() as connection:
        return connection.execute("SELECT state,attempt FROM assessment_work WHERE id=%s",
                                  (work["id"],)).fetchone()


def _assert_saved_once(scenario, work, action_id, original):
    with scenario.connect() as connection:
        rows = [entry for entry in storage.history(connection, work["situation_id"])
                if entry["kind"] == "turn" and entry["author"] == "participant"]
        action = connection.execute("""SELECT state,request_json,request_checksum
            FROM assessment_actions WHERE id=%s""", (action_id,)).fetchone()
        assert rows == [original]
        assert (action["state"], action["request_json"]["text"]) == ("completed", ORIGINAL)


@pytest.mark.parametrize("foreground_first", [True, False])
def test_current_and_background_recovery_project_only_current_work(scenario, monkeypatch, foreground_first):
    initial = _read(scenario)
    _assert_active(initial)
    accepted = _accept_turn(scenario)
    _assert_blocked(_read(scenario), accepted["action_id"], "pending")
    current = _fail(scenario, _work(scenario, 0, "dialogue"))
    _process(scenario, _work(scenario, 1, "prepare"))
    background = _fail(scenario, _work(scenario, 1, "review"))
    blocked = _read(scenario)
    _assert_blocked(blocked, accepted["action_id"], "failed", _retry_target(current))
    original, = (entry for entry in _current_snapshot(scenario)[2]
                 if entry["kind"] == "turn" and entry["author"] == "participant")
    assert original["text"] == ORIGINAL
    assert {item["stage"] for item in blocked["problems"]} == {"dialogue", "review"}

    # The outgoing problem registry may lag or come in either order.
    for cards in ([], list(reversed(blocked["problems"]))):
        with monkeypatch.context() as patch:
            patch.setattr(incidents, "list_active", lambda *args, **kwargs: cards)
            view = _read(scenario)
            assert _read_state(view) == _read_state(blocked)
            assert view["current_situation"] == blocked["current_situation"]

    before_invalid = _current_snapshot(scenario)
    for kind in ("turn", "submit"):
        body = {**_scope(blocked, kind, f"u01-blocked-{kind}"), "text": "Отклонённый новый ход"}
        response = _command(scenario, body)
        assert response.status_code == 409 and response.json()["detail"] == "ASSESSMENT_ACTION_PENDING"
    assert _current_snapshot(scenario) == before_invalid
    stale = {**_scope(blocked, "retry", "u01-stale-failure-version"), **blocked["retry_target"],
             "failure_version": current["attempt"] + 1}
    refusal = _command(scenario, stale)
    assert refusal.status_code == 409 and refusal.json()["detail"] == "ASSESSMENT_RECOVERY_SCOPE_CONFLICT"
    assert _read_state(refusal.json()["runtime"]) == _read_state(blocked)
    assert _receipt_count(scenario) == 0

    order = (current, background) if foreground_first else (background, current)
    for work in order:
        if work is current:
            current_view = _read(scenario)
            body, result = _retry(scenario, current_view, current, "u01-current")
            receipt = _verify_receipt(scenario, result, current, "participant", "u01-current")
            _assert_blocked(result, accepted["action_id"], "pending")
            assert _job_state(scenario, current) == {"state": "queued", "attempt": current["attempt"]}
            _process(scenario, current)
            drain(scenario.connect, provider=_controlled_as, at=scenario.clock.now)
            _assert_active(_read(scenario))
            replay_before = _current_snapshot(scenario)
            assert payload(_command(scenario, body))["recovery_receipt"] == receipt
            assert _current_snapshot(scenario) == replay_before
        else:
            before = _current_snapshot(scenario)
            current_view = _read_state(_read(scenario))
            path, body = _operator_request(scenario, background, "u01-background")
            result = payload(scenario.platform.post(path, json=body))
            _verify_receipt(scenario, result, background, "operator", "u01-background")
            assert _job_state(scenario, background) == {"state": "queued", "attempt": background["attempt"]}
            assert _read_state(_read(scenario)) == current_view
            _process(scenario, background)
            assert _current_snapshot(scenario) == before
            assert _read_state(_read(scenario)) == current_view

    assert _receipt_count(scenario) == 2
    for work in (current, background):
        assert _job_state(scenario, work) == {"state": "completed", "attempt": work["attempt"] + 1}
    ready = _read(scenario)
    assert ready["position"] == 0
    assert ready["calendar_deadline"] == initial["calendar_deadline"]
    assert ready["remaining_seconds"] <= initial["remaining_seconds"]
    _assert_saved_once(scenario, current, accepted["action_id"], original)
    ended = payload(_command(scenario, _scope(ready, "submit", "u01-finish-first")))
    assert ended["position"] == 1
    _assert_saved_once(scenario, current, accepted["action_id"], original)
    with scenario.connect() as connection:
        closed = connection.execute("""SELECT state,close_reason,final_checksum
            FROM assessment_situations WHERE situation_id=%s""", (current["situation_id"],)).fetchone()
        assert closed["state"] == "closed" and closed["close_reason"] == "explicit_submission"
        assert closed["final_checksum"]


@pytest.mark.parametrize("s02_open_first", [False])
def test_failed_first_preparation_stays_hidden_until_requested_open_can_complete(scenario):
    preparing = _read(scenario)
    _assert_unpresented(preparing, 0)
    assert "start" in preparing["allowed_actions"] and preparing["retry_target"] is None
    asked = payload(_command(scenario, _scope(preparing, "start", "u01-open-first")))
    _assert_unpresented(asked, 0)

    failed = _fail(scenario, _work(scenario, 0, "prepare"))
    blocked = _read(scenario)
    _assert_unpresented(blocked, 0)
    assert blocked["pending_action"] is None and blocked["status_message"]
    assert "start" not in blocked["allowed_actions"]
    _, queued = _retry(scenario, blocked, failed, "u01-retry-first")
    _verify_receipt(scenario, queued, failed, "participant", "u01-retry-first")
    _assert_unpresented(queued, 0)
    assert queued["retry_target"] is None
    _process(scenario, failed)
    _process(scenario, _work(scenario, 0, "review"))
    reopened = _read(scenario)
    _assert_active(reopened)
    assert reopened["position"] == 0
    assert reopened["current_situation"]["situation_id"] == str(failed["situation_id"])
    assert reopened["current_situation"]["materials"]


def test_review_failure_of_next_as_is_retryable_only_after_requesting_transition(scenario):
    _process(scenario, _work(scenario, 1, "prepare"))
    background = _fail(scenario, _work(scenario, 1, "review"))
    active = _read(scenario)
    _assert_active(active)
    assert {item["stage"] for item in active["problems"]} == {"review"}
    _accept_turn(scenario)
    drain(scenario.connect, provider=_controlled_as, at=scenario.clock.now)
    ready = _read(scenario)
    _assert_active(ready)
    between = payload(_command(scenario, _scope(ready, "submit", "u01-submit-before-next")))
    _assert_unpresented(between, 1)
    assert "next" in between["allowed_actions"] and "retry" not in between["allowed_actions"]
    assert between["status_message"] == "" and between["retry_target"] is None
    early = {**_scope(between, "retry", "u01-premature-retry"), **_retry_target(background)}
    refusal = _command(scenario, early)
    assert refusal.status_code == 409 and refusal.json()["runtime"]["retry_target"] is None
    assert _receipt_count(scenario) == 0

    asked = payload(_command(scenario, _scope(between, "next", "u01-ask-next")))
    _assert_unpresented(asked, 1)
    assert asked["pending_action"] is None and asked["status_message"]
    assert "next" not in asked["allowed_actions"]
    _, queued = _retry(scenario, asked, background, "u01-retry-requested-next")
    _verify_receipt(scenario, queued, background, "participant", "u01-retry-requested-next")
    _assert_unpresented(queued, 1)
    _process(scenario, background)
    reopened = _read(scenario)
    _assert_active(reopened)
    assert reopened["position"] == 1
    assert reopened["current_situation"]["situation_id"] == str(background["situation_id"])


@pytest.mark.parametrize("reason", ["expired", "revoked"])
def test_stale_retry_denied_for_other_actor_or_owner_after_assessment_becomes_unavailable(scenario, reason):
    accepted = _accept_turn(scenario)
    failed = _fail(scenario, _work(scenario, 0, "dialogue"))
    blocked = _read(scenario)
    _assert_blocked(blocked, accepted["action_id"], "failed", _retry_target(failed))
    request = {**_scope(blocked, "retry", "u01-no-access"), **blocked["retry_target"]}
    before_foreign = _current_snapshot(scenario)
    foreign = _command(scenario, request, client=scenario.admin)
    assert foreign.status_code == 404
    assert set(foreign.json()) == {"detail"}
    assert _current_snapshot(scenario) == before_foreign

    if reason == "expired":
        scenario.clock.now += timedelta(days=4)
        ended = _read(scenario)
        assert ended["close_reason"] == "calendar_deadline"
        assert not {"turn", "submit", "retry"}.intersection(ended["allowed_actions"])
        assert ended["retry_target"] is None
    else:
        with scenario.connect() as connection:
            connection.execute("""UPDATE organization_assessment_assignments SET status='revoked',revoked_at=%s
                WHERE id=%s""", (scenario.clock.now, scenario.assignment))
        assert scenario.owner.get(scenario.url + "/runtime").status_code == 404
        # A command which passed the HTTP route's owner precheck before revocation
        # must recheck the active assignment in its write transaction.
        with scenario.connect() as connection, pytest.raises(PermissionError, match="ASSESSMENT_NOT_AVAILABLE"):
            runtime.command(connection, scenario.identity, scenario.participant, "u01-revoked-finish",
                            {"kind": "finish", "expected_position": 0}, at=scenario.clock.now)
    before_denied = _current_snapshot(scenario) if reason == "expired" else None
    before_work = _work(scenario, 0, "dialogue")
    denied = _command(scenario, request)
    if reason == "expired":
        assert denied.status_code == 409
        assert denied.json()["detail"] == "ASSESSMENT_COLLECTION_CLOSED"
        assert denied.json()["runtime"]["retry_target"] is None
        assert _current_snapshot(scenario) == before_denied
    else:
        assert denied.status_code == 404 and set(denied.json()) == {"detail"}
    assert "recovery_receipt" not in denied.json()
    assert _work(scenario, 0, "dialogue") == before_work and _receipt_count(scenario) == 0
