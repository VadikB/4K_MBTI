"""Reconstruct the paired SPEC.02 facts from the bc60a2e1 acceptance report."""

import json
import os
from copy import deepcopy
from pathlib import Path

import pytest

from tests.integration import test_p4k06_supplements_db as assessment
from tests.integration.test_p4k06_supplements_db import candidate_program, release_db  # noqa: F401


SAMPLE_QUOTE = "Учебное условие: объём выборки составляет пять записей."
SAMPLE = {"key": "sample_size", "label": "Объём выборки", "material_id": "M05", "quote": SAMPLE_QUOTE,
          "source": {"kind": "training_condition"}}
CORRECTION = ("REPAIR_REMOVED_PRESENT_FACT", "/previous_supplements/2/key")
WRONG_LOCATOR = ("MATERIAL_MISSING_OR_AMBIGUOUS", "/supplements/2/material_id")
WRONG_FACT = ("TECHNICAL_CORRECTION_CHANGED_UNRELATED_FIELD", "/supplements/2/quote")


class SampleGateway(assessment.TurnoverGateway):
    def __init__(self, change, valid):
        content_repair = change != "locator"
        super().__init__(bare_first=False, content_repair=content_repair,
                         negative_control="unsupported_advantage" if content_repair else None)
        self.valid = valid
        self.corrections = []
        self.sample_quote = SAMPLE_QUOTE
        self.initial_documents["M05"] = assessment.DOCUMENTS["M05"] + " " + SAMPLE_QUOTE
        self.supplements = [*assessment.SUPPLEMENTS, SAMPLE if content_repair else {**SAMPLE, "material_id": "m05"}]
        if content_repair:
            self.sample_quote = SAMPLE_QUOTE.replace("ё", "е" if change == "plain" else "е\u0308")
            self.repaired_documents["M05"] = assessment.DOCUMENTS["M05"] + " " + self.sample_quote
            if valid:
                self.repaired_supplements.append({**SAMPLE, "quote": self.sample_quote})

    def chat_with_trace(self, messages, **options):
        routing = options["routing_key"]
        if ":generation:" not in routing:
            return super().chat_with_trace(messages, **options)
        request = json.loads(messages[-1]["content"])
        if ":repair:" in routing:
            assert request["previous_supplements"] == self.supplements
        if "technical_correction" in request:
            correction = request["technical_correction"]
            self.corrections.append((correction["reason"], correction["path"]))
            envelope = deepcopy(self.last_envelope)
            if not self.content_repair:
                envelope["supplements"][-1] = (SAMPLE if self.valid else
                                               {**SAMPLE, "material_id": "M01", "quote": assessment.TRAINING_QUOTE})
            response = assessment.SimpleNamespace(content=json.dumps(envelope, ensure_ascii=False),
                                                  sent={"messages": messages}, provider={})
        else:
            response = assessment.WorkTaskGateway.chat_with_trace(self, messages, **options)
            self.last_envelope = json.loads(response.content)
        self.sent_task = request["work_task"]
        response.provider["finish_reason"] = "stop"
        self.generation_calls[routing] = (deepcopy(messages), response.content)
        return response


def _read_support(support, organization):
    url = "/users/admin/support/preparation"
    items = assessment.payload(support.get(url, params={"organization_id": organization}))["items"]
    rows = (assessment.payload(support.get(f"{url}/{item['reference']}")) for item in items)
    return [{key: gap[key] for key in ("key", "material_id", "supplement", "applied")}
            for row in rows if row.get("case_id") == assessment.CASE for gap in row.get("gaps", [])
            if gap["key"] in {"comparison_window", "sample_size"}]


