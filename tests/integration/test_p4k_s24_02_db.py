"""№02 through real HTTP, isolated PostgreSQL, controlled preparation and M6."""
from datetime import timedelta
from io import BytesIO

import pytest
from pypdf import PdfReader

from Api.assessment import incidents, m6, results, storage, submission, total
from Api.m5_case_runtime import checksum
from tests.assessment_assignment_fixtures import payload
from tests.integration import test_one_reply_journey_db as journey
from tests.one_reply_m6 import evaluate, publish_registered_result
from tests.one_reply_stand import controlled_as, one_reply_ready, or_db


pytestmark = pytest.mark.integration


def open_case(s, position):
    journey.drive(s, ["prepare", "review"], controlled_as)
    return journey.step(s, "next" if position else "start", position)


def test_submission_requires_confirmation_and_explicit_text(one_reply_ready):
    s = one_reply_ready
    view = open_case(s, 0)
    as_ = view["current_situation"]
    assert view["submission_contract"] == submission.CONTRACT
    s.clock.now += timedelta(seconds=2)
    command = {"kind": "submit", "request_id": "unconfirmed", "expected_position": 0,
               "expected_state": "active", "situation_id": as_["situation_id"],
               "expected_revision": as_["revision"], "draft_version": as_["draft"].get("version", 0)}
    endpoint = s.url + "/runtime/commands"
    for extra, code in (
        ({"text": "Я не буду выполнять это поручение."}, "ASSESSMENT_CONFIRMATION_REQUIRED"),
        ({"confirmation": "empty"}, "ASSESSMENT_TEXT_REQUIRED"),
        ({"text": "  ", "confirmation": "answer"}, "ASSESSMENT_CONFIRMATION_REQUIRED"),
        ({"text": "\u200b\u2060\ufeff\u0085\ufe0f", "confirmation": "answer"}, "ASSESSMENT_CONFIRMATION_REQUIRED"),
        ({"text": "\u2800", "confirmation": "answer"}, "ASSESSMENT_CONFIRMATION_REQUIRED"),
        ({"text": " \t\u2800\n", "confirmation": "answer"}, "ASSESSMENT_CONFIRMATION_REQUIRED"),
    ):
        assert payload(s.owner.post(endpoint, json={**command, **extra}), 409)["detail"] == code
    local_text = " \u2800Я не буду выполнять это поручение. " + "Мне нужно объяснить основания отказа. " * 120 + "\u2800\n"
    assert len(local_text) > 4000
    previous_edit = "45ad28cf-b010-4f20-bc39-335b294a428c"
    draft_path = f'{s.url}/runtime/{as_["situation_id"]}/draft'
    payload(s.owner.put(draft_path, json={"expected_version": command["draft_version"],
                                         "expected_revision": as_["revision"], "edit_id": previous_edit,
                                         "text": "Ранее введённый черновик."}))
    # The preceding autosave already committed, but its response has not reached the editor.
    confirmed = {**command, "request_id": "confirmed-answer", "confirmation": "answer",
                 "draft_predecessor_id": previous_edit, "text": local_text}
    assert payload(s.owner.post(endpoint, json=confirmed))["accepted_answers"] == 1
    s.clock.now += timedelta(seconds=view["timing"]["calendar_window_seconds"])
    assert journey.read(s)["state"] == "collection_closed"
    receipt = payload(s.owner.get(s.url + "/runtime/receipt", params={"request_id": confirmed["request_id"]}))
    assert receipt == {"request_id": confirmed["request_id"], "accepted": True, "kind": "submit"}
    payload(s.owner.post(endpoint, json=confirmed))
    with s.connect() as c:
        case = c.execute("SELECT final_json FROM assessment_situations WHERE situation_id=%s",
                         (as_["situation_id"],)).fetchone()["final_json"]
        assert m6.collection(c, s.identity)["expected_pairs"] == 3
    assert [entry["text"] for entry in case["history"] if entry["kind"] == "turn"] == [local_text]


