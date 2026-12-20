"""Явное открытие и восстановление письменной AS через HTTP и PostgreSQL."""
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

from Api.assessment import participant_opening, storage, submission, worker
from tests.assessment_assignment_fixtures import payload
from tests.integration.test_one_reply_journey_db import drive, read, step
from tests.one_reply_stand import controlled_as, historical_one_reply_ready, one_reply_ready, or_db


pytestmark = pytest.mark.integration


def _scope(view, kind, request_id):
    case = view["current_situation"]
    return {"kind": kind, "request_id": request_id, "expected_position": view["position"],
            "situation_id": case["situation_id"], "expected_revision": case["revision"]}


def _send(s, request, status=200):
    return payload(s.owner.post(s.url + "/runtime/commands", json=request), status)


def _not_ready(s, request):
    assert _send(s, request, 409)["detail"] == "ASSESSMENT_CASE_NOT_READY"
    receipt = payload(s.owner.get(s.url + "/runtime/receipt", params={"request_id": request["request_id"]}))
    assert receipt == {"request_id": request["request_id"], "accepted": False}


def _opened(s, started_at, count):
    with s.connect() as c:
        row = storage.assessment(c, s.identity, lock=False)
        assert row["started_at"] == started_at and not row["continue_requested"]
        intervals = c.execute("SELECT kind FROM assessment_clock_intervals WHERE assessment_id=%s",
                              (s.identity,)).fetchall()
        assert [interval["kind"] for interval in intervals] == ["active"] * count
        history = c.execute("""SELECT count(*) AS opened FROM assessment_history h
            JOIN assessment_situations a USING(situation_id)
            WHERE a.assessment_id=%s AND h.kind='opened'""", (s.identity,)).fetchone()
        assert history["opened"] == count


def _fail_review(s, monkeypatch):
    drive(s, ["prepare"], controlled_as)
    with monkeypatch.context() as one_attempt:
        one_attempt.setattr(worker, "MAX_ATTEMPTS", 1)
        drive(s, ["review"], lambda _request, _job: {"content": "не JSON"})


