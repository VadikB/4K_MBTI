"""Verify transfer provenance on the saved STUD.03 C45 in an owned PostgreSQL stand."""
import json
import sys

from psycopg.types.json import Jsonb
import pytest

from Api import m10_orchestration as orchestration, m5_scenario_runtime as runtime
from Api import m6_repository as evidence
from Api.database import get_connection
from Api.m10_input_resolver import resolve
from Api.m5_case_runtime import checksum
from Api.m6_evidence_service_v2 import evaluate
from tests.integration.test_m5_student_assignment_owned_stand import (
    _internal, _present_next, run_student_owned_stand,
)
from tests.integration.test_m10_product_path_db import EvidenceGateway
from tests.integration.test_p4k10_student_db import FIGURE_WITH_BASIS, check_stud01, check_stud03
from tests.integration.test_p4k11_student_db import TRANSFER, _brief_final


@pytest.mark.integration
def test_stud03_transfer_recipients_match_the_saved_fragment(test_database_url, tmp_path, monkeypatch):
    run_student_owned_stand(test_database_url, tmp_path, monkeypatch, __file__, "P4K11_AUDIENCE_EVIDENCE")


def _transfer_from(envelope):
    event, = [
        item for item in envelope["dialogue"]["events"]
        if item["event_type"] == "information_transferred" and item["payload"]["scenario_event_id"] == "R05"
    ]
    return event


class TransferEvidence(EvidenceGateway):
    def __init__(self, event_id, recipients):
        self.event_id = event_id
        self.recipients = recipients

    def chat(self, messages, **kwargs):
        material = json.loads(messages[1]["content"])
        value = json.loads(super().chat(messages, **kwargs))
        event, = [item for item in material["events"] if item["event_id"] == self.event_id]
        assert event["payload"]["recipient_ids"] == self.recipients
        assert event["payload"]["text"] == FIGURE_WITH_BASIS
        turn_id = event["cause"]["message_turn_id"]
        criterion, = [item for item in material["criteria"] if item["id"] == TRANSFER]
        fragment = {"id": "frag", "turn_id": turn_id, "quote": FIGURE_WITH_BASIS}
        if material["schema_version"] == 1:
            fragment.update(start=0, end=len(FIGURE_WITH_BASIS))
        value["fragments"] = [fragment]
        value["signals"] = [{
            "id": "signal", "fragment_id": "frag", "observation": "Передал уточнённую цифру с основанием.",
            "form_description": "Реплика участника", "context_refs": [],
        }]
        item = {
            "id": "ev", "indicator_id": TRANSFER, "m2_version": criterion["m2_version"], "type": "Simple",
            "interpretation": "Передал уточнённую цифру указанным в событии получателям.",
            "bs_ids": ["signal"], "fragment_ids": ["frag"], "ordered_turn_ids": [turn_id],
            "context_refs": [{"kind": "event", "id": self.event_id, "meaning": "Адресная передача."}],
            "limitations": [],
        }
        if material["schema_version"] < 3:
            item["attribution"] = {field: criterion[key] for field, key in (
                ("function", "function"), ("product", "product"),
                ("evidence_pattern", "evidence_pattern"), ("boundaries", "boundary"),
            )}
        value["evidence"] = [item]
        bundle, = [bundle for bundle in value["bundles"] if bundle["indicator_id"] == TRANSFER]
        bundle["evidence_ids"] = ["ev"]
        return json.dumps(value, ensure_ascii=False)


