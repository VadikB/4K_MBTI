"""Persisted Evidence and numeric contribution for a relabelled basis on SPEC.03."""

import json

import pytest

from Api import m10_orchestration, m6_assessment_repository, m6_repository
from Api.m6_assessment_worker_v2 import run_request as run_assessment
from Api.m6_worker_v2 import run_request as run_evidence
from tests.integration import test_p4k10_spec03_db as spec03
from tests.integration.test_p4k10_spec03_db import candidate_program, release_db, spec03_http  # noqa: F401
from tests.integration.test_p4k11_specialist_evidence_db import (
    TRANSFER_INDICATOR, TransferAssessmentGateway, TransferEvidenceGateway,
    _close_after_replay, _failure_codes, _read_handoffs,
)


pytestmark = pytest.mark.integration
COPY_ID = "copy"


class DuplicateEvidenceGateway(TransferEvidenceGateway):
    def chat(self, messages, **kwargs):
        # A retry appends repair messages after the original system and material messages.
        result = json.loads(super().chat(messages[:2], **kwargs))
        fragment, = result["fragments"]
        signal, = result["signals"]
        evidence, = result["evidence"]
        result["fragments"].append({**fragment, "id": "copy-fragment"})
        result["signals"].append({**signal, "id": "copy-signal", "fragment_id": "copy-fragment"})
        result["evidence"].append({
            **evidence, "id": COPY_ID, "fragment_ids": ["copy-fragment"],
            "bs_ids": ["copy-signal"], "context_refs": [],
        })
        bundle = next(item for item in result["bundles"] if item["indicator_id"] == self.indicator)
        bundle["evidence_ids"].append(COPY_ID)
        return json.dumps(result, ensure_ascii=False)


def test_relabelled_copy_cannot_pass_evidence_worker(spec03_http, release_db, monkeypatch):
    client, _, operator, cycle, situation = spec03_http
    recorded = {}
    monkeypatch.setattr(spec03, "_export", lambda _, value: recorded.update(value))
    spec03.test_spec03_saved_delivery_transfer_and_recovery(spec03_http, release_db, monkeypatch, True)
    transfer, = recorded["turn_5_events"]
    with release_db() as connection:
        final = _read_handoffs(connection, situation)[-1]
        handoff_id = str(final["handoff_id"])
        request = m10_orchestration.enqueue_handoff(connection, handoff_id=handoff_id, created_by=operator)
        opportunities = {row["indicator_id"]: row["status"] == "DELIVERED"
                         for row in final["envelope_json"]["conditional_opportunities"]}
    gateway = DuplicateEvidenceGateway(transfer, TRANSFER_INDICATOR)
    run_evidence(request["id"], connection_factory=release_db, gateway=gateway)
    with release_db() as connection:
        processed = m6_repository.read_request(connection, request["id"])
        revision_id = processed["analysis_revision_id"]
        diagnostic = {
            "cycle_id": cycle, "as_id": situation, "handoff_id": handoff_id,
            "transfer_id": transfer["event_id"], "request_id": str(request["id"]),
            "request_status": processed["status"],
            "analysis_revision_id": str(revision_id) if revision_id else None,
            "attempts": _failure_codes(connection, "m6_processing_attempts", request["id"]),
        }
        # If run on the original candidate, follow an accepted copy through the real IA/C56 stages.
        if revision_id:
            revision = m6_repository.read_analysis(connection, revision_id)
            diagnostic["saved_evidence"] = [row["id"] for row in revision["analysis"]["evidence"]]
            assert COPY_ID in diagnostic["saved_evidence"]
            assert m10_orchestration._queue_assessment(connection)
            assessment = connection.execute(
                "SELECT id FROM m6_assessment_requests WHERE evidence_revision_id=%s", (revision_id,),
            ).fetchone()
    if revision_id:
        run_assessment(assessment["id"], connection_factory=release_db,
                       gateway=TransferAssessmentGateway(opportunities))
        with release_db() as connection:
            assessed = m6_assessment_repository.read_request(connection, assessment["id"])
            assert assessed["status"] == "succeeded"
        _, calculation, _ = _close_after_replay(client, release_db, cycle, operator)
        contributions = calculation["c56"]["indicator_contributions"]
        diagnostic["indicator_contributions"] = {row["indicator_id"]: row["score"]["value"]
                                                 for row in contributions}
        assert diagnostic["indicator_contributions"] == {TRANSFER_INDICATOR: 1.0}
    print("P4K11_REVIEW_DEDUP " + json.dumps(diagnostic, ensure_ascii=False))

    assert processed["status"] == "failed"
    assert revision_id is None
    validation = diagnostic["attempts"][0]["validation"]
    assert validation[0] == {"status": "rejected", "error_code": "M6_DUPLICATE_REFERENCE"}