def _read_observation(release_db, gateway, client, support, organization, acquaintance, status):
    with release_db() as connection:
        operation = connection.execute("""SELECT result_json, attempts FROM product_cycle_preparation_operations
            WHERE operation_id=%s""", (assessment.OPERATION,)).fetchone()
    result = operation["result_json"]
    if status["status"] == "completed":
        plan = assessment.payload(client.get(acquaintance))["prepared_plan"]
        assert plan["start_readiness"]["pilot_admission"]["program_ref"]["version"] == "2.2"
    else:
        plan = result["plan"]
    cycle_id = plan["cycle_id"]
    start = client.post("/users/assessment/cycles/start", json={
        "cycle_id": cycle_id, "idempotency_key": "p4k06-fact-reception-start",
    })
    with release_db() as connection:
        situations = connection.execute("""SELECT s.execution_payload_json FROM m5_assessment_situations s
            JOIN m5_cycles c ON c.id=s.cycle_db_id WHERE c.cycle_id=%s""", (cycle_id,)).fetchall()
    observation = {
        "scope": "LOCAL_CONTROLLED_BC60A2E1_FACT_RECEPTION", "preparation_status": status["status"],
        "start_status": start.status_code, "persisted_situations": len(situations),
        "worker_attempts": operation["attempts"], "generation_calls": len(gateway.generation_calls),
        "correction_requests": gateway.corrections,
        "review_rounds": sorted({json.loads(messages[-1]["content"])["review_dispatch"]["round"]
                                 for messages, _ in gateway.review_calls.values()}),
        "support": _read_support(support, organization),
    }
    if start.status_code == 201:
        card = start.json()["runtime"]["current_situation"]["participant_payload"]
        reopened = assessment.payload(client.get(f"/users/assessment/cycles/{cycle_id}/runtime"))
        m05, = [item["text"] for item in card["initial_materials"] if item["material_id"] == "M05"]
        situation, = situations
        trace = situation["execution_payload_json"]["ai_operations"]["functional_personalization"]
        observation.update(
            reopened=reopened["current_situation"]["participant_payload"] == card,
            m05_sample_visible=gateway.sample_quote in m05, checksum=trace["candidate_checksum"],
            persisted_sample=[row for row in trace["situation_supplements"] if row["key"] == SAMPLE["key"]],
            reviews=trace["tester"]["review_statuses"],
        )
    else:
        observation.update(stage=result["stage"], retry_allowed=status["retry_allowed"],
                           start_rejection=start.json()["detail"].partition(":")[0])
        if result.get("supplement_failure"):
            failure = result["supplement_failure"]
            observation["rejection"] = (failure["reason"], failure["path"])
        if result.get("generated"):
            generated = result["generated"]
            observation["decision"] = generated["admission_decision"]["actual"]
            repair = generated["repair"]
            observation["repair_outcome"] = repair["outcome"]
            observation["repair_failures"] = [(failure["reason"], failure["path"])
                                              for failure in repair["repair_generation_operation"]["parse_failures"]]
    return observation


@pytest.mark.integration
@pytest.mark.parametrize("change,valid", [("locator", True), ("locator", False), ("plain", True),
                                          ("plain", False), ("nfd", True), ("nfd", False)],
                         ids=["locator-valid", "locator-copy", "plain-valid", "plain-missing", "nfd-valid", "nfd-missing"])
