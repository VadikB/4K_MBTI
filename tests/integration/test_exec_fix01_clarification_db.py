"""EXEC-FIX-01: real isolated PG + HTTP, deterministic recorded providers only.

Reuses the frozen M6 synthetic fixture; creates a single route position around
that fixture's AS so that presence/Continue/finish exercise production services.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from threading import Barrier, local
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from Api import m6_repository as evidence_repo, m6_assessment_repository as assessments
from Api.m5_case_runtime import checksum
from Api.m5_scenario_runtime import build_c45
from Api.m6_assessment_package import load_mechanism as load_assessment_mechanism
from Api.m6_assessment_worker import run_request as run_assessment
from Api.m6_worker import run_request as run_evidence
from tests.integration.test_m6_evidence_db import empty_output, enqueue, _assessment_output

pytestmark = pytest.mark.integration


class RecordedEvidence:
    enabled = True
    def chat(self, messages, **_kwargs):
        return json.dumps(empty_output(json.loads(messages[1]['content'])))


class RecordedAssessment:
    enabled = True
    def __init__(self, uncertain=True): self.uncertain = uncertain
    def chat(self, messages, **_kwargs):
        value = _assessment_output(json.loads(messages[1]['content']))
        if not self.uncertain:
            for target in value['targets']: target['uncertainty'] = None
        return json.dumps(value, ensure_ascii=False)


def _request(decision):
    return {'decision_id': str(decision['id']), 'request_id': 'answer-' + uuid4().hex,
            'turn_id': str(uuid4()), 'content': 'Этот довод связывает обе части моего решения.'}


def _counts(c):
    return c.execute('''SELECT
        (SELECT count(*) FROM m5_dialogue_turns) AS turns,
        (SELECT count(*) FROM m7_clarification_responses) AS responses,
        (SELECT count(*) FROM m5_c45_handoffs) AS handoffs,
        (SELECT count(*) FROM m6_processing_requests) AS jobs,
        (SELECT count(*) FROM m7_finalization_outbox) AS outbox''').fetchone()
