"""Финал письменной оценки через HTTP на сохранённом состоянии PM-04."""
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

from Api.assessment import runtime, storage, submission
from tests.assessment_assignment_fixtures import payload
from tests.integration.test_one_reply_journey_db import drive, read, step
from tests.one_reply_stand import controlled_as, historical_one_reply_ready, one_reply_ready, or_db, user


pytestmark = pytest.mark.integration


def _open(s, position=0):
    drive(s, ["prepare", "review"], controlled_as)
    return step(s, "next" if position else "start", position)


def _saved_draft(s, situation, text):
    url = f'{s.url}/runtime/{situation["situation_id"]}/draft'
    edit = {"expected_version": situation["draft"].get("version", 0), "expected_revision": situation["revision"],
            "edit_id": str(uuid4()), "text": text}
    return url, edit, payload(s.owner.put(url, json=edit))


def _assert_projection(s, closed, reason, expected):
    assert closed["assessment_id"] == s.identity and closed["assignment_id"] == s.assignment
    assert closed["state"] == "collection_closed" and closed["close_reason"] == reason
    assert closed["current_situation"] is None and "previous_situation" not in closed
    assert closed["allowed_actions"] == [] and closed["pending_action"] is None
    assert closed["final_situation"] == expected
    for session in (s.owner, s.signed_in(s.participant)):
        response = session.get(s.url + "/runtime")
        assert response.headers["Cache-Control"] == "private, no-store"
        reopened = payload(response)
        assert reopened["current_situation"] is None and reopened["final_situation"] == expected
        assert reopened["state"] == "collection_closed" and reopened["close_reason"] == reason
        for field in ("assessment_id", "assignment_id", "accepted_answers", "closed_situations"):
            assert reopened[field] == closed[field]


def _final(current, reason, text=None):
    fields = ("situation_id", "position", "case_id", "case_version", "materials", "presentation")
    return {**{field: current[field] for field in fields if field in current}, "state": "closed",
            "close_reason": reason, "accepted_reply": text}


@pytest.mark.parametrize("outcome", [submission.TEXT, submission.EMPTY, submission.SKIPPED])
def test_last_route_situation_has_only_its_own_accepted_text(one_reply_ready, outcome):
    s = one_reply_ready
    total = read(s)["planned_total"]
    for position in range(total - 1):
        _open(s, position)
        if position == total - 2:
            step(s, "submit", position, text="Ответ предыдущей ситуации.")
        else:
            step(s, "skip", position)

    open_view = _open(s, total - 1)
    current = open_view["current_situation"]
    local_draft = "Черновик в первой вкладке."
    _, _, stored = _saved_draft(s, current, local_draft)
    tab = s.signed_in(s.participant)
    answer = "  Ответ из второй вкладки.\nПродолжение 🚀  "
    kind = "skip" if outcome == submission.SKIPPED else "submit"
    request = {"kind": kind, "request_id": "last-explicit-command", "expected_position": total - 1,
               "expected_state": "active", "expected_revision": current["revision"],
               "situation_id": current["situation_id"], "draft_version": stored["version"],
               "confirmation": "skip" if kind == "skip" else "answer" if outcome == submission.TEXT else "empty"}
    if kind == "submit":
        request["text"] = answer if outcome == submission.TEXT else ""
    response = tab.post(s.url + "/runtime/commands", json=request)
    expected = _final(current, outcome, answer if outcome == submission.TEXT else None)
    _assert_projection(s, payload(response), "route_completed", expected)
    assert payload(tab.post(s.url + "/runtime/commands", json=request))["final_situation"] == expected
    assert local_draft not in response.text and "Ответ предыдущей ситуации." not in response.text
    s.clock.now = datetime.fromisoformat(open_view["calendar_deadline"])
    assert read(s)["final_situation"] == expected


@pytest.mark.parametrize("by_deadline", [False, True], ids=["finish", "calendar"])
def test_between_closure_never_exposes_ready_next_situation(one_reply_ready, by_deadline):
    s = one_reply_ready
    current = _open(s)["current_situation"]
    answer = "Ответ до перерыва."
    between = step(s, "submit", 0, text=answer)
    expected = _final(current, submission.TEXT, answer)
    assert between["previous_situation"] == expected and "final_situation" not in between
    drive(s, ["prepare", "review"], controlled_as)
    ready = read(s)
    next_id = ready["current_situation"]["situation_id"]
    assert ready["current_situation"]["state"] == "ready" and next_id != current["situation_id"]

    if by_deadline:
        s.clock.now = datetime.fromisoformat(ready["calendar_deadline"])
        closed = read(s)
    else:
        closed = step(s, "finish", 1)
    _assert_projection(s, closed, "calendar_deadline" if by_deadline else "participant_finished", expected)
    assert next_id not in str(closed)

    if not by_deadline:
        status_url = f"/users/assessment/m8/assessments/{s.identity}/status"
        assert payload(s.owner.get(status_url))["report_id"] is None
        with s.connect() as c:
            other_org = c.execute("INSERT INTO organizations(code,name) VALUES('outside','Другая организация') RETURNING id").fetchone()["id"]
            outsider = user(c, other_org, "outside-member")
        for session, status in ((s.admin, 404), (s.signed_in(outsider), 404), (s.signed_in(None), 401)):
            denied = session.get(s.url + "/runtime")
            assert denied.status_code == status and answer not in denied.text and "final_situation" not in denied.json()
        with s.connect() as c:
            c.execute("UPDATE organization_assessment_assignments SET status='revoked', revoked_at=now() WHERE id=%s",
                      (s.assignment,))
        assert payload(s.owner.get(s.url + "/runtime"), 404) == {"detail": "ASSESSMENT_NOT_AVAILABLE"}


