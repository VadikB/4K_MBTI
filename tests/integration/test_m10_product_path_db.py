from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
import copy
import json
import time
from pathlib import Path
from threading import Lock, local
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.pq import TransactionStatus
from tests.preparation_assertions import assert_queued_operation
from psycopg.rows import dict_row

from Api.database import ensure_m5_runtime_schema, ensure_role_profile_schema, ensure_assessment_context_schema
from Api.assessment_role_profiles import publish_base_roles
from Api import assessment_contexts as contexts, participant_profile
from Api.schemas import PersonalizedProfileSelection
from Api.m5_case_runtime import checksum
from Api.m5_functional_generation_service import checksum as functional_checksum
from Api.m5_rule_engine import CharacterReply, Decision, RuleOutcome
from Api.m5_storage import import_package
from tests.passport_as_fixture import synthetic_as
from tests.m6_admission_fixture import RecordedAdmissionGateway as AdmissionOnlyGateway
from Api.m10_test_gateway import BrowserAcceptanceGateway
from Api import m6_repository
from Api.m6_worker_v2 import run_request as run_evidence
from Api.m6_assessment_worker import run_request as run_assessment
from Api.m8_results import read_latest_report, render_pdf
from Api import m6_cycle_aggregation_repository
from Api.m8_results import create_results, create_report, read_report
from Api.assessment.history import read_c46
from scripts.build_m5_case_package import OUTPUT
from scripts.build_m5_functional_package import OUTPUT as FUNCTIONAL_OUTPUT
from scripts.build_m5_sales_package import build_execution_rules
from Api.m5_runtime_rules import import_runtime_rule_version, load_runtime_rule_package
from Api.m5_catalog_integrity import publication_plan, publish_catalog

pytestmark = pytest.mark.integration


class RecordedAdmissionGateway(AdmissionOnlyGateway):
    """Isolated transport for both M6 admission and publishable M8 content."""

    def chat(self, messages, **kwargs):
        value = json.loads(messages[1]["content"])
        if value.get("contract_version") == "m8-descriptive-report/1.2.0":
            return BrowserAcceptanceGateway().chat(messages, **kwargs)
        return super().chat(messages, **kwargs)


class EvidenceGateway:
    enabled=True
    def chat(self,messages,**_kwargs):
        material=json.loads(messages[1]["content"])
        return json.dumps({"schema_version":material.get("schema_version",1),"fragments":[],"signals":[],"evidence":[],"attribution_notes":[],
            "bundles":[{"indicator_id":x["indicator_id"],"evidence_ids":[],"opportunity_basis":"whole closed dialogue",
                "context_refs":[],"limitations":[],"contradictions":[]} for x in material["indicator_targets"]]})


class AssessmentGateway:
    enabled=True
    def chat(self,messages,**_kwargs):
        value=json.loads(messages[1]["content"]);turn=value["material"]["turns"][-1]
        return json.dumps({"schema_version":1,"mode":"final","targets":[{
            "indicator_id":x["indicator_id"],"m2_version":x["m2_version"],"status":"ASSESSED","outcome":"L0",
            "descriptor_basis":"Synthetic S10 boundary fixture","rationale":"Observed nonperformance in the accepted closed turn",
            "refs":[{"kind":"turn","id":turn["turn_id"],"meaning":"accepted participant action"}],
            "opportunity":"PRESENT","opportunity_basis":"Case requested the action","uncertainty":None,
            "contradictions":[],"clarification_history":[],"stop_reason":None,
            "confidence":{"confirmed_features":["closed turn"],"alternatives_considered":[],
                "limitations":["technical fixture; not GC"],"reliability_protocol_ref":None}}
            for x in value["material"]["indicator_targets"]]})


def _add_turn(connection, as_id, text, key):
    as_db=connection.execute("SELECT id FROM m5_assessment_situations WHERE assessment_situation_id=%s",(as_id,)).fetchone()["id"]
    connection.execute("""INSERT INTO m5_dialogue_turns
        (assessment_situation_db_id,turn_id,sequence_no,speaker_type,speaker_id,content_text,request_id)
        VALUES(%s,%s,2,'assessee','assessee',%s,%s)""",(as_db,uuid4(),text,key))
