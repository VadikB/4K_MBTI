import json
from copy import deepcopy

import pytest

from Api.m5_addressed_contract import validate_scenario_contract
from Api.m5_passport_generation import ADDRESSED_RUNTIME, BANK_PACKAGE
from Api.m5_runtime_rules import load_runtime_rule_package
from tests.passport_as_fixture import synthetic_as
from tests.unit.test_m5_passport_bank import CaptureGateway


@pytest.fixture
def spec03():
    cases = json.loads((BANK_PACKAGE / "case-package.json").read_bytes())["cases"]
    rules = load_runtime_rule_package(ADDRESSED_RUNTIME, cases, expected_case_package_version="0.6")
    case = cases[2]
    binding = rules["bindings"]["case_bindings"][case["case_id"]]
    return case, binding["scenario_contract"]




class ScenarioGateway(CaptureGateway):
    def __init__(self, candidates):
        super().__init__("pass")
        self.candidates = iter(candidates)

    def chat_with_trace(self, messages, **kwargs):
        reply = super().chat_with_trace(messages, **kwargs)
        if ":generation:" in kwargs["routing_key"]:
            reply.content = json.dumps(next(self.candidates), ensure_ascii=False)
        return reply








def test_missing_binding_or_condition_refuses_preparation(spec03):
    case, design = spec03
    for field in ("material_ids", "condition"):
        broken = deepcopy(design)
        broken["events"]["E01_UPDATE"].pop(field)
        with pytest.raises(ValueError, match=f"events/E01_UPDATE/{field}"):
            validate_scenario_contract(case, broken)
