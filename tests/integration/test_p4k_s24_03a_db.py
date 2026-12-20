"""OneReply 3.10.0, immutable assessments and targeted recovery on disposable PostgreSQL."""
from copy import deepcopy
import json

import pytest

from Api import m5_one_reply_catalog as bank
from Api.assessment import assignment, m6, m6_binding, m6_input, m6_result, one_reply, problems, results, storage, total, worker
from Api.m5_case_runtime import checksum
from scripts.release_specialist_test import install_working_on_stand
from tests.assessment_assignment_fixtures import payload
from tests.integration import test_one_reply_journey_db as journey
from tests.integration.test_p4k_s24_02_db import open_case
from tests.integration.test_p4k_s24_03_db import inputs, packet
from tests.one_reply_m6 import evaluate
from tests.one_reply_stand import install, issue, or_db, organization, prepare  # noqa: F401


pytestmark = pytest.mark.integration
QUOTE = "Предлагаю проверить примеры по реестру."


def work_ids(s, position):
    with s.connect() as c:
        return [row["work_id"] for row in c.execute("""SELECT p.work_id FROM assessment_m6_pairs p
            JOIN assessment_situations sit ON sit.situation_id=p.situation_id
            WHERE p.assessment_id=%s AND sit.position=%s ORDER BY p.ordinal""", (s.identity, position)).fetchall()]


def assess(s, work, provider):
    with s.connect() as c:
        job = worker.claim(c, work, at=s.clock.now)
        assert job is not None
    worker.process(s.connect, job, provider, at=s.clock.now)
    with s.connect() as c:
        return c.execute("""SELECT w.state,w.attempt,w.error_code,r.result_json
            FROM assessment_work w JOIN assessment_m6_pairs p ON p.work_id=w.id
            LEFT JOIN assessment_m6_results r ON r.pair_id=p.id WHERE w.id=%s""", (work,)).fetchone()


def ambiguity(messages, job, *, status="present", reference="material"):
    source = json.loads(messages[1]["content"].split("\n")[-1])
    response = evaluate(messages, job, decision="insufficient_data")
    value = json.loads(response["content"])
    refs = {
        "material": [source["observation"]["receipts"][-1]["history_id"]],
        "missing": [],
        "answer": [source["observation"]["boundary_history_id"]],
    }
    value["opportunity"].update(status=status, history_ids=refs[reference])
    value["rationale"] = "The quote can describe a check or a proposal to check. The level is undetermined."
    return {**response, "content": json.dumps(value, ensure_ascii=False)}


def submit_first(s):
    first = open_case(s, 0)["current_situation"]
    assert journey.submit(s, first)["accepted_answers"] == 1
    with s.connect() as c:
        m6.fanout_pending(c)
    return first


