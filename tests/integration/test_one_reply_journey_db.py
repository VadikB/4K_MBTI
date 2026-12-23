"""OR-08. Проверяется общий HTTP и очередь, ответы обоих провайдеров управляемые."""
from collections import Counter
from copy import copy
from hashlib import sha256
from io import BytesIO
import json
from uuid import uuid4
import os
from pathlib import Path
from time import perf_counter

import pytest
from pypdf import PdfReader

from Api import assessment_programs as programs
from Api.assessment import m6, results, storage, total, worker
from Api.m5_case_runtime import checksum
from Api.schema_bootstrap import schema_marker
from tests.assessment_assignment_fixtures import confirm_profile, payload
from tests.integration.test_assessment_assignment_db import _controlled_as, _controlled_m6
from tests.integration.test_one_reply_program_db import evidence, old, student
from tests.one_reply_m6 import evaluate, publish_registered_result
from tests.one_reply_stand import ANSWERS, controlled_as, install, issue, one_reply_ready, or_db, organization, prepare, user
from tests.historical_specialist import before_retirement
from tests.one_reply_support import logistics_context, logistics_response

pytestmark = pytest.mark.integration


def pdf_identity(data):
    # Typst при повторной выгрузке проставляет дату и идентификатор файла заново.
    reader = PdfReader(BytesIO(data))
    return {"sha256": sha256(data).hexdigest(), "created": reader.metadata.creation_date,
            "pages": [{"size": list(map(float, page.mediabox)),
                       "text": sha256(page.extract_text().encode()).hexdigest(),
                       "drawing": sha256(page.get_contents().get_data()).hexdigest()}
                      for page in reader.pages]}


def protected(c):
    from Api.schema_bootstrap import ACTIVE_FEATURE_TABLES
    from tests.integration.test_legacy04_runtime_schema_db import _feature_rows
    snapshot = _feature_rows(c, ACTIVE_FEATURE_TABLES | {"retired_assessment_operations"})
    assert len(snapshot) == 6 and all(snapshot.values())
    return {table: checksum(rows) for table, rows in snapshot.items()}


def sentinels(c, org, uid):
    subject = uuid4()
    c.execute("""INSERT INTO agent_conversation_sessions(session_id,mode,stage,user_id)
        VALUES('or-control','web','ask_personal_data_consent',%s)""", (uid,))
    c.execute("""INSERT INTO educational_project_organizations(source_system,project_ref,project_code,organization_id)
        VALUES('telegram_student_bot','stand','synthetic',%s)""", (org,))
    c.execute("""INSERT INTO telegram_assessment_subjects(external_subject_ref,organization_id,runtime_owner_id)
        VALUES(%s,%s,%s)""", (subject, org, uid))
    c.execute("""INSERT INTO external_educational_contexts(source_system,assignment_ref,organization_id,
        recipient_user_id,external_subject_ref,runtime_assignment_ref,status,snapshot_json,snapshot_checksum)
        VALUES('telegram_student_bot','or-history',%s,%s,%s,'student-pilot','awaiting_admission','{}',%s)""",
        (org, uid, subject, checksum({})))
    c.execute("""INSERT INTO educational_channel_operations(assignment_ref,idempotency_key,request_checksum,
        request_json,execution_json,status,result_json,completed_at) VALUES('or-history','receipt',%s,
        '{}','{}','completed','{}',now())""", (checksum({}),))
    c.execute("""INSERT INTO retired_assessment_operations VALUES('connection',%s,0,'or-historical',%s,false)""",
              (org, checksum({})))
    return protected(c)


def drive(s, kinds, provider):
    attempts = []
    while True:
        t = perf_counter()
        with s.connect() as c:
            rows = c.execute("""SELECT id FROM assessment_work WHERE assessment_id=%s AND state='queued'
                    AND kind=ANY(%s) ORDER BY priority,created_at,id""", (s.identity, kinds)).fetchall()
            job = next((claim for r in rows if (claim := worker.claim(c, r["id"], at=s.clock.now))), None)
        if not job:
            return attempts
        worker.process(s.connect, job, provider, at=s.clock.now)
        attempts.append({"kind": job["kind"], "attempt": job["attempt"], "ms": round(1000 * (perf_counter() - t))})
        assert len(attempts) <= 60