@pytest.mark.parametrize(("third", "reason"), [
    ("unopened", "not_presented"), ("open", "interrupted"), ("empty", "no_answer_text"),
])
def test_two_text_answers_then_early_finish(one_reply_ready, third, reason, monkeypatch):
    s = one_reply_ready
    for position in range(2):
        view = open_case(s, position)
        journey.submit(s, view["current_situation"])
    assert journey.read(s)["accepted_answers"] == 2
    with s.connect() as c:
        assert not c.execute("SELECT id FROM assessment_m6_pairs WHERE assessment_id=%s", (s.identity,)).fetchall()
    if third != "unopened":
        view = open_case(s, 2)
        assert view["accepted_answers"] == 2
        if third == "empty":
            current = view["current_situation"]
            state = journey.step(s, "submit", 2, situation_id=current["situation_id"],
                                 expected_revision=current["revision"], confirmation="empty",
                                 text=" \n\u200b\u2060\ufeff\u0085\ufe0f\u2800")
            assert state["accepted_answers"] == 2
    closed = journey.step(s, "finish", 3 if third == "empty" else 2)
    assert closed["accepted_answers"] == 2 and closed["planned_total"] == 8
    _, report, _, saved = journey.register(s, evaluate, 12)
    result = saved["results"]
    progress = result["partial_result"]["progress"]
    assert progress["answers_submitted"] == 2 and progress["empty_submissions"] == (third == "empty")
    assert progress["interrupted"] == (third == "open")
    position = result["actual_route"][2]
    assert len(position["target_ids"]) == 4
    assert {item["indicator_id"] for item in position["unassessed_targets"]} == set(position["target_ids"])
    assert {item["reason"] for item in position["unassessed_targets"]} == {reason}
    assert all(item["level"] is None for item in position["unassessed_targets"])
    assert len(result["observations"]) == 12
    assert report["c67"]["partial_result"]["progress"]["answers_submitted"] == 2
    monkeypatch.setattr(incidents.observations, "delay_seconds", lambda: 0)
    with s.connect() as c:
        work = c.execute("SELECT kind, count(*) AS count FROM assessment_work WHERE assessment_id=%s "
                         "AND kind IN ('m6','m6_indicator') GROUP BY kind", (s.identity,)).fetchall()
        assert {row["kind"]: row["count"] for row in work} == {"m6": 2, "m6_indicator": 12}
        with c.transaction(force_rollback=True):
            submitted_id = result["actual_route"][0]["as_id"]
            assert c.execute("DELETE FROM assessment_work WHERE work_key=%s", (f"m6:{submitted_id}",)).rowcount == 1
            incidents.watchdog(c)
            missing = c.execute("""SELECT scope_json->'finding'->'evidence'->>'operation' AS operation
                FROM preparation_observations WHERE source='assessment_incident' AND stage='queue'
                AND scope_json->>'outcome'='failed' AND scope_json->>'assessment_id'=%s
                AND scope_json->'finding'->'evidence'->>'error_code'='ASSESSMENT_WORK_MISSING'""",
                (s.identity,)).fetchall()
            assert [record["operation"] for record in missing] == [f"missing:m6:{submitted_id}"]


@pytest.mark.parametrize("empty_cases", [0, 8])
def test_zero_text_results_publish_without_m6_or_model(one_reply_ready, empty_cases, monkeypatch):
    s = one_reply_ready
    for position in range(empty_cases):
        current = open_case(s, position)["current_situation"]
        journey.step(s, "submit", position, situation_id=current["situation_id"],
                     expected_revision=current["revision"], text="")
    if empty_cases == 0:
        journey.step(s, "finish", 0)
    status_url = f"/users/assessment/m8/assessments/{s.identity}/status"
    expected_progress = {"answers_submitted": 0, "empty_submissions": empty_cases}
    waiting = payload(s.owner.get(status_url))
    assert waiting["written_submission_progress"] == expected_progress
    assert waiting["processing"]["status"] == "processing"
    with s.connect() as c:
        packet = m6.collection(c, s.identity)
        assert packet["ready_for_total"] and packet["expected_pairs"] == packet["accepted_pairs"] == 0
        assert packet["close_events"] == []
        recipe = total.register(c, s.identity)
    from tests.one_reply_m6 import OneReplyReportGateway

    monkeypatch.setattr(OneReplyReportGateway, "chat", lambda *_args, **_kwargs: pytest.fail("unexpected model call"))
    published = publish_registered_result(s.connect, recipe, at=s.clock.now)
    ready = payload(s.owner.get(status_url))
    assert ready["written_submission_progress"] == expected_progress
    assert ready["report_id"] == published["id"] and ready["report_has_no_skill_results"] is True
    assert ready["result_summary"]["label"] == ("Ситуации сданы без текста ответа" if empty_cases else
                                                "Ни одна ситуация не сдана")
    url = "/users/assessment/m8/reports/" + published["id"]
    view = payload(s.owner.get(url))["c67"]
    assert view["partial_result"]["progress"]["empty_submissions"] == empty_cases
    assert view["partial_result"]["progress"]["answers_submitted"] == 0
    assert all(skill["score"] is None for skill in view["skills"])
    assert view["descriptive"]["claims"] == [] and published["c67"]["recommendations"] == []
    assert ("Нет текста ответа." in view["limitations"]) == bool(empty_cases)
    pdf = s.owner.get(url + "/pdf")
    assert pdf.status_code == 200 and PdfReader(BytesIO(pdf.content)).pages