def test_opportunity_proofs_retry_and_final_calculation(or_db, monkeypatch):
    with or_db() as c:
        program = install_working_on_stand(c, publisher=or_db.publisher, package_version=bank.OPPORTUNITY_PACKAGE_VERSION)
        assert program == install_working_on_stand(c, publisher=or_db.publisher,
                                                   package_version=bank.OPPORTUNITY_PACKAGE_VERSION)
    with organization(or_db, monkeypatch, program, code="opportunity") as s:
        s.assignment = issue(s, program, s.participant, "opportunity")
        prepare(s)
        first = submit_first(s)
        initial, correction, exhausted = work_ids(s, 0)
        absent = assess(s, initial, lambda m, j: ambiguity(m, j, status="absent"))
        assert (absent["state"], absent["error_code"], absent["result_json"]) == (
            "queued", "M6_INSUFFICIENT_DATA_REQUIRES_FRAGMENTS", None)
        accepted = assess(s, initial, ambiguity)
        assert accepted["state"] == "completed" and accepted["attempt"] == 2
        exact = accepted["result_json"]["result"]
        assert exact["outcome"] == "insufficient_data" and exact["level"] is None
        assert exact["fragments"][0]["quote"] == QUOTE
        assert accepted["result_json"]["mechanism_ref"]["version"] == m6_result.ONE_REPLY_OPPORTUNITY_VERSION

        invalid = assess(s, correction, lambda m, j: ambiguity(m, j, status="unknown"))
        assert (invalid["state"], invalid["attempt"], invalid["result_json"]) == ("queued", 1, None)

        def repaired(messages, job):
            feedback = json.loads(messages[-1]["content"].split("\n")[-1])["feedback"]
            assert feedback["class"] == "reassessment"
            assert feedback["code"] == "M6_INSUFFICIENT_DATA_OPPORTUNITY_UNPROVEN"
            return ambiguity(messages, job)

        fixed = assess(s, correction, repaired)
        assert (fixed["state"], fixed["attempt"]) == ("completed", 2)
        assert fixed["result_json"]["result"]["fragments"] == exact["fragments"]

        for attempt, reference in enumerate(("missing", "answer"), start=1):
            row = assess(s, exhausted, lambda m, j: ambiguity(m, j, reference=reference))
            assert row["attempt"] == attempt and row["error_code"] == "M6_INSUFFICIENT_DATA_OPPORTUNITY_UNPROVEN"
            assert row["result_json"] is None and row["state"] == ("failed" if attempt == 2 else "queued")

        with s.connect() as c:
            problems.reconcile(c)
            traces = c.execute("""SELECT response_json, disposition FROM assessment_llm_attempts
                WHERE work_id IN (%s,%s,%s) ORDER BY created_at,id""", (initial, correction, exhausted)).fetchall()
            assert [trace["disposition"] for trace in traces] == [
                "rejected", "applied", "rejected", "applied", "rejected", "rejected"]
            responses = [json.loads(trace["response_json"]["content"]) for trace in traces]
            assert all(value["fragments"] == responses[0]["fragments"] for value in responses)
            failed_pair = c.execute("SELECT indicator_id FROM assessment_m6_pairs WHERE work_id=%s",
                                    (exhausted,)).fetchone()
            original = c.execute("""SELECT p.*, a.final_json FROM assessment_m6_pairs p
                JOIN assessment_situations a ON a.situation_id=p.situation_id WHERE p.work_id=%s""",
                                 (initial,)).fetchone()
            assessment = storage.assessment(c, s.identity)
            saved_program = c.execute("SELECT * FROM assessment_program_definitions WHERE id=%s",
                                      (assessment["program_definition_id"],)).fetchone()
            foreign_ref = original["input_json"]["observation"]["receipts"][0]["history_id"]

            changed = deepcopy(saved_program)
            changed["source_refs_json"]["assessment_execution"]["mechanism"] = one_reply.mechanism()
            with pytest.raises(ValueError, match="ONE_REPLY_PROGRAM_BINDING_INVALID"):
                assignment._execution(changed)

            changed_pair = deepcopy(original)
            changed_pair["input_json"]["mechanism"] = m6_input.prompt_package(m6_result.ONE_REPLY_VERSION)
            changed_pair["input_checksum"] = checksum(changed_pair["input_json"])
            with pytest.raises(ValueError, match="M6_PAIR_INPUT_CHANGED"):
                m6_binding.verify_pair(c, assessment, changed_pair, criterion=original["input_json"]["criterion"])

            incomplete = deepcopy(original["final_json"])
            next(row for row in incomplete["history"] if row["kind"] == "material")["payload"]["complete"] = False
            with pytest.raises(ValueError, match="M6_OPENING_DELIVERY_UNCONFIRMED"):
                m6_input.build(assessment, incomplete, checksum(incomplete),
                               incomplete["source"]["targets"][0], original["input_json"]["criterion"], [],
                               original["input_json"]["mechanism"])

        status = packet(s)
        assert not status["collection_closed"] and not status["ready_for_total"] and status["accepted_pairs"] == 2
        support_url = "/users/admin/support/preparation"
        cases = payload(s.platform.get(support_url, params={"organization_id": s.organization}))["items"]
        problem, = cases
        detail = payload(s.platform.get(f"{support_url}/{problem['reference']}"))
        finding, = detail["diagnosis"]["work"]
        assert (finding["work_id"], finding["situation_id"], finding["case_id"], finding["case_version"]) == (
            str(exhausted), first["situation_id"], "CASE.SPEC.01", "v0.13")
        assert finding["indicator_id"] == failed_pair["indicator_id"] and finding["attempt"] == 2
        assert finding["package"] == accepted["result_json"]["mechanism_ref"]
        assert finding["error_code"] == "M6_INSUFFICIENT_DATA_OPPORTUNITY_UNPROVEN"

        second = open_case(s, 1)
        assert second["state"] == "active" and not second["problems"]
        assert journey.submit(s, second["current_situation"])["accepted_answers"] == 2
        with s.connect() as c:
            m6.fanout_pending(c)
        foreign, no_quote, other_author, level, zero, no_chance, *_ = work_ids(s, 1)

        def defective(messages, job):
            response = ambiguity(messages, job)
            value = json.loads(response["content"])
            if job["id"] == foreign:
                value["opportunity"]["history_ids"] = [foreign_ref]
            elif job["id"] == no_quote:
                value["fragments"] = []
            elif job["id"] == other_author:
                source = json.loads(messages[1]["content"].split("\n")[-1])
                material = source["observation"]["receipts"][-1]
                value["fragments"] = [{"fragment_id": material["history_id"]}]
            else:
                value["level"] = "L0"
            return {**response, "content": json.dumps(value)}

        for job, reason in (
            (foreign, "M6_OPPORTUNITY_REFERENCE_INVALID"),
            (no_quote, "M6_INSUFFICIENT_DATA_REQUIRES_FRAGMENTS"),
            (other_author, "M6_FRAGMENT_REFERENCE_INVALID"),
            (level, "M6_OUTPUT_SCHEMA_INVALID"),
        ):
            rejected = assess(s, job, defective)
            assert rejected["state"] == "queued" and rejected["error_code"] == reason
            assert rejected["result_json"] is None
            assert assess(s, job, ambiguity)["state"] == "completed"

        for job, decision in ((zero, "L0"), (no_chance, "no_opportunity")):
            canonical = assess(s, job, lambda m, j: evaluate(m, j, decision=decision))["result_json"]["result"]
            assert canonical["outcome"] == ("level" if decision == "L0" else decision)
            assert canonical["level"] == ("L0" if decision == "L0" else None) and not canonical["fragments"]
        assert len(journey.drive(s, ["m6_indicator"], evaluate)) == 3
        open_case(s, 2)
        journey.step(s, "finish", 2)
        before = {item["id"]: item for item in inputs(s) if item["result_checksum"]}
        assert len(before) == 11 and packet(s)["collection_closed"]
        assert not packet(s)["ready_for_total"]
        with s.connect() as c:
            assert total.register(c, s.identity) is None and not results.logical(c, s.identity)

        url = f"{s.url}/m6/{exhausted}"
        assert s.platform.post(f"{url}/revalidate").status_code == 409
        assert not packet(s)["ready_for_total"]
        assert payload(s.platform.post(f"{url}/retry"))["work_id"] == str(exhausted)
        addressed = []
        def recover(messages, job):
            addressed.append(job["id"])
            return ambiguity(messages, job)

        assert len(journey.drive(s, ["m6_indicator"], recover)) == 1
        assert addressed == [exhausted]
        after = {item["id"]: item for item in inputs(s)}
        assert all(after[identity] == row for identity, row in before.items())
        assert packet(s)["accepted_pairs"] == 12 and packet(s)["ready_for_total"]
        with s.connect() as c:
            saved = total.register(c, s.identity)
            assert total.register(c, s.identity)["revision_id"] == saved["revision_id"]
            hydrated = results.resolve_basis(c, saved)["projections"]
            first_read = next(item for item in hydrated if item["revision_id"] == str(original["id"]))
            assert first_read["target"]["fragments"][0]["quote"] == QUOTE
            assert first_read["target"]["rationale"] == exact["rationale"]
            assert first_read["target"]["outcome"] == "insufficient_data"
            assert all(str(original["id"]) not in item["included_revision_ids"]
                       for item in saved["results"]["indicator_contributions"])
            assert saved["results"]["actual_route"][2]["unassessed_targets"][0]["reason"] == "interrupted"
            assert c.execute("""SELECT count(*) AS n FROM m8_result_revisions r
                JOIN m8_results m ON m.id=r.results_id WHERE m.assessment_id=%s""", (s.identity,)).fetchone()["n"] == 1


