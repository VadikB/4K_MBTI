import json

import pytest

from Api.llm.contracts import LlmResponse
from Api.m5_rule_engine import (ControlledSemanticAdapter, DeepSeekCharacterAdapter,
                                DeepSeekSemanticAdapter, RuleOutcome,
                                build_m5_ai_operations_snapshot, evaluate_rule)
from Api.llm.provider_contract import operation_parameters

pytestmark = pytest.mark.unit


def decide(rule, outcomes):
    return evaluate_rule(rule, state={"status": "active"}, data={}, text="Любой смысловой текст",
                         turn_id="turn-1", semantic_adapter=ControlledSemanticAdapter(outcomes))


def test_semantic_decision_does_not_depend_on_keyword_presence():
    rule = {"rule_id": "r1", "type": "semantic_decision", "decision_code": "REQUEST", "condition": "asked for data"}
    assert decide(rule, {"r1": "TRUE"}).outcome == RuleOutcome.TRUE
    assert decide(rule, {"r1": "FALSE"}).outcome == RuleOutcome.FALSE


@pytest.mark.parametrize("value", ["UNKNOWN", "ERROR"])
def test_not_does_not_turn_unknown_or_error_into_permission(value):
    rule = {"type": "not", "rules": [{"rule_id": "r1", "type": "semantic_decision"}]}
    assert decide(rule, {"r1": value}).outcome.value == value


def test_all_any_propagate_uncertainty_safely():
    yes = {"rule_id": "yes", "type": "semantic_decision"}
    unknown = {"rule_id": "unknown", "type": "semantic_decision"}
    adapter = {"yes": "TRUE", "unknown": "UNKNOWN"}
    assert decide({"type": "all", "rules": [yes, unknown]}, adapter).outcome == RuleOutcome.UNKNOWN
    assert decide({"type": "any", "rules": [yes, unknown]}, adapter).outcome == RuleOutcome.TRUE


def test_unknown_operator_is_rejected():
    with pytest.raises(ValueError, match="RULE_OPERATOR_UNSUPPORTED"):
        decide({"type": "python", "code": "open('/tmp/x')"}, {})


def test_real_adapter_keeps_versioned_prompt_ref_when_gateway_is_unavailable():
    gateway = type("Gateway", (), {"enabled": False, "model": "test-model"})()
    decision = DeepSeekSemanticAdapter(gateway).decide(
        rule={"rule_id": "r", "condition": {}, "allowed_codes": ["MATCH", "NO_MATCH", "UNKNOWN"]},
        text="text", turn_id="turn", context={})
    assert decision.outcome == RuleOutcome.UNKNOWN
    assert decision.prompt_ref["id"] == "m5_semantic_decision"


def test_character_adapter_keeps_versioned_prompt_ref_when_gateway_is_unavailable():
    gateway = type("Gateway", (), {"enabled": False, "model": "test-model"})()
    reply = DeepSeekCharacterAdapter(gateway).respond(
        material={"material_id": "m", "reaction_rule": "constraint"},
        character={"character_id": "c", "public_position": "position"},
        text="turn", turn_id="turn", context={})
    assert reply.status == "UNKNOWN"
    assert reply.prompt_ref["id"] == "m5_character_response"