def test_skip_has_no_level_and_logout_does_not_close_current_case(one_reply_ready):
    s = one_reply_ready
    first = open_case(s, 0)
    journey.step(s, "skip", 0)
    second = open_case(s, 1)
    assert second["accepted_answers"] == 0
    payload(s.owner.post("/users/session/logout", json={}))
    s.clock.now += timedelta(seconds=3)
    s.owner = s.signed_in(s.participant)
    resumed = journey.read(s)
    assert resumed["state"] == "active"
    assert resumed["current_situation"]["situation_id"] == second["current_situation"]["situation_id"]
    assert resumed["elapsed_seconds"] == second["elapsed_seconds"] + 3
    journey.step(s, "finish", 1)
    with s.connect() as c:
        packet = m6.collection(c, s.identity)
        assert packet["expected_pairs"] == 0
        assert [{target["reason"] for target in item["unassessed_targets"]} for item in packet["closed_as"]] == [
            {"skipped"}, {"interrupted"}]
        assert total.register(c, s.identity)["results"]["partial_result"]["progress"]["skipped"] == 1


def test_missing_m6_result_blocks_total_and_replays_only_that_pair(one_reply_ready):
    s = one_reply_ready
    for position in range(2):
        journey.submit(s, open_case(s, position)["current_situation"])
    journey.step(s, "finish", 2)
    with s.connect() as c:
        m6.fanout_pending(c)
    assert len(journey.drive(s, ["m6_indicator"], evaluate)) == 12
    with s.connect() as c:
        records = c.execute("SELECT pair_id,result_checksum FROM assessment_m6_results ORDER BY pair_id").fetchall()
        missing, *kept = records
        with c.transaction(force_rollback=True):
            c.execute("ALTER TABLE assessment_m6_pairs DISABLE TRIGGER immutable_assessment_m6")
            c.execute("UPDATE assessment_m6_pairs SET indicator_id=%s WHERE id=%s",
                      ("synthetic-substitute", missing["pair_id"]))
            assert c.execute("SELECT count(*) AS count FROM assessment_m6_pairs WHERE assessment_id=%s",
                             (s.identity,)).fetchone()["count"] == len(records)
            with pytest.raises(ValueError, match="M6_RESULT_SET_MISMATCH"):
                total.register(c, s.identity)
            assert not results.logical(c, s.identity)
        with c.transaction(force_rollback=True):
            stolen = c.execute("SELECT result_json FROM assessment_m6_results WHERE pair_id=%s",
                              (missing["pair_id"],)).fetchone()["result_json"]
            stolen["as_id"] = "df7b22f4-4d3e-4469-965a-37303e77c5e0"
            c.execute("ALTER TABLE assessment_m6_results DISABLE TRIGGER immutable_assessment_m6")
            c.execute("UPDATE assessment_m6_results SET result_json=%s::jsonb,result_checksum=%s WHERE pair_id=%s",
                      (storage.dump(stolen), checksum(stolen), missing["pair_id"]))
            with pytest.raises(ValueError, match="M6_ACCEPTED_SOURCE_MISMATCH"):
                total.register(c, s.identity)
            assert not results.logical(c, s.identity)
        c.execute("ALTER TABLE assessment_m6_results DISABLE TRIGGER immutable_assessment_m6")
        c.execute("DELETE FROM assessment_m6_results WHERE pair_id=%s", (missing["pair_id"],))
        c.execute("ALTER TABLE assessment_m6_results ENABLE TRIGGER immutable_assessment_m6")
        total.pending(c)
        failure = c.execute("SELECT error_code FROM assessment_result_failures WHERE assessment_id=%s",
                            (s.identity,)).fetchone()
        assert failure["error_code"] == "M6_ACCEPTED_RESULT_MISSING"
        assert not results.logical(c, s.identity)
        total.retry(c, s.identity)
    def no_call(*_):
        pytest.fail("reuse the previously accepted synthetic response")

    assert len(journey.drive(s, ["m6_indicator"], no_call)) == 1
    with s.connect() as c:
        current = c.execute("SELECT pair_id,result_checksum FROM assessment_m6_results WHERE pair_id<>%s ORDER BY pair_id",
                            (missing["pair_id"],)).fetchall()
        assert current == kept
        assert len(total.register(c, s.identity)["results"]["observations"]) == 12
