import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from Api.cycle_execution_manifest import PROJECT_ROLE_PROMPT, ROOT
from Api.m5_passport_generation import BANK_PACKAGE
from Api.m5_package import digest
from scripts.build_m5_passport_bank import build_bank
from tests.passport_as_fixture import synthetic_as


def _raw_cases():
    return json.loads((BANK_PACKAGE / "case-package.json").read_bytes())["cases"]


@pytest.fixture
def passport_source(tmp_path):
    index = json.loads((BANK_PACKAGE / "passport-index.json").read_bytes())
    root = tmp_path / "input"
    (root / "sources").mkdir(parents=True)
    for row in index["cases"]:
        (root / row["path"]).write_bytes((BANK_PACKAGE / row["path"]).read_bytes())
    (root / "passport-index.json").write_text(json.dumps(index))
    return root


def test_bank_build_ignores_present_old_catalog_and_diagnoses_missing_passport_link(passport_source, tmp_path):
    bank, rules = tmp_path / "bank", tmp_path / "rules"
    initial = build_bank(passport_source, bank, rules)
    assert initial["case_count"] == 9 and initial["target_count"] == 55
    assert (bank / "case-package.json").read_bytes() == (BANK_PACKAGE / "case-package.json").read_bytes()
    (passport_source / "04_as").mkdir()
    (passport_source / "04_as/AS_SPEC_02_FUNCTIONAL_DONT_READ.json").write_text("old sentinel")
    assert build_bank(passport_source, bank, rules) == initial
    index_file = passport_source / "passport-index.json"
    index = json.loads(index_file.read_text())
    entry = index["cases"][1]
    path = passport_source / entry["path"]
    case = json.loads(path.read_bytes())
    case["Паспорт"]["22 IndicatorIDs"]["Проектные условия"].pop()
    path.write_text(json.dumps(case))
    entry["sha256"] = digest(path.read_bytes())
    index_file.write_text(json.dumps(index))
    with pytest.raises(ValueError, match=r"CASE\.SPEC\.02:v0\.6:22/Точный перечень→Проектные условия"):
        build_bank(passport_source, tmp_path / "invalid", tmp_path / "invalid-rules")


class CaptureGateway:
    def __init__(self, mode):
        self.mode = mode
        self.calls = []

    def chat_with_trace(self, messages, **kwargs):
        payload = json.loads(messages[-1]["content"])
        routing = kwargs["routing_key"]
        self.calls.append((routing, deepcopy(messages), payload))
        if ":generation:" in routing:
            result = synthetic_as(payload)
            if self.mode == "repair" and ":repair:" not in routing:
                result["IndicatorObservability"][0]["material_refs"] = ["unavailable"]
        else:
            checks = (payload.get("applicability_plan") or {}).get("required_checks") or payload["protected_checks"]
            result = {"candidate_checksum": payload["candidate_checksum"], "checks": [{
                "check_id": check["check_id"], "status": "PASS", "reason": "isolated fixture",
                "evidence_paths": [], "findings": [],
                "adversarial_review": {"candidate_conflicts": [], "resolution": "fixture"},
            } for check in checks]}
            if self.mode == "protocol" and ":challenger:" in routing:
                result["candidate_checksum"] = "wrong-candidate"
        return SimpleNamespace(content=json.dumps(result, ensure_ascii=False), sent={}, provider={"finish_reason": "stop"})