def test_pinned_390_still_accepts_unknown_and_reads_without_reassessment(or_db, monkeypatch):
    with or_db() as c:
        old = install(c, or_db.publisher)
        install_working_on_stand(c, publisher=or_db.publisher, package_version=bank.OPPORTUNITY_PACKAGE_VERSION)
    with organization(or_db, monkeypatch, old, code="historical-m6") as s:
        s.assignment = issue(s, old, s.participant, "historical-m6")
        prepare(s)
        submit_first(s)
        assert not work_ids(s, 0)
        journey.step(s, "finish", 1)
        with s.connect() as c:
            m6.fanout_pending(c)
        initial, *_ = work_ids(s, 0)
        value = assess(s, initial, lambda m, j: ambiguity(m, j, status="unknown", reference="missing"))["result_json"]
        assert value["mechanism_ref"]["version"] == m6_result.ONE_REPLY_VERSION
        assert value["result"]["opportunity"]["status"] == "unknown"
        assert value["result"]["level"] is None and value["result"]["fragments"][0]["quote"] == QUOTE
        assert len(journey.drive(s, ["m6_indicator"], evaluate)) == 2
        prior = inputs(s)
        with s.connect() as c:
            saved = total.register(c, s.identity)
            assert total.register(c, s.identity)["revision_id"] == saved["revision_id"]
            target = next(item["target"] for item in results.resolve_basis(c, saved)["projections"]
                          if item["target"]["outcome"] == "insufficient_data")
            assert target["opportunity"]["status"] == "unknown" and target["fragments"][0]["quote"] == QUOTE
        assert inputs(s) == prior and not journey.drive(s, ["m6_indicator"], lambda *_: pytest.fail("unexpected request"))