def _final_variant(db, situation_id, user_id, event_id, recipients):
    """Build a real final C45 after a controlled event-row mutation, then roll back."""
    with db.transaction(force_rollback=True):
        if recipients != ["DASHA"]:
            changed, = db.execute("""
                UPDATE m5_scenario_events
                   SET payload_json=jsonb_set(payload_json, '{recipient_ids}', %s::jsonb)
                 WHERE event_id=%s
                RETURNING payload_json
            """, (Jsonb(recipients), event_id)).fetchall()
            assert changed["payload_json"]["recipient_ids"] == recipients
        runtime.transition(db, assessment_situation_id=situation_id, action="close",
                           reason="p4k11-review-control", request_id="p4k11-review-close")
        handoff = runtime.build_c45(db, situation_id, mode="final")
        envelope = handoff["envelope_json"]
        assert handoff["envelope_checksum"] == checksum(envelope)
        transfer = _transfer_from(envelope)
        assert transfer["event_id"] == event_id and transfer["payload"]["recipient_ids"] == recipients
        turn_id = transfer["cause"]["message_turn_id"]
        scope, = envelope["runtime_state"]["battery_fragments"][turn_id]
        assert scope == {"start": 0, "end": len(FIGURE_WITH_BASIS), "recipient_ids": ["DASHA"]}
        result = {
            "handoff_id": str(handoff["handoff_id"]), "checksum": handoff["envelope_checksum"],
            "boundary_sequence": handoff["boundary_sequence"], "turn_audience": scope,
            "event_recipients": recipients, "checksum_valid": True, "assessment_requested": False,
        }
        try:
            request = orchestration.enqueue_handoff(db, handoff_id=result["handoff_id"], created_by=user_id)
        except ValueError as exc:
            assert str(exc).startswith("SOURCE_UNRESOLVED:dialogue.events."), str(exc)
            assert str(exc).endswith(".payload.recipient_ids"), str(exc)
            assert db.execute("SELECT id FROM m6_processing_requests WHERE handoff_id=%s",
                              (result["handoff_id"],)).fetchone() is None
            return {**result, "last_stage": "C45", "error": str(exc)}
        job = evidence.claim(db, request["id"])
        assert job is not None
        material = job["input_json"]
        normalized_turn, = [item for item in material["turns"] if item["turn_id"] == turn_id]
        assert normalized_turn["content"] == FIGURE_WITH_BASIS
        assert "audience_fragments" not in normalized_turn
        output, trace = evaluate(material, job["mechanism_json"], job["mechanism_hash"],
                                 gateway=TransferEvidence(event_id, recipients))
        assert evidence.finish(db, job, output, trace, None)
        saved = evidence.read_request(db, request["id"])
        assert saved["status"] == "succeeded"
        analysis = evidence.read_analysis(db, saved["analysis_revision_id"])
        assert analysis["analysis"]["evidence"][0]["context_refs"][0]["id"] == event_id
        return {**result, "last_stage": "EVIDENCE", "error": None,
                "analysis_revision_id": str(analysis["id"]), "normalized_turn_fields": sorted(normalized_turn)}


def _check_audience(participant, *, cycle_id, situation_id, user_id):
    for play in (check_stud01, _brief_final):
        play(participant, situation_id)
        situation_id, _ = _present_next(participant, cycle_id, situation_id, user_id)
    check_stud03(participant, situation_id)
    with get_connection() as db:
        handoff = runtime.build_c45(db, situation_id, mode="interim")
        envelope = handoff["envelope_json"]
        assert envelope["case_ref"]["id"] == "CASE.STUD.03"
        transfer = _transfer_from(envelope)
        event_id = transfer["event_id"]
        turn_id = transfer["cause"]["message_turn_id"]
        assert transfer["cause"]["turn_id"] == turn_id
        turn, = [item for item in envelope["dialogue"]["turns"] if item["turn_id"] == turn_id]
        assert turn["sequence_no"] < transfer["sequence_no"]
        assert transfer["payload"]["recipient_ids"] == ["DASHA"]
        # Mutating a frozen envelope while retaining its digest is a different control.
        with db.transaction(force_rollback=True):
            envelope["dialogue"]["events"][
                next(index for index, item in enumerate(envelope["dialogue"]["events"]) if item["event_id"] == event_id)
            ]["payload"]["recipient_ids"] = ["ARTEM"]
            db.execute("UPDATE m5_c45_handoffs SET envelope_json=%s WHERE handoff_id=%s",
                       (Jsonb(envelope), handoff["handoff_id"]))
            with pytest.raises(ValueError, match="^CHECKSUM_MISMATCH$"):
                resolve(db, str(handoff["handoff_id"]))
    with get_connection() as db:
        results = [_final_variant(db, situation_id, user_id, event_id, recipients)
                   for recipients in (["DASHA"], ["ARTEM"], ["DASHA", "ARTEM"])]
    print("P4K11_REVIEW_AUDIENCE " + json.dumps({
        "cycle_id": cycle_id, "assessment_situation_id": situation_id,
        "snapshot_checksum": envelope["assessment_situation_ref"]["checksum"], "turn_id": turn_id,
        "event_id": event_id, "turn_sequence": turn["sequence_no"], "event_sequence": transfer["sequence_no"],
        "changed_frozen_envelope": "CHECKSUM_MISMATCH", "pre_checksum_results": results,
    }, ensure_ascii=False), flush=True)
    assert results[0]["last_stage"] == "EVIDENCE"
    assert [item["last_stage"] for item in results[1:]] == ["C45", "C45"], results[1:]


if __name__ == "__main__" and sys.argv[1:] == ["--internal"]:
    _internal(check_dialogue=_check_audience)
