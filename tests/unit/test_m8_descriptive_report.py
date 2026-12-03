from io import BytesIO
import json
from pathlib import Path

import pytest

from Api.llm import deepseek_gateway
from Api.m8_descriptive_report import build_input, generate, load_package, load_semantic_package
from test_m8_recommendations import fixture


class Gateway:
    enabled = True

    def __init__(self, output, semantic_response=json.dumps):
        self.output = output
        self.semantic_response = semantic_response
        self.calls = []

    def chat(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        value = json.loads(messages[1]["content"])
        if "candidate" in value:
            candidate = value["candidate"]
            return self.semantic_response({
                "claim_decisions": [
                    {"index": index, "decision": "supported", "reason_code": "SUPPORTED_FIXTURE"}
                    for index, _ in enumerate(candidate["claims"])
                ],
                "summary_decisions": [
                    {"index": index, "decision": "supported", "reason_code": "SUPPORTED_FIXTURE"}
                    for index, _ in enumerate(candidate["summary"])
                ],
            })
        return json.dumps(self.output, ensure_ascii=False)


def inputs():
    payload, resolved = fixture()
    results = {
        "id": "results-1",
        "revision_id": payload.pop("results_revision_id"),
        "revision_no": 1,
        "cycle_id": payload["cycle_id"],
        "results": {
            **payload,
            "personalized_profile_snapshot": {
                "content": {
                    "user_context": {
                        "regular_tasks": ["Согласование сроков"],
                        "email": "private@example.invalid",
                    }
                }
            },
            "limitations": ["Проверка гипотез не наблюдалась."],
            "partial_result": None,
        },
    }
    return results, resolved


def valid_output():
    return {
        "summary": ["Вывод основан на явно названной цели."],
        "claims": [
            {
                "kind": "explanation",
                "skill_ids": ["K1.1"],
                "basis_refs": ["ia-1"],
                "text": "Вывод основан на явно названной цели.",
                "limitations": ["Проверка гипотез не наблюдалась."],
                "context_refs": ["user_context.regular_tasks"],
            },
            {
                "kind": "quote",
                "skill_ids": ["K1.1"],
                "basis_refs": ["ia-1"],
                "text": "Хочет согласовать срок",
                "limitations": [],
                "context_refs": [],
            },
        ],
    }


def test_package_and_grounded_description_are_versioned_and_pii_free():
    results, resolved = inputs()
    gateway = Gateway(valid_output())
    report = generate(results, resolved, gateway=gateway)

    assert load_package()["manifest"]["version"] == "1.2.0"
    assert report["status"] == "ready"
    assert report["claims"][1]["text"] == "Хочет согласовать срок"
    assert "private@example.invalid" not in str(report)
    assert gateway.calls[0][1]["temperature"] == 0
    assert gateway.calls[0][1]["response_format"] == {"type": "json_object"}
    assert [call[1]["max_tokens"] for call in gateway.calls] == [12000, 8000]
    assert report["generation_execution"]["max_tokens"] == 12000
    assert report["generation_execution"]["version"] == "1.0.0"
    assert gateway.calls[1][1]["routing_key"] == "m8-description-validation:r1"
    sent_schemas = [json.loads(messages[0]['content'].rsplit('\nJSON Schema:\n', 1)[1])
                    for messages, _ in gateway.calls]
    package = load_package()
    assert sent_schemas[0] == package['schema']
    assert sent_schemas[0]['properties']['summary']['maxItems'] == 4
    validator = load_semantic_package()['schema']
    assert sent_schemas[1]['required'] == ['claim_decisions', 'summary_decisions']
    assert sent_schemas[1]['$defs'] == validator['$defs']
    for group, count in (('claim_decisions', 2), ('summary_decisions', 1)):
        rules = sent_schemas[1]['properties'][group]
        assert rules['minItems'] == rules['maxItems'] == count
        assert rules['items']['properties']['index']['maximum'] == count - 1
        assert 'maxItems' not in validator['properties'][group]
    assert report['semantic_validation_trace']['request_schema_checksum']
    assert 'status' not in sent_schemas[1]['properties']
    assert report['semantic_validation_trace']['request_contract'] == 'M8.SemanticGroundingDecision/2'
    assert report['semantic_validation_trace']['response_contract'] == 'M8.SemanticGroundingDecision/2'
    assert 'status' not in json.loads(report['semantic_validation_trace']['raw_response'])
    assert all(schema['additionalProperties'] is False for schema in sent_schemas)


def test_v1_package_keeps_frozen_single_pass_behavior():
    results, resolved = inputs()
    gateway = Gateway(valid_output())
    package = Path(__file__).resolve().parents[2] / "assessment_definitions/prompts/m8_descriptive_report/v1"

    report = generate(results, resolved, gateway=gateway, package_path=package)

    assert report["status"] == "ready"
    assert report["contract_version"] == "m8-descriptive-report/1.1.0"
    assert len(gateway.calls) == 1
    assert gateway.calls[0][1]["max_tokens"] == load_package(package)["manifest"]["execution"]["max_tokens"]


@pytest.mark.parametrize("finish_reason", ["length", "stop"])
def test_stock_gateway_rejects_truncation_or_validates_every_complete_item(monkeypatch, finish_reason):
    results, resolved = inputs()
    output = valid_output()
    outgoing = []
    semantic_reply = {
        group: [{"index": index, "decision": "supported", "reason_code": "SOURCE_CHECKED"}
                for index in range(len(output[field]))]
        for group, field in (("claim_decisions", "claims"), ("summary_decisions", "summary"))
    }

    def local_reply(request, *, timeout):
        assert request.full_url == "https://api.deepseek.com/chat/completions"
        outgoing.append(json.loads(request.data))
        raw, reason = (output, finish_reason) if len(outgoing) == 1 else (semantic_reply, "stop")
        return BytesIO(json.dumps({
            "choices": [{"message": {"content": json.dumps(raw, ensure_ascii=False)}, "finish_reason": reason}],
            "usage": {"completion_tokens": 12000 if reason == "length" else 200},
        }).encode())

    monkeypatch.delenv("AGENT4K_SYNTHETIC_ONLY", raising=False)
    monkeypatch.setattr(deepseek_gateway.request, "urlopen", local_reply)
    gateway = deepseek_gateway.DeepSeekGateway(api_keys=["offline-fixture"])
    report = generate(results, resolved, gateway=gateway)

    if finish_reason == "length":
        assert report["status"] == "failed"
        assert report["failure_stage"] == "generation" and report["failure_code"] == "LlmGatewayError"
        assert report["claims"] == report["summary"] == []
        assert [request["max_tokens"] for request in outgoing] == [12000]
        return

    assert report["status"] == "ready"
    assert report["claims"] == output["claims"] and report["summary"] == output["summary"]
    assert report["semantic_validation"] == {"status": "accepted", **semantic_reply}
    assert [request["max_tokens"] for request in outgoing] == [12000, 8000]
    assert json.loads(outgoing[1]["messages"][1]["content"])["candidate"] == output


def test_extra_semantic_index_still_fails_with_exact_count_in_request():
    results, resolved = inputs()
    output = valid_output()
    output["summary"] = []

    def with_extra(decision):
        decision["claim_decisions"].append({"index": 2, "decision": "supported", "reason_code": "EXTRA"})
        return json.dumps(decision)

    gateway = Gateway(output, semantic_response=with_extra)
    report = generate(results, resolved, gateway=gateway)

    assert report["failure_stage"] == "semantic_validation"
    assert report["failure_code"] == "M8_DESCRIPTION_SEMANTIC_COVERAGE_INVALID"
    request = json.loads(gateway.calls[1][0][0]["content"].rsplit("\nJSON Schema:\n", 1)[1])
    summary = request["properties"]["summary_decisions"]
    assert summary["maxItems"] == summary["minItems"] == 0 and summary["items"] is False
    assert len(json.loads(report["semantic_validation_trace"]["raw_response"])["claim_decisions"]) == 3


class RejectingSemanticGateway(Gateway):
    def __init__(self, output, reason_code="OPPOSITE_MEANING"):
        super().__init__(output)
        self.reason_code = reason_code

    def chat(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        value = json.loads(messages[1]["content"])
        if "candidate" not in value:
            return json.dumps(self.output, ensure_ascii=False)
        candidate = value["candidate"]
        return json.dumps({
            "status": "rejected",
            "claim_decisions": [
                {"index": index, "decision": "contradicted" if index == 0 else "supported",
                 "reason_code": self.reason_code if index == 0 else "SUPPORTED_QUOTE"}
                for index, _ in enumerate(candidate["claims"])
            ],
            "summary_decisions": [
                {"index": index, "decision": "contradicted", "reason_code": self.reason_code}
                for index, _ in enumerate(candidate["summary"])
            ],
        }, ensure_ascii=False)


@pytest.mark.parametrize("reason_code", [
    "OPPOSITE_MEANING",
    "UNSUPPORTED_GENERALIZATION",
    "UNSUPPORTED_CAUSALITY",
    "WRONG_CONTEXT",
    "INSUFFICIENT_EVIDENCE",
])
def test_semantically_invalid_description_is_rejected_and_not_exposed_as_ready(reason_code):
    results, resolved = inputs()
    opposite = valid_output()
    opposite["summary"] = ["Участник не обозначил цель коммуникации."]
    opposite["claims"][0]["text"] = "Участник не обозначил цель коммуникации."
    report = generate(results, resolved, gateway=RejectingSemanticGateway(opposite, reason_code))

    assert report["status"] == "failed"
    assert report["failure_reason"] == "DESCRIPTION_SEMANTIC_REJECTED"
    assert report["summary"] == [] and report["claims"] == []
    assert report["semantic_validation"]["claim_decisions"][0]["reason_code"] == reason_code


def test_input_uses_only_selected_frozen_context():
    results, resolved = inputs()
    model_input, allowed = build_input(results, resolved)

    assert model_input["context"] == [
        {"ref": "user_context.regular_tasks", "text": "Согласование сроков"}
    ]
    assert allowed["quotes"] == {"Хочет согласовать срок": {("ia-1", "K1.1")}}
    assert "email" not in str(model_input)


def test_no_interpretable_basis_uses_saved_limitation_without_provider_call():
    results, resolved = inputs()
    resolved["projections"] = []
    results["results"]["partial_result"] = {"limitation_reasons": [
        {"code": "observation_missing", "message": "Оснований для вывода пока нет."}]}
    gateway = Gateway({"summary": ["must not be used"], "claims": []})
    report = generate(results, resolved, gateway=gateway)
    assert report["status"] == "ready"
    assert report["summary"] == ["Оснований для вывода пока нет."] and report["claims"] == []
    assert gateway.calls == []


def test_no_basis_and_no_saved_explanation_is_not_publishable():
    results, resolved = inputs()
    resolved["projections"] = []
    results["results"]["partial_result"] = None
    report = generate(results, resolved, gateway=Gateway({"summary": [], "claims": []}))
    assert report["status"] == "failed"
    assert report["failure_reason"] == "DESCRIPTION_BASIS_MISSING"


def test_forbidden_advice_and_unverified_references_fail_closed():
    results, resolved = inputs()
    cases = []
    advice = valid_output()
    advice["claims"][0]["text"] = "Вам следует попробовать упражнение."
    cases.append(advice)
    foreign_basis = valid_output()
    foreign_basis["claims"][0]["basis_refs"] = ["foreign"]
    cases.append(foreign_basis)
    changed_quote = valid_output()
    changed_quote["claims"][1]["text"] = "Изменённая цитата"
    cases.append(changed_quote)
    foreign_context = valid_output()
    foreign_context["claims"][0]["context_refs"] = ["user_context.email"]
    cases.append(foreign_context)
    invented_limitation = valid_output()
    invented_limitation["claims"][0]["limitations"] = ["Выдуманное ограничение."]
    cases.append(invented_limitation)
    empty_basis = valid_output()
    empty_basis["claims"][0]["basis_refs"] = []
    cases.append(empty_basis)
    ungrounded_summary = valid_output()
    ungrounded_summary["summary"] = ["Новый вывод без проверенного утверждения."]
    cases.append(ungrounded_summary)

    for output in cases:
        report = generate(results, resolved, gateway=Gateway(output))
        assert report["status"] == "failed"
        assert report["claims"] == []
        assert report["failure_reason"] == "DESCRIPTION_GENERATION_FAILED"


def test_response_format_echo_and_excess_summary_still_fail_validation():
    results, resolved = inputs()
    output = valid_output()
    output['summary'] *= 5
    for candidate in ({**output, 'type':'json_object'}, output):
        gateway = Gateway(candidate)
        report = generate(results, resolved, gateway=gateway)
        assert report['status'] == 'failed' and report['claims'] == []
        assert len(gateway.calls) == 1


def test_limitations_restore_only_an_exact_stored_terminal_period():
    results, resolved = inputs()
    candidate = valid_output()
    original = candidate["claims"][0]["limitations"][0]
    candidate["claims"][0]["limitations"] = [original.removesuffix(".")]
    gateway = Gateway(candidate)

    report = generate(results, resolved, gateway=gateway)

    assert report["status"] == "ready"
    assert report["claims"][0]["limitations"] == [original]
    semantic = json.loads(gateway.calls[1][0][1]["content"])
    assert semantic["candidate"]["claims"][0]["limitations"] == [original]
    assert candidate["claims"][0]["limitations"] == [original.removesuffix(".")]

    candidate["claims"][0]["limitations"] = ["Проверка гипотез недостаточно наблюдалась"]
    assert generate(results, resolved, gateway=Gateway(candidate))["status"] == "failed"


@pytest.mark.parametrize(("decision","stated","expected"), [
    ("supported","rejected","accepted"),
    ("insufficient","accepted","rejected"),
    ("contradicted","accepted","rejected"),
])
def test_legacy_aggregate_does_not_override_item_decisions(decision, stated, expected):
    results, resolved = inputs()

    def legacy(reply):
        reply["claim_decisions"][0]["decision"] = decision
        return json.dumps({"status": stated, **reply})

    gateway = Gateway(valid_output(), semantic_response=legacy)
    report = generate(results, resolved, gateway=gateway)

    assert len(gateway.calls) == 2
    assert report["semantic_validation"]["status"] == expected
    trace = report["semantic_validation_trace"]
    assert trace["response_contract"] == "M8.SemanticGroundingDecision/1"
    assert json.loads(trace["raw_response"])["status"] == stated
    if expected == "accepted":
        assert report["status"] == "ready" and report["claims"] and report["summary"]
    else:
        assert report["status"] == "failed" and report["claims"] == [] and report["summary"] == []


@pytest.mark.parametrize(("malformed","failure_code"), [
    ("missing_index", "M8_DESCRIPTION_SEMANTIC_COVERAGE_INVALID"),
    ("duplicate_index", "M8_DESCRIPTION_SEMANTIC_COVERAGE_INVALID"),
    ("foreign_index", "M8_DESCRIPTION_SEMANTIC_COVERAGE_INVALID"),
    ("boolean_index", "M8_DESCRIPTION_SEMANTIC_COVERAGE_INVALID"),
    ("missing_group", "M8_DESCRIPTION_SEMANTIC_OUTPUT_INVALID"),
    ("duplicate_group", "M8_DESCRIPTION_SEMANTIC_OUTPUT_INVALID"),
    ("non_text_reason", "M8_DESCRIPTION_SEMANTIC_DECISION_INVALID"),
    ("unknown_decision", "M8_DESCRIPTION_SEMANTIC_DECISION_INVALID"),
])
def test_incomplete_or_malformed_validator_reply_is_technical_failure(malformed, failure_code):
    results, resolved = inputs()

    def invalid(reply):
        if malformed == "missing_index":
            reply["claim_decisions"].pop()
        elif malformed == "duplicate_index":
            reply["claim_decisions"][1]["index"] = 0
        elif malformed == "foreign_index":
            reply["claim_decisions"][1]["index"] = 2
        elif malformed == "boolean_index":
            reply["claim_decisions"][1]["index"] = True
        elif malformed == "missing_group":
            del reply["summary_decisions"]
        elif malformed == "duplicate_group":
            return json.dumps(reply)[:-1] + ', "summary_decisions": []}'
        elif malformed == "non_text_reason":
            reply["summary_decisions"][0]["reason_code"] = 1
        elif malformed == "unknown_decision":
            reply["summary_decisions"][0]["decision"] = "approved"
        return json.dumps(reply)

    gateway = Gateway(valid_output(), semantic_response=invalid)
    report = generate(results, resolved, gateway=gateway)

    assert len(gateway.calls) == 2
    assert report["status"] == "failed" and report["claims"] == report["summary"] == []
    assert report["failure_stage"] == "semantic_validation"
    assert report["failure_reason"] == "DESCRIPTION_SEMANTIC_VALIDATION_FAILED"
    assert report["failure_code"] == failure_code
    assert report["semantic_validation_trace"]["raw_response"]


def test_basis_and_quote_must_belong_to_the_claimed_skill():
    results, resolved = inputs()
    other = dict(resolved["projections"][0])
    other["revision_id"] = "ia-2"
    other["criterion"] = {**other["criterion"], "skill_id": "K1.2"}
    other["target"] = {**other["target"], "indicator_id": "K1.2.I1"}
    other["traces"] = [{"fragments": [{"id": "f-2", "quote": "Другая цитата"}]}]
    resolved["projections"].append(other)
    results["results"]["assessed_skill_profile"].append({
        **results["results"]["assessed_skill_profile"][0],
        "skill_id": "K1.2",
    })

    foreign_skill_basis = valid_output()
    foreign_skill_basis["claims"][0]["basis_refs"] = ["ia-2"]
    changed_owner = valid_output()
    changed_owner["claims"][1]["basis_refs"] = ["ia-2"]
    for output in (foreign_skill_basis, changed_owner):
        report = generate(results, resolved, gateway=Gateway(output))
        assert report["status"] == "failed"


def test_each_claimed_skill_requires_its_own_basis_and_quote_ownership():
    results, resolved = inputs()
    other = dict(resolved["projections"][0])
    other["revision_id"] = "ia-2"
    other["criterion"] = {**other["criterion"], "skill_id": "K1.2"}
    other["target"] = {**other["target"], "indicator_id": "K1.2.I1"}
    other["traces"] = [{"fragments": [{"id": "f-2", "quote": "Другая цитата"}]}]
    resolved["projections"].append(other)
    results["results"]["assessed_skill_profile"].append({
        **results["results"]["assessed_skill_profile"][0],
        "skill_id": "K1.2",
    })

    unsupported_skill = valid_output()
    unsupported_skill["claims"][0]["skill_ids"] = ["K1.1", "K1.2"]
    unsupported_quote = valid_output()
    unsupported_quote["claims"][1]["skill_ids"] = ["K1.1", "K1.2"]
    for output in (unsupported_skill, unsupported_quote):
        report = generate(results, resolved, gateway=Gateway(output))
        assert report["status"] == "failed"
        assert report["failure_reason"] == "DESCRIPTION_GENERATION_FAILED"
