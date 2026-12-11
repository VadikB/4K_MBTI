"""Synthetic assignments, public runtime and final submission with controlled gateways."""

import json
import os
from html import escape
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import assessment_programs, auth_service, cycle_review_store, m5_profile_references, m5_scenario_runtime, routes
from Api import cycle_review_html, cycle_review_publication
from Api import web_session_service as sessions
from Api.llm import deepseek_gateway
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from scripts.release_specialist_pilot import RELEASE_DIR, ROOT, publish_v06_program, publish_v07_program, release
from tests.integration.test_m5_battery_scenario_db import TurnGateway, matched
from tests.integration.test_specialist_pilot_release_db import publish_v06_fixture, publish_v07_fixture, release_db
from tests.integration.test_task6_processing_status_db import payload
from tests.spec02_v010_fixture import PACKETS, PROFILES, WorkTaskGateway, task_selection


TARGETS = {"K4.I03", "K4.I05", "K4.I12", "K4.I13", "K4.I14", "K4.I16", "K4.I17", "K1.I06", "K1.I09"}
RECOMMENDATIONS = (
    "Коллеге. Предлагаю B при условии проверки охвата ссылками на всех 100 анкетах. "
    "19 из 20 в M05 получены на учебной выборке. Если владелец HR-процесса сможет проверить выгрузку после "
    "7 апреля 12:00 и будет не менее 95 ссылок, B укладывается в срок: 16:00 раньше 17:00. "
    "До подтверждения руководителем подбора срок не обещаю.",
    "Коллеге. Предлагаю подготовить согласование изменённого срока для A: два часа ручной работы против трёх, "
    "96 ссылок по плану при требовании 95. По M03 готовность в 18:00 выходит за предел 17:00. "
    "Спрошу руководителя подбора, возможна ли передача в 18:00. Пока это предложение, обязательство не принято. "
    "Сдаю рекомендацию коллеге как итог.",
)
SUPPLEMENT_TEXT = "Для учебного сравнения затрат используйте горизонт 12 месяцев."
CONTEXTUAL_SALES_OBJECT = "заявки на монтаж подъёмных платформ"
CONTEXTUAL_SALES_ACTIVITY = f"Подразделение принимает {CONTEXTUAL_SALES_OBJECT}."


def create_assignment(administrator, organization, participant, *, activity_description=None,
                      situation_review_mode=None):
    admin_path = f"/users/admin/organizations/{organization}"
    form_path = ROOT / "assessment_definitions/questionnaires/corporate/0.1/example.synthetic.csv"
    csv_text = form_path.read_text(encoding="utf-8")
    if activity_description:
        column = "C01,activity_description,"
        csv_text = "\n".join(column + activity_description if row.startswith(column) else row
                             for row in csv_text.splitlines())
    form = payload(administrator.post(admin_path + "/questionnaire/preview", json={
        "assignment_ref": "specialist-pilot", "source_author": "Синтетическая организация",
        "idempotency_key": "spec02-v010-form", "channel": "csv",
        "csv_text": csv_text,
    }), 201)
    payload(administrator.post(admin_path + f"/questionnaire/{form['id']}/confirm", json={"recipients": ["participant"]}))
    result = payload(administrator.post(admin_path + "/assessment-assignments", json={
        "user_ids": [participant], "assignment_ref": "specialist-pilot", "operation_id": "spec02-v010-assignment",
        **({"situation_review_mode": situation_review_mode} if situation_review_mode else {}),
    }))
    return result["items"][0]["assignment_id"]


def confirm_profile(client, participant, answers):
    acquaintance = f"/users/{participant}/acquaintance"
    initial = payload(client.get(acquaintance))
    payload(client.post(acquaintance + "/consent", json={
        "version": initial["readiness"]["briefing"]["consent_version"],
    }))
    payload(client.put(acquaintance + "/answers", json={"confirm": True, "answers": answers}))
    resolved = payload(client.post(acquaintance + "/resolve-profile"))
    assert resolved["late_readiness"]["status"] == "ready_to_prepare"
    return acquaintance