@pytest.mark.parametrize("reason", ["participant_finished", "calendar_deadline", "time_budget"])
def test_interrupted_open_situation_hides_saved_draft(one_reply_ready, reason):
    s = one_reply_ready
    open_view = _open(s)
    if reason == "calendar_deadline":
        # Spend the long wait between cases, otherwise the working budget runs out first.
        deadline = datetime.fromisoformat(open_view["calendar_deadline"])
        step(s, "skip", 0)
        s.clock.now = deadline - timedelta(seconds=60)
        open_view = _open(s, 1)
        assert datetime.fromisoformat(open_view["calendar_deadline"]) == deadline
        assert open_view["remaining_seconds"] > 60
    current = open_view["current_situation"]
    draft = "Сохранённый черновик до закрытия."
    draft_url, original_put, stored = _saved_draft(s, current, draft)
    if reason == "calendar_deadline":
        s.clock.now = datetime.fromisoformat(open_view["calendar_deadline"])
        late = s.owner.put(draft_url, json={**original_put, "expected_version": stored["version"],
                                          "text": "Позднее сохранение не принимается."})
    elif reason == "time_budget":
        s.clock.now += timedelta(seconds=open_view["remaining_seconds"])
        late = s.owner.post(s.url + "/runtime/commands", json={"kind": "submit", "request_id": "after-time-budget",
            "expected_position": 0, "expected_state": "active", "expected_revision": current["revision"],
            "situation_id": current["situation_id"], "confirmation": "answer", "draft_version": stored["version"],
            "text": draft})
    else:
        late = None
    if late is None:
        closed = step(s, "finish", 0)
    else:
        assert late.headers["Cache-Control"] == "private, no-store"
        refusal = payload(late, 409)
        assert refusal["detail"] == "ASSESSMENT_COLLECTION_CLOSED"
        closed = refusal["runtime"]
    _assert_projection(s, closed, reason, _final(current, reason))
    if reason == "calendar_deadline":
        assert closed["remaining_seconds"] == open_view["remaining_seconds"] - 60 > 0
    assert draft not in str(closed)
    with s.connect() as c:
        kept = c.execute("SELECT draft_json FROM assessment_situations WHERE situation_id=%s", (current["situation_id"],)).fetchone()
        assert kept["draft_json"]["text"] == draft


def test_closure_without_any_presented_situation(one_reply_ready):
    s = one_reply_ready
    drive(s, ["prepare", "review"], controlled_as)
    unpresented = read(s)["current_situation"]["situation_id"]
    closed = step(s, "finish", 0)
    _assert_projection(s, closed, "participant_finished", None)
    assert unpresented not in str(closed)


def test_missing_text_and_failed_optional_projection_keep_collection_closed(one_reply_ready, monkeypatch, caplog):
    s = one_reply_ready
    current = _open(s)["current_situation"]
    answer = "Сохранённая сдача для проверки источника."
    step(s, "submit", 0, text=answer)
    project = runtime._written_projection

    def failed(c, row, situation, presented):
        if row["status"] == "collection_closed":
            c.execute("SELECT 1 / 0")
        return project(c, row, situation, presented)

    with monkeypatch.context() as broken_presentation:
        broken_presentation.setattr(runtime, "_written_projection", failed)
        closed = step(s, "finish", 1)
        _assert_projection(s, closed, "participant_finished", None)
        assert "ASSESSMENT_FINAL_SITUATION_UNAVAILABLE" in caplog.messages

    with monkeypatch.context() as missing_event:
        missing_event.setattr(runtime, "_written_submissions", lambda *_: [])
        _assert_projection(s, read(s), "participant_finished", _final(current, submission.TEXT))
        assert "ASSESSMENT_FINAL_SUBMISSION_UNCONFIRMED" in caplog.messages
    assert all(answer not in message for message in caplog.messages)
    _assert_projection(s, read(s), "participant_finished", _final(current, submission.TEXT, answer))
    with s.connect() as c:
        assert storage.assessment(c, s.identity)["status"] == "collection_closed"


