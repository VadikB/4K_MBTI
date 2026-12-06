"""Retry a Specialist preparation without moving its profile evidence to a new operation."""

import json
import os
from pathlib import Path

import pytest

from Api import m10_product_flow
from tests.integration import test_m5_spec02_v010_product_db as product
from tests.integration.test_m5_spec02_v010_product_db import candidate_program, payload, release_db  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize("failure", ["before-plan", "first-generation", "before-evidence-and-plan"])
def test_retry_keeps_the_operation_that_created_the_evidence(release_db, candidate_program, monkeypatch, failure):
    gateway = product.WorkTaskGateway
    original_chat = gateway.chat
    original_generate = gateway.chat_with_trace
    original_prepare = m10_product_flow.prepare
    extraction_attempts = []
    plan_attempts = []
    dispatches = []

    def chat(self, messages, **options):
        routing = options["routing_key"]
        if routing.startswith("m5-specialist-profile-evidence:"):
            extraction_attempts.append(routing)
            if failure == "before-evidence-and-plan" and len(extraction_attempts) == 1:
                raise TimeoutError("controlled_transient_before_evidence")
        return original_chat(self, messages, **options)

    def generate(self, messages, **options):
        routing = options["routing_key"]
        if ":generation:" in routing:
            task = json.loads(messages[-1]["content"])["work_task"]
            dispatches.append({"routing_key": routing, "work_task": task})
            if failure == "first-generation" and len(dispatches) == 1:
                raise TimeoutError("controlled_transient_in_generator")
        return original_generate(self, messages, **options)

    def prepare(*args, **kwargs):
        plan_attempts.append(kwargs["key"])
        if failure != "first-generation" and len(plan_attempts) == 1:
            assert kwargs["profile_fit"]
            raise TimeoutError("controlled_transient_before_plan")
        return original_prepare(*args, **kwargs)

    monkeypatch.setattr(gateway, "chat", chat)
    monkeypatch.setattr(gateway, "chat_with_trace", generate)
    monkeypatch.setattr(m10_product_flow, "prepare", prepare)

    def prepare_with_retry(client, acquaintance):
        results = []
        worker = product.preparation.product_cycle_preparation_queue
        keys = ["p4k05-retry-A", "p4k05-retry-B"]
        if failure == "before-evidence-and-plan":
            keys.append("p4k05-retry-C")
        expected_origin = keys[-2]

        def enqueue(key):
            return payload(client.post("/users/assessment/cycles/prepare", json={
                "idempotency_key": key, "selected_skills": ["K1", "K2", "K3", "K4"],
            }), 202)

        for key in keys:
            queued = enqueue(key)
            assert queued["operation_id"] == key
            assert enqueue(key)["operation_id"] == key
            job = worker._claim()
            assert job["operation_id"] == key
            worker._process(job)
            status = payload(client.get(f"/users/assessment/cycles/preparation/{key}"))
            with release_db() as connection:
                saved = connection.execute("""SELECT error_code,request_json->>'preparation_key' AS preparation_key,
                    request_json#>>'{specialist_profile_fit,CASE.SPEC.02,profile_evidence_scope,operation_id}' AS evidence_origin
                    FROM product_cycle_preparation_operations WHERE operation_id=%s""", (key,)).fetchone()
            assert saved["preparation_key"] == keys[0]
            assert saved["evidence_origin"] == (None if len(keys) == 3 and key == keys[0] else expected_origin)
            if key == keys[-1]:
                assert status["status"] == "completed", status
                assert enqueue(key)["status"] == "completed"
            else:
                assert status["status"] == "failed" and status["retry_allowed"] and saved["error_code"] == "TimeoutError"
            results.append({"operation_id": key, "status": status["status"], "error": status.get("error"),
                            "retry_allowed": status.get("retry_allowed"), **saved})
        assert worker._claim() is None
        assert len(dispatches) == (2 if failure == "first-generation" else 1)
        assert all(call["work_task"] == dispatches[-1]["work_task"] for call in dispatches)
        assert dispatches[-1]["work_task"]["evidence"]["object"]["reference"]["operation_id"] == expected_origin
        assert dispatches[-1]["routing_key"].startswith(keys[-1] + ":generation:")
        plan = payload(client.get(acquaintance))["prepared_plan"]
        cycle_id = plan["cycle_id"]
        opened = payload(client.post("/users/assessment/cycles/start", json={
            "cycle_id": cycle_id, "idempotency_key": "p4k05-retry-start",
        }), 201)["runtime"]
        with release_db() as connection:
            counts = connection.execute("""SELECT count(DISTINCT c.id) AS cycles, count(s.id) AS situations
                FROM m5_cycles c LEFT JOIN m5_assessment_situations s ON s.cycle_db_id=c.id
                WHERE c.assignment_id=(SELECT assignment_id FROM m5_cycles WHERE cycle_id=%s)""", (cycle_id,)).fetchone()
            assert counts == {"cycles": 1, "situations": 1}
        if directory := os.getenv("P4K05_EVIDENCE"):
            (Path(directory) / f"retry-{failure}-after.json").write_text(json.dumps({
                "scope": "LOCAL_CONTROLLED", "operations": results, "generator_dispatches": dispatches,
                "cycle_id": cycle_id, "opened": opened["current_situation"]["assessment_situation_id"],
                "counts": counts}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return cycle_id, opened

    monkeypatch.setattr(product, "prepare_and_open", prepare_with_retry)
    product.test_v010_assignment_opens_all_documents(release_db, candidate_program, monkeypatch, "hr")
