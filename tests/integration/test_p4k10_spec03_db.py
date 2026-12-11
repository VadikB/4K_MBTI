"""Две ветви SPEC.03 через продуктовый HTTP, PostgreSQL и штатный M7."""

import json
import os
from pathlib import Path
from uuid import uuid4

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient

from Api import auth_service, m5_scenario_runtime as runtime, routes
from Api import web_session_service as sessions
from Api.llm import deepseek_gateway
from Api.assessment.presentation import participant_trace
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from tests.integration.test_m5_battery_scenario_db import TurnGateway, matched
from tests.integration.test_m5_spec02_v010_product_db import confirm_profile, create_assignment, release_db
from tests.integration.test_p4k07_route_matrix_db import SPEC02, RouteGateway, _confirmed_answers
from tests.integration.test_task6_processing_status_db import payload
from tests.unit.test_p4k08_spec03_context import FULL_UPDATE, PUBLIC_FACT, PUBLIC_UPDATE, ROLES
from tests.unit.test_p4k09_spec03 import PROPOSAL


pytestmark = pytest.mark.integration
CASE = "CASE.SPEC.03"
PRIVATE_REPLY = "Для личной сверки уточните код промежуточного расчёта 928."
FINAL = "Фиксирую порядок сверки составов и условий поддержки. Сдаю согласованный порядок как итог."


class Spec03Gateway(RouteGateway):
    def chat_with_trace(self, messages, **kwargs):
        response = super().chat_with_trace(messages, **kwargs)
        if ":generation:" in kwargs["routing_key"]:
            request = json.loads(messages[-1]["content"])
            if request["case"]["CaseID"] == CASE:
                value = json.loads(response.content)
                candidate = value.get("candidate_as", value)
                material = next(row for row in candidate["Материалы"] if row["MaterialID"] == "M04")
                material["Текст"] = FULL_UPDATE
                response.content = json.dumps(value, ensure_ascii=False)
        return response


class DialogueGateway(TurnGateway):
    def __init__(self, rules, *, control="CONTINUE", recipients=ROLES, responses=None):
        super().__init__(rules, control=control, recipients=recipients, responses=responses)
        self.transfer_requests = []

    def chat(self, messages, **kwargs):
        value = json.loads(messages[-1]["content"])
        condition = value.get("condition")
        if isinstance(condition, dict) and condition.get("passport_rule", {}).get("ID") == "E02_TRANSFER":
            self.transfer_requests.append(value["message"])
        return super().chat(messages, **kwargs)


def _frozen(conn, situation):
    value = conn.execute("""
        SELECT c.cycle_id, s.assessment_situation_id, cv.case_id, cv.case_version,
               cv.content_checksum AS case_checksum, s.snapshot_json, s.snapshot_checksum,
               s.execution_payload_json, r.revision_no, r.content_checksum AS proposal_revision_checksum
        FROM m5_assessment_situations s JOIN m5_cycles c ON c.id=s.cycle_db_id
        JOIN m5_case_versions cv ON cv.id=s.case_version_id JOIN m7_cycle_plans p ON p.cycle_db_id=c.id
        JOIN LATERAL (SELECT revision_no,content_checksum FROM m7_plan_revisions
                      WHERE plan_id=p.id ORDER BY revision_no DESC LIMIT 1) r ON TRUE
        WHERE s.assessment_situation_id=%s
    """, (situation,)).fetchone()
    snapshot, execution = value.pop("snapshot_json"), value.pop("execution_payload_json")
    assert runtime.checksum(snapshot) == value["snapshot_checksum"]
    assert runtime.checksum(execution) == snapshot["execution_payload_ref"]["checksum"]
    return {**value, "execution_checksum": snapshot["execution_payload_ref"]["checksum"]}


def _read(factory, situation):
    with factory() as conn:
        return runtime.trace(conn, situation)


def _events(entries, event_type):
    return [entry for entry in entries if entry["event_type"] == event_type]


def _command(number, content):
    return {"request_id": f"p4k10-spec03-{number}", "turn_id": str(uuid4()), "content": content}


def _send(client, monkeypatch, path, command, gateway, *, drop_receipt=False):
    with monkeypatch.context() as patch:
        patch.setattr(runtime, "DeepSeekSemanticAdapter", lambda **kw: DeepSeekSemanticAdapter(gateway, **kw))
        patch.setattr(runtime, "DeepSeekCharacterAdapter", lambda **kw: DeepSeekCharacterAdapter(gateway, **kw))
        if not drop_receipt:
            return payload(client.post(path + "/turns", json=command))

        def drop_response(response):
            assert response.status_code == 200, response.text
            raise httpx2.ReadError("Синтетическая потеря HTTP-квитанции", request=response.request)

        client.event_hooks["response"].append(drop_response)
        try:
            with pytest.raises(httpx2.ReadError, match="потеря HTTP-квитанции"):
                client.post(path + "/turns", json=command)
        finally:
            client.event_hooks["response"].remove(drop_response)


def _receipt_after_loss(client, path, command, cycle):
    identity = {key: command[key] for key in ("request_id", "turn_id")}
    status = payload(client.get(path + "/answer-status", params=identity))
    assert (status["status"], status["processing_status"], status["cycle_id"]) == ("accepted", "applied", cycle)
    assert status["turn"]["content_text"] == command["content"]
    receipt = payload(client.post(path + "/turns", json=command))
    assert receipt["idempotent"] and receipt["turn"]["turn_id"] == command["turn_id"]
    return receipt


def _export(branch, value):
    if directory := os.getenv("P4K10_RECEIPT_DIR"):
        path = Path(directory) / f"spec03-{branch}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, default=str, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