def test_semantic_adapter_sends_frozen_model_endpoint_parameters_and_keeps_provider_trace():
    operation = build_m5_ai_operations_snapshot()["semantic_decision"]

    class Gateway:
        enabled = True
        model = operation["model"]
        base_url = operation["endpoint"].removesuffix("/chat/completions")

        def chat_with_trace(self, messages, **kwargs):
            assert kwargs["temperature"] == operation["parameters"]["temperature"]
            assert kwargs["max_tokens"] == operation["parameters"]["max_tokens"]
            return LlmResponse(
                '{"code":"MATCH","basis":"ok"}',
                {"request_id": "provider-1", "model": operation["model"], "revision": None},
                {"provider": "deepseek", "endpoint": operation["endpoint"], "model": operation["model"],
                 "parameters": operation_parameters(operation), "messages": messages},
            )

    result = DeepSeekSemanticAdapter(Gateway(), operation=operation).decide(
        rule={"rule_id": "r", "condition": {}, "allowed_codes": ["MATCH", "NO_MATCH", "UNKNOWN"]},
        text="text", turn_id="turn", context={},
    )
    assert result.outcome == RuleOutcome.TRUE
    assert result.ai_trace["sent"]["model"] == operation["model"]
    assert result.ai_trace["provider"]["request_id"] == "provider-1"
    assert result.ai_trace["provider"]["revision"] is None


def test_semantic_adapter_records_provider_resolved_model_alias():
    operation = build_m5_ai_operations_snapshot()["semantic_decision"]

    class Gateway:
        enabled = True
        model = operation["model"]
        base_url = operation["endpoint"].removesuffix("/chat/completions")

        def chat_with_trace(self, messages, **kwargs):
            return LlmResponse(
                '{"code":"MATCH","basis":"ok"}', {"model": "unexpected-model"},
                {"provider": operation["provider"], "endpoint": operation["endpoint"],
                 "model": operation["model"], "parameters": operation_parameters(operation), "messages": messages},
            )

    result = DeepSeekSemanticAdapter(Gateway(), operation=operation).decide(
        rule={"rule_id": "r", "condition": {}, "allowed_codes": ["MATCH", "NO_MATCH", "UNKNOWN"]},
        text="text", turn_id="turn", context={},
    )
    assert result.outcome == RuleOutcome.TRUE
    assert result.code == "MATCH"
    assert result.ai_trace["provider_model_status"] == "provider_resolved_alias"
    assert result.ai_trace["provider"]["model"] == "unexpected-model"


def test_semantic_adapter_rejects_sent_model_different_from_snapshot():
    operation = build_m5_ai_operations_snapshot()["semantic_decision"]

    class Gateway:
        enabled = True
        model = operation["model"]
        base_url = operation["endpoint"].removesuffix("/chat/completions")

        def chat_with_trace(self, messages, **kwargs):
            return LlmResponse(
                '{"code":"MATCH","basis":"ok"}', {"model": "unexpected-model"},
                {"provider": operation["provider"], "endpoint": operation["endpoint"],
                 "model": "unexpected-model", "parameters": operation_parameters(operation), "messages": messages},
            )

    result = DeepSeekSemanticAdapter(Gateway(), operation=operation).decide(
        rule={"rule_id": "r", "condition": {}, "allowed_codes": ["MATCH", "NO_MATCH", "UNKNOWN"]},
        text="text", turn_id="turn", context={},
    )
    assert result.outcome == RuleOutcome.ERROR
    assert result.code == "M5_AI_SENT_CONFIG_MISMATCH"