def step(s, kind, position, **fields):
    command = {"request_id": f"{kind}-{position}", "expected_position": position, "kind": kind, **fields}
    if kind in {"start", "next", "submit", "finish", "skip"}:
        view = read(s)
        current = view["current_situation"]
        if kind in {"start", "next"} and view.get("participant_opening") and current:
            command.setdefault("situation_id", current["situation_id"])
            command.setdefault("expected_revision", current["revision"])
        if kind in {"submit", "finish", "skip"} and view.get("submission_contract"):
            command.setdefault("expected_state", view["state"])
            command.setdefault("confirmation", ("answer" if command.get("text", "").strip() else "empty")
                               if kind == "submit" else kind)
            if current:
                command.setdefault("expected_revision", current["revision"])
                command.setdefault("situation_id", current["situation_id"])
                command.setdefault("draft_version", current["draft"].get("version", 0))
    return payload(s.owner.post(s.url + "/runtime/commands", json=command))


def submit(s, current, **fields):
    return step(s, "submit", current["position"], situation_id=current["situation_id"],
                expected_revision=current["revision"],
                text="Предлагаю проверить примеры по реестру. Кто подтвердит условия?", **fields)


def logistic_reply(request, job):
    return {"content": json.dumps(logistics_response(request), ensure_ascii=False)}


def counts(plan):
    targets = [x["indicator_id"] for entry in plan["route"] for x in entry["targets"]]
    return len(plan["route"]), len(targets), len(set(targets))


def read(s):
    return payload(s.owner.get(s.url + "/runtime"))


