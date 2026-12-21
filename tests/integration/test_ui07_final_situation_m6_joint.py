"""Финал той же письменной оценки через HTTP при удерживаемой паре М6."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
import json
import os
from threading import Event, current_thread
from uuid import uuid4

import pytest

from Api import m5_one_reply_catalog as bank
from Api.assessment import aggregation, m6, m6_policy, one_reply_presentation, participant_opening, report, results, storage, submission, worker
from Api.llm.priority import PrioritySlots
from Api.m5_case_runtime import checksum
from tests.assessment_assignment_fixtures import payload
from tests.assessment_report_fixture import ControlledReportGateway
from tests.integration.test_one_reply_journey_db import drive, read, step
from tests.integration.test_one_reply_ui_presentation_w02_db import _prepare_assessment, _publish_release
from tests.integration.test_p4k_s24_02_db import open_case
from tests.one_reply_m6 import evaluate
from tests.one_reply_stand import ANSWERS, controlled_as, issue, or_db, organization  # noqa: F401
from tests.ui03_04_live_browser import check_live_between_browser, check_live_final_browser


pytestmark = pytest.mark.integration
WAIT = 15
BROWSER_AND_REPORT_WAIT = 100
PROVIDER_WAIT = 220  # Both Chromium phases before releasing M6 can take up to 90 seconds each.


def _counts(s):
    with s.connect.fresh() as connection:
        return connection.execute("""
            WITH scope AS (SELECT %s::uuid AS id),
            actions AS (SELECT a.request_json FROM assessment_actions a JOIN scope s ON a.assessment_id = s.id),
            jobs AS (SELECT w.id, w.attempt FROM assessment_work w JOIN scope s ON w.assessment_id = s.id
                     WHERE w.kind = 'm6_indicator'),
            revisions AS (SELECT rr.id FROM m8_result_revisions rr JOIN m8_results r ON r.id = rr.results_id
                          JOIN scope s ON r.assessment_id = s.id)
            SELECT (SELECT count(*) FROM actions) AS commands,
                   (SELECT count(*) FROM actions WHERE request_json->>'kind' = 'submit') AS submissions,
                   (SELECT COALESCE(sum(attempt), 0) FROM jobs) AS m6_started,
                   (SELECT count(*) FROM assessment_llm_attempts a JOIN jobs j ON a.work_id = j.id) AS m6_attempts,
                   (SELECT count(*) FROM revisions) AS calculation_revisions,
                   (SELECT count(*) FROM m8_reports p JOIN revisions r ON p.result_revision_id = r.id) AS report_revisions
            """, (s.identity,)).fetchone()


def test_final_situation_and_published_report_share_assessment_while_m6_is_held(or_db, monkeypatch, tmp_path):
    live_browser = os.getenv("P4K_UI07_FINAL_M6_LIVE_BROWSER") == "1"
    program = _publish_release(or_db, monkeypatch)
    with organization(or_db, monkeypatch, program) as s:
        s.assignment = issue(s, program, s.participant, "ui07-final-while-m6-held")
        _prepare_assessment(s, ANSWERS)
        assert payload(s.owner.post(s.url + "/runtime/prepare"))["state"] == "preparing"
        runtime_url = s.url + "/runtime"
        outcome_url = f"/users/assessment/m8/assessments/{s.identity}"
        other_tab = s.signed_in(s.participant)
        fresh_owner = s.signed_in(s.participant)
        anonymous = s.signed_in(None)
        with s.connect.fresh() as connection:
            row = storage.assessment(connection, s.identity, lock=False)
            plan = row["plan_json"]
            assert plan["admission"] == "shared_test"
            assert row["program_definition_id"] == plan["program"]["id"] == program["program_id"]
            assert plan["catalog"]["package"]["version"] == bank.RELEASE_PACKAGE_VERSION
            assert plan["m6_mechanism"]["version"] == "3.10.0"
            assert row["assignment_id"] == s.assignment
            assert checksum(plan) == row["plan_checksum"]
            assert m6_policy.starts_after_as(plan) and participant_opening.enabled(plan)
            assert plan["material_presentation"] == one_reply_presentation.REF
            assert plan["program"]["version"] == bank.RELEASE_PROGRAM_VERSION
            assert plan["calculation_rule"]["version"] == aggregation.PROGRAM_VERSION

        first = open_case(s, 0)["current_situation"]
        first_answer = "Предыдущий принятый текст A: сверю журнал заявок."
        assert [job["kind"] for job in drive(s, ["prepare", "review"], controlled_as)] == ["prepare", "review"]
        s.clock.now += timedelta(seconds=11)
        paused = step(s, "submit", 0, text=first_answer)
        assert paused["state"] == "between" and paused["accepted_answers"] == 1
        assert paused["remaining_seconds"] == 7189
        unsent = "Несданный черновик B: локальная формулировка до отправки."

        dispatcher = worker.Dispatcher()
        dispatcher.slots = PrioritySlots(1)
        entered, release, report_finished = Event(), Event(), Event()
        later_revision = str(uuid4())
        later_entered, release_later = Event(), Event()
        provider_timed_out = Event()
        running = {}
        worker_threads = set()
        run_job = dispatcher.run_job
        process_report = report.process
        gateway = ControlledReportGateway()

        def held_provider(messages, job):
            assert str(job["assessment_id"]) == s.identity
            if not entered.is_set():
                assert str(job["situation_id"]) == first["situation_id"]
                running["id"] = job["id"]
                entered.set()
                if not release.wait(PROVIDER_WAIT):
                    provider_timed_out.set()
                    raise TimeoutError("held M6 provider was not released")
            return evaluate(messages, job)

        def controlled_report(connection, job):
            assert str(job["assessment_id"]) == s.identity
            if job["payload"]["results_revision_id"] == later_revision:
                later_entered.set()
                assert release_later.wait(BROWSER_AND_REPORT_WAIT), "newer report barrier timed out"
                process_report(connection, job, gateway=gateway)
                return
            process_report(connection, job, gateway=gateway)
            with connection() as c:
                state = c.execute("SELECT state FROM assessment_work WHERE id=%s", (job["id"],)).fetchone()["state"]
                if state in {"completed", "failed"}:
                    report_finished.set()

        def tracked_job(job):
            worker_threads.add(current_thread())
            run_job(job)

        monkeypatch.setattr(dispatcher, "provider", held_provider)
        monkeypatch.setattr(dispatcher, "run_job", tracked_job)
        monkeypatch.setattr(worker, "dispatcher", dispatcher)
        monkeypatch.setattr(report, "process", controlled_report)

        def close_while_held():
            answer = "  Принятый текст B 🚀.\nУточню сроки по реестру.  \n"
            request_id = "ui07-submit-second-tab"
            between = payload(other_tab.post(runtime_url + "/commands", json={
                "kind": "submit", "request_id": request_id, "expected_position": 1, "expected_state": "active",
                "situation_id": second["situation_id"], "expected_revision": second["revision"],
                "draft_version": draft["version"], "confirmation": "answer", "text": answer,
            }))
            assert between["assessment_id"] == s.identity and between["assignment_id"] == s.assignment
            assert between["state"] == "between" and between["accepted_answers"] == 2
            receipt = payload(s.owner.get(runtime_url + "/receipt", params={"request_id": request_id}))
            assert receipt == {"request_id": request_id, "accepted": True, "kind": "submit"}
            future = between["current_situation"]
            assert future["position"] == 2 and future["state"] == "ready" and future["materials"] == []
            assert "presentation" not in future
            expected = {
                "situation_id": second["situation_id"], "position": 1, "state": "closed", "close_reason": submission.TEXT,
                "case_id": second["case_id"], "case_version": second["case_version"], "materials": second["materials"],
                "presentation": second["presentation"], "accepted_reply": answer,
            }
            assert between["previous_situation"] == expected

            s.clock.now += timedelta(minutes=8)
            returning = payload(s.signed_in(s.participant).get(runtime_url))
            assert returning["assessment_id"] == s.identity
            assert returning["state"] == "between" and returning["previous_situation"] == expected
            assert returning["current_situation"] == future
            assert returning["remaining_seconds"] == between["remaining_seconds"] == 7189
            immediate = step(s, "finish", 2)
            before_reads = _counts(s)
            response = fresh_owner.get(runtime_url)
            fresh = payload(response)
            assert "private" in response.headers["cache-control"] and "no-store" in response.headers["cache-control"]
            for view in (immediate, fresh):
                assert view["assessment_id"] == s.identity and view["assignment_id"] == s.assignment
                assert view["state"] == "collection_closed" and view["close_reason"] == "participant_finished"
                assert view["waiting_for_result"] is True and view["accepted_answers"] == 2
                assert view["current_situation"] is None and view["allowed_actions"] == []
                assert "previous_situation" not in view
                assert view["final_situation"] == expected
                wire = json.dumps(view, ensure_ascii=False)
                assert all(hidden not in wire for hidden in (future["situation_id"], future["case_id"], first_answer, unsent))
            assert anonymous.get(runtime_url).status_code == 401
            assert s.admin.get(runtime_url).status_code == 404
            blocked = payload(fresh_owner.get(outcome_url + "/status"))
            assert blocked["collection_status"] == "collection_closed" and blocked["report_id"] is None
            assert blocked["result_summary"] is None
            assert fresh_owner.get(outcome_url + "/reports/latest").status_code == 404
            with s.connect.fresh() as connection:
                work = connection.execute("SELECT state FROM assessment_work WHERE id=%s", (running["id"],)).fetchone()
                assert work == {"state": "running"} and not release.is_set()
                assert not results.logical(connection, s.identity)
            return expected, [future["situation_id"], future["case_id"], first_answer, unsent], before_reads

        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                dispatcher.start()
                assert entered.wait(WAIT), "M6 provider was not reached"
                s.clock.now += timedelta(minutes=8)
                reloaded = payload(s.signed_in(s.participant).get(runtime_url))
                assert reloaded["assessment_id"] == s.identity and reloaded["assignment_id"] == s.assignment
                assert reloaded["previous_situation"] == paused["previous_situation"]
                assert reloaded["remaining_seconds"] == paused["remaining_seconds"] == 7189
                assert reloaded["current_situation"]["state"] == "ready"
                assert not reloaded["current_situation"]["materials"]
                pause_browser = None
                if live_browser:
                    pause_browser = check_live_between_browser(
                        s, previous=paused["previous_situation"], next_case=reloaded["current_situation"],
                        draft_text=unsent, remaining=7189,
                    )
                    assert pause_browser["browser_pause_reloaded"] and pause_browser["browser_autosaved"]
                    assert pause_browser["browser_explicit_open"] and pause_browser["editor_count"] == 1
                    second = pause_browser["open_response"]["current_situation"]
                    draft = read(s)["current_situation"]["draft"]
                    assert draft["version"] == second["draft"]["version"] + 1 and draft["text"] == unsent
                else:
                    second = step(s, "next", 1)["current_situation"]
                    draft = payload(s.owner.put(runtime_url + "/" + second["situation_id"] + "/draft", json={
                        "text": unsent, "expected_version": second["draft"]["version"],
                        "expected_revision": second["revision"], "edit_id": str(uuid4()),
                    }))
                assert second["situation_id"] == reloaded["current_situation"]["situation_id"]
                assert [job["kind"] for job in drive(s, ["prepare", "review"], controlled_as)] == ["prepare", "review"]
                assert not release.is_set() and not provider_timed_out.is_set()
                expected, hidden, held_before = pool.submit(close_while_held).result(WAIT)
                before_browser = check_live_final_browser(s, owner=fresh_owner, final=expected,
                                                         hidden=hidden) if live_browser else None
                with s.connect.fresh() as connection:
                    held_work = connection.execute("SELECT state FROM assessment_work WHERE id=%s",
                                                   (running["id"],)).fetchone()
                assert held_work == {"state": "running"} and not release.is_set() and not provider_timed_out.is_set()
                held_after = _counts(s)
                assert held_before == held_after == {"commands": 5, "submissions": 2, "m6_started": 1,
                    "m6_attempts": 0, "calculation_revisions": 0, "report_revisions": 0}

                release.set()
                assert report_finished.wait(BROWSER_AND_REPORT_WAIT), "dispatcher did not reach report publication"
                published_before = _counts(s)
                published_owner = s.signed_in(s.participant)
                status = payload(published_owner.get(outcome_url + "/status"))
                with s.connect() as connection:
                    packet = m6.collection(connection, s.identity)
                    saved = results.latest(connection, s.identity)
                    published = results.latest_report(connection, s.identity)
                assert packet["ready_for_total"] and saved["assessment_id"] == s.identity
                expected_pairs = sum(len(item["targets"]) for item in plan["route"][:2])
                assert packet["accepted_pairs"] == expected_pairs
                publication = {"id": published["id"], "results_revision_id": saved["revision_id"]}
                report_url = "/users/assessment/m8/reports/" + publication["id"]
                public = payload(published_owner.get(report_url))
                assert status["assessment_id"] == public["assessment_id"] == s.identity
                assert status["report_id"] == public["id"] == published["id"]
                assert status["results_revision_id"] == public["results_revision_id"] == published["results_revision_id"] == saved["revision_id"]
                assert status["result_summary"]["program_coverage"] == "partial"
                assert set(public["c67"]["coverage"]) == {"cycle_plan"}
                cuts = public["c67"]["coverage"]["cycle_plan"]
                expected_cuts = {
                    "indicator_assessments": (12, 29),
                    "components_with_score": (9, 22), "complete_components": (8, 22),
                    "skills_with_score": (6, 14), "complete_skills": (4, 14),
                }
                for cut, expected_ratio in expected_cuts.items():
                    assert (cuts[cut]["numerator"], cuts[cut]["denominator"]) == expected_ratio
                assert public["c67"]["coverage_context"]["assessment_plan"]["accepted_pairs"] == expected_pairs == 12
                assert s.admin.get(report_url).status_code == 403
                assert read(s)["final_situation"] == expected
                published_after = _counts(s)
                assert published_before == published_after == {"commands": 5, "submissions": 2,
                    "m6_started": expected_pairs, "m6_attempts": expected_pairs,
                    "calculation_revisions": 1, "report_revisions": 1}

                # Синтетическая ревизия B сохраняет факты той же оценки. Её отчёт
                # удерживается штатной очередью, пока владелец читает опубликованный A.
                later_result = deepcopy(saved["results"])
                later_result["result_ref"]["id"] = later_revision
                with s.connect() as connection:
                    connection.execute("""INSERT INTO m8_result_revisions
                        (id,results_id,revision_no,composition_checksum,payload_json,payload_checksum,reason,created_by)
                        VALUES(%s,%s,2,%s,%s::jsonb,%s,'synthetic pending publication',%s)""",
                        (later_revision, saved["id"], later_result["composition_checksum"],
                         storage.dump(later_result), checksum(later_result), s.participant))
                    closed = storage.assessment(connection, s.identity)
                    assert closed["plan_checksum"] == row["plan_checksum"]
                    later_work = storage.enqueue(connection, closed, kind="report", key=f"report:{later_revision}",
                                                 payload={"results_revision_id": later_revision})
                    assert later_work is not None
                dispatcher.notify()
                assert later_entered.wait(WAIT), "dispatcher did not start the newer report"
                newer_before_reads = _counts(s)
                still_ready = payload(published_owner.get(outcome_url + "/status"))
                assert still_ready["latest_results_revision_id"] == later_revision
                assert still_ready["results_revision_id"] == saved["revision_id"]
                assert still_ready["report_id"] == publication["id"]
                assert still_ready["result_summary"] == status["result_summary"]
                assert payload(published_owner.get(report_url)) == public
                after_browser = check_live_final_browser(
                    s, owner=published_owner, final=expected, hidden=hidden,
                    publication={**publication, "latest_results_revision_id": later_revision},
                ) if live_browser else None
                with s.connect.fresh() as connection:
                    pending = connection.execute("SELECT state FROM assessment_work WHERE id=%s",
                                                 (later_work["id"],)).fetchone()
                    assert pending == {"state": "running"} and not release_later.is_set()
                newer_after_reads = _counts(s)
                assert newer_before_reads == newer_after_reads == {**published_after, "calculation_revisions": 2}
                if live_browser:
                    (tmp_path / "ui07-final-m6-chromium.json").write_text(json.dumps({
                        "program_version": plan["program"]["version"],
                        "saved_plan": row["plan_checksum"],
                        "pause_spent_seconds": paused["remaining_seconds"] - reloaded["remaining_seconds"],
                        "pause_reloaded_and_opened": pause_browser["browser_explicit_open"],
                        "before_release": before_browser,
                        "after_publication": after_browser,
                        "held_before_reads": held_before,
                        "held_after_reads": held_after,
                        "published_before_reads": published_before,
                        "published_after_reads": published_after,
                        "newer_before_reads": newer_before_reads,
                        "newer_after_reads": newer_after_reads,
                        "m6_held_through_chromium": True,
                        "dispatcher_published": True,
                        "expected_pairs": expected_pairs,
                    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            finally:
                release.set()
                release_later.set()
                dispatcher.stop()
                for thread in tuple(worker_threads):
                    thread.join(WAIT)
                    assert not thread.is_alive(), "assessment worker did not stop"
                dispatcher.stop()
                assert dispatcher.thread is not None and not dispatcher.thread.is_alive(), "assessment dispatcher did not stop"
