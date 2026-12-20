"""OR-04. Штатные команды, проекция, таймер и закрытый снимок на изолированной v2."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest

from Api.assessment import compiled_dialogue, m6_input, storage
from Api.m5_case_runtime import checksum
from tests.assessment_assignment_fixtures import payload
from tests.integration.test_assessment_runtime_db import drain
from tests.integration.test_assessment_u03_recipients_db import _command, _read, _receipt, _scope, _snapshot
from tests.one_reply_stand import controlled_as, historical_one_reply_ready, or_db, user  # noqa: F401


pytestmark = pytest.mark.integration
ANSWER = '  Когда ждать подтверждения?\nЯ отправлю…  '


def _open(s, calls):
    def instrumented(request, job):
        calls.append(job["kind"])
        return controlled_as(request, job)

    drain(s.connect, provider=instrumented, at=s.clock.now)
    view = _read(s)
    assert view["execution_contract"] == "one_reply_v1" and view["planned_total"] == 8
    current = view["current_situation"]
    assert current["state"] == "ready" and current["materials"] == [] and current["reply_to"] is None
    kind = "next" if view["position"] else "start"
    command = _scope(view, kind, "open-" + str(view["position"]))
    opened = payload(_command(s, command))
    assert opened == payload(_command(s, command))
    reread = _read(s)
    assert datetime.fromisoformat(reread["calendar_deadline"]) == datetime.fromisoformat(opened["calendar_deadline"])
    assert {**reread, "calendar_deadline": opened["calendar_deadline"]} == opened
    assert set(opened["allowed_actions"]) == {"finish", "submit"}
    return opened


def _close_record(s, position, reason, text=None):
    with s.connect() as c:
        case = c.execute("""SELECT * FROM assessment_situations WHERE assessment_id=%s AND position=%s""",
                         (s.identity, position)).fetchone()
        final = case["final_json"]
        assert checksum(final) == case["final_checksum"]
        assert storage.history(c, case["situation_id"]) == final["history"]
        assert final["close_reason"] == reason
        body = final["generated"]["body"]
        submitted = reason == "explicit_submission"
        assert final["history"][-1]["payload"] == dict(
            reason=reason, event_id="E_END", submission=submitted, has_text=bool(text))
        projected = m6_input.factual_recording(final)
        assert projected["submission"] is submitted and projected["has_text"] is bool(text)
        assert "draft" not in projected
        if text:
            event = final["history"][-2]
            assert event["text"] == text and event["recipients"] == [body["reply"]["author"]]
        intervals = c.execute("""SELECT kind,started_at,ended_at FROM assessment_clock_intervals
            WHERE situation_id=%s""", (case["situation_id"],)).fetchall()
        assert intervals == [dict(kind="active", started_at=case["presented_at"], ended_at=case["closed_at"])]
        return final


def test_http_eight_cases_and_early_stale_writes(historical_one_reply_ready, monkeypatch):
    s = historical_one_reply_ready
    monkeypatch.setattr(compiled_dialogue, "submission_needs_dialogue", lambda *_: pytest.fail("dialogue"))
    calls, snapshots = [], []
    for pos, index in enumerate([1, 2, 3, 4, 5, 6, 7, 9]):
        opened = _open(s, calls)
        snapshots.append(opened)
        current = opened["current_situation"]
        assert current["case_id"] == f"CASE.SPEC.{index:02d}"
        assert current["position"] == opened["position"] == pos
        assert not {"scene", "assignment", "actors", "history", "recipient_options", "targets", "profile"} & current.keys()
        row, case, history, actions, work, intervals, attempts = _snapshot(s)
        body = case["generated_json"]["body"]
        order = [m["id"] for m in body["materials"]]
        assert [h["kind"] for h in history] == ["opened"] + ["material"] * len(order)
        assert [h["payload"]["material_id"] for h in history[1:]] == order
        assert all(h["recipients"] == ["participant"] for h in history[1:])
        assert current["reply_to"] == body["reply"]["label"]
        assert current["materials"] == [
            dict(title=m["title"], text=case["generated_json"]["items"][m["id"]], question=m["id"] == order[-1])
            for m in body["materials"]]
        submit = _scope(opened, "submit", f"answer-{pos}")
        if pos == 0:
            previous = _snapshot(s)
            for i, (extra, code) in enumerate([
                (dict(kind="turn"), "ASSESSMENT_TURN_UNAVAILABLE"),
                (dict(kind="skip"), "ASSESSMENT_SKIP_UNAVAILABLE"),
                (dict(recipients=["participant"]), "ASSESSMENT_AUDIENCE_INVALID"),
                (dict(expected_revision=99), "ASSESSMENT_REVISION_CONFLICT"),
                (dict(situation_id=str(uuid4())), "ASSESSMENT_SITUATION_SCOPE_CONFLICT"),
            ]):
                rejected = {**submit, **extra, "text": ANSWER, "request_id": f"invalid-{i}"}
                assert payload(_command(s, rejected), 409)["detail"] == code
                assert not _receipt(s, rejected["request_id"])["accepted"]
            assert _snapshot(s) == previous
        text = [ANSWER, "", "   \n ", "Начну с", "отправлю", "finish", "Уточните?", ANSWER][pos]
        response = payload(_command(s, {**submit, "text": text}))
        assert response["position"] == pos + 1 and response["state"] == ("between" if pos < 7 else "collection_closed")
        _close_record(s, pos, "explicit_submission", text if text.strip() else None)
        assert _receipt(s, submit["request_id"])["accepted"]
    assert response["close_reason"] == "route_completed" and response["waiting_for_result"]
    assert calls == ["prepare", "review"] * 8
    with s.connect() as c:
        row = storage.assessment(c, s.identity)
        assert len(row["collection_json"]["presented"]) == 8
        assert checksum(row["collection_json"]) == row["collection_checksum"]
        assert c.execute("""SELECT count(*) n FROM assessment_material_deliveries d
            JOIN assessment_situations s USING (situation_id) WHERE s.assessment_id=%s""", (s.identity,)).fetchone()["n"] == 44
        work = c.execute("""SELECT kind,count(*) n FROM assessment_work WHERE assessment_id=%s GROUP BY kind""",
                         (s.identity,)).fetchall()
        assert {w["kind"]: w["n"] for w in work} == {"prepare": 8, "review": 8, "m6": 8}
    if root := os.getenv("OR_EVIDENCE"):
        folder = Path(root) / "runtime"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "views.json").write_text(json.dumps(snapshots + [response], ensure_ascii=False, indent=2), encoding="utf-8")


def test_two_tabs_exact_replay_after_restart_and_late_draft(historical_one_reply_ready):
    s = historical_one_reply_ready
    initial = _open(s, [])
    current = initial["current_situation"]
    draft_url = s.url + "/runtime/" + current["situation_id"] + "/draft"
    command = {**_scope(initial, "submit", "receipt-after-restart"), "text": ANSWER}
    draft = dict(expected_version=0, expected_revision=0, text="Пока только вопрос?", edit_id=str(uuid4()))
    assert payload(s.owner.put(draft_url, json={**draft, "recipients": ["stranger"]}), 409)["detail"] == "ASSESSMENT_AUDIENCE_INVALID"
    saved = payload(s.owner.put(draft_url, json=draft))
    assert payload(s.owner.put(draft_url, json=draft), 409)["detail"] == "DRAFT_VERSION_CONFLICT"
    with s.connect() as c:
        org = c.execute("INSERT INTO organizations(code,name) VALUES('outside','Другая') RETURNING id").fetchone()["id"]
        outsider = user(c, org, "outside")
    for client, status in [(s.signed_in(None), 401), (s.signed_in(outsider), 404), (s.admin, 404)]:
        assert _command(s, command, client=client).status_code == status
        assert client.get(s.url + "/runtime/receipt", params={"request_id": command["request_id"]}).status_code == status
        assert client.put(draft_url, json=draft).status_code == status
    second = s.signed_in(s.participant)
    reread = payload(second.get(s.url + "/runtime"))["current_situation"]
    assert reread == {**current, "draft": saved}
    s.clock.now += timedelta(seconds=7199)
    barrier = Barrier(2)

    def send(client):
        barrier.wait(timeout=10)
        return payload(_command(s, command, client=client))

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(send, [s.owner, second])
    assert a == b and a["elapsed_seconds"] == 7199
    assert payload(_command(s, {**command, "request_id": "other"}), 409)["detail"] == "ASSESSMENT_POSITION_CONFLICT"
    assert payload(_command(s, {**command, "text": "Подмена"}), 409)["detail"] == "ASSESSMENT_ACTION_IDEMPOTENCY_CONFLICT"
    assert payload(second.put(draft_url, json={**draft, "expected_version": 1}), 409)["detail"] == "ASSESSMENT_CASE_NOT_CURRENT"
    frozen = _close_record(s, 0, "explicit_submission", ANSWER)
    s.connect.restart()
    s.clock.now += timedelta(days=4)
    assert payload(_command(s, command, client=s.signed_in(s.participant))) == a
    assert _read(s)["close_reason"] == "calendar_deadline"
    assert payload(_command(s, command)) == a
    assert _close_record(s, 0, "explicit_submission", ANSWER) == frozen


@pytest.mark.parametrize("event", ["before_start", "finish", "timeout"])
def test_finish_does_not_consume_a_draft(historical_one_reply_ready, event):
    s = historical_one_reply_ready
    if event == "before_start":
        payload(_command(s, dict(kind="finish", request_id="before", expected_position=0)))
        with s.connect() as c:
            assert storage.assessment(c, s.identity)["collection_json"]["presented"] == []
            assert not c.execute("SELECT id FROM assessment_work WHERE kind='m6' AND assessment_id=%s", (s.identity,)).fetchall()
        return
    initial = _open(s, [])
    current = initial["current_situation"]
    draft = dict(expected_version=0, text="Не сдавал", edit_id=str(uuid4()))
    payload(s.owner.put(s.url + "/runtime/" + current["situation_id"] + "/draft", json=draft))
    if event == "timeout":
        s.clock.now += timedelta(seconds=7200)
        attempt = {**_scope(initial, "submit", "at-timeout"), "text": ANSWER}
        assert payload(_command(s, attempt), 409)["detail"] == "ASSESSMENT_COLLECTION_CLOSED"
        assert not _receipt(s, attempt["request_id"])["accepted"]
        reason = "time_budget"
    else:
        payload(_command(s, _scope(initial, "finish", "early")))
        reason = "participant_finished"
    final = _close_record(s, 0, reason)
    assert final["draft"]["text"] == draft["text"] and _read(s)["close_reason"] == reason
