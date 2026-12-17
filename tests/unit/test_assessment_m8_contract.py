"""Synthetic successor AS labels with the same registered Assessment M8 contract."""

import json
from copy import deepcopy

import pytest

from Api.assessment import results
from Api.m5_case_runtime import checksum
from Api.m8_descriptive_report import generate
from tests.assessment_report_fixture import ControlledReportGateway


class RecordingGateway(ControlledReportGateway):
    def __init__(self):
        self.generation_schema = None

    def chat(self, messages, **kwargs):
        request = json.loads(messages[1]["content"])
        if "candidate" not in request:
            self.generation_schema = json.loads(messages[0]["content"].rsplit("\nJSON Schema:\n", 1)[1])
        return super().chat(messages, **kwargs)


@pytest.mark.parametrize(("code", "program_version", "quote"), [
    ("specialist_pilot", "2.3", "Согласую критерий готовности и проверю данные с заказчиком."),
    ("student_pilot", "1.0", "Уточню у команды цель и зафиксирую общий результат."),
])
def test_report_wire_uses_frozen_c56_contract_for_both_as_labels(code, program_version, quote):
    revision = f"{code}-c56"
    assessment_id = f"{code}-assessment"
    frozen = results.freeze_report_dependencies()
    registered = {"id": revision, "revision_id": revision, "cycle_id": assessment_id,
                  "assessment_id": assessment_id, "results": {
                      "results_version": "assessment-results/1.0.0",
                      "assessed_skill_profile": [{"skill_id": "K1.1", "outcome": "partial_score",
                                                  "score": {"value": 1}}],
                      "limitations": [], "partial_result": None, "report_dependencies": frozen,
                  }}
    resolved = {"cycle_id": assessment_id, "results_revision_id": revision, "projections": [{
        "revision_id": "synthetic-m6-revision", "criterion": {"skill_id": "K1.1"},
        "target": {"indicator_id": "K1.I01", "outcome": "L1"},
        "traces": [{"fragments": [{"id": "synthetic-fragment", "quote": quote}]}],
    }]}
    description = results.ROOT / frozen["paths"]["description"]
    outcomes = []
    for label in ("2.7.1", "2.7.2"):
        candidate = deepcopy(registered)
        candidate["results"]["plan"] = {"program": {"code": code, "version": program_version},
                                         "as_prompt_package": {"id": "assessment-case", "version": label}}
        before = checksum(candidate)
        gateway = RecordingGateway()
        wire = results.report_wire_package(candidate, description)
        generated = generate(candidate, resolved, gateway=gateway, package_path=description, wire_package=wire)
        assert checksum(candidate) == before
        assert generated["wire"] == frozen["wire_contract"]
        assert (generated["wire"]["id"], generated["wire"]["version"]) == ("m8-descriptive-wire", "1.0.0")
        assert generated["contract_version"] == "m8-descriptive-report/1.2.0"
        assert generated["status"] == "ready"
        assert generated["semantic_validation"]["status"] == "accepted"
        assert generated["claims"][0]["text"] == quote
        assert "summary_claim_indexes" in gateway.generation_schema["properties"]
        outcomes.append((generated["input_checksum"], checksum(gateway.generation_schema)))
    assert outcomes[0] == outcomes[1]


def test_registered_results_without_separate_wire_pin_keep_the_current_report_contract():
    dependencies = results.freeze_report_dependencies()
    wire_ref = dependencies.pop("wire_contract")
    wire_path = dependencies["paths"].pop("wire")
    dependencies["sha256"] = {name: digest for name, digest in dependencies["sha256"].items()
                              if not name.startswith(wire_path)}
    candidate = {"results": {"results_version": "assessment-results/1.0.0", "report_dependencies": dependencies}}
    description = results.ROOT / dependencies["paths"]["description"]
    before = checksum(candidate)
    assert results.report_wire_package(candidate, description)[1] == wire_ref
    assert checksum(candidate) == before


def test_report_wire_ref_must_match_the_frozen_artifacts():
    dependencies = results.freeze_report_dependencies()
    dependencies["wire_contract"]["checksum"] = "0" * 64
    candidate = {"results": {"results_version": "assessment-results/1.0.0", "report_dependencies": dependencies}}
    description = results.ROOT / dependencies["paths"]["description"]
    with pytest.raises(ValueError, match="ASSESSMENT_REPORT_DEPENDENCY_CHANGED"):
        results.report_wire_package(candidate, description)
