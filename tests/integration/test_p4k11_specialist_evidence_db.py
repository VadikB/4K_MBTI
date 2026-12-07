"""Связь применённого действия SPEC.03 с Evidence на сохранённом C45."""

import json
import os
from pathlib import Path
from scripts.run_evidence import receipt as write_run_receipt, write_json

import pytest

from Api import m10_orchestration, m6_assessment_repository, m6_cycle_aggregation_repository, m6_repository, m7_completion
from Api.m5_case_runtime import checksum
from Api.m6_assessment_worker_v2 import run_request as run_assessment
from Api.m6_worker_v2 import run_request as run_evidence
from tests.integration import test_p4k10_spec03_db as spec03
from tests.integration.test_m10_product_path_db import AssessmentGateway, EvidenceGateway, RecordedAdmissionGateway
from tests.integration.test_p4k10_spec03_db import candidate_program, release_db, spec03_http  # noqa: F401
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


def _close_after_replay(client, factory, cycle, operator):
    """Close collection at the original boundary without adding other actions."""
    command = {"idempotency_key": "p4k11-close-after-spec03", "action": "final_refusal", "reason": "participant_refused"}
    path = f"/users/assessment/m7/cycles/{cycle}/completion"
    closure = payload(client.post(path, json=command))
    assert closure["states"]["cycle"] == "collection_closed" and closure["final_handoff_ids"] == []
    assert payload(client.post(path, json=command)) == closure
    with factory() as connection:
        c46 = m7_completion.read_c46(connection, cycle)
    gateway = RecordedAdmissionGateway()
    options = {
        "cycle_id": cycle, "key": "p4k11-spec03-calculation", "created_by": operator,
        "expected_composition_checksum": c46["composition_checksum"], "gateway": gateway,
        "connection_factory": factory,
    }
    calculation = m6_cycle_aggregation_repository.create_substantive_detached(**options)
    calls = len(gateway.calls)
    assert m6_cycle_aggregation_repository.create_substantive_detached(**options) == calculation
    assert len(gateway.calls) == calls
    with factory() as connection:
        assert m6_cycle_aggregation_repository.read(connection, calculation["id"]) == calculation
    return closure, calculation, calls


