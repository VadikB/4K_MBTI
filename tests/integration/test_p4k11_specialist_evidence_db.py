"""Связь применённого действия SPEC.03 с Evidence на сохранённом C45."""

import json
import os
from pathlib import Path
from scripts.run_evidence import receipt as write_run_receipt, write_json

import pytest

from Api import m6_assessment_repository, m6_cycle_aggregation_repository, m6_repository
from Api.m5_case_runtime import checksum
from Api.m6_assessment_worker_v2 import run_request as run_assessment
from Api.m6_worker_v2 import run_request as run_evidence
from tests.integration import test_p4k10_spec03_db as spec03
from tests.integration.test_m10_product_path_db import AssessmentGateway, EvidenceGateway, RecordedAdmissionGateway
from tests.integration.test_p4k10_spec03_db import release_db
from tests.integration.test_task6_processing_status_db import payload
from tests.unit.test_p4k08_spec03_context import FULL_UPDATE, PUBLIC_FACT, ROLES


pytestmark = pytest.mark.integration
EVIDENCE_ID = "spec03-share-evidence"
TRANSFER_INDICATOR = "K2.I08"


class TransferEvidenceGateway(EvidenceGateway):
    calls = 0

    def __init__(self, transfer, indicator):
        self.transfer = transfer
        self.indicator = indicator

    def chat(self, messages, **kwargs):
        self.calls += 1
        material = json.loads(messages[-1]["content"])
        result = json.loads(super().chat(messages, **kwargs))
        if self.transfer is None:
            return json.dumps(result)
        event = next(item for item in material["events"] if item["event_id"] == self.transfer["event_id"])
        turn = next(item for item in material["turns"] if item["turn_id"] == event["cause"]["message_turn_id"])
        criterion = next(item for item in material["criteria"] if item["id"] == self.indicator)
        fragment = {"id": "public-quote", "turn_id": turn["turn_id"], "quote": PUBLIC_FACT}
        if material["schema_version"] == 1:
            start = turn["content"].index(PUBLIC_FACT)
            fragment.update(start=start, end=start + len(PUBLIC_FACT))
        result["fragments"] = [fragment]
        result["signals"] = [{
            "id": "addressed-share",
            "fragment_id": fragment["id"],
            "observation": "Участник процитировал существенное условие.",
            "form_description": "Дословная цитата из доступного документа.",
            "context_refs": [{"kind": "material", "id": "M04", "meaning": "Личный исходный материал участника."}],
        }]
        candidate = {
            "id": EVIDENCE_ID, "indicator_id": criterion["id"], "m2_version": criterion["m2_version"],
            "type": "Simple", "interpretation": "Участник сообщил коллегам фактически процитированное условие.",
            "bs_ids": ["addressed-share"], "fragment_ids": [fragment["id"]],
            "context_refs": [{"kind": "event", "id": event["event_id"], "meaning": "Применённая передача цитаты."}],
            "limitations": ["Управляемый ответ шлюза."], "ordered_turn_ids": [turn["turn_id"]],
        }
        if material["schema_version"] != 3:
            candidate["attribution"] = {
                "function": criterion["function"], "product": criterion["product"],
                "evidence_pattern": criterion["evidence_pattern"], "boundaries": criterion["boundary"],
            }
        result["evidence"] = [candidate]
        next(row for row in result["bundles"] if row["indicator_id"] == self.indicator)["evidence_ids"] = [EVIDENCE_ID]
        return json.dumps(result, ensure_ascii=False)


class TransferAssessmentGateway(AssessmentGateway):
    calls = 0

    def __init__(self, opportunities):
        self.opportunities = opportunities

    def chat(self, messages, **kwargs):
        self.calls += 1
        value = json.loads(messages[-1]["content"])
        result = json.loads(super().chat(messages, **kwargs))
        evidence = value["evidence_analysis"]["evidence"]
        for item in result["targets"]:
            indicator = item["indicator_id"]
            opportunity = self.opportunities[indicator]
            basis = next((row for row in evidence if row["indicator_id"] == indicator), None)
            if basis:
                assert opportunity
                criterion = next(row for row in value["material"]["criteria"] if row["id"] == indicator)
                item.update(outcome="L1", descriptor_basis=criterion["levels"]["L1"],
                            rationale="В рамках фикстуры подтверждена передача точной цитаты.",
                            refs=[{"kind": "evidence", "id": basis["id"], "meaning": "Ход и применённая передача."}])
            else:
                reason = "На предъявленном участке отсутствует подтверждённое действие по индикатору."
                item.update(status="ASSESSED" if opportunity else "NO_ASSESSMENT",
                            outcome="INSUFFICIENT_EVIDENCE" if opportunity else None, descriptor_basis=None,
                            opportunity="PRESENT" if opportunity else "ABSENT", opportunity_basis=reason,
                            rationale=reason, refs=[], uncertainty={
                                "missing_or_conflicting_feature": reason,
                                "impact": "По данному участку числовой вклад не подтверждён.",
                                "clarification_needed": "В фикстуре других действий участника нет.",
                                "resolution_information": [], "requires_new_independent_action": True,
                            })
        return json.dumps(result, ensure_ascii=False)


def _failure_codes(connection, request_table, request_id):
    assert request_table in {"m6_processing_attempts", "m6_assessment_attempts"}
    rows = connection.execute(
        f"SELECT status,error_code,trace_json FROM {request_table} WHERE request_id=%s", (request_id,),
    ).fetchall()
    return [{
        "status": row["status"], "error_code": row["error_code"],
        "validation": [{"status": attempt["status"], "error_code": attempt.get("error_code")}
                       for attempt in row["trace_json"].get("validation_attempts", [])],
    } for row in rows]


def _read_handoffs(connection, situation):
    return connection.execute("""
        SELECT h.handoff_id,h.mode,h.boundary_sequence,h.envelope_checksum,h.envelope_json
        FROM m5_c45_handoffs h JOIN m5_assessment_situations s ON s.id=h.assessment_situation_db_id
        WHERE s.assessment_situation_id=%s ORDER BY h.boundary_sequence
    """, (situation,)).fetchall()


def _write_receipt(branch, receipt):
    if directory := os.getenv("P4K11_SPEC_RECEIPT_DIR"):
        folder = Path(directory)
        result = folder / f"{branch}.json"
        write_json(result, receipt, exclusive=True)
        write_run_receipt(folder, "p4k-11-specialist-evidence", "synthetic", "PASS", [result],
                          name=f"{branch}-receipt.json")
