"""Одна Assessment: UI-05/06 через HTTP и Chromium при реальной фоновой работе №03."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
import os
from threading import Event, current_thread
from uuid import uuid4

import pytest

from Api import m5_one_reply_catalog as bank
from Api.assessment import m6, m6_policy, one_reply_presentation, participant_opening, results, storage, submission, worker
from Api.llm.priority import PrioritySlots
from Api.m5_case_runtime import checksum
from tests.assessment_assignment_fixtures import payload
from tests.integration.test_one_reply_journey_db import drive, read, step
from tests.integration.test_one_reply_ui_presentation_w02_db import _prepare_assessment, _publish_release
from tests.one_reply_m6 import evaluate
from tests.one_reply_stand import ANSWERS, controlled_as, issue, or_db, organization  # noqa: F401
from tests.ui03_04_live_browser import check_live_between_browser


pytestmark = pytest.mark.integration
HTTP_WAIT = 15
PROVIDER_WAIT = 150  # Browser bridge already caps Chromium at 90 seconds.
ANSWER = "  Синтетический ответ по первой ситуации.\nСверю исходные данные.  "


def _counts(s):
    with s.connect() as c:
        opened = c.execute("""SELECT count(*) AS n FROM assessment_history h
            JOIN assessment_situations a USING(situation_id)
            WHERE a.assessment_id=%s AND h.kind='opened'""", (s.identity,)).fetchone()["n"]
        intervals = c.execute("""SELECT count(*) AS n FROM assessment_clock_intervals
            WHERE assessment_id=%s AND kind='active'""", (s.identity,)).fetchone()["n"]
        return opened, intervals


def test_same_written_assessment_while_m6_is_running(or_db, monkeypatch, tmp_path):
    browser = None
    program = _publish_release(or_db, monkeypatch)
    with organization(or_db, monkeypatch, program) as s:
        s.assignment = issue(s, program, s.participant, "ui05-06-background")
        _prepare_assessment(s, ANSWERS)
        assert payload(s.owner.post(s.url + "/runtime/prepare"))["state"] == "preparing"
        with s.connect() as c:
            row = storage.assessment(c, s.identity, lock=False)
            plan = row["plan_json"]
            assert plan["admission"] == "shared_test"
            assert row["program_definition_id"] == plan["program"]["id"] == program["program_id"]
            assert plan["catalog"]["package"]["version"] == bank.RELEASE_PACKAGE_VERSION
            assert plan["m6_mechanism"]["version"] == "3.10.0"
            frozen = row["plan_checksum"]
        assert plan["program"]["version"] == bank.RELEASE_PROGRAM_VERSION
        assert checksum(plan) == frozen and m6_policy.starts_after_as(plan)
        assert plan["submission_contract"] == submission.CONTRACT
        assert plan["participant_opening"] == participant_opening.CONTRACT
        assert plan["material_presentation"] == one_reply_presentation.REF

        assert [x["kind"] for x in drive(s, ["prepare", "review"], controlled_as)] == ["prepare", "review"]
        first = step(s, "start", 0)["current_situation"]
        assert [x["kind"] for x in drive(s, ["prepare", "review"], controlled_as)] == ["prepare", "review"]
        assert _counts(s) == (1, 1)

        reload_client = s.signed_in(s.participant)
        s.clock.now += timedelta(seconds=11)
        commands = s.url + "/runtime/commands"
        request = {"kind": "submit", "request_id": "joint-submit-01", "expected_position": 0,
                   "expected_state": "active", "confirmation": "answer", "text": ANSWER,
                   "situation_id": first["situation_id"], "expected_revision": first["revision"],
                   "draft_version": first["draft"].get("version", 0)}

        fanout_entered, release_fanout = Event(), Event()
        model_entered, release_model, model_timeout = Event(), Event(), Event()
        dispatcher = worker.Dispatcher()
        dispatcher.slots = PrioritySlots(1)
        run_job = dispatcher.run_job
        fanout = m6.fanout
        worker_threads = set()
        model_job = {}

        def held_fanout(c, row, root):
            fanout(c, row, root)
            if str(root["situation_id"]) == first["situation_id"]:
                fanout_entered.set()
                assert release_fanout.wait(HTTP_WAIT * 2), "fanout barrier timed out"

        def provider(messages, job):
            if job["kind"] in {"prepare", "review"}:
                return controlled_as(messages, job)
            assert job["kind"] == "m6_indicator", job["kind"]
            assert str(job["assessment_id"]) == s.identity
            assert str(job["situation_id"]) == first["situation_id"]
            if not model_entered.is_set():
                model_job.update(job)
                model_entered.set()
                if not release_model.wait(PROVIDER_WAIT):
                    model_timeout.set()
                    raise TimeoutError("M6 provider barrier timed out")
            return evaluate(messages, job)

        def track_worker(job):
            worker_threads.add(current_thread())
            run_job(job)

        with monkeypatch.context() as hooks, ThreadPoolExecutor(max_workers=2) as clients:
            hooks.setattr(m6, "fanout", held_fanout)
            hooks.setattr(dispatcher, "provider", provider)
            hooks.setattr(dispatcher, "run_job", track_worker)
            hooks.setattr(worker, "dispatcher", dispatcher)
            try:
                dispatcher.start()
                submitted = clients.submit(s.owner.post, commands, json=request)
                assert fanout_entered.wait(HTTP_WAIT), "the actual #03 fanout did not run"
                between = payload(submitted.result(HTTP_WAIT))
                receipt = payload(clients.submit(
                    reload_client.get, s.url + "/runtime/receipt", params={"request_id": request["request_id"]},
                ).result(HTTP_WAIT))
                assert receipt == {"request_id": "joint-submit-01", "accepted": True, "kind": "submit"}
                assert between["state"] == "between" and between["allowed_actions"].count("next") == 1
                assert between["closed_situations"] == between["accepted_answers"] == 1
                assert between["remaining_seconds"] == 7189
                assert _counts(s) == (1, 1)

                release_fanout.set()
                assert model_entered.wait(HTTP_WAIT), "no actual M6 provider call for the first situation"
                s.clock.now += timedelta(minutes=8)
                reloaded = payload(clients.submit(reload_client.get, s.url + "/runtime").result(HTTP_WAIT))
                previous = reloaded["previous_situation"]
                assert previous == between["previous_situation"]
                assert {k: previous[k] for k in ("situation_id", "case_id", "case_version", "materials", "presentation")} == {
                    k: first[k] for k in ("situation_id", "case_id", "case_version", "materials", "presentation")
                }
                assert previous["accepted_reply"] == ANSWER and previous["close_reason"] == submission.TEXT
                pause_spend = between["remaining_seconds"] - reloaded["remaining_seconds"]
                assert pause_spend == 0
                assert reloaded["calendar_deadline"] == between["calendar_deadline"]
                assert reloaded["assessment_id"] == s.identity and reloaded["assignment_id"] == s.assignment
                second = reloaded["current_situation"]
                assert second["position"] == 1 and second["state"] == "ready"
                assert second["materials"] == [] and "presentation" not in second
                assert _counts(s) == (1, 1)

                draft_text = "Синтетический черновик второй ситуации."
                if os.getenv("P4K_UI05_06_M6_LIVE_BROWSER") == "1":
                    browser = check_live_between_browser(s, previous=previous, next_case=second,
                                                         draft_text=draft_text, remaining=7189)
                    opening, active = browser["open_request"], browser["open_response"]
                    assert browser["editor_count"] == 1
                else:
                    opening = {"kind": "next", "request_id": "joint-open-02", "expected_position": 1,
                               "situation_id": second["situation_id"], "expected_revision": second["revision"]}
                    active = payload(clients.submit(reload_client.post, commands, json=opening).result(HTTP_WAIT))
                    current = active["current_situation"]
                    draft_request = {"text": draft_text, "expected_version": current["draft"]["version"],
                                     "edit_id": str(uuid4()), "expected_revision": current["revision"]}
                    draft_url = s.url + "/runtime/" + second["situation_id"] + "/draft"
                    payload(clients.submit(reload_client.put, draft_url, json=draft_request).result(HTTP_WAIT))
                assert payload(clients.submit(s.owner.post, commands, json=opening).result(HTTP_WAIT)) == active
                assert active["state"] == "active" and "previous_situation" not in active
                assert active["remaining_seconds"] == 7189 and _counts(s) == (2, 2)
                fresh_active = payload(clients.submit(reload_client.get, s.url + "/runtime").result(HTTP_WAIT))
                draft = fresh_active["current_situation"]["draft"]
                assert draft["version"] == active["current_situation"]["draft"]["version"] + 1
                assert draft["text"] == draft_text

                with s.connect() as c:
                    work = c.execute("SELECT state, attempt_token FROM assessment_work WHERE id=%s",
                                     (model_job["id"],)).fetchone()
                    assert not release_model.is_set() and not model_timeout.is_set()
                    assert work == {"state": "running", "attempt_token": model_job["attempt_token"]}
                    assert not c.execute("""SELECT 1 FROM assessment_m6_results r JOIN assessment_m6_pairs p
                        ON r.pair_id=p.id WHERE p.assessment_id=%s""", (s.identity,)).fetchone()
                    assert storage.assessment(c, s.identity, lock=False)["plan_checksum"] == frozen
            finally:
                release_fanout.set()
                try:
                    dispatcher.stop()
                finally:
                    release_model.set()
                for thread in tuple(worker_threads):
                    thread.join(HTTP_WAIT)
                    assert not thread.is_alive(), "worker thread did not stop"
                dispatcher.stop()

        # Удержанный запрос завершился с тем же attempt_token. Остальные пары проводим по штатной очереди.
        with s.connect() as c:
            completed = c.execute("SELECT state, attempt_token FROM assessment_work WHERE id=%s",
                                  (model_job["id"],)).fetchone()
            assert completed == {"state": "completed", "attempt_token": model_job["attempt_token"]}
            m6.fanout_pending(c)
        drive(s, ["m6_indicator"], evaluate)
        packet = payload(s.platform.get(s.url + "/m6"))
        assert not packet["collection_closed"] and not packet["ready_for_total"]
        assert packet["accepted_pairs"] == 3 and [x["as_id"] for x in packet["closed_as"]] == [first["situation_id"]]
        assert read(s)["current_situation"]["situation_id"] == second["situation_id"]
        with s.connect() as c:
            assert results.logical(c, s.identity) is None and not results.status(c, s.identity)["report_id"]
            assignments = c.execute("""SELECT assignment.id, a.assessment_id::text AS assessment_id
                FROM organization_assessment_assignments assignment
                LEFT JOIN assessments a ON a.assignment_id=assignment.id
                WHERE assignment.organization_id=%s AND assignment.recipient_user_id=%s""",
                (s.organization, s.participant)).fetchall()
            assert assignments == [{"id": s.assignment, "assessment_id": s.identity}]
        if browser:
            (tmp_path / "ui05-06-m6-joint.json").write_text(json.dumps({
                "program_version": plan["program"]["version"], "saved_plan": frozen,
                "same_assessment": True, "same_assignment": browser["same_assignment"],
                "assignment_count": len(assignments), "accepted_receipt": True, "pause_reload_matches": True,
                "future_materials_hidden": True, "working_seconds_during_pause": pause_spend,
                "opened_intervals": 2, "chrome_editor_checked_while_m6_running": browser["chromium"],
                "chrome_pause_reload_checked_while_m6_running": browser["browser_pause_reloaded"],
                "chrome_explicit_open_checked": browser["browser_explicit_open"],
                "browser_previous_materials_and_reply": browser["browser_previous_materials_and_reply"],
                "browser_no_editor_before_open": browser["browser_no_editor_before_open"],
                "real_draft_saved_while_m6_running": browser["browser_autosaved"],
                "early_accepted_pairs": packet["accepted_pairs"],
            }, ensure_ascii=False) + "\n", encoding="utf-8")
