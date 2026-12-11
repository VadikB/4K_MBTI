import json
from contextlib import nullcontext
from dataclasses import replace
from uuid import UUID, uuid4

import pytest

from Api import m5_scenario_runtime, m6_assessment_worker_v2, m6_worker_v2, routes, web_session_service
from Api.config import settings
from Api.m5_rule_engine import ControlledSemanticAdapter
from Api.m6_interim_retry import RetryRefused, RetryTarget, retry
from scripts.retry_m6_interim_evidence import main
from tests.integration.test_m10_product_path_db import AssessmentGateway, EvidenceGateway
from tests.integration.test_specialist_pilot_release_db import release_db
from tests.m6_bundle_repair_fixture import RecordedEvidenceGateway

pytestmark = pytest.mark.integration
ANSWER = "🧪 Сверил сроки и записал порядок действий."


class SpanGateway(EvidenceGateway):
    def __init__(self, *, correct_on_retry=False, on_claim=None):
        self.correct_on_retry = correct_on_retry
        self.on_claim = on_claim
        self.calls = 0

    def chat(self, messages, **kwargs):
        self.calls += 1
        if self.calls == 1 and self.on_claim:
            self.on_claim()
        if self.calls == 2:
            assert "fragments[0]: start=2, end=14" in messages[-1]["content"]
            assert '["fragments", 0, "end"]' in messages[-1]["content"]
        value = json.loads(super().chat(messages, **kwargs))
        material = json.loads(messages[1]["content"])
        turn, = [item for item in material["turns"] if item["speaker_type"] == "assessee"]
        assert turn["content"] == ANSWER
        end = len(ANSWER) + 1
        if self.calls == 1:
            end = 0
        elif self.correct_on_retry:
            end = 14
        value["fragments"] = [{
            "id": "synthetic-span", "turn_id": turn["turn_id"], "start": 2, "end": end, "quote": "Сверил сроки",
        }]
        return json.dumps(value, ensure_ascii=False)


class InterimAssessmentGateway(AssessmentGateway):
    def chat(self, messages, **kwargs):
        result = json.loads(super().chat(messages, **kwargs))
        result["mode"] = "interim"
        for target in result["targets"]:
            target.update(status="INTERIM", outcome=None, descriptor_basis=None)
        return json.dumps(result)


def _answer(db, as_db_id):
    return db.execute("""SELECT turn_id,sequence_no,created_at,content_text
        FROM m5_dialogue_turns WHERE assessment_situation_db_id=%s AND speaker_type='assessee'""",
        (as_db_id,)).fetchall()


def _request(db, as_id):
    value, = db.execute("""SELECT r.id,r.as_db_id,r.handoff_id,r.input_hash,r.mechanism_hash
        FROM m6_processing_requests r JOIN m5_assessment_situations s ON s.id=r.as_db_id
        WHERE s.assessment_situation_id=%s AND r.mode='interim'""", (as_id,)).fetchall()
    return value


def _submit_to_interim(client, as_id, monkeypatch, *, answer=ANSWER):
    monkeypatch.setattr(m5_scenario_runtime, "DeepSeekSemanticAdapter",
                        lambda **_: ControlledSemanticAdapter({"SCENARIO_CONTROL": "FINAL"}))
    turn_id = str(uuid4())
    receipt = client.post(f"/users/assessment/m5/situations/{as_id}/turns", json={
        "request_id": "task5-turn", "turn_id": turn_id, "content": answer,
    })
    assert receipt.status_code == 200, receipt.text
    readback = client.get(f"/users/assessment/m5/situations/{as_id}/answer-status",
                          params={"request_id": "task5-turn", "turn_id": turn_id})
    assert readback.status_code == 200 and readback.json()["status"] == "accepted"