def test_participant_material_and_receipt_agree_after_correction(release_db, candidate_program, monkeypatch, caplog,
                                                                 change, valid):
    organization, admin = candidate_program
    gateway = SampleGateway(change, valid)
    with release_db() as connection:
        participant = connection.execute("INSERT INTO users(email,full_name) VALUES(%s,%s) RETURNING id",
            ("p4k06-fact@example.test", "Синтетический HR-партнёр")).fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
            VALUES(%s,%s,'member','admin_add')""", (organization, participant))
        publisher = connection.execute("SELECT id FROM users WHERE email=%s", (assessment.LOCAL_SUPERADMIN_EMAIL,)).fetchone()["id"]
    for module in (assessment.routes, assessment.preparation, assessment.sessions, assessment.auth_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    monkeypatch.setattr(assessment.org_access, "configured_superadmin_emails", lambda: {assessment.LOCAL_SUPERADMIN_EMAIL})
    assessment.auth_service.auth_service.ensure_schema()
    assessment.sessions.web_session_service.ensure_schema()
    monkeypatch.setattr(assessment.deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)
    app = assessment.FastAPI()
    app.include_router(assessment.routes.router)
    with assessment.TestClient(app) as administrator, assessment.TestClient(app) as client, assessment.TestClient(app) as support:
        for http, user in ((administrator, admin), (client, participant), (support, publisher)):
            http.cookies.set(assessment.routes.SESSION_COOKIE_NAME, assessment.sessions.web_session_service.create_session(user))
        assessment.create_assignment(administrator, organization, participant,
                                     activity_description="Компания обслуживает производственное оборудование.")
        acquaintance = assessment.confirm_profile(client, participant, {
            "answer_1": assessment.WORK, "answer_2": assessment.DECISION, "answer_3": assessment.LIMITS,
        })
        assessment.payload(client.post("/users/assessment/cycles/prepare", json={
            "idempotency_key": assessment.OPERATION, "selected_skills": ["K1", "K2", "K3", "K4"],
        }), 202)
        worker = assessment.preparation.product_cycle_preparation_queue
        job = worker._claim()
        assert job["operation_id"] == assessment.OPERATION
        worker._process(job)
        status = assessment.payload(client.get(f"/users/assessment/cycles/preparation/{assessment.OPERATION}"))
        observation = _read_observation(release_db, gateway, client, support, organization, acquaintance, status)
    if directory := os.getenv("P4K06_FACT_ACCEPTANCE_EVIDENCE"):
        outcome = "valid" if valid else "copy" if change == "locator" else "missing"
        file = Path(directory) / f"fact-{change}-{outcome}.json"
        observation.update(change=change, control=valid, sample_quote=gateway.sample_quote)
        file.write_text(json.dumps(observation, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    assert observation["worker_attempts"] == 1
    assert "Context case review failed" not in caplog.text
    assert gateway.context_stages == ["selection"] + ["materials"] * (1 if change != "locator" else 0) + (
        ["materials"] if valid or observation["start_status"] == 201 else []
    )
    if valid:
        assert observation["start_status"] == 201 and observation["persisted_situations"] == 1
        assert observation["reopened"] and observation["m05_sample_visible"]
        assert observation["reviews"] == {"tester": "PASS", "challenger": "PASS"}
        assert observation["generation_calls"] == 2
        assert observation["correction_requests"] == ([WRONG_LOCATOR] if change == "locator" else [])
        assert observation["review_rounds"] == ([1] if change == "locator" else [1, 2])
        assert observation["persisted_sample"] == [{**SAMPLE, "quote": gateway.sample_quote}]
        sample_gap, = [gap for gap in observation["support"] if gap["key"] == SAMPLE["key"]]
        assert sample_gap == {"key": SAMPLE["key"], "material_id": "M05", "supplement": gateway.sample_quote,
                              "applied": True}
        return

    assert observation["preparation_status"] == "failed" and observation["retry_allowed"] is False, observation
    assert observation["start_status"] == 409 and observation["persisted_situations"] == 0
    assert observation["start_rejection"] == "M7_START_NOT_ADMITTED"
    assert all(not gap["applied"] for gap in observation["support"])
    if change == "locator":
        assert observation["stage"] == "functional_materials"
        assert observation["correction_requests"] == [WRONG_LOCATOR] and observation["rejection"] == WRONG_FACT
        assert observation["generation_calls"] == 2 and observation["review_rounds"] == []
    else:
        assert observation["stage"] == "functional_tester_admission"
        assert observation["correction_requests"] == [CORRECTION] and observation["repair_failures"] == [CORRECTION] * 2
        assert observation["generation_calls"] == 3 and observation["review_rounds"] == [1]
        assert observation["repair_outcome"] == "INVALID_REPAIR_RESPONSE"
        assert observation["decision"] == {"admitted": False, "reason": "STANDARD_REVIEW_BLOCKED"}
