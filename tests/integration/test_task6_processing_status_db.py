"""Assignment-scoped failure presentation on the published 2.0 program."""
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient

from Api import assessment_programs, auth_service, m5_scenario_runtime, m6_assessment_worker_v2, m6_worker_v2, m8_results, routes, web_session_service as sessions
from Api.llm import deepseek_gateway
from Api.m5_rule_engine import ControlledSemanticAdapter
from Api.m6_interim_retry import RetryTarget, retry
from scripts.release_specialist_pilot import RELEASE_DIR, ROOT, release
from tests.integration.test_m5_battery_v04_db import V04Gateway
from tests.integration.test_m10_product_path_db import AssessmentGateway, EvidenceGateway, RecordedAdmissionGateway
from tests.integration.test_specialist_pilot_release_db import release_db

pytestmark = pytest.mark.integration
ASSIGNMENT = "specialist-pilot"
ASSIGNMENT_ID = 33
ANSWER = "Сверил сроки и записал порядок действий."


class InvalidGateway:
    def chat(self, *_args, **_kwargs):
        return "{}"


class InterimAssessmentGateway(AssessmentGateway):
    def chat(self, messages, **kwargs):
        result = json.loads(super().chat(messages, **kwargs))
        result["mode"] = "interim"
        for target in result["targets"]:
            target.update(status="INTERIM", outcome=None, descriptor_basis=None)
        return json.dumps(result)


def payload(response, code=200):
    assert response.status_code == code, response.text
    return response.json()
