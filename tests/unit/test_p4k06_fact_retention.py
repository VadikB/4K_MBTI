"""Exercise fact retention and literal receipt binding through the real repair gateway."""

import json
import os
import unicodedata
from pathlib import Path

import pytest

from tests.unit import test_p4k06_generation_retry as previous


pytestmark = pytest.mark.unit
CLAIM = "Учебное условие: объём выборки составляет пять записей."
BACKUP = "Учебное условие: восстановление архива занимает три часа."
UNRELATED = "В журнале предусмотрено три часа ручной работы в неделю."


def add_material_text(candidate, material, text):
    previous.set_material(candidate, material, lambda body: f"{body}\n{text}")


def repair(mode, original_text, receipt_quote, new_materials, corrected_quote, name):
    receipt = {**previous.training("supplemented_condition", receipt_quote), "material_id": "M05"}

    def original(candidate):
        response = previous.repair_first(candidate)
        add_material_text(candidate, "M05", original_text)
        response["supplements"].append(receipt)
        return response

    def adjusted(candidate):
        response = previous.repair_reply(candidate, "updated")
        for material, text in new_materials.items():
            add_material_text(candidate, material, text)
        return response

    def corrected(candidate):
        response = adjusted(candidate)
        if corrected_quote is not None:
            response["supplements"].append({**receipt, "quote": corrected_quote})
        return response

    gateway = previous.RepairReviewGateway(2, original, adjusted, corrected)
    gateway.mutation = "object"
    snapshot = previous.fixture.snapshot(2, gateway, version="1.3")
    prepared = previous.SERVICE.prepare(snapshot, gateway, admission_rule=previous.rule(mode))
    result = prepared["repair"]
    if directory := os.getenv("P4K06_EVIDENCE"):
        evidence = {"scope": "LOCAL_CONTROLLED_RECONSTRUCTION", "mode": mode, "original_claim": original_text,
                    "new_material_fragments": new_materials, "offered_correction": corrected_quote,
                    "outcome": result["outcome"], "selected_as_sha256": prepared["candidate_checksum"],
                    "original_as_sha256": result["original_candidate_checksum"],
                    "attempt_failures": result["repair_generation_operation"]["parse_failures"],
                    "generation_calls": len(gateway.generation_calls), "receipt": prepared["situation_supplements"],
                    "admission": prepared["admission_decision"]["actual"]}
        (Path(directory) / f"retention-{mode}-{name}.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
    return snapshot, prepared, gateway, receipt


@pytest.mark.parametrize("mode", ["standard", "advisory"])
@pytest.mark.parametrize("spelling,claim", [("plain", CLAIM.replace("ё", "е")), ("nfd", unicodedata.normalize("NFD", CLAIM))])
@pytest.mark.parametrize("restore", [False, True], ids=["missing", "restored"])
def test_orthography_retains_the_fact_but_only_its_literal_receipt_is_applied(mode, spelling, claim, restore):
    snapshot, prepared, gateway, receipt = repair(mode, CLAIM, CLAIM, {"M05": claim}, claim if restore else None,
                                                   f"{spelling}-{'restored' if restore else 'missing'}")
    result = prepared["repair"]
    assert len(gateway.generation_calls) == 3
    assert result["repair_generation_operation"]["parse_failures"][0]["reason"] == "REPAIR_REMOVED_PRESENT_FACT"
    if restore:
        assert result["outcome"] == "PASS"
        assert prepared["candidate_checksum"] != result["original_candidate_checksum"]
        rows = [row for row in prepared["situation_supplements"] if row["key"] == receipt["key"]]
        assert rows == [{**receipt, "quote": claim}]
        trace = previous.SERVICE.build_persistence_trace(snapshot, prepared)
        previous.functional_gate(trace, operation_id=snapshot["operation_id"],
                                 evidence_scope=snapshot["refs"]["profile_evidence_scope"])
    else:
        assert result["outcome"] == "INVALID_REPAIR_RESPONSE"
        assert prepared["candidate_checksum"] == result["original_candidate_checksum"]
        assert prepared["admitted_for_participant"] == (mode == "advisory")


@pytest.mark.parametrize("mode", ["standard", "advisory"])
def test_repair_can_remove_a_condition_with_a_duration_used_by_another_work_object(mode):
    _, prepared, gateway, receipt = repair(mode, BACKUP, "три часа", {"M04": UNRELATED}, None, "unrelated-duration")
    assert len(gateway.generation_calls) == 2
    assert prepared["repair"]["outcome"] == "PASS" and prepared["admitted_for_participant"]
    removed, = [row for row in prepared["situation_supplements"] if row["key"] == receipt["key"]]
    assert removed == {**receipt, "removed": True}


def test_repair_retains_a_short_receipt_when_its_claim_moves_to_another_material():
    _, prepared, gateway, _ = repair("standard", BACKUP, "три часа", {"M04": BACKUP}, None, "same-duration-moved")
    assert len(gateway.generation_calls) == 3
    assert prepared["repair"]["outcome"] == "INVALID_REPAIR_RESPONSE"
    assert not prepared["admitted_for_participant"]


def test_repair_rejects_a_stale_quote_even_when_spelling_is_equivalent():
    claim = CLAIM.replace("ё", "е")
    _, prepared, _, _ = repair("standard", CLAIM, CLAIM, {"M05": claim}, CLAIM, "stale-orthography")
    failures = prepared["repair"]["repair_generation_operation"]["parse_failures"]
    assert [row["reason"] for row in failures] == ["REPAIR_REMOVED_PRESENT_FACT", "MATERIAL_QUOTE_NOT_VERBATIM"]
    assert not prepared["admitted_for_participant"]
