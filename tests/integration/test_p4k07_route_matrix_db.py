"""Exact Specialist 2.2 routes from confirmed profiles through participant HTTP."""

import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import auth_service, m5_scenario_runtime, org_access, routes
from Api import web_session_service as sessions
from Api.llm import deepseek_gateway
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from tests.integration.test_m5_battery_scenario_db import TurnGateway
from tests.integration.test_m5_spec02_v010_product_db import confirm_profile, create_assignment, release_db
from tests.integration.test_specialist_ranked_route_db import AUTHORITY_09, WORK_09, RouteVariantGateway
from tests.integration.test_task6_processing_status_db import payload
from tests.spec02_v010_fixture import PROFILES


SPEC02, SPEC09 = "CASE.SPEC.02", "CASE.SPEC.09"
FULL = (2, 3, 4, 7, 5, 1, 6, 8)
WITHOUT_02 = (3, 4, 7, 5, 9, 6, 1, 8)
MISSING_WITHOUT_02 = {"K1.I06", "K1.I09", "K4.I03", "K4.I05", "K4.I13", "K4.I14", "K4.I17"}
VERSIONS = {
    f"CASE.SPEC.{number:02d}": f"v0.{edition}-pilot.1"
    for number, edition in enumerate((8, 10, 6, 8, 7, 6, 7, 7, 7), start=1)
}
ANSWER = (
    "Проверю актуальную версию по карточке и уточню неподтверждённое у владельца. "
    "Итоги для заказчика и окончательное решение оставляю на согласование руководителю. "
    "Сдаю письменную рекомендацию как итог."
)


class RouteGateway(RouteVariantGateway):
    def chat_with_trace(self, messages, **kwargs):
        if ":context-case:" in kwargs["routing_key"]:
            return SimpleNamespace(content='{"findings":[]}', sent={"messages": messages, "model": "p4k07-controlled"},
                                   provider={"finish_reason": "stop"})
        return super().chat_with_trace(messages, **kwargs)


def _confirmed_answers(excluded):
    source = PROFILES["sales"]["user_context"]
    answers = {
        "answer_1": source["regular_tasks"] if SPEC02 not in excluded else "Веду реестр и сверяю комплектность.",
        "answer_2": source["decision_situations"] if SPEC02 not in excluded else "Переношу принятое решение в карточку.",
        "answer_3": source["constraints_and_interactions"] if SPEC02 not in excluded else "Итог утверждает руководитель.",
    }
    if SPEC09 not in excluded:
        answers["answer_1"] += " " + WORK_09
        answers["answer_3"] += " " + AUTHORITY_09
    return answers


def _delivery(connection, situation):
    return connection.execute("""
        SELECT p.position_no, p.case_id, p.case_version AS planned_case_version,
               cv.case_version, s.execution_payload_json
        FROM m7_route_positions p
        JOIN m5_assessment_situations s ON s.id=p.current_as_db_id
        JOIN m5_case_versions cv ON cv.id=s.case_version_id AND cv.case_id=p.case_id
        WHERE s.assessment_situation_id=%s
    """, (situation,)).fetchone()
