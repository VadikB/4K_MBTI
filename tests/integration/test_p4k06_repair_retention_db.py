"""Check retained material facts through the queue, participant and support HTTP APIs."""

import json
import os
from copy import deepcopy
from pathlib import Path

import pytest

from tests.integration import test_p4k06_supplements_db as assessment
from tests.integration.test_p4k06_supplements_db import candidate_program, release_db  # noqa: F401


class RetainedFactGateway(assessment.TurnoverGateway):
    def __init__(self, quote, restore):
        super().__init__(bare_first=False, content_repair=True, negative_control="unsupported_advantage")
        self.quote = quote
        self.restore = restore
        self.repaired_documents["M05"] += " " + quote
        self.corrections = []

    def chat_with_trace(self, messages, **options):
        key = options["routing_key"]
        if ":generation:repair:" not in key or not key.endswith(":json-retry"):
            return super().chat_with_trace(messages, **options)
        self.corrections.append(json.loads(messages[-1]["content"])["technical_correction"])
        envelope = deepcopy(self.valid_envelope)
        if self.restore:
            envelope["supplements"].append({**assessment.REMOVED_SUPPLEMENT, "quote": self.quote})
        raw = json.dumps(envelope, ensure_ascii=False)
        self.generation_calls[key] = (deepcopy(messages), raw)
        return assessment.SimpleNamespace(content=raw, sent={"messages": messages}, provider={"finish_reason": "stop"})


@pytest.mark.integration
@pytest.mark.parametrize("typography", ["punctuation", "spacing"])
@pytest.mark.parametrize("restore", [False, True], ids=["refused", "restored"])
def test_repair_keeps_facts_with_changed_typography(release_db, candidate_program, monkeypatch, caplog, typography, restore):
    organization, admin = candidate_program
    original = assessment.REMOVED_TRAINING_QUOTE
    quote = original[:-1] + "!" if typography == "punctuation" else original.replace("на сутки", "на  сутки")
    gateway = RetainedFactGateway(quote, restore)
    operation = assessment.OPERATION
    with release_db() as connection:
        participant = connection.execute("INSERT INTO users(email,full_name) VALUES(%s,%s) RETURNING id",
            ("p4k06-retained@example.test", "Синтетический HR-партнёр")).fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
            VALUES(%s,%s,'member','admin_add')""", (organization, participant))
        publisher = connection.execute("SELECT id FROM users WHERE email=%s", (assessment.LOCAL_SUPERADMIN_EMAIL,)).fetchone()["id"]
    for module in (assessment.routes, assessment.preparation, assessment.sessions, assessment.auth_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    monkeypatch.setattr(assessment.org_access, "configured_superadmin_emails", lambda: {assessment.LOCAL_SUPERADMIN_EMAIL})
    monkeypatch.setattr(assessment.deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)
    assessment.auth_service.auth_service.ensure_schema()
    assessment.sessions.web_session_service.ensure_schema()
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
            "idempotency_key": operation, "selected_skills": ["K1", "K2", "K3", "K4"],
        }), 202)
        worker = assessment.preparation.product_cycle_preparation_queue
        job = worker._claim()
        assert job["operation_id"] == operation
        worker._process(job)
        status = assessment.payload(client.get(f"/users/assessment/cycles/preparation/{operation}"))
        assert "Context case review failed" not in caplog.text
        assert {"selection", "materials"} <= set(gateway.context_stages)
        correction, = gateway.corrections
        assert len(gateway.generation_calls) == 3
        assert (correction["reason"], correction["path"]) == ("REPAIR_REMOVED_PRESENT_FACT", "/previous_supplements/2/key")
        review_rounds = {json.loads(messages[-1]["content"])["review_dispatch"]["round"]
                         for messages, _ in gateway.review_calls.values()}
        with release_db() as connection:
            saved = connection.execute("""SELECT result_json, attempts FROM product_cycle_preparation_operations
                WHERE operation_id=%s""", (operation,)).fetchone()
        assert saved["attempts"] == 1
        result = saved["result_json"]
        if restore:
            assert status["status"] == "completed" and review_rounds == {1, 2}
            cycle_id = assessment.payload(client.get(acquaintance))["prepared_plan"]["cycle_id"]
        else:
            assert status["status"] == "failed" and status["retry_allowed"] is False and review_rounds == {1}
            assert result["stage"] == "functional_tester_admission"
            generated = result["generated"]
            repair = generated["repair"]
            assert generated["admission_decision"]["actual"] == {"admitted": False, "reason": "STANDARD_REVIEW_BLOCKED"}
            assert repair["outcome"] == "INVALID_REPAIR_RESPONSE"
            assert repair["original_candidate_checksum"] == generated["candidate_checksum"]
            assert [(failure["reason"], failure["path"]) for failure in repair["repair_generation_operation"]["parse_failures"]] == [
                ("REPAIR_REMOVED_PRESENT_FACT", "/previous_supplements/2/key"),
            ] * 2
            cycle_id = result["plan"]["cycle_id"]
        start = client.post("/users/assessment/cycles/start", json={
            "cycle_id": cycle_id, "idempotency_key": "p4k06-retained-fact-start",
        })
        assert start.status_code == (201 if restore else 409)
        with release_db() as connection:
            situations = connection.execute("""SELECT s.execution_payload_json FROM m5_assessment_situations s
                JOIN m5_cycles c ON c.id=s.cycle_db_id WHERE c.cycle_id=%s""", (cycle_id,)).fetchall()
        support_url = "/users/admin/support/preparation"
        listed = assessment.payload(support.get(support_url, params={"organization_id": organization}))["items"]
        details = [assessment.payload(support.get(f"{support_url}/{item['reference']}")) for item in listed]
        gaps = [gap for row in details if row.get("case_id") == assessment.CASE for gap in row.get("gaps", [])
                if gap["key"] == "scheduled_day"]
        gap, = gaps
        assert gap["applied"] is restore and gap["supplement"] == (quote if restore else original)
        if restore:
            card = start.json()["runtime"]["current_situation"]["participant_payload"]
            reopened = assessment.payload(client.get(f"/users/assessment/cycles/{cycle_id}/runtime"))
            assert reopened["current_situation"]["participant_payload"] == card
            m05, = [item["text"] for item in card["initial_materials"] if item["material_id"] == "M05"]
            assert quote in m05
            situation, = situations
            trace = situation["execution_payload_json"]["ai_operations"]["functional_personalization"]
            row, = [row for row in trace["situation_supplements"] if row["key"] == "scheduled_day"]
            assert row == {**assessment.REMOVED_SUPPLEMENT, "quote": quote}
        else:
            assert not situations
        if directory := os.getenv("P4K06_EVIDENCE"):
            name = f"retained-fact-{typography}-{'restored' if restore else 'refused'}.json"
            evidence = {"scope": "LOCAL_CONTROLLED_RECHECK", "typography": typography, "attempts": saved["attempts"],
                        "prepare": status["status"], "start_http": start.status_code, "correction_path": correction["path"],
                        "correction_reason": correction["reason"], "review_rounds": sorted(review_rounds),
                        "saved_situations": len(situations), "quoted_material": gap["supplement"], "applied": gap["applied"]}
            (Path(directory) / name).write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
