"""L1–L8: real queue, gateway and owner HTTP on an isolated owned PG.

Only identity lookup and upstream human permission/admission are synthetic.
Provider transport is local and deterministic; production queue/domain code runs.
"""
from __future__ import annotations
import copy
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from uuid import uuid4
from pathlib import Path

import psycopg
import pytest
from tests.preparation_assertions import assert_same_operation_readback
from fastapi import FastAPI
from fastapi.testclient import TestClient
from Api import routes
from Api.llm import deepseek_gateway as gateway_module
from tests.passport_as_fixture import synthetic_as
from Api.llm.deepseek_gateway import DeepSeekGateway
from Api.m5_case_runtime import checksum
from Api.m5_catalog_integrity import publication_plan, publish_catalog
from Api.m5_runtime_rules import import_runtime_rule_version, load_runtime_rule_package
from Api.m5_storage import import_package
from Api.schemas import PersonalizedProfileSelection
from Api import participant_profile
from scripts.build_m5_functional_package import OUTPUT as FUNCTIONAL_OUTPUT
from scripts.build_m5_sales_package import build_execution_rules
from tests.integration.test_m10_product_path_db import _add_turn
from tests.conftest import test_database_url as configured_database_url

pytestmark = pytest.mark.integration


@pytest.fixture
def test_database_url(configured_database_url, tmp_path):
    """CI and local runs both obtain marker-owned resources without shared writes."""
    import os
    import subprocess
    import sys
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    from scripts.test_stand import admin_params
    with psycopg.connect(configured_database_url) as c:
        marker = c.execute("SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=current_database()").fetchone()[0]
    if str(marker or "").startswith("stand-10.2:"):
        yield configured_database_url
        return
    admin_params(configured_database_url)
    root = Path(__file__).resolve().parents[2]
    state_path = tmp_path / "exec02-owned-state.json"
    env = dict(os.environ, STAND_ADMIN_URL=configured_database_url, PYTHON_DOTENV_DISABLED="1", DB_POOL_MIN_SIZE="0")
    command = [sys.executable, str(root / "scripts/test_stand.py")]
    subprocess.run([*command, "create", "--state", str(state_path), "--provider", "disabled"],
                   env=env, cwd=root, check=True, capture_output=True, text=True)
    state = json.loads(state_path.read_text())
    try:
        yield make_conninfo(**{**conninfo_to_dict(configured_database_url), "dbname": state["database"]})
    finally:
        subprocess.run([*command, "destroy", "--state", str(state_path)],
                       env=env, cwd=root, check=True, capture_output=True, text=True)


class TechnicalTransport:
    def __init__(self):
        self.slots = threading.BoundedSemaphore(1)
        self.sent = 0
        self.mode = "success"
        self.tester_outcome = None

    def urlopen(self, req, **_kwargs):
        self.sent += 1
        messages = json.loads(req.data)["messages"]
        payload = json.loads(next(x["content"] for x in reversed(messages) if x["role"] == "user"))
        if "protected_checks" not in payload and "applicability_plan" not in payload:
            content = synthetic_as(payload)
        else:
            required = (payload.get("applicability_plan") or {}).get("required_checks") or payload["protected_checks"]
            content = {"candidate_checksum": payload.get("candidate_checksum"), "checks": [
                {"check_id": x["check_id"], "status": self.tester_outcome or "PASS", "reason": "synthetic provider",
                 "evidence_paths": [], "findings": [],
                 "adversarial_review": {"candidate_conflicts": [], "resolution": "fixture"}} for x in required]}
        body = {"choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}, "finish_reason": "stop"}]}
        class Response:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def read(self): return json.dumps(body).encode()
        return Response()


def _post(env, key, cycle=None):
    url = f"/users/assessment/m7/cycles/{cycle}/next" if cycle else "/users/assessment/cycles/prepare"
    body = {"idempotency_key": key}
    if not cycle: body.update(personalized_profile_id=env.profile, selected_skills=["K1", "K2", "K3", "K4"])
    return env.http.post(url, json=body)


def _process(env):
    job = env.queue._claim(); assert job
    env.queue._process(job)
    return job, env.queue.get_status(job["operation_id"])


def _present_admitted_next(env, cycle, assessment_situation_id):
    runtime = env.http.get(f'/users/assessment/cycles/{cycle}/runtime').json()
    assert runtime['current_situation'] is None
    target = runtime['next_presentation']
    assert target['assessment_situation_id'] == assessment_situation_id
    presented = env.http.post(f'/users/assessment/m7/cycles/{cycle}/present-next', json=target)
    assert presented.status_code == 201, presented.text
    assert presented.json()['presentation']['assessment_situation_id'] == assessment_situation_id