@pytest.mark.parametrize("details,expected", [
    ('{"recipient_ids":["COLLEAGUE_3"],"text":"Новая граница"}', RuleOutcome.TRUE),
    ("null", RuleOutcome.ERROR),
    ('{"recipient_ids":["COLLEAGUE_3"]}', RuleOutcome.ERROR),
    ('{"recipient_ids":[],"text":"Новая граница"}', RuleOutcome.ERROR),
    ('{"recipient_ids":["COLLEAGUE_3","COLLEAGUE_3"],"text":"Новая граница"}', RuleOutcome.ERROR),
    ('{"recipient_ids":["COLLEAGUE_3"],"text":" "}', RuleOutcome.ERROR),
])
def test_semantic_adapter_requires_structured_transfer_details(details, expected):
    operation = build_m5_ai_operations_snapshot()["semantic_decision"]

    class Gateway:
        enabled = True
        model = operation["model"]
        base_url = operation["endpoint"].removesuffix("/chat/completions")

        def chat_with_trace(self, messages, **kwargs):
            assert "Верни только JSON по response_contract." in messages[0]["content"]
            assert "Верни только JSON с" not in messages[0]["content"]
            contract = json.loads(messages[1]["content"])["response_contract"]
            assert contract["details_by_code"]["DELEGATE"]["required"] == ["recipient_ids", "text"]
            assert set(contract["detail_field_types"]) == {"recipient_ids", "text"}
            return LlmResponse(
                '{"code":"DELEGATE","basis":"confirmed","details":' + details + '}',
                {"model": operation["model"]},
                {"provider": operation["provider"], "endpoint": operation["endpoint"],
                 "model": operation["model"], "parameters": operation_parameters(operation), "messages": messages},
            )

    decision = DeepSeekSemanticAdapter(Gateway(), operation=operation).decide(
        rule={"rule_id": "E02_TRANSFER", "allowed_codes": ["DIRECT", "DELEGATE", "UNKNOWN"],
              "true_codes": ["DIRECT", "DELEGATE"],
              "details_by_code": {code: {"required": ["recipient_ids", "text"]} for code in ("DIRECT", "DELEGATE")}},
        text="Передайте Рите новое условие.", turn_id="turn", context={},
    )
    assert decision.outcome == expected
    if expected == RuleOutcome.TRUE:
        assert decision.details == {"recipient_ids": ["COLLEAGUE_3"], "text": "Новая граница"}
    else:
        assert decision.code == "SEMANTIC_OUTPUT_INVALID"


SCENARIO_CONTROL = {
    "rule_id": "SCENARIO_CONTROL",
    "allowed_codes": ["CONTINUE", "FINAL", "STOP", "UNKNOWN"],
    "true_codes": ["CONTINUE"],
    "details_by_code": {},
}


class _SemanticGateway:
    enabled = True

    def __init__(self, response):
        self.response = response
        self.requests = []

    def chat(self, messages, **kwargs):
        self.requests.append(json.loads(messages[-1]["content"]))
        return self.response


@pytest.mark.parametrize("code,outcome", [
    ("CONTINUE", RuleOutcome.TRUE), ("FINAL", RuleOutcome.FALSE),
    ("STOP", RuleOutcome.FALSE), ("UNKNOWN", RuleOutcome.UNKNOWN),
])
def test_scenario_control_json_marker_has_no_decision_meaning(code, outcome):
    canonical = {"code": code, "basis": "синтетическая проверка"}
    for response in (canonical, {"type": "json_object", **canonical}):
        raw = json.dumps(response, ensure_ascii=False)
        gateway = _SemanticGateway(raw)
        decision = DeepSeekSemanticAdapter(gateway).decide(
            rule=SCENARIO_CONTROL, text="Продолжим?", turn_id="turn", context={},
        )
        assert (decision.code, decision.basis, decision.outcome, decision.details) == (
            code, canonical["basis"], outcome, None,
        )
        assert decision.turn_ids == ("turn",)
        assert decision.ai_trace["response"]["content"] == raw
        request, = gateway.requests
        contract = request["response_contract"]
        assert set(contract["required"]) == {"code", "basis"}
        assert contract["optional"]["type"] == {"const": "json_object"}
        assert "Поле type опусти" in contract["instruction"]


@pytest.mark.parametrize("raw", [
    '{"code":"GO","basis":"ok","type":"json_object"}',
    '{"code":"CONTINUE","basis":"ok","type":"FINAL"}',
    '{"code":"CONTINUE","basis":"ok","type":{"type":"json_object"}}',
    '{"code":"CONTINUE","basis":"ok","type":"STOP","type":"json_object"}',
    '{"code":"CONTINUE","basis":"ok","type":"json_object","recipient_ids":["C3"]}',
    '{"code":"CONTINUE","basis":"ok","type":"json_object","details":{"material_id":"M04"}}',
])
def test_scenario_control_keeps_invalid_responses_rejected(raw):
    gateway = _SemanticGateway(raw)
    result = DeepSeekSemanticAdapter(gateway).decide(
        rule=SCENARIO_CONTROL, text="Продолжим?", turn_id="turn", context={},
    )
    assert (result.outcome, result.code) == (RuleOutcome.ERROR, "SEMANTIC_OUTPUT_INVALID")
    assert result.ai_trace["response"]["content"] == raw
    assert len(gateway.requests) == 1