def test_ready_only_open_and_recover_second_situation(one_reply_ready, monkeypatch):
    s = one_reply_ready
    preparing = read(s)
    assert preparing["participant_opening"] == participant_opening.CONTRACT
    assert preparing["state"] == "preparing" and "start" not in preparing["allowed_actions"]
    assert preparing["calendar_deadline"] is None and preparing["remaining_seconds"] == 7200
    premature_start = _scope(preparing, "start", "premature-start")
    _not_ready(s, premature_start)
    _opened(s, None, 0)

    s.clock.now += timedelta(days=4)
    drive(s, ["prepare", "review"], controlled_as)
    ready = read(s)
    assert ready["state"] == "ready" and "start" in ready["allowed_actions"]
    assert ready["calendar_deadline"] is None and ready["current_situation"]["materials"] == []
    assert ready["current_situation"]["revision"] > premature_start["expected_revision"]
    assert _send(s, premature_start, 409)["detail"] == "ASSESSMENT_REVISION_CONFLICT"
    _opened(s, None, 0)
    start = _scope(ready, "start", "explicit-start")
    for fields, error in (
        ({"situation_id": None}, "ASSESSMENT_SITUATION_SCOPE_CONFLICT"),
        ({"situation_id": str(uuid4())}, "ASSESSMENT_SITUATION_SCOPE_CONFLICT"),
        ({"expected_revision": None}, "ASSESSMENT_REVISION_CONFLICT"),
        ({"expected_revision": start["expected_revision"] + 1}, "ASSESSMENT_REVISION_CONFLICT"),
        ({"kind": "next"}, "ASSESSMENT_START_STATE_INVALID"),
    ):
        assert _send(s, {**start, **fields}, 409)["detail"] == error
    opened_at = s.clock.now
    active = _send(s, start)
    assert _send(s, start) == active
    assert _send(s, {**start, "request_id": "second-start"}, 409)["detail"] == "ASSESSMENT_START_STATE_INVALID"
    assert active["state"] == "active" and "previous_situation" not in active
    assert datetime.fromisoformat(active["calendar_deadline"]) == opened_at + timedelta(hours=72)
    _opened(s, opened_at, 1)

    s.clock.now += timedelta(seconds=11)
    answer = "  Синтетический ответ 🚀\nс сохранением пробелов.  "
    between = step(s, "submit", 0, text=answer)
    first = active["current_situation"]
    previous = {"situation_id": first["situation_id"], "position": 0, "state": "closed",
                "close_reason": submission.TEXT, "case_id": first["case_id"], "case_version": first["case_version"],
                "materials": first["materials"], "accepted_reply": answer}
    assert between["previous_situation"] == previous
    assert between["closed_situations"] == between["accepted_answers"] == 1
    assert between["state"] == "between" and "next" not in between["allowed_actions"]
    premature_next = _scope(between, "next", "premature-next")
    _not_ready(s, premature_next)
    assert s.admin.get(s.url + "/runtime").status_code == 404
    assert s.signed_in(None).get(s.url + "/runtime").status_code == 401

    _fail_review(s, monkeypatch)
    s.clock.now += timedelta(minutes=5)
    reloaded = payload(s.signed_in(s.participant).get(s.url + "/runtime"))
    assert reloaded["state"] == "between" and reloaded["previous_situation"] == previous
    current = reloaded["current_situation"]
    assert current["state"] == "failed" and current["materials"] == [] and current["draft"] == {}
    assert "next" not in reloaded["allowed_actions"] and "retry" in reloaded["allowed_actions"]
    assert reloaded["elapsed_seconds"] == 11 and reloaded["remaining_seconds"] == 7189
    failed_next = _scope(reloaded, "next", "failed-next")
    _not_ready(s, failed_next)
    retry = {**_scope(reloaded, "retry", "retry-second"), **reloaded["retry_target"]}
    for field, error in (
        ("situation_id", "ASSESSMENT_SITUATION_SCOPE_CONFLICT"),
        ("expected_revision", "ASSESSMENT_REVISION_CONFLICT"),
        ("work_id", "ASSESSMENT_RECOVERY_SCOPE_CONFLICT"),
        ("failure_version", "ASSESSMENT_RECOVERY_SCOPE_CONFLICT"),
    ):
        missing = {key: value for key, value in retry.items() if key != field}
        assert _send(s, missing, 409)["detail"] == error
    for changes, error in (
        ({"situation_id": first["situation_id"]}, "ASSESSMENT_SITUATION_SCOPE_CONFLICT"),
        ({"expected_revision": retry["expected_revision"] + 1}, "ASSESSMENT_REVISION_CONFLICT"),
        ({"work_id": str(uuid4())}, "ASSESSMENT_RECOVERY_SCOPE_CONFLICT"),
        ({"failure_version": retry["failure_version"] + 1}, "ASSESSMENT_RECOVERY_SCOPE_CONFLICT"),
    ):
        assert _send(s, {**retry, **changes}, 409)["detail"] == error
    assert read(s)["retry_target"] == reloaded["retry_target"]
    queued = _send(s, retry)
    assert queued["recovery_receipt"] == _send(s, retry)["recovery_receipt"]
    assert queued["current_situation"]["state"] == "preparing" and "next" not in queued["allowed_actions"]

    s.clock.now += timedelta(seconds=17)
    drive(s, ["review"], controlled_as)
    ready = read(s)
    assert ready["state"] == "between" and ready["previous_situation"] == previous
    assert ready["current_situation"]["state"] == "ready" and ready["current_situation"]["materials"] == []
    assert "next" in ready["allowed_actions"] and ready["remaining_seconds"] == 7189
    for stale_next in (premature_next, failed_next):
        assert ready["current_situation"]["revision"] > stale_next["expected_revision"]
        assert _send(s, stale_next, 409)["detail"] == "ASSESSMENT_REVISION_CONFLICT"
    _opened(s, opened_at, 1)

    advanced = _send(s, _scope(ready, "next", "explicit-next"))
    assert advanced["current_situation"]["state"] == "active" and advanced["current_situation"]["materials"]
    assert "previous_situation" not in advanced and advanced["calendar_deadline"] == active["calendar_deadline"]
    _opened(s, opened_at, 2)
    s.clock.now += timedelta(seconds=7)
    second_answer = "Проверю сроки по второй ситуации."
    second = step(s, "submit", 1, text=second_answer)
    assert second["previous_situation"]["accepted_reply"] == second_answer
    assert second["closed_situations"] == second["accepted_answers"] == 2
    drive(s, ["prepare", "review"], controlled_as)
    step(s, "next", 2)
    empty = step(s, "submit", 2, text="")
    assert empty["previous_situation"]["close_reason"] == submission.EMPTY
    assert empty["previous_situation"]["accepted_reply"] is None
    assert empty["closed_situations"] == 3 and empty["accepted_answers"] == 2
    assert empty["elapsed_seconds"] == 18 and empty["remaining_seconds"] == 7182
    assert payload(s.signed_in(s.participant).get(s.url + "/runtime"))["previous_situation"] == (
        empty["previous_situation"])

    s.clock.now = opened_at + timedelta(hours=72)
    expired = read(s)
    assert expired["state"] == "collection_closed" and expired["close_reason"] == "calendar_deadline"
    assert expired["closed_situations"] == 3 and expired["elapsed_seconds"] == 18
    assert "previous_situation" not in expired