@pytest.mark.parametrize("complete", [False, True], ids=["missing-reply", "complete-feedback"])
def test_spec03_saved_transfer_to_evidence_and_indicator(spec03_http, release_db, monkeypatch, complete):
    client, _, operator, cycle, situation = spec03_http
    recorded = {}
    monkeypatch.setattr(spec03, "_export", lambda branch, value: recorded.update(branch=branch, value=value))
    spec03.test_spec03_saved_delivery_transfer_and_recovery(spec03_http, release_db, monkeypatch, complete)
    with release_db() as connection:
        handoffs = _read_handoffs(connection, situation)
        assert [row["boundary_sequence"] for row in handoffs] == ([30, 31] if complete else [26, 27])
        final = handoffs[-1]
        envelope = final["envelope_json"]
        owner = connection.execute("""
            SELECT c.id,c.cycle_id,c.target_set_checksum,c.status FROM m5_cycles c
            JOIN m5_assessment_situations s ON s.cycle_db_id=c.id
            WHERE s.assessment_situation_id=%s
        """, (situation,)).fetchone()
        assert str(owner["cycle_id"]) == cycle
        assert owner["status"] == "paused"
        assert envelope["cycle_ref"]["id"] == str(owner["id"])
        assert envelope["cycle_ref"]["checksum"] == checksum({
            "cycle_id": cycle, "target_set_checksum": owner["target_set_checksum"],
        })
        assert envelope["assessment_situation_ref"] == {
            "id": situation, "checksum": recorded["value"]["frozen"]["snapshot_checksum"],
        }
        opportunity = {item["indicator_id"]: item["status"] == "DELIVERED"
                       for item in envelope["conditional_opportunities"]}
        indicator = TRANSFER_INDICATOR
        assert opportunity[indicator] is complete
        transfer, = recorded["value"]["turn_5_events"] if complete else [None]
        request = m10_orchestration.enqueue_handoff(
            connection, handoff_id=str(final["handoff_id"]), created_by=operator,
        )
    gateway = TransferEvidenceGateway(transfer, indicator)
    run_evidence(request["id"], connection_factory=release_db, gateway=gateway)
    with release_db() as connection:
        processed = m6_repository.read_request(connection, request["id"])
        assert processed["status"] == "succeeded", _failure_codes(connection, "m6_processing_attempts", request["id"])
        revision = m6_repository.read_analysis(connection, processed["analysis_revision_id"])
        assert (revision["material"]["cycle_id"], revision["material"]["as_id"]) == (cycle, situation)
        assert revision["material"]["handoff_ref"]["id"] == str(final["handoff_id"])
        assert revision["material"]["handoff_ref"]["checksum"] == final["envelope_checksum"]
        assert m10_orchestration._queue_assessment(connection)
        assessment = connection.execute(
            "SELECT id FROM m6_assessment_requests WHERE evidence_revision_id=%s",
            (processed["analysis_revision_id"],),
        ).fetchone()
    ia_gateway = TransferAssessmentGateway(opportunity)
    run_assessment(assessment["id"], connection_factory=release_db, gateway=ia_gateway)
    with release_db() as connection:
        assessed = m6_assessment_repository.read_request(connection, assessment["id"])
        assert assessed["status"] == "succeeded", _failure_codes(connection, "m6_assessment_attempts", assessment["id"])
        result = m6_assessment_repository.read_result(connection, assessed["assessment_revision_id"])
        assert result["input"]["material"] == revision["material"]
        assert result["input"]["evidence_analysis"] == revision["analysis"]
        target = next(row for row in result["output"]["targets"] if row["indicator_id"] == indicator)
        ia = next((row for row in result["indicator_assessments"] if row["indicator_id"] == indicator), None)
        assert m10_orchestration.enqueue_handoff(
            connection, handoff_id=str(final["handoff_id"]), created_by=operator,
        )["id"] == request["id"]
    run_evidence(request["id"], connection_factory=release_db, gateway=gateway)
    run_assessment(assessment["id"], connection_factory=release_db, gateway=ia_gateway)
    with release_db() as connection:
        assert (gateway.calls, ia_gateway.calls) == (1, 1)
        assert _read_handoffs(connection, situation) == handoffs
        assert m6_repository.read_analysis(connection, revision["id"]) == revision
        assert m6_assessment_repository.read_result(connection, result["id"]) == result
    closure, calculation, admission_calls = _close_after_replay(client, release_db, cycle, operator)
    contributions = calculation["c56"]["indicator_contributions"]
    sharing = next(row for row in revision["material"]["turns"]
                   if row["turn_id"] == recorded["value"]["turn_5"]["turn_id"])
    material = next((row for row in revision["material"]["materials"] if row["material_id"] == "M04"), None)
    base = {
        "cycle_id": cycle, "assessment_situation_id": situation,
        "snapshot_checksum": envelope["assessment_situation_ref"]["checksum"], "case_ref": envelope["case_ref"],
        "handoffs": [{key: row[key] for key in ("handoff_id", "mode", "boundary_sequence", "envelope_checksum")}
                     for row in handoffs],
        "turn_id": sharing["turn_id"], "turn_sequence_no": sharing["sequence_no"], "actor": sharing["speaker_id"],
        "indicator_id": indicator, "evidence_revision_id": revision["id"], "assessment_revision_id": result["id"],
        "ia_revision_id": ia["revision_id"] if ia else None, "c54_revision_id": result["c54"]["id"],
        "target_status": target["status"], "target_outcome": target["outcome"], "reread_equal": True,
        "provider_calls_after_replay": {"evidence": gateway.calls, "ia": ia_gateway.calls},
        "cycle_at_original_receipt": {"status": owner["status"], "calculation": "NOT_STARTED"},
        "cycle_extension": {"action": closure["action"], "c46_revision_id": closure["c46_revision_id"],
                            "no_additional_handoffs": True, "calculation_id": calculation["id"],
                            "composition_checksum": calculation["c56"]["composition_checksum"],
                            "admission_calls_after_replay": admission_calls, "reread_equal": True},
    }
    if complete:
        fragment, = revision["analysis"]["fragments"]
        item, = revision["analysis"]["evidence"]
        assert fragment["quote"] == sharing["content"][34:76] == PUBLIC_FACT
        assert (fragment["start"], fragment["end"]) == (34, 76)
        assert material["content"]["Текст"] == FULL_UPDATE
        assert material["available_sequence"] < sharing["sequence_no"] < transfer["sequence_no"]
        assert transfer["payload_json"]["recipient_ids"] == ROLES
        assert item["context_refs"][0]["id"] == transfer["event_id"]
        assert ia is not None and target["outcome"] == "L1" and target["refs"][0]["id"] == item["id"]
        contribution, = contributions
        assert (contribution["indicator_id"], contribution["score"]["value"]) == (indicator, 1.0)
        observation, = [row for row in calculation["c56"]["observations"]
                        if row["revision_id"] in contribution["included_revision_ids"]]
        assert (observation["assessment_situation_id"], observation["evidence_revision_id"], observation["revision_id"]) == (
            situation, str(revision["id"]), str(ia["revision_id"]),
        )
        appearance = next(row for row in envelope["dialogue"]["events"] if row["event_id"] == material["event_id"])
        source_start = FULL_UPDATE.index(PUBLIC_FACT)
        base.update(material={"id": "M04", "event_id": material["event_id"],
                              "sequence_no": material["available_sequence"],
                              "actor": appearance["payload"]["speaker_id"],
                              "author": appearance["payload"]["author_id"],
                              "recipients": appearance["payload"]["recipient_ids"],
                              "source_span": [source_start, source_start + len(PUBLIC_FACT)]},
                    transfer={"event_id": transfer["event_id"], "sequence_no": transfer["sequence_no"],
                              "actor": transfer["payload_json"]["sender_id"],
                              "recipients": transfer["payload_json"]["recipient_ids"]},
                    fragment=fragment, evidence_id=item["id"], contribution=contribution,
                    expected="TRANSFER_TO_EVIDENCE_TO_L1_TO_C56", actual="PASS", last_confirmed="C56")
    else:
        assert material is None and not revision["analysis"]["evidence"]
        assert target["status"] == "NO_ASSESSMENT" and ia is None and not contributions
        base.update(material=None, transfer=None, fragment=None, evidence_id=None, contribution=None,
                    expected="NO_M04_NO_TRANSFER_NO_EVIDENCE_NO_ASSESSMENT", actual="PASS",
                    last_confirmed="C56 без вклада", no_contribution_reason="Условие K2.I08 не возникло без M04.")
    _write_receipt("spec03-" + recorded["branch"], base)
