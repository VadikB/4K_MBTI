"""Специалист в двух редакциях: HTTP, долговечная очередь и управляемые ответы."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Event
from uuid import uuid4

import pytest

from Api import m5_one_reply_catalog as bank
from Api.assessment import m6, m6_binding, m6_policy, one_reply, problems, results, storage, total, worker
from Api.llm.priority import PrioritySlots
from Api.m5_case_runtime import checksum
from scripts.release_specialist_test import install_working_on_stand
from tests.assessment_assignment_fixtures import payload
from tests.integration import test_one_reply_journey_db as journey
from tests.integration.test_p4k_s24_02_db import open_case
from tests.one_reply_m6 import evaluate, publish_registered_result
from tests.one_reply_stand import controlled_as, install, issue, or_db, organization, prepare


pytestmark = pytest.mark.integration
WAIT = 10


@pytest.fixture
def background(or_db, monkeypatch):
    with or_db() as c:
        program = install_working_on_stand(c, publisher=or_db.publisher, package_version=bank.BACKGROUND_PACKAGE_VERSION)
        assert program == install_working_on_stand(c, publisher=or_db.publisher, package_version=bank.BACKGROUND_PACKAGE_VERSION)
    with organization(or_db, monkeypatch, program) as s:
        s.assignment = issue(s, program, s.participant, "background")
        prepare(s)
        yield s


def packet(s):
    return payload(s.platform.get(s.url + "/m6"))


def first_job(s, position=0):
    with s.connect() as c:
        identity = c.execute("""SELECT p.work_id FROM assessment_m6_pairs p
            JOIN assessment_situations a ON a.situation_id=p.situation_id
            WHERE p.assessment_id=%s AND a.position=%s AND p.ordinal=0""",
            (s.identity, position)).fetchone()["work_id"]
        job = worker.claim(c, identity, at=s.clock.now)
        assert job is not None
        return job


def inputs(s):
    with s.connect() as c:
        return c.execute("""SELECT p.id,p.input_json,p.input_checksum,r.result_checksum
            FROM assessment_m6_pairs p LEFT JOIN assessment_m6_results r ON r.pair_id=p.id
            WHERE p.assessment_id=%s ORDER BY p.situation_id,p.ordinal""", (s.identity,)).fetchall()


def test_receipt_next_draft_and_each_pair_during_paused_queue(background, monkeypatch):
    s = background
    first = open_case(s, 0)["current_situation"]
    journey.drive(s, ["prepare", "review"], controlled_as)
    dispatcher = worker.Dispatcher()
    dispatcher.slots = PrioritySlots(1)
    monkeypatch.setattr(worker, "dispatcher", dispatcher)
    fanout_entered, release_fanout = Event(), Event()
    total_entered, release_total = Event(), Event()
    second_entered, release_second = Event(), Event()
    all_accepted = Event()
    fanout, pending, process = m6.fanout, total.pending, worker.process
    hits = []

    def paused_fanout(c, row, root):
        fanout(c, row, root)
        fanout_entered.set()
        assert release_fanout.wait(WAIT)

    def paused_total(c):
        if fanout_entered.is_set() and not total_entered.is_set():
            total_entered.set()
            assert release_total.wait(WAIT)
        pending(c)

    def provider(messages, job):
        if job["kind"] != "m6_indicator":
            return controlled_as(messages, job)
        hits.append(job["id"])
        if len(hits) == 2:
            second_entered.set()
            assert release_second.wait(WAIT)
        return evaluate(messages, job)

    def observed_process(connect, job, provider):
        process(connect, job, provider)
        if job["kind"] == "m6_indicator" and len(hits) == 3:
            all_accepted.set()

    monkeypatch.setattr(m6, "fanout", paused_fanout)
    monkeypatch.setattr(total, "pending", paused_total)
    monkeypatch.setattr(worker, "process", observed_process)
    monkeypatch.setattr(dispatcher, "provider", provider)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            dispatcher.start()
            submitted = pool.submit(journey.submit, s, first)
            assert fanout_entered.wait(WAIT)
            assert submitted.result(WAIT)["accepted_answers"] == 1

            def read_receipt():
                return payload(s.owner.get(s.url + "/runtime/receipt", params={"request_id": "submit-0"}))

            assert pool.submit(read_receipt).result(WAIT)["accepted"] is True
            next_view = pool.submit(journey.step, s, "next", 1).result(WAIT)
            current = next_view["current_situation"]
            assert next_view["state"] == "active" and current["position"] == 1
            release_fanout.set()
            assert total_entered.wait(WAIT)
            assert pool.submit(read_receipt).result(WAIT)["accepted"] is True

            draft_version = current["draft"]["version"]

            def write_draft():
                return payload(s.owner.put(s.url + "/runtime/" + current["situation_id"] + "/draft",
                    json={"text": "Черновик второй ситуации.", "expected_version": draft_version,
                          "expected_revision": current["revision"], "edit_id": str(uuid4())}))

            assert pool.submit(write_draft).result(WAIT)["version"] == draft_version + 1
            release_total.set()
            assert second_entered.wait(WAIT)
            interim = packet(s)
            assert not interim["collection_closed"] and not interim["ready_for_total"]
            assert interim["accepted_pairs"] == 1
            assert len(interim["closed_as"]) == 1
            records = interim["closed_as"][0]["records"]
            assert len(records) == 3 and sum(r["result_json"] is not None for r in records) == 1
            release_second.set()
            assert all_accepted.wait(WAIT)
            complete = packet(s)
            assert (complete["accepted_pairs"], complete["collection_checksum"]) == (3, None)
            assert journey.read(s)["current_situation"]["situation_id"] == current["situation_id"]
            with s.connect() as c:
                assert results.logical(c, s.identity) is None
                assert not results.status(c, s.identity)["report_id"]
        finally:
            release_fanout.set()
            release_total.set()
            release_second.set()
            dispatcher.stop()


@pytest.mark.parametrize("submitted,expected", [(2, 12), (8, 40)])
def test_frozen_inputs_and_final_report(background, submitted, expected):
    s = background
    before_close = []
    calls = []

    def provider(request, job):
        calls.append(job["id"])
        return evaluate(request, job)

    for position in range(submitted):
        current = open_case(s, position)["current_situation"]
        if position == submitted - 1:
            before_close = inputs(s)
        journey.submit(s, current)
        if submitted == 8 and position == 7:
            break
        with s.connect() as c:
            m6.fanout_pending(c)
        journey.drive(s, ["m6_indicator"], provider)
    if submitted == 2:
        assert packet(s)["accepted_pairs"] == expected
        before_close = inputs(s)
        open_case(s, 2)
        journey.step(s, "finish", 2)
    else:
        assert len(before_close) == 35 and all(item["result_checksum"] for item in before_close)
        assert packet(s)["accepted_pairs"] == 35
    with s.connect() as c:
        m6.fanout_pending(c)
        assert not results.logical(c, s.identity)
    new_calls = journey.drive(s, ["m6_indicator"], provider)
    assert len(new_calls) == expected - len(before_close)
    all_rows = inputs(s)
    assert len(calls) == len(set(calls)) == len(all_rows) == expected
    by_id = {row["id"]: row for row in all_rows}
    assert all(by_id[row["id"]] == row for row in before_close)
    assert all("collection_checksum" not in row["input_json"] and checksum(row["input_json"]) == row["input_checksum"]
               for row in all_rows)
    with s.connect() as c:
        saved = total.register(c, s.identity)
        assert total.register(c, s.identity)["revision_id"] == saved["revision_id"]
        assert len(saved["results"]["observations"]) == expected
        if submitted == 2:
            assert {target["reason"] for target in saved["results"]["actual_route"][2]["unassessed_targets"]} == {"interrupted"}
        assert c.execute("SELECT count(*) AS n FROM assessment_work WHERE assessment_id=%s AND kind='report'",
                         (s.identity,)).fetchone()["n"] == 1
    published = publish_registered_result(s.connect, saved, at=s.clock.now)
    status = payload(s.owner.get(f"/users/assessment/m8/assessments/{s.identity}/status"))
    assert status["report_id"] == published["id"]


def test_late_attempt_after_finishing_and_dispatcher_restart(background):
    s = background
    journey.submit(s, open_case(s, 0)["current_situation"])
    with s.connect() as c:
        m6.fanout_pending(c)
    old = first_job(s)
    started, release = Event(), Event()
    before = inputs(s)

    def held(request, job):
        started.set()
        assert release.wait(WAIT)
        return evaluate(request, job)

    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(worker.process, s.connect, old, held)
        try:
            assert started.wait(WAIT)
            journey.step(s, "finish", 1)
            assert inputs(s) == before
            with s.connect() as c:
                c.execute("UPDATE assessment_work SET lease_until=clock_timestamp()-interval '1 second' WHERE id=%s",
                          (old["id"],))
            replacement = worker.Dispatcher()
            replacement.slots = PrioritySlots(1)
            try:
                replacement.notify()
                replacement.notify()
                replacement.sync(maintenance=False)
                fresh = first_job(s)
                assert fresh["attempt_token"] != old["attempt_token"]
                worker.process(s.connect, fresh, evaluate)
            finally:
                replacement.stop()
            assert packet(s)["accepted_pairs"] == 1
        finally:
            release.set()
        future.result(WAIT)
    journey.drive(s, ["m6_indicator"], evaluate)
    with s.connect() as c:
        assert c.execute("SELECT disposition FROM assessment_llm_attempts WHERE work_id=%s ORDER BY created_at",
                         (old["id"],)).fetchall() == [{"disposition": "applied"}, {"disposition": "discarded"}]
        saved = total.register(c, s.identity)
        assert total.register(c, s.identity)["revision_id"] == saved["revision_id"]
        assert len(saved["results"]["observations"]) == 3


def test_two_failure_sources_bound_and_recovered_individually(background):
    s = background
    failed = []
    for position in range(2):
        journey.submit(s, open_case(s, position)["current_situation"])
        with s.connect() as c:
            m6.fanout_pending(c)
        job = first_job(s, position)

        def fail(*_):
            raise ValueError("controlled provider failure with private diagnostic text")

        worker.process(s.connect, job, fail)
        failed.append(job)
        journey.drive(s, ["m6_indicator"], evaluate)
    open_case(s, 2)
    with s.connect() as c:
        problems.reconcile(c)
        scope = next(row for row in problems.list_rows(c)
                     if row["scope_json"]["assessment_id"] == s.identity and row["scope_json"]["phase"] == "m6")
        diagnosis = problems.project(scope, connection=c, detail=True)
        assert diagnosis["situation_id"] is None
        assert [(work["position_number"], work["case_id"], work["case_version"], work["attempt"],
                 work["package"]["id"], work["error_code"]) for work in diagnosis["diagnosis"]["work"]] == [
            (1, "CASE.SPEC.01", "v0.13", 1, "assessment-m6", "M6_PROVIDER_FAILED"),
            (2, "CASE.SPEC.02", "v0.14", 1, "assessment-m6", "M6_PROVIDER_FAILED"),
        ]
        for work, job in zip(diagnosis["diagnosis"]["work"], failed, strict=True):
            assert work["situation_id"] == str(job["situation_id"]) and work["indicator_id"]
    assert journey.read(s)["state"] == "active" and not journey.read(s)["problems"]
    journey.step(s, "finish", 2)
    with s.connect() as c:
        assert total.register(c, s.identity) is None
        item = c.execute("SELECT * FROM assessment_m6_pairs WHERE work_id=%s", (failed[0]["id"],)).fetchone()
        row = storage.assessment(c, s.identity)
        other = deepcopy(dict(item))
        other["input_json"]["criterion"]["ref"]["m2_version"] = "substituted"
        other["input_checksum"] = checksum(other["input_json"])
        with pytest.raises(ValueError, match="M6_PAIR_INPUT_CHANGED"):
            m6_binding.verify_pair(c, row, other)
    already = {x["id"]: x for x in inputs(s) if x["result_checksum"]}
    for index, job in enumerate(failed, 1):
        payload(s.platform.post(s.url + "/m6/" + str(job["id"]) + "/retry"))
        assert len(journey.drive(s, ["m6_indicator"], evaluate)) == 1
        with s.connect() as c:
            current = total.register(c, s.identity)
            assert bool(current) == (index == len(failed))
    after = {x["id"]: x for x in inputs(s)}
    assert all(after[identity] == row for identity, row in already.items())


def test_background_program_is_separate_and_old_plan_stays_deferred(background, monkeypatch):
    s = background
    with s.connect() as c:
        old_program = install(c, s.connect.publisher)
        early_plan = storage.assessment(c, s.identity)["plan_json"]
        old_definition = c.execute("SELECT source_refs_json FROM assessment_program_definitions WHERE id=%s",
                                   (old_program["program_id"],)).fetchone()["source_refs_json"]["assessment_execution"]
        assert old_definition["execution"]["m6_start"] == m6_policy.AFTER_COLLECTION
        assert early_plan["execution"]["m6_start"] == m6_policy.AFTER_AS
    with organization(s.connect, monkeypatch, old_program, code="deferred") as old:
        old.assignment = issue(old, old_program, old.participant, "old-version")
        prepare(old)
        for scenario in (s, old):
            journey.submit(scenario, open_case(scenario, 0)["current_situation"])
        with s.connect() as c:
            m6.fanout_pending(c)
        assert len(inputs(s)) == 3 and not inputs(old)
        journey.drive(s, ["m6_indicator"], evaluate)
        with s.connect() as c:
            pair = c.execute("SELECT * FROM assessment_m6_pairs WHERE assessment_id=%s LIMIT 1", (s.identity,)).fetchone()
            with pytest.raises(ValueError, match="M6_PAIR_OWNER_MISMATCH"):
                m6_binding.verify_pair(c, storage.assessment(c, old.identity), pair)
        for scenario in (s, old):
            journey.submit(scenario, open_case(scenario, 1)["current_situation"])
            open_case(scenario, 2)
            journey.step(scenario, "finish", 2)
        with s.connect() as c:
            m6.fanout_pending(c)
            reverse = c.execute("""SELECT p.work_id FROM assessment_m6_pairs p
                JOIN assessment_situations sit ON sit.situation_id=p.situation_id
                WHERE p.assessment_id=%s ORDER BY sit.position DESC,p.ordinal""", (old.identity,)).fetchall()
        old_inputs = inputs(old)
        assert len(old_inputs) == 12 and all(row["input_json"]["collection_checksum"] for row in old_inputs)
        for record in reverse:
            with s.connect() as c:
                job = worker.claim(c, record["work_id"], at=s.clock.now)
            assert job is not None
            worker.process(s.connect, job, evaluate)
        journey.drive(s, ["m6_indicator"], evaluate)
        with s.connect() as c:
            early_outcome = total.register(c, s.identity)["results"]
            old_outcome = total.register(c, old.identity)["results"]
        def contributions(result):
            return [{key: value for key, value in item.items() if key != "included_revision_ids"}
                    for item in result["indicator_contributions"]]

        assert contributions(early_outcome) == contributions(old_outcome)
        assert early_outcome["assessed_skill_profile"] == old_outcome["assessed_skill_profile"]
    monkeypatch.setattr(one_reply, "require_environment", lambda _c: "shared_test")
    with pytest.raises(PermissionError, match="ONE_REPLY_SYNTHETIC_STAND_REQUIRED"):
        one_reply.require_program_environment(None, bank.BACKGROUND_PACKAGE_VERSION)


def test_shared_priority_and_next_selection_with_two_assessments(background, monkeypatch):
    s = background
    with organization(s.connect, monkeypatch, s.program, code="second-background") as other:
        other.assignment = issue(other, s.program, other.participant, "second-assignment")
        prepare(other)
        for scenario in (s, other):
            journey.submit(scenario, open_case(scenario, 0)["current_situation"])
        dispatcher = worker.Dispatcher()
        dispatcher.slots = PrioritySlots(1)
        try:
            rows = dispatcher.sync(maintenance=False)
            dispatcher.slots.register("live-dialogue", 1)
            assert all(not dispatcher.slots.take(str(row["id"])) for row in rows)
            assert dispatcher.slots.take("live-dialogue")
            assert all(not dispatcher.slots.take(str(row["id"])) for row in rows)
            dispatcher.slots.release()

            def claim_next():
                rows = dispatcher.sync(maintenance=False)
                selected = next(row for row in rows if dispatcher.slots.take(str(row["id"])))
                with s.connect() as c:
                    return worker.claim(c, selected["id"], at=s.clock.now)

            order = []
            for _ in range(4):
                job = claim_next()
                order.append(job["kind"])
                worker.process(s.connect, job, controlled_as)
                dispatcher.slots.release()
            assert order.count("prepare") == order.count("review") == 2

            # Две AS вправе занять два слота. Из той же AS одновременно
            # доступна одна пара, а появившийся P1 получает следующий слот.
            dispatcher.stop()
            dispatcher.slots = PrioritySlots(2)
            pair_a, pair_b = claim_next(), claim_next()
            assert pair_a["assessment_id"] != pair_b["assessment_id"]
            assert pair_a["priority"] == pair_b["priority"] == 3
            assert not dispatcher.sync(maintenance=False)
            dispatcher.slots.register("incoming-dialogue", 1)
            worker.process(s.connect, pair_a, evaluate)
            dispatcher.slots.release()
            rows = dispatcher.sync(maintenance=False)
            assert len(rows) == 1
            assert not dispatcher.slots.take(str(rows[0]["id"]))
            assert dispatcher.slots.take("incoming-dialogue")
            dispatcher.slots.release()
            worker.process(s.connect, pair_b, evaluate)
            dispatcher.slots.release()
        finally:
            dispatcher.stop()


def test_watchdog_counts_m6_delay_only_while_pair_can_run(background, monkeypatch):
    from Api.assessment import incidents

    s = background
    journey.submit(s, open_case(s, 0)["current_situation"])
    journey.drive(s, ["prepare", "review"], controlled_as)
    monkeypatch.setattr(incidents.observations, "delay_seconds", lambda: 60)
    with s.connect() as c:
        m6.fanout_pending(c)
        c.execute("""UPDATE assessment_work SET created_at=clock_timestamp()-interval '10 minutes'
            WHERE assessment_id=%s AND kind='m6_indicator'""", (s.identity,))
        incidents.watchdog(c)
        problems.reconcile(c)
        assert not incidents.list_active(c, assessment_id=s.identity)
    first = first_job(s)
    worker.process(s.connect, first, evaluate)
    with s.connect() as c:
        incidents.watchdog(c, m6_available_for=60)
        problems.reconcile(c)
        assert not incidents.list_active(c, assessment_id=s.identity)
        monkeypatch.setattr(incidents.observations, "delay_seconds", lambda: 0)
        incidents.watchdog(c, m6_available_for=0)
        problems.reconcile(c)
        issue, = incidents.list_active(c, assessment_id=s.identity)
        assert issue["stage"] == "queue"


def test_watchdog_waits_for_capacity_after_higher_priority_preparation(background, monkeypatch):
    from Api.assessment import incidents
    from Api.llm import priority

    s = background
    journey.submit(s, open_case(s, 0)["current_situation"])
    elapsed = 0
    monkeypatch.setattr(priority, "monotonic", lambda: elapsed)
    dispatcher = worker.Dispatcher()
    dispatcher.slots = PrioritySlots(1)
    assert dispatcher.slots.acquire(blocking=False)
    delay = incidents.observations.delay_seconds()

    def scan():
        dispatcher.last_watchdog = None
        return dispatcher.sync()

    def active():
        with s.connect() as c:
            problems.reconcile(c)
            return incidents.list_active(c, assessment_id=s.identity)

    try:
        scan()
        with s.connect() as c:
            c.execute("""UPDATE assessment_work SET created_at=clock_timestamp()-interval '10 minutes'
                WHERE assessment_id=%s AND kind='m6_indicator'""", (s.identity,))
        elapsed += delay + 1
        scan()
        assert not active()

        dispatcher.slots.release()
        queue = scan()
        prep, pair = queue
        assert (prep["priority"], pair["priority"]) == (2, 3)
        assert not active()
        assert not dispatcher.slots.take(str(pair["id"]))
        assert dispatcher.slots.take(str(prep["id"]))
        assert [x["kind"] for x in journey.drive(s, ["prepare", "review"], controlled_as)] == ["prepare", "review"]

        dispatcher.slots.release()
        scan()
        assert not active()
        elapsed += delay + 1
        scan()
        issue, = active()
        assert issue["stage"] == "queue"
        with s.connect() as c:
            alarm, = c.execute("""SELECT scope_json->'finding'->'evidence' AS evidence
                FROM preparation_observations WHERE source='assessment_incident' AND stage='queue'
                AND scope_json->>'assessment_id'=%s AND scope_json->>'outcome'='failed'""",
                (str(s.identity),)).fetchall()
        assert alarm["evidence"]["operation"] == str(pair["id"])
        assert alarm["evidence"]["error_code"] == "ASSESSMENT_WORK_DELAYED"
    finally:
        dispatcher.stop()