def test_working_budget_closes_active_case_without_accepting_draft(one_reply_ready):
    s = one_reply_ready
    drive(s, ["prepare", "review"], controlled_as)
    step(s, "start", 0)
    s.clock.now += timedelta(seconds=1)
    assert step(s, "submit", 0, text="Проверю первый вариант.")["accepted_answers"] == 1
    drive(s, ["prepare", "review"], controlled_as)
    second = step(s, "next", 1)
    current = second["current_situation"]
    text = "Синтетический черновик второй ситуации."
    draft = payload(s.owner.put(s.url + f'/runtime/{current["situation_id"]}/draft', json={
        "expected_version": current["draft"].get("version", 0), "expected_revision": current["revision"],
        "edit_id": str(uuid4()), "text": text,
    }))
    s.clock.now += timedelta(seconds=7198)
    before = read(s)
    assert before["state"] == "active" and before["remaining_seconds"] == 1
    s.clock.now += timedelta(seconds=1)
    late = _send(s, {**_scope(before, "submit", "after-budget"), "text": text,
                     "confirmation": "answer", "expected_state": "active", "draft_version": draft["version"]}, 409)
    assert late["detail"] == "ASSESSMENT_COLLECTION_CLOSED"
    closed = late["runtime"]
    assert closed["close_reason"] == "time_budget" and closed["remaining_seconds"] == 0
    assert closed["elapsed_seconds"] == 7200 and closed["closed_situations"] == 2
    assert closed["accepted_answers"] == 1
    receipt = payload(s.owner.get(s.url + "/runtime/receipt", params={"request_id": "submit-0"}))
    assert receipt == {"request_id": "submit-0", "accepted": True, "kind": "submit"}
    with s.connect() as c:
        history = storage.history(c, current["situation_id"])
    assert all(event["kind"] != "turn" for event in history)


def test_historical_pending_start_still_opens_after_review(historical_one_reply_ready):
    s = historical_one_reply_ready
    preparing = read(s)
    assert "participant_opening" not in preparing and "start" in preparing["allowed_actions"]
    waiting = _send(s, {"kind": "start", "request_id": "legacy-start", "expected_position": 0})
    assert waiting["state"] == "waiting" and waiting["calendar_deadline"] is None
    drive(s, ["prepare", "review"], controlled_as)
    active = read(s)
    assert active["state"] == "active" and active["current_situation"]["materials"]
    assert active["current_situation"]["revision"] == preparing["current_situation"]["revision"]
    assert "previous_situation" not in active and "closed_situations" not in active
    _opened(s, s.clock.now, 1)


def test_withdrawal_resolves_uncertain_opening_and_retry(one_reply_ready, monkeypatch):
    s = one_reply_ready
    second_tab = s.signed_in(s.participant)
    withdraw_url = s.url + "/runtime/receipt/withdraw"
    receipt_url = s.url + "/runtime/receipt"

    def settle(view, kind, expected_error):
        lost = _scope(view, kind, f"lost-{kind}")
        if kind == "retry":
            lost.update(view["retry_target"])
        lookup = {"request_id": lost["request_id"]}
        assert payload(s.owner.get(receipt_url, params=lookup)) == {**lookup, "accepted": False}
        withdrawn = {**lookup, "accepted": False, "withdrawn": True}
        assert payload(second_tab.post(withdraw_url, json=lookup)) == withdrawn
        assert _send(s, lost, 409)["detail"] == expected_error
        assert payload(s.owner.get(receipt_url, params=lookup)) == withdrawn
        assert payload(second_tab.post(withdraw_url, json=lookup)) == withdrawn
        refreshed = read(s)
        assert refreshed["state"] == view["state"] and refreshed["current_situation"] == view["current_situation"]
        assert kind in refreshed["allowed_actions"]

        fresh = {**lost, "request_id": f"fresh-{kind}"}
        result = payload(second_tab.post(s.url + "/runtime/commands", json=fresh))
        accepted = {"request_id": fresh["request_id"], "accepted": True, "kind": kind}
        assert payload(s.owner.post(withdraw_url, json={"request_id": fresh["request_id"]})) == accepted
        assert payload(s.owner.get(receipt_url, params={"request_id": fresh["request_id"]})) == accepted
        assert _send(s, fresh) == result
        return result

    drive(s, ["prepare", "review"], controlled_as)
    first = settle(read(s), "start", "ASSESSMENT_COMMAND_WITHDRAWN")
    assert first["state"] == "active"
    opened_at = s.clock.now
    _opened(s, opened_at, 1)

    step(s, "submit", 0, text="Проверю сроки по первой ситуации.")
    _fail_review(s, monkeypatch)
    retried = settle(read(s), "retry", "ASSESSMENT_ACTION_IDEMPOTENCY_CONFLICT")
    assert retried["current_situation"]["state"] == "preparing"
    _opened(s, opened_at, 1)
    with s.connect() as c:
        receipts = c.execute("SELECT request_id FROM assessment_recovery_receipts WHERE assessment_id=%s",
                             (s.identity,)).fetchall()
        assert receipts == [{"request_id": "fresh-retry"}]

    drive(s, ["review"], controlled_as)
    second = settle(read(s), "next", "ASSESSMENT_COMMAND_WITHDRAWN")
    assert second["state"] == "active" and second["current_situation"]["position"] == 1
    _opened(s, opened_at, 2)
