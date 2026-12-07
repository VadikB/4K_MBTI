"""Send the four reconstructed failures through the real generator and review gates."""

import json
import os
from copy import deepcopy
from pathlib import Path

import pytest

from Api.assessment_start_readiness import functional_gate
from Api.m5_specialist_supplements import ERROR
from tests import p4k06_fixture as fixture


pytestmark = pytest.mark.unit
PRIMARY = {1: "source_type", 2: "bare_as", 8: "source_type", 9: "bare_as"}


def export(name, evidence):
    if directory := os.getenv("P4K06_EVIDENCE"):
        (Path(directory) / f"{name}.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize("number", fixture.NUMBERS)
@pytest.mark.parametrize("correct_first", [True, False], ids=["correct-first", "technical-correction"])
def test_actual_generator_and_review_pair(number, correct_first):
    expected = fixture.correct_reply(number)
    options = [expected] if correct_first else [fixture.RECONSTRUCTIONS[(number, PRIMARY[number])], expected]
    gateway = fixture.MatrixGateway(number, *options)
    snapshot = fixture.snapshot(number, gateway, version="1.3")
    prepared = fixture.generation.prepare(snapshot, gateway)
    assert prepared["admitted_for_participant"] and prepared["repair"] is None, prepared["admission_decision"]
    assert len(gateway.generation_calls) == len(options) and not gateway.answers
    requests = [item[2]["requirements"] for item in gateway.generation_calls]
    for requirements in requests:
        assert requirements["required_top_level_fields_exact"] == ["candidate_as", "supplements"]
        assert set(requirements["required_candidate_as_fields_exact"]) == set(gateway.raw_candidate)
    reviews = [call[2] for call in gateway.calls if "review_dispatch" in call[2]]
    assert {row["review_dispatch"]["reviewer"] for row in reviews} == {"tester", "challenger"}
    assert all(fixture.generation.checksum(row["candidate_as"]) == prepared["candidate_checksum"] for row in reviews)
    dispatches = [call["review_dispatch"] for key in ("provider_operation", "challenger_operation")
                  for batch in prepared["tester"][key]["batches"] for call in batch["calls"]]
    assert {row["candidate_sha256"] for row in dispatches} == {prepared["candidate_checksum"]}
    trace = fixture.generation.build_persistence_trace(snapshot, prepared)
    functional_gate(trace, operation_id=snapshot["operation_id"], evidence_scope=snapshot["refs"].get("profile_evidence_scope"))
    docs = {row["MaterialID"]: row["Текст"] for row in prepared["candidate_as"]["Материалы"]}
    checks = prepared["tester"]["independent_checks"]
    export(f"spec-{number:02d}-{'first' if correct_first else 'corrected'}", {
        "scope": "LOCAL_CONTROLLED_RECONSTRUCTION", "case_id": snapshot["case"]["CaseID"],
        "version": snapshot["case"]["Version"], "generator_calls": len(gateway.generation_calls),
        "declared_shapes": requests, "candidate_checksum": prepared["candidate_checksum"], "p00": docs["P00"],
        "case_version": snapshot["case_version"]["version"], "supplements": trace["situation_supplements"],
        "review_dispatch": dispatches,
        "reviews": {role: {"outcome": prepared["tester"]["review_statuses"][role],
                           "check_statuses": sorted({row["status"] for row in rows}), "check_count": len(rows),
                           "calls": sum(dispatch["reviewer"] == role for dispatch in dispatches)}
                    for role, rows in checks.items()}, "admission": prepared["admission_decision"]["actual"],
    })


@pytest.mark.parametrize(("number", "name", "reason"), [
    (1, "source_type", "SOURCE_KIND_INVALID"),
    (1, "first_person_source", "SOURCE_QUOTE_NOT_VERBATIM"),
    (9, "marker_only", "MATERIAL_QUOTE_NOT_VERBATIM"),
    (9, "marker_with_fact", "MATERIAL_QUOTE_NOT_VERBATIM"),
    (9, "source_type", "SOURCE_KIND_INVALID"),
])
def test_isolated_failures_are_distinct_and_retry_can_preserve_as(number, name, reason):
    response = fixture.RECONSTRUCTIONS[(number, name)]
    gateway = fixture.MatrixGateway(number, response, response)
    snapshot = fixture.snapshot(number, gateway, version="1.3")
    with pytest.raises(ValueError, match=ERROR) as failure:
        fixture.generation.prepare(snapshot, gateway)
    assert len(gateway.generation_calls) == 2 and not gateway.calls
    assert failure.value.reason == reason
    export(f"spec-{number:02d}-{name}-rejected", {"scope": "LOCAL_CONTROLLED_RECONSTRUCTION",
        "case_id": snapshot["case"]["CaseID"], "version": snapshot["case"]["Version"],
        "defect": name, "reason": failure.value.reason, "path": failure.value.path,
        "generator_calls": len(gateway.generation_calls), "review_calls": len(gateway.calls), "admitted": False})


@pytest.mark.parametrize("number", [1, 8])
@pytest.mark.parametrize(("defect", "reason"), [
    ("kind", "SOURCE_KIND_INVALID"),
    ("path", "SOURCE_QUOTE_NOT_VERBATIM"),
    ("source_quote", "SOURCE_QUOTE_NOT_VERBATIM"),
    ("material_quote", "MATERIAL_QUOTE_NOT_VERBATIM"),
])
def test_source_and_material_defects_each_change_a_single_condition(number, defect, reason):
    def broken(candidate):
        package = fixture.correct_reply(number)(candidate)
        supplement, = package["supplements"]
        source = supplement["source"]
        if defect == "kind":
            source["type"] = source.pop("kind")
        elif defect == "path":
            source["path"] = "/user_context/decision_situations" if number == 1 else "/user_context/regular_tasks/1"
        elif defect == "source_quote":
            source["quote"] = "Проверяемая строка из другого примера."
        else:
            supplement["quote"] = "Строка, отсутствующая в итоговом материале."
        return package

    gateway = fixture.MatrixGateway(number, broken, broken)
    snapshot = fixture.snapshot(number, gateway, version="1.3")
    with pytest.raises(ValueError, match=ERROR) as failure:
        fixture.generation.prepare(snapshot, gateway)
    assert failure.value.reason == reason
    assert len(gateway.generation_calls) == 2 and not gateway.calls
    export(f"spec-{number:02d}-isolated-{defect}", {"scope": "LOCAL_CONTROLLED_RECONSTRUCTION",
        "case_id": snapshot["case"]["CaseID"], "version": snapshot["case"]["Version"],
        "defect": defect, "reason": failure.value.reason, "path": failure.value.path,
        "generator_calls": len(gateway.generation_calls), "review_calls": len(gateway.calls), "admitted": False})


def test_runtime_replay_rejects_tampered_supplement_with_recomputed_checksum():
    gateway = fixture.MatrixGateway(8, fixture.correct_reply(8))
    snapshot = fixture.snapshot(8, gateway, version="1.3")
    prepared = fixture.generation.prepare(snapshot, gateway)
    trace = fixture.generation.build_persistence_trace(snapshot, prepared)
    functional_gate(trace, operation_id=snapshot["operation_id"])
    invalid = deepcopy(trace)
    invalid["situation_supplements_checksum"] = "0" * 64
    with pytest.raises(ValueError, match="SITUATION_SUPPLEMENT_RECEIPT_MISMATCH"):
        functional_gate(invalid, operation_id=snapshot["operation_id"])
    invalid = deepcopy(trace)
    invalid["situation_supplements"][0]["label"] = "Другая запись"
    invalid["situation_supplements_checksum"] = fixture.generation.checksum(invalid["situation_supplements"])
    with pytest.raises(ValueError, match="SITUATION_SUPPLEMENT_RECEIPT_MISMATCH"):
        functional_gate(invalid, operation_id=snapshot["operation_id"])
    invalid = deepcopy(trace)
    sent = invalid["generation_operation"]["sent"]["messages"][-1]
    payload = json.loads(sent["content"])
    payload["requirements"]["required_top_level_fields_exact"] = ["Материалы"]
    sent["content"] = json.dumps(payload, ensure_ascii=False)
    with pytest.raises(ValueError, match="SITUATION_SUPPLEMENT_DISPATCH_MISMATCH"):
        functional_gate(invalid, operation_id=snapshot["operation_id"])


def test_runtime_replay_rechecks_fields_frozen_before_source_correction():
    gateway = fixture.MatrixGateway(8, fixture.RECONSTRUCTIONS[(8, "source_type")], fixture.correct_reply(8))
    snapshot = fixture.snapshot(8, gateway, version="1.3")
    trace = fixture.generation.build_persistence_trace(snapshot, fixture.generation.prepare(snapshot, gateway))
    functional_gate(trace, operation_id=snapshot["operation_id"])

    rows = trace["situation_supplements"]
    rows[0]["label"] = "Переименованная запись"
    digest = fixture.generation.checksum(rows)
    trace["situation_supplements_checksum"] = digest
    trace["generation_operation"]["supplement_receipt_checksum"] = digest
    with pytest.raises(ValueError, match="SITUATION_SUPPLEMENT_DISPATCH_MISMATCH"):
        functional_gate(trace, operation_id=snapshot["operation_id"])