@pytest.mark.parametrize("rule_id,code,details", [
    ("SCENARIO_AUDIENCE", "MATCH", {"fragments": [{"text": "Коллега 1", "recipient_ids": ["C1"]}]}),
    ("E03_REPLY", "MATCH", {"speaker_ids": ["C1"], "fact_ids": ["F01"]}),
    ("E02_TRANSFER", "DIRECT", {"recipient_ids": ["C2"], "text": "Уточнение из M04"}),
    ("E02_FORWARD", "MATCH", {"recipient_ids": ["C3"], "text": "Уточнение из M04"}),
    ("E01_UPDATE", "MATCH", {"speaker_ids": ["C1"]}),
])
def test_structured_scenario_rules_keep_their_details_with_a_format_marker(rule_id, code, details):
    rule = {"rule_id": rule_id, "allowed_codes": [code, "NO_MATCH", "UNKNOWN"], "true_codes": [code],
            "details_by_code": {code: {"required": list(details)}}}
    canonical = {"code": code, "basis": "проверенный фрагмент", "details": details}
    for response in (canonical, {"type": "json_object", **canonical}):
        raw = json.dumps(response, ensure_ascii=False)
        gateway = _SemanticGateway(raw)
        result = DeepSeekSemanticAdapter(gateway).decide(rule=rule, text="Коллега 1, продолжим?", turn_id="turn", context={})
        assert (result.outcome, result.code, result.basis, result.details) == (
            RuleOutcome.TRUE, code, canonical["basis"], details,
        )
        assert result.ai_trace["response"]["content"] == raw
        request, = gateway.requests
        contract = request["response_contract"]
        assert contract["optional"]["type"] == {"const": "json_object"}
        assert contract["details_by_code"] == rule["details_by_code"]


def test_structured_rule_rejects_the_marker_when_text_format_is_requested():
    operation = {**build_m5_ai_operations_snapshot()["semantic_decision"], "response_format": "text"}
    gateway = _SemanticGateway('{"code":"CONTINUE","basis":"ok","type":"json_object"}')
    result = DeepSeekSemanticAdapter(gateway, operation=operation).decide(
        rule=SCENARIO_CONTROL, text="Продолжим?", turn_id="turn", context={},
    )
    assert (result.outcome, result.code) == (RuleOutcome.ERROR, "SEMANTIC_OUTPUT_INVALID")
    request, = gateway.requests
    assert "type" not in request["response_contract"].get("optional", {})


@pytest.mark.parametrize("text, expected", [
    ("  Не согласен.\nВторой сотрудник с 10:20.  ", "Не согласен.\nВторой сотрудник с 10:20."),
    ("Да. 👩‍💻", "Да. 👩‍💻"),
    ("Да.\x00", None),
    ("Нет.\ud800", None),
    ("\u200b\ufeff", None),
], ids=["multiline", "emoji", "embedded-nul", "embedded-surrogate", "format-only"])
def test_character_reply_requires_visible_storable_text(text, expected):
    class Gateway:
        enabled = True

        def chat(self, messages, **kwargs):
            return json.dumps({"response": text})

    reply = DeepSeekCharacterAdapter(Gateway()).respond(
        material={"material_id": "m", "reaction_rule": "constraint"},
        character={"character_id": "C2"}, text="Вопрос", turn_id="turn", context={})
    assert reply.status == ("ERROR" if expected is None else "COMPLETED")
    assert reply.content == expected
    assert reply.ai_trace is not None