def register(s, provider, expected):
    with s.connect() as c:
        m6.fanout_pending(c)
        assert not total.register(c, s.identity)
    attempts = drive(s, ["m6_indicator"], provider)
    with s.connect() as c:
        packet = m6.collection(c, s.identity)
        assert packet["ready_for_total"] and packet["accepted_pairs"] == expected, len(attempts)
        assert len(attempts) == expected
        saved = total.register(c, s.identity)
        assert total.register(c, s.identity)["revision_id"] == saved["revision_id"]
        assert results.has_saved_completion(c, s.identity)
        assert not results.status(c, s.identity)["report_id"]
        with pytest.raises(ValueError, match="M8_REPORT_NOT_FOUND"):
            results.latest_report(c, s.identity)
    published = publish_registered_result(s.connect, saved, at=s.clock.now)
    url = "/users/assessment/m8/reports/" + published["id"]
    report = payload(s.owner.get(url))
    pdf = s.owner.get(url + "/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    return url, report, pdf.content, saved


def written(s, provider, neighbor=None, *, background_m6=False):
    stats = []
    with s.connect() as c:
        row = storage.assessment(c, s.identity)
        plan = row["plan_json"]
        assert checksum(plan) == row["plan_checksum"] and counts(plan) == (8, 40, 29)
        assert plan["timing"] == {"time_budget_seconds": 7200, "calendar_window_seconds": 259200}
        assert plan["execution"]["m6_start"] == ("after_as_closed" if background_m6 else "after_collection_closed")
        pilot = plan.get("one_reply_context") == "w02_assigned_role_v1" and plan["program"]["version"] == "2.4.1"
        assert plan["as_prompt_package"]["version"] == ("2.9.1" if pilot else "2.8.0")
        assert plan["m6_mechanism"]["version"] == ("3.10.0" if background_m6 else "3.9.0")
    for position, entry in enumerate(plan["route"]):
        attempts = drive(s, ["prepare", "review"], provider)
        assert [x["kind"] for x in attempts] == ["prepare", "review"], attempts
        before = perf_counter()
        current = step(s, "next" if position else "start", position)["current_situation"]
        assert current["case_id"] == entry["case"]["id"] == "CASE.SPEC." + f"{position+1 if position<7 else 9:02}"
        assert current["materials"][-1]["question"] and current["reply_to"]
        stats.append({"position": position + 1, "id": current["case_id"], "materials": len(current["materials"]),
                      "open_ms": round(1000 * (perf_counter() - before)), "work": attempts})
        if position == 6:
            s.connect.restart()
            assert read(s)["current_situation"] == current
        outcome = submit(s, current)
        if position == 6 and neighbor:
            neighbor()
        if position < 7:
            with s.connect() as c:
                m6.fanout_pending(c, limit=1)
                existing = c.execute("SELECT 1 FROM assessment_m6_pairs WHERE assessment_id=%s", (s.identity,)).fetchone()
                assert bool(existing) is background_m6
                assert total.register(c, s.identity) is None
            assert outcome["state"] == "between"
    start = perf_counter()
    assert outcome["state"] == "collection_closed" and outcome["waiting_for_result"]
    url, report, pdf, saved = register(s, evaluate, 40)
    elapsed = round(1000 * (perf_counter() - start))
    assert saved["results"]["partial_result"]["plan_completed"]
    with s.connect() as c:
        grouped = Counter(x["kind"] for x in c.execute("""SELECT h.kind FROM assessment_history h
            JOIN assessment_situations s USING(situation_id) WHERE s.assessment_id=%s""", (s.identity,)))
        assert grouped == {"opened": 8, "material": 44, "turn": 8, "closed": 8}
        work = Counter(x["kind"] for x in c.execute("SELECT kind FROM assessment_work WHERE assessment_id=%s",
                                                   (s.identity,)))
        assert work == {"prepare": 8, "review": 8, "m6": 8, "m6_indicator": 40, "report": 1}
        pairs = c.execute("""SELECT s.position,p.indicator_id,p.input_checksum,r.result_checksum
            FROM assessment_m6_pairs p JOIN assessment_situations s USING(situation_id)
            JOIN assessment_m6_results r ON r.pair_id=p.id
            WHERE p.assessment_id=%s ORDER BY s.position,p.ordinal""", (s.identity,)).fetchall()
        assert {(p["position"], p["indicator_id"]) for p in pairs} == {
            (i, t["indicator_id"]) for i, item in enumerate(plan["route"]) for t in item["targets"]}
        marks = schema_marker(c)
    name = "full" if not neighbor else "logistics"
    evidence(name + "/summary.json", {"identity": s.identity, "schema": marks, "program": s.program,
             "plan_checksum": row["plan_checksum"], "positions": stats, "history": grouped, "work": work,
             "after_close_ms": elapsed, "pairs": pairs, "pdf_sha256": sha256(pdf).hexdigest()})
    evidence(name + "/report.json", report)
    if base := os.getenv("OR_EVIDENCE"):
        (Path(base) / name / "report.pdf").write_bytes(pdf)
    return url, report


def test_full_education(one_reply_ready):
    written(one_reply_ready, controlled_as)
    one_reply_ready.connect.application_check()


def ordinary(s, uid, assignment, student_mode=False):
    a = copy(s)
    a.owner, a.participant, a.assignment = s.signed_in(uid), uid, assignment
    confirm_profile(a.owner, uid, {"answer_5": "Стажировка в библиотеке, сверял списки."} if student_mode else ANSWERS)
    a.identity = payload(a.owner.post(f"/users/assessment/assignments/{assignment}/prepare"))["assessment_id"]
    a.url = "/users/assessment/" + a.identity
    with a.connect() as c:
        plan = storage.assessment(c, a.identity)["plan_json"]
        assert counts(plan) == ((5, 39, 36) if student_mode else (9, 55, 39))
        assert plan["as_prompt_package"]["version"] == "2.7.1" and plan["m6_mechanism"]["version"] == "3.8.3"
    payload(a.owner.post(a.url + "/runtime/prepare"))
    drive(a, ["prepare", "review"], _controlled_as)
    a.current = step(a, "start", 0)["current_situation"]
    assert a.current["actors"] and a.current["recipient_options"]
    return a


def _historical_snapshot(c, ids):
    result = {}
    for table in ("assessments", "assessment_situations", "assessment_actions", "assessment_work",
                  "assessment_clock_intervals", "assessment_m6_pairs"):
        rows = c.execute(f"""SELECT to_jsonb(t)::text AS contents FROM {table} t
            WHERE assessment_id=ANY(%s::uuid[]) ORDER BY 1""", (ids,)).fetchall()
        result[table] = checksum([r["contents"] for r in rows])
    return result


def _check_withdrawal(s, spec, a, pending, pending_id, queued):
    from Api.assessment import retirement

    assert retirement.retired({"code": "specialist_pilot", "version": "2.3"})
    removed = spec["program_id"]
    def denied(response):
        assert payload(response, 409)["detail"] == retirement.ERROR

    for url, key in (("/users/admin/assessment-programs", "items"),
                     ("/users/admin/organizations", "assessment_programs")):
        assert removed not in [item["id"] for item in payload(s.platform.get(url))[key]]
    state = payload(s.platform.get(s.path + "/assessment-program"))["connection"]
    assert state["available_for_new_assignments"] is False
    assert "assessment_execution" not in state["source_refs_json"]
    assert payload(s.admin.get(s.path + "/assessment-source-options")) == {"configurations": [], "roles": []}
    unavailable = payload(s.admin.post(s.assign_path, json={"assignment_ref": "specialist-pilot",
        "program_definition_id": removed, "user_ids": [s.participant], "operation_id": "after-removal"}), 409)
    assert unavailable["detail"] == "PROGRAM_NOT_AVAILABLE_FOR_NEW_ASSIGNMENTS"
    denied(a.owner.get(a.url + "/runtime"))
    denied(a.owner.post(a.url + "/runtime/prepare"))
    denied(a.owner.put(a.url + "/runtime/" + a.current["situation_id"] + "/draft",
                       json={"expected_version": 1, "text": "Поздняя запись"}))
    for kind in ("start", "turn", "submit", "finish"):
        denied(a.owner.post(a.url + "/runtime/commands", json={"kind": kind, "expected_position": 0,
            "request_id": "withdrawn-" + kind, "situation_id": a.current["situation_id"]}))
    assert s.owner.get(a.url + "/runtime").status_code == 404
    for uid, assignment, client in ((pending, pending_id, s.signed_in(pending)), (a.participant, a.assignment, a.owner)):
        denied(client.get(f"/users/assessment/assignments/{assignment}/assessment"))
        denied(client.post(f"/users/assessment/assignments/{assignment}/prepare"))
        assert not payload(client.get(f"/users/{uid}/acquaintance")).get("assignment_id")
        assert payload(client.get(f"/users/{uid}/journey-state"))["next_action"] != "resume_assessment"
        dashboard = payload(client.get(f"/users/{uid}/session-bootstrap"))["dashboard"]
        assert not any(card.get("assignment_id") == assignment for card in dashboard["current_assessments"])
    with s.connect() as c:
        job = c.execute("""SELECT id FROM assessment_work WHERE assessment_id=%s AND state='queued'
            AND kind IN ('dialogue','character')""", (queued.identity,)).fetchone()
        assert job and worker.claim(c, job["id"]) is None
        with pytest.raises(ValueError, match=retirement.ERROR):
            old(c, s.connect.publisher)
    assert job["id"] not in [item["id"] for item in worker.Dispatcher().sync()]
    return {"withdrawn_program_id": removed, "version": "2.3", "administrative_issue": unavailable["detail"],
            "participant": retirement.ERROR, "dialogue_claim": False, "listed": False, "resume": False}


def test_switch_with_old_draft_pending_assignment_and_student(or_db, monkeypatch, request):
    legacy = pytest.MonkeyPatch()
    request.addfinalizer(legacy.undo)
    before_retirement(legacy)
    with or_db() as c:
        spec = old(c, or_db.publisher)
        study = student(c, or_db.publisher)
    with organization(or_db, monkeypatch, spec) as s, organization(
            or_db, monkeypatch, study, code="study", ref="student-pilot") as b:
        with or_db() as c:
            older = user(c, s.organization, "older")
            pending = user(c, s.organization, "pending")
            archived = user(c, s.organization, "completed")
            waiting = user(c, s.organization, "queued")
        pending_id = issue(s, spec, pending, "issue-pending")
        a = ordinary(s, older, issue(s, spec, older, "issue-older"))
        text = "Сначала проверю ограничения."
        payload(a.owner.put(a.url + "/runtime/" + a.current["situation_id"] + "/draft",
                            json={"expected_version": 0, "text": text}))
        previous = read(a)
        assert previous["current_situation"]["draft"]["text"] == text
        d = ordinary(s, archived, issue(s, spec, archived, "completed"))
        submit(d, d.current, recipients=["participant"])
        drive(d, ["prepare", "review", "dialogue", "character"], _controlled_as)
        step(d, "finish", 1)
        with or_db() as c:
            targets = len(storage.assessment(c, d.identity)["plan_json"]["route"][0]["targets"])
        old_path, old_report, old_pdf, _ = register(d, _controlled_m6, targets)
        queued = ordinary(s, waiting, issue(s, spec, waiting, "queued-dialogue"))
        step(queued, "turn", 0, situation_id=queued.current["situation_id"],
             expected_revision=queued.current["revision"], text="Поясните запрос.", recipients=["participant"])
        with or_db() as c:
            ids = [str(x["assessment_id"]) for x in c.execute(
                "SELECT assessment_id FROM assessments WHERE program_definition_id=%s AND status<>'collection_closed'",
                (spec["program_id"],))]
            assert len(ids) == 3
            frozen = _historical_snapshot(c, ids)
        legacy.undo()
        proof = _check_withdrawal(s, spec, a, pending, pending_id, queued)
        enrollment = payload(b.admin.post(b.assign_path, json={"assignment_ref": "student-pilot",
            "user_ids": [b.participant], "operation_id": "issue-student", "program_definition_id": study["program_id"]}))
        enrolled = ordinary(b, b.participant, enrollment["items"][0]["assignment_id"], True)
        with or_db() as c:
            controls = sentinels(c, b.organization, user(c, b.organization, "control"))
            candidate = install(c, or_db.publisher)
            assert programs.current_connection(c, organization_id=s.organization)["program_definition_id"] == spec["program_id"]
            assert student(c, or_db.publisher) == study
            assert install(c, or_db.publisher) == candidate
        or_db.restart()
        or_db.application_check()
        selected = {"program_definition_id": candidate["program_id"], "operation_id": "switch-24"}
        payload(s.platform.put(s.path + "/assessment-program", json=selected))
        stale = {"program_definition_id": spec["program_id"], "user_ids": [s.participant],
                 "assignment_ref": "specialist-pilot", "operation_id": "switch-issue"}
        assert payload(s.admin.post(s.assign_path, json=stale), 409)["detail"] == "PROGRAM_SOURCE_SELECTION_STALE"
        fresh = {**stale, "program_definition_id": candidate["program_id"]}
        for uid in (older, pending):
            protected_request = {**fresh, "user_ids": [uid], "operation_id": f"preserve-{uid}"}
            assert payload(s.admin.post(s.assign_path, json=protected_request),
                           409)["detail"] == "ASSESSMENT_ASSIGNMENT_PROGRAM_FROZEN"
        accepted = payload(s.admin.post(s.assign_path, json=fresh))
        s.assignment = accepted["items"][0]["assignment_id"]
        s.program = candidate
        prepare(s, professional=logistics_context())
        assert payload(a.owner.get(a.url + "/runtime"), 409)["detail"] == "SPECIALIST_DIALOGUE_RETIRED"
        assert read(enrolled)["current_situation"] == enrolled.current
        rejected = payload(s.platform.put(s.path + "/assessment-program", json={
            "program_definition_id": spec["program_id"], "operation_id": "switch-back"}), 409)
        assert rejected["detail"] == "PROGRAM_NOT_AVAILABLE"
        payload(s.platform.put(s.path + "/assessment-program", json={
            "program_definition_id": spec["program_id"], "operation_id": "initial-connect"}))
        assert payload(s.admin.post(s.assign_path, json=fresh)) == accepted
        assert payload(s.admin.post(s.assign_path, json=stale), 409)["detail"] == "ASSIGNMENT_OPERATION_SCOPE_MISMATCH"
        payload(s.platform.put(s.path + "/assessment-program", json=selected))
        with or_db() as c:
            assert programs.current_connection(c, organization_id=s.organization)["program_definition_id"] == candidate["program_id"]
            c.execute("UPDATE assessment_program_definitions SET status='retired' WHERE id=%s", (candidate["program_id"],))
            assert candidate["program_id"] not in {p["id"] for p in programs.list_assignable(c)}
        assert payload(s.admin.post(s.assign_path, json={**fresh, "operation_id": "withdrawn"}),
                       409)["detail"] == "PROGRAM_NOT_AVAILABLE_FOR_NEW_ASSIGNMENTS"

        def eligible_neighbor():
            submit(enrolled, enrolled.current, recipients=["participant"])
            drive(enrolled, ["prepare", "review", "dialogue", "character"], _controlled_as)
            with or_db() as c:
                m6.fanout_pending(c, limit=1)
                assert c.execute("SELECT 1 FROM assessment_m6_pairs WHERE assessment_id=%s", (enrolled.identity,)).fetchone()

        url, report = written(s, logistic_reply, eligible_neighbor)
        or_db.restart()
        or_db.application_check()
        with or_db() as c:
            assert protected(c) == controls
            evidence("protected.json", controls)
            assert _historical_snapshot(c, ids) == frozen
            evidence("withdrawal.json", {**proof, "frozen": frozen, "unchanged": True, "open_old": len(ids),
                                         "reconnect": rejected["detail"]})
        closed_runtime = read(d)
        assert not closed_runtime["current_situation"] and not closed_runtime["allowed_actions"]
        assert payload(s.owner.get(url)) == report
        assert payload(d.owner.get(old_path)) == old_report
        again = d.owner.get(old_path + "/pdf")
        assert again.status_code == 200 and again.content.startswith(b"%PDF")
        before_pdf = pdf_identity(old_pdf)
        after_pdf = pdf_identity(again.content)
        assert before_pdf["pages"] and before_pdf["pages"] == after_pdf["pages"]
        evidence("specialist-23/verification.json", {"before": before_pdf, "after": after_pdf})
        if base := os.getenv("OR_EVIDENCE"):
            folder = Path(base) / "specialist-23"
            (folder / "before.pdf").write_bytes(old_pdf)
            (folder / "after.pdf").write_bytes(again.content)
        assert payload(a.owner.get(a.url + "/runtime"), 409)["detail"] == "SPECIALIST_DIALOGUE_RETIRED"
        assert b.admin.get("/users/admin/m8-access/reports/" + report["id"]).status_code in (403, 404)