def test_historical_closed_runtime_keeps_previous_contract(historical_one_reply_ready):
    s = historical_one_reply_ready
    current = _open(s)["current_situation"]
    closed = step(s, "finish", 0)
    assert closed["state"] == "collection_closed" and "final_situation" not in closed
    assert closed["current_situation"]["situation_id"] == current["situation_id"]
    reopened = read(s)
    assert "final_situation" not in reopened and reopened["current_situation"] == closed["current_situation"]


def test_finish_between_after_empty_submission_has_no_reply(one_reply_ready):
    s = one_reply_ready
    current = _open(s)["current_situation"]
    between = step(s, "submit", 0, text="")
    expected = _final(current, submission.EMPTY)
    assert between["state"] == "between" and between["accepted_answers"] == 0 and between["closed_situations"] == 1
    assert between["previous_situation"] == expected
    drive(s, ["prepare", "review"], controlled_as)
    ready = read(s)["current_situation"]
    assert ready["state"] == "ready" and ready["situation_id"] != current["situation_id"]
    closed = step(s, "finish", 1)
    _assert_projection(s, closed, "participant_finished", expected)
    assert closed["accepted_answers"] == 0 and closed["closed_situations"] == 1
    assert ready["situation_id"] not in str(closed)
    receipt = payload(s.owner.get(s.url + "/runtime/receipt", params={"request_id": "submit-0"}))
    assert receipt == {"request_id": "submit-0", "accepted": True, "kind": "submit"}
    with s.connect() as c:
        history = storage.history(c, current["situation_id"])
    assert not any(event["kind"] == "turn" and event["author"] == "participant" for event in history)


@pytest.mark.parametrize(("calendar", "before"), [
    pytest.param(False, True, id="work_before"),
    pytest.param(False, False, id="work_at"),
    pytest.param(True, True, id="calendar_before"),
    pytest.param(True, False, id="calendar_at"),
])
def test_final_submit_at_deadline(one_reply_ready, calendar, before):
    """Два порядка последней сдачи и истечения срока на управляемых серверных часах."""
    s = one_reply_ready
    last = read(s)["planned_total"] - 1
    assert last >= 1
    for position in range(last):
        opened = _open(s, position)
        s.clock.now += timedelta(seconds=1)
        step(s, "skip", position)
    calendar_end = datetime.fromisoformat(opened["calendar_deadline"])
    if calendar:
        # Дождаться последней минуты в перерыве, когда рабочее время остановлено.
        s.clock.now = calendar_end - timedelta(minutes=1)
    active = _open(s, last)
    current = active["current_situation"]
    assert active["elapsed_seconds"] == last
    assert datetime.fromisoformat(active["calendar_deadline"]) == calendar_end
    work_end = s.clock.now + timedelta(seconds=active["remaining_seconds"])
    assert calendar_end != work_end and (calendar_end < work_end) == calendar
    cutoff = min(work_end, calendar_end)
    unsent = "Черновик, от которого отказались перед сдачей."
    _, _, stored = _saved_draft(s, current, unsent)
    attempted_at = cutoff - timedelta(microseconds=1) if before else cutoff
    s.clock.now = attempted_at
    answer = "Последний подтверждённый текст на границе."
    request = {"kind": "submit", "request_id": "ui07-last-submit", "expected_position": last,
               "expected_state": "active", "expected_revision": current["revision"],
               "situation_id": current["situation_id"], "draft_version": stored["version"],
               "confirmation": "answer", "text": answer}
    # Не использовать step: его подготовительный GET сам закрыл бы сбор на границе.
    response = s.owner.post(s.url + "/runtime/commands", json=request)
    s.clock.now = cutoff + timedelta(seconds=1)
    if before:
        closed = payload(response)
        reason = "route_completed"
        expected = _final(current, submission.TEXT, answer)
    else:
        assert response.headers["Cache-Control"] == "private, no-store"
        refusal = payload(response, 409)
        assert refusal["detail"] == "ASSESSMENT_COLLECTION_CLOSED"
        closed = refusal["runtime"]
        reason = "calendar_deadline" if calendar else "time_budget"
        expected = _final(current, reason)
        assert answer not in str(closed)
    _assert_projection(s, closed, reason, expected)
    assert unsent not in str(closed)
    assert closed["accepted_answers"] == int(before) and closed["closed_situations"] == last + 1
    if calendar:
        assert closed["remaining_seconds"] > 0
    else:
        assert closed["remaining_seconds"] == int(before)
    receipt = payload(s.owner.get(s.url + "/runtime/receipt", params={"request_id": request["request_id"]}))
    assert receipt == {"request_id": request["request_id"], "accepted": before, **({"kind": "submit"} if before else {})}
    with s.connect() as c:
        assert storage.assessment(c, s.identity, lock=False)["closed_at"] == attempted_at
        rows = c.execute("""SELECT text, occurred_at FROM assessment_history
            WHERE situation_id=%s AND kind='turn' AND author='participant' AND payload->>'submission'='true'""",
            (current["situation_id"],)).fetchall()
        assert rows == ([{"text": answer, "occurred_at": attempted_at}] if before else [])
