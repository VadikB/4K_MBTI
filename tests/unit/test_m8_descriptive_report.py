from io import BytesIO
import json
from pathlib import Path

import pytest

from Api.llm import deepseek_gateway
from Api.llm.contracts import LlmGatewayError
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


def test_v2_uses_versioned_prompts_and_same_validated_candidate():
    results, resolved = inputs()
    output = valid_output()
    gateway = Gateway(output)
    package = load_package()
    validator = load_semantic_package()
    report = generate(results, resolved, gateway=gateway)

    assert report["status"] == "ready"
    generation, validation = [messages for messages, _ in gateway.calls]
    for messages, prompt in ((generation, package["prompt"]), (validation, validator["prompt"])):
        assert [message["role"] for message in messages] == ["system", "user"]
        assert messages[0]["content"].startswith(prompt.rstrip() + "\n")
    assert json.loads(generation[1]["content"]) == report["input"]
    assert json.loads(validation[1]["content"]) == {
        "contract_version": report["contract_version"], "evidence": report["input"], "candidate": output,
    }

@pytest.mark.parametrize("extra_index", [False, True])
def test_v2_semantic_request_lists_exact_indices_and_rejects_extra_index(extra_index):
    class IndexedGateway(Gateway):
        def chat(self, messages, **kwargs):
            raw = super().chat(messages, **kwargs)
            if not extra_index or "candidate" not in json.loads(messages[1]["content"]):
                return raw
            semantic = json.loads(raw)
            semantic["claim_decisions"].append({"index": 29, "decision": "supported",
                                                "reason_code": "SUPPORTED_FIXTURE"})
            return json.dumps(semantic)

    results, resolved = inputs()
    output = valid_output()
    output["claims"] = [output["claims"][0]] * 29
    output["summary"] = output["summary"] * 4
    gateway = IndexedGateway(output)
    report = generate(results, resolved, gateway=gateway)

    assert len(gateway.calls) == (3 if extra_index else 2)
    validator, _ = gateway.calls[1]
    schema = json.loads(validator[0]["content"].rsplit("\nJSON Schema:\n", 1)[1])
    for group, count in (("claim_decisions", 29), ("summary_decisions", 4)):
        rules = schema["properties"][group]
        assert rules["minItems"] == rules["maxItems"] == count
        assert rules["items"]["properties"]["index"]["maximum"] == count - 1
    if extra_index:
        assert report["status"] == "failed"
        assert report["failure_reason"] == "DESCRIPTION_SEMANTIC_VALIDATION_FAILED"
        assert report["summary"] == report["claims"] == []
        assert gateway.calls[-1][1]["routing_key"] == "m8-description-validation:r1:technical-correction"
    else:
        assert report["status"] == "ready"
        assert report["summary"] == output["summary"]
        assert report["claims"] == output["claims"]


def test_v1_package_keeps_frozen_single_pass_behavior():
    results, resolved = inputs()
    gateway = Gateway(valid_output())
    package = Path(__file__).resolve().parents[2] / "assessment_definitions/prompts/m8_descriptive_report/v1"

    report = generate(results, resolved, gateway=gateway, package_path=package)

    assert report["status"] == "ready"
    assert report["contract_version"] == "m8-descriptive-report/1.1.0"
    assert len(gateway.calls) == 1
    assert gateway.calls[0][0][0]["content"] == (package / "prompt.md").read_text(encoding="utf-8")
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
        raw, reason = (output, finish_reason) if finish_reason == "length" or len(outgoing) == 1 else (semantic_reply, "stop")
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
        assert report["failure_stage"] == "generation" and report["failure_code"] == "M8_DESCRIPTION_PROVIDER_LENGTH"
        assert report["claims"] == report["summary"] == []
        assert [request["max_tokens"] for request in outgoing] == [12000, 12000]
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



@pytest.mark.parametrize("generator_failure", ["limitations", "summary", "output"])
def test_technical_attempts_reuse_frozen_input_and_same_validated_candidate(generator_failure):
    class TechnicalErrorsGateway(Gateway):
        def chat(self, messages, **kwargs):
            answer = json.loads(super().chat(messages, **kwargs))
            if kwargs["routing_key"] == "m8-description:r1":
                if generator_failure == "limitations":
                    answer["claims"][0]["limitations"] = ["Собственная переформулировка ограничения."]
                elif generator_failure == "summary":
                    answer["summary"] = ["Новый вывод, которого нет в утверждениях."]
                else:
                    answer["observations"] = answer.pop("claims")
            elif kwargs["routing_key"] == "m8-description-validation:r1":
                answer["claim_decisions"].append({"index": len(answer["claim_decisions"]), "decision": "supported",
                                                  "reason_code": "SUPPORTED_FIXTURE"})
            return json.dumps(answer, ensure_ascii=False)

    results, resolved = inputs()
    output = valid_output()
    gateway = TechnicalErrorsGateway(output)
    report = generate(results, resolved, gateway=gateway)

    assert report["status"] == "ready"
    assert report["claims"] == output["claims"]
    assert [options["routing_key"] for _, options in gateway.calls] == [
        "m8-description:r1", "m8-description:r1:technical-correction",
        "m8-description-validation:r1", "m8-description-validation:r1:technical-correction",
    ]
    generation, generation_retry, validation, validation_retry = [messages for messages, _ in gateway.calls]
    assert generation[1] == generation_retry[1]
    assert validation[1] == validation_retry[1]
    assert json.loads(validation[1]["content"])["candidate"] == output
    assert "Каждый элемент summary скопируй дословно из text" in generation[0]["content"]
    assert "Техническое уточнение формата ответа" in generation_retry[0]["content"]
    assert "Техническое уточнение формата ответа" in validation_retry[0]["content"]
    assert "Собственная переформулировка ограничения." not in str(gateway.calls)
    assert "Новый вывод, которого нет в утверждениях." not in str(gateway.calls)


@pytest.mark.parametrize("version, attempts, expected_calls", [("1.1.0", 2, 1), ("1.2.0", 1, 1), ("1.2.0", 2, 2)])
def test_technical_generation_failure_is_bounded_by_package(version, attempts, expected_calls, monkeypatch):
    results, resolved = inputs()
    if version == "1.1.0":
        package_path = Path(__file__).resolve().parents[2] / "assessment_definitions/prompts/m8_descriptive_report/v1"
        package = load_package(package_path)
    else:
        package = load_package()
    package["manifest"]["execution"]["max_attempts"] = attempts
    monkeypatch.setattr("Api.m8_descriptive_report.load_package", lambda _: package)
    output = valid_output()
    output["claims"][0]["limitations"] = ["Собственная переформулировка ограничения."]
    gateway = Gateway(output)

    report = generate(results, resolved, gateway=gateway)

    assert len(gateway.calls) == expected_calls
    assert report["status"] == "failed"
    assert report["summary"] == report["claims"] == []


def test_failure_telemetry_uses_validation_code_and_omits_provider_text(caplog):
    results, resolved = inputs()
    invalid = valid_output()
    invalid["summary"] = ["Необоснованная формулировка из ответа."]
    report = generate(results, resolved, gateway=Gateway(invalid))
    assert report["status"] == "failed"
    assert "M8 descriptive report failed code=M8_DESCRIPTION_SUMMARY_INVALID" in caplog.messages
    assert "Необоснованная формулировка из ответа." not in caplog.text

    class ProviderErrorGateway(Gateway):
        def chat(self, messages, **kwargs):
            raise ValueError("Произвольный текст исключения провайдера.")

    caplog.clear()
    report = generate(results, resolved, gateway=ProviderErrorGateway(valid_output()))
    assert report["status"] == "failed"
    assert "M8 descriptive report failed code=ValueError" in caplog.messages
    assert "Произвольный текст исключения провайдера." not in caplog.text


@pytest.mark.parametrize("provider, retry_code", [
    ({"finish_reason": "length", "transport_attempts": [{"outcome": "truncated"}]}, "M8_DESCRIPTION_PROVIDER_LENGTH"),
    ({"transport_attempts": [{"outcome": "timeout"}, {"outcome": "empty_response"}]},
     "M8_DESCRIPTION_PROVIDER_EMPTY_RESPONSE"),
    ({"transport_attempts": [{"outcome": "empty_response"}, {"outcome": "timeout"}]}, None),
    ({"transport_attempts": [{"outcome": "truncated"}]}, None),
])
def test_only_typed_provider_output_failure_retries_with_same_input(provider, retry_code, caplog):
    class ProviderShapeGateway(Gateway):
        def chat(self, messages, **kwargs):
            if kwargs["routing_key"] == "m8-description:r1":
                self.calls.append((messages, kwargs))
                raise LlmGatewayError("Не передавать сообщение провайдера.", sent={"messages": messages},
                                      provider=provider)
            return super().chat(messages, **kwargs)

    caplog.set_level("INFO", logger="Api.m8_descriptive_report")
    results, resolved = inputs()
    output = valid_output()
    gateway = ProviderShapeGateway(output)
    report = generate(results, resolved, gateway=gateway)

    assert "Не передавать сообщение провайдера." not in caplog.text
    if retry_code is None:
        assert report["status"] == "failed"
        assert len(gateway.calls) == 1
        assert "M8 descriptive report failed code=LlmGatewayError" in caplog.messages
    else:
        assert report["status"] == "ready"
        assert [options["routing_key"] for _, options in gateway.calls] == [
            "m8-description:r1", "m8-description:r1:technical-correction", "m8-description-validation:r1",
        ]
        first, second, _ = [messages for messages, _ in gateway.calls]
        assert first[1] == second[1]
        assert "от одного до четырёх проверяемых утверждений" in first[0]["content"]
        assert "confirmed_features" in first[0]["content"]
        assert f"M8 descriptive response technical correction code={retry_code}" in caplog.messages


@pytest.mark.parametrize("first_is_transport", [False, True])
def test_transport_and_format_errors_share_one_correction(first_is_transport, caplog):
    class MixedErrorGateway(Gateway):
        def chat(self, messages, **kwargs):
            raw = super().chat(messages, **kwargs)
            initial = not kwargs["routing_key"].endswith(":technical-correction")
            if initial == first_is_transport:
                raise LlmGatewayError("Длина ответа достигла предела.", sent={},
                                      provider={"finish_reason": "length"})
            invalid = json.loads(raw)
            invalid["summary"] = ["Выдуманная формулировка."]
            return json.dumps(invalid)

    results, resolved = inputs()
    gateway = MixedErrorGateway(valid_output())
    report = generate(results, resolved, gateway=gateway)

    assert report["status"] == "failed"
    assert [options["routing_key"] for _, options in gateway.calls] == [
        "m8-description:r1", "m8-description:r1:technical-correction",
    ]
    terminal = "M8_DESCRIPTION_SUMMARY_INVALID" if first_is_transport else "M8_DESCRIPTION_PROVIDER_LENGTH"
    assert f"M8 descriptive report failed code={terminal}" in caplog.messages
    assert "Выдуманная формулировка." not in caplog.text
    assert "Длина ответа достигла предела." not in caplog.text


def test_contentless_response_logs_machine_reason(caplog):
    results, resolved = inputs()
    report = generate(results, resolved, gateway=Gateway({"summary": [], "claims": []}))

    assert report["summary"] == report["claims"] == []
    assert "M8 descriptive report has no publishable content code=M8_DESCRIPTION_OUTPUT_EMPTY" in caplog.messages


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
def test_semantically_invalid_description_is_rejected_and_not_exposed_as_ready(reason_code, caplog):
    results, resolved = inputs()
    opposite = valid_output()
    opposite["summary"] = ["Участник не обозначил цель коммуникации."]
    opposite["claims"][0]["text"] = "Участник не обозначил цель коммуникации."
    gateway = RejectingSemanticGateway(opposite, reason_code)
    report = generate(results, resolved, gateway=gateway)

    assert report["status"] == "failed"
    assert report["failure_reason"] == "DESCRIPTION_SEMANTIC_REJECTED"
    assert report["summary"] == [] and report["claims"] == []
    assert report["semantic_validation"]["claim_decisions"][0]["reason_code"] == reason_code
    assert [options["routing_key"] for _, options in gateway.calls] == [
        "m8-description:r1", "m8-description-validation:r1",
    ]
    assert "M8 descriptive report semantic status=rejected rejected_claims=1 rejected_summaries=1" in caplog.messages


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
        assert len(gateway.calls) == 2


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


@pytest.mark.parametrize("claim_count", [2, 77])
@pytest.mark.parametrize(("decision","stated","expected"), [
    ("supported","rejected","accepted"),
    ("insufficient","accepted","rejected"),
    ("contradicted","accepted","rejected"),
])
def test_legacy_aggregate_does_not_override_item_decisions(decision, stated, expected, claim_count):
    results, resolved = inputs()

    def legacy(reply):
        reply["claim_decisions"][0]["decision"] = decision
        return json.dumps({"status": stated, **reply})

    output = valid_output()
    if claim_count > len(output["claims"]):
        output["claims"] = [output["claims"][0]] * claim_count
        output["summary"] *= 4
    gateway = Gateway(output, semantic_response=legacy)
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

    coverage_retry = failure_code == "M8_DESCRIPTION_SEMANTIC_COVERAGE_INVALID"
    assert len(gateway.calls) == (3 if coverage_retry else 2)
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


@pytest.mark.parametrize("size", [999, 1000, 1001, 4000])
def test_report_request_keeps_per_value_limit_after_trimming(size):
    results, resolved = inputs()
    user = results["results"]["personalized_profile_snapshot"]["content"]["user_context"]
    answer = "а" * (size - 1) + "Я"
    user["decision_situations"] = "  " + answer + " "
    user["one_reply_mandate"] = {"schema_version": 1, "revision": "PRIVATE_MANDATE"}
    gateway = Gateway(valid_output())
    original = user.copy()

    first = generate(results, resolved, gateway=gateway)
    repeated = generate(results, resolved, gateway=gateway)
    assert first["status"] == repeated["status"] == "ready"
    assert gateway.calls[:2] == gateway.calls[2:]
    assert user == original
    for messages, _ in gateway.calls[:2]:
        body = json.loads(messages[1]["content"])
        context = body.get("evidence", body)["context"]
        decisions, = [item["text"] for item in context if item["ref"] == "user_context.decision_situations"]
        assert decisions == answer[:1000]
        assert decisions.endswith("Я") == (size <= 1000)
        assert "PRIVATE_MANDATE" not in messages[1]["content"]


@pytest.mark.parametrize("size", [999, 1000, 1001, 3999, 4000])
@pytest.mark.parametrize("legacy_shape", [False, True])
def test_frozen_w02_projection_sends_same_normalized_context_in_both_requests(size, legacy_shape):
    from Api import m8_descriptive_report as description
    from Api.m8_report_access import public_projection
    from tests.assessment_report_fixture import ControlledReportGateway

    markers = ["Оговорка задач", "Окончательное решение принимает руководитель", "Оговорка ограничений"]
    boundary = '\nЯ"\\\x01😀'
    values = [" " + "я" * (size - len(marker) - len(boundary) - 3) + boundary + marker + " " for marker in markers]
    assert all(len(value.encode('utf-16-le')) // 2 == size for value in values)
    results, resolved = inputs()
    snapshot = results["results"]["personalized_profile_snapshot"]
    legacy = {"confirmed_cases": ["PRIVATE_PASSPORT"], "facts": {}, "revision": "PRIVATE_REVISION"}
    snapshot["content"].update({
        "user_context": {
            "regular_tasks": values[0],
            "decision_situations": legacy if legacy_shape else values[1],
            "constraints_and_interactions": values[2],
            "one_reply_mandate": None if legacy_shape else {**legacy, "schema_version": 1},
            "acquaintance_answers": {"schema_variant": "corporate", "items": [
                {"key": "other", "raw_answer": "PRIVATE_OTHER"},
                {"key": "decision_situations", "raw_answer": values[1] if legacy_shape else "PRIVATE_OLD_COPY"},
            ]},
            "email": "private@example.test", "admin_duties": "PRIVATE_DUTIES",
        },
        "role_profile": {"card": {"typical_tasks": ["р" * 1300, "Короткая задача"], "link": "PRIVATE_LINK"}},
        "organization_context": {"activity_description": "о" * 1500, "id": "PRIVATE_ORG"},
    })
    if legacy_shape:
        snapshot["content"]["user_context"].pop("one_reply_mandate")

    class Capture(ControlledReportGateway):
        def __init__(self):
            self.messages = []

        def chat(self, messages, **kwargs):
            self.messages.append(messages)
            return super().chat(messages, **kwargs)

    def send(package):
        gateway = Capture()
        report = generate(results, resolved, gateway=gateway, wire_package=package)
        assert report["status"] == "ready", report.get("failure_code")
        assert len(gateway.messages) == 2
        payloads = [json.loads(messages[1]["content"]) for messages in gateway.messages]
        contexts = [item.get("evidence", item)["context"] for item in payloads]
        assert contexts[0] == contexts[1] == report["input"]["context"]
        assert not any(term in json.dumps(payloads, ensure_ascii=False) for term in ("PRIVATE_", "private@example.test"))
        assert 'input' not in public_projection({'c67': {'descriptive': report}})['c67']['descriptive']
        return contexts[0], payloads, report

    legacy_wire = description.load_wire_package()
    new_wire = description.load_wire_package(description.WIRE_FULL_W02_PACKAGE)
    assert description.freeze_w02_wire(snapshot["content"]) == {"m8_descriptive_wire": new_wire[1]}
    short, short_requests, old_description = send(legacy_wire)
    full, full_requests, new_description = send(new_wire)
    assert [item["text"] for item in short[:3]] == [value.strip()[:1000] for value in values]
    assert [item["text"] for item in full[:3]] == [value.strip() for value in values]
    assert short[3:] == full[3:]
    assert [len(item["text"]) for item in full[3:]] == [1000, 15, 1000]
    for old, new in zip(short_requests, full_requests, strict=True):
        old.get("evidence", old).pop("context")
        new.get("evidence", new).pop("context")
        assert old == new
    if size == 4000:
        from Api.m8_results import _report_content
        from test_m8_results import results as registered_result

        frozen_results = registered_result("partial_score", {"value": 1.0, "numerator": 1, "denominator": 1})
        previous = _report_content(frozen_results, "assessee", None, descriptive_override=old_description)
        current = _report_content(frozen_results, "assessee", None, descriptive_override=new_description)
        assert previous.pop("descriptive") != current.pop("descriptive")
        assert previous == current


def test_new_context_wire_measures_both_http_requests_even_above_reference_size(monkeypatch):
    from Api import m8_descriptive_report as description
    from tests.assessment_report_fixture import ControlledReportGateway

    results, resolved = inputs()
    fields = ('regular_tasks', 'decision_situations', 'constraints_and_interactions')
    pattern = 'Я"\\\n\x01😀'
    values = [(pattern * 570 + str(i) * 10) for i in range(1, 4)]
    assert all(len(text.encode('utf-16-le')) // 2 == 4000 for text in values)
    results['results']['personalized_profile_snapshot']['content']['user_context'].update(dict(zip(fields, values)))
    wire = description.load_wire_package(description.WIRE_FULL_W02_PACKAGE)
    payload_sizes = []
    expected = values
    responses = ControlledReportGateway()

    def send(request, *, timeout):
        payload_sizes.append(len(request.data))
        outer = json.loads(request.data)
        body = json.loads(outer['messages'][1]['content'])
        assert [x['text'] for x in body.get('evidence', body)['context'][:3]] == expected
        return BytesIO(json.dumps({'choices': [{'message': {'content': responses.chat(outer['messages'])},
                                              'finish_reason':'stop'}]}).encode())

    monkeypatch.delenv('AGENT4K_SYNTHETIC_ONLY', raising=False)
    monkeypatch.setattr(deepseek_gateway.request, 'urlopen', send)
    monkeypatch.setattr(deepseek_gateway, 'pause_thread_connections_for_external_io', lambda:0)
    gateway = deepseek_gateway.DeepSeekGateway(api_keys=['offline-fixture'])
    expected = [value[:1000] for value in values]
    assert generate(results, resolved, gateway=gateway, wire_package=description.load_wire_package())['status'] == 'ready'
    print('W02 legacy wire bytes', payload_sizes)
    payload_sizes.clear()
    expected = values
    assert generate(results, resolved, gateway=gateway, wire_package=wire)['status'] == 'ready'
    assert len(payload_sizes) == 2 and max(payload_sizes) < 160_000
    print('W02 4000 UTF-16 wire bytes', payload_sizes)
    results['results']['assessed_skill_profile'][0]['skill_description'] = 'Ж' * 80_000
    payload_sizes.clear()
    receipts = []
    report = generate(results, resolved, gateway=gateway, wire_package=wire, receipts=receipts)
    assert report['status'] == 'ready'
    assert len(payload_sizes) == 2 and min(payload_sizes) > 160_000
    assert [receipt['actual_bytes'] for receipt in receipts] == payload_sizes


def _full_m8_wire_fixture():
    from copy import deepcopy
    from uuid import UUID

    results, resolved = inputs()
    payload = results["results"]
    context = payload["personalized_profile_snapshot"]["content"]
    context["user_context"] = {
        key: (phrase * 200)[:3990] + 'Я"\\\n\x01😀XYZ'
        for key, phrase in (
            ("regular_tasks", "Я сверяю сроки и обсуждаю очередность выполнения задач. "),
            ("decision_situations", "Я уточняю условия, а окончательное решение принимает руководитель. "),
            ("constraints_and_interactions", "Срок фиксирован. Перед изменением бюджета я согласую документ. "),
        )
    }
    context["role_profile"] = {"card": {"typical_tasks": ["Проверить срок доставки.", "Уточнить бюджет."]}}
    context["organization_context"] = {"activity_description": "Тестовое описание организационного контекста."}
    skill = payload["assessed_skill_profile"][0]
    skills = [
        dict(skill, skill_id=f"K{index}.1", skill_name=f"Навык {index}",
             skill_description="Фиксировать ограничения, сроки и выводы по доступным данным.",
             competency_id=f"K{index}", competency_name=f"Область {index}", completeness={"observed": index})
        for index in range(1, 5)
    ]
    payload["assessed_skill_profile"] = skills
    template = resolved["projections"][0]
    projections = []
    for case, count in enumerate((3, 9, 4, 5, 6, 2, 6, 5), 1):
        for index in range(1, count + 1):
            item = deepcopy(template)
            item["revision_id"] = str(UUID(int=100 * case + index))
            item["criterion"]["skill_id"] = skills[(case - 1) % len(skills)]["skill_id"]
            target = item["target"]
            target["indicator_id"] = f"K{(case - 1) % len(skills) + 1}.I{index:02}"
            target["rationale"] = (f"В ситуации {case} участник явно указал зависимость срока от решения коллег. " * 5)[:205]
            target["confidence"] = {
                "confirmed_features": [("Ограничение указано вместе с условием. " * 4)[:100]],
                "limitations": ["Данных о следующем этапе не было."],
            }
            item["traces"][0]["fragments"] = [{
                "id": str(UUID(int=2000 + 100 * case + index)),
                "quote": ("Я согласую дату поставки и уточню условия письменно. " * 4)[:155],
            }]
            projections.append(item)
    resolved["projections"] = projections
    return results, resolved


def _offline_m8_wire(monkeypatch, response):
    captured = []
    logical = []

    def send(request, *, timeout):
        captured.append(request.data)
        output = response(json.loads(request.data)["messages"])
        return BytesIO(json.dumps({"choices": [{"message": {"content": output}, "finish_reason": "stop"}]}).encode())

    monkeypatch.delenv("AGENT4K_SYNTHETIC_ONLY", raising=False)
    monkeypatch.setattr(deepseek_gateway.request, "urlopen", send)
    monkeypatch.setattr(deepseek_gateway, "pause_thread_connections_for_external_io", lambda: 0)

    class RecordingGateway(deepseek_gateway.DeepSeekGateway):
        def chat_with_trace(self, messages, **kwargs):
            payload = deepseek_gateway.completion_payload(self.model, messages, {
                "temperature": kwargs["temperature"], "max_tokens": kwargs["max_tokens"],
                "thinking": dict(deepseek_gateway.load_provider_contract()["thinking"]),
                "response_format": kwargs["response_format"],
            })
            logical.append(payload)
            return super().chat_with_trace(messages, **kwargs)

    return RecordingGateway(api_keys=["offline-fixture"], model="deepseek-flash"), captured, logical


@pytest.mark.parametrize("corrective", [False, True])
def test_m8_wire_compacts_full_fixture_for_both_stages(monkeypatch, corrective):
    from Api import m8_descriptive_report as m8
    from tests.assessment_report_fixture import ControlledReportGateway

    results, resolved = _full_m8_wire_fixture()
    answers = ControlledReportGateway()
    stages = {"generation": 0, "review": 0}

    def response(messages):
        stage = "review" if "candidate" in json.loads(messages[1]["content"]) else "generation"
        stages[stage] += 1
        if corrective and stages[stage] == 1:
            return "{}" if stage == "generation" else '{"claim_decisions":[],"summary_decisions":[]}'
        return answers.chat(messages)

    gateway, captured, logical = _offline_m8_wire(monkeypatch, response)
    package = m8.load_wire_package(m8.WIRE_FULL_W02_PACKAGE)
    receipts = []
    result = generate(results, resolved, gateway=gateway, wire_package=package, receipts=receipts)
    assert [item["actual_bytes"] for item in receipts] == list(map(len, captured))
    assert all(item["dispatched"] == 1 for item in receipts)
    assert result["status"] == "ready", (result.get("failure_code"), len(captured))
    assert stages == dict.fromkeys(stages, 2 if corrective else 1)
    assert len(captured) == len(logical)
    expected_quotes = [fragment["quote"] for item in resolved["projections"]
                       for trace in item["traces"] for fragment in trace["fragments"]]
    expected_w02 = list(results["results"]["personalized_profile_snapshot"]["content"]["user_context"].values())
    for received, expected in zip(captured, logical, strict=True):
        legacy_bytes = json.dumps(expected).encode()
        assert len(received) <= 160_000 < len(legacy_bytes)
        assert json.loads(received) == json.loads(legacy_bytes) == expected
        assert received == json.dumps(expected, ensure_ascii=False, separators=(",", ":")).encode()
        body = json.loads(expected["messages"][1]["content"])
        evidence = body.get("evidence", body)
        assert [x["text"] for x in evidence["context"][:3]] == expected_w02
        assert evidence["bases"] == result["input"]["bases"]
        assert [f["quote"] for b in evidence["bases"] for f in b["fragments"]] == expected_quotes
        if "candidate" in body:
            assert body["candidate"]["claims"] == result["claims"]
    if corrective:
        for first, retry in zip(logical[::2], logical[1::2], strict=True):
            assert first["messages"][1] == retry["messages"][1]
            assert "Техническое уточнение" in retry["messages"][0]["content"]


@pytest.mark.parametrize("stage", ["generation", "semantic_validation"])
@pytest.mark.parametrize("actual_bytes", [159_999, 160_000, 160_001])
def test_m8_boundary_and_correction_use_exact_body(monkeypatch, stage, actual_bytes):
    from Api import m8_descriptive_report as m8

    def reply(messages):
        return "{}" if "Техническое уточнение" in messages[0]["content"] else '{"retry":true}'

    gateway, captured, _ = _offline_m8_wire(monkeypatch, reply)
    prompt, schema = "Проверка", {"type": "object"}
    parameters = {"temperature": 0, "max_tokens": 1,
                  "thinking": deepseek_gateway.load_provider_contract()["thinking"],
                  "response_format": {"type": "json_object"}}
    empty = deepseek_gateway.completion_payload(gateway.model, [
        {"role": "system", "content": m8._with_output_schema(prompt, schema)},
        {"role": "user", "content": '{"text":""}'},
    ], parameters)
    overhead = len(json.dumps(empty, ensure_ascii=False, separators=(",", ":")).encode())
    body = json.dumps({"text": "a" * (actual_bytes - overhead)}, separators=(",", ":"))
    receipts = []

    def validate(raw):
        parsed = json.loads(raw)
        if parsed.get("retry"):
            raise ValueError("M8_DESCRIPTION_OUTPUT_INVALID")
        return parsed

    assert m8._validated_response(gateway, prompt=prompt, body=body, schema=schema,
        execution={"timeout_seconds": 1, "max_tokens": 1, "max_attempts": 2},
        routing_key="m8-description:boundary", stage=stage, validate=validate,
        corrections={"M8_DESCRIPTION_OUTPUT_INVALID": "Исправь JSON."}, receipts=receipts) == {}
    assert len(captured) == 2 and len(captured[0]) == actual_bytes and len(captured[1]) > 160_000
    assert [item["stage"] for item in receipts] == [stage, stage]
    assert [item["attempt"] for item in receipts] == [1, 2]
    assert [item["actual_bytes"] for item in receipts] == list(map(len, captured))


def test_m8_does_not_expand_duplicate_source_claims_for_review(monkeypatch):
    from Api import m8_descriptive_report as m8
    from tests.assessment_report_fixture import ControlledReportGateway

    results, resolved = _full_m8_wire_fixture()
    answers = ControlledReportGateway()

    def duplicate(messages):
        output = json.loads(answers.chat(messages))
        output["claims"] *= 80
        return json.dumps(output)

    gateway, captured, _ = _offline_m8_wire(monkeypatch, duplicate)
    outcome = generate(results, resolved, gateway=gateway, wire_package=m8.load_wire_package(m8.WIRE_FULL_W02_PACKAGE))
    assert outcome["failure_code"] == "M8_DESCRIPTION_CLAIM_INVALID"
    assert outcome["failure_stage"] == "generation"
    assert len(captured) == 2 and all(b"candidate" not in request for request in captured)


@pytest.mark.parametrize("kind,repeat_count,expected", [
    (429, 2, "http_error"), (503, 2, "http_error"), (400, 2, "http_error"),
    ("temporary_413", 2, "http_error"), ("timeout", 2, "timeout"),
    ("malformed_400", 2, "http_error"),
    ("truncated", 1, "truncated"), ("empty", 1, "empty_response"),
    ("unicode", 0, None),
])
def test_m8_temporary_and_preparation_failures_release_only_own_slot(monkeypatch, kind, repeat_count, expected):
    from threading import BoundedSemaphore
    from urllib.error import HTTPError

    from Api import m8_descriptive_report as m8
    from Api.llm.priority import reserved_slot

    monkeypatch.delenv("AGENT4K_SYNTHETIC_ONLY", raising=False)
    monkeypatch.setattr(deepseek_gateway, "pause_thread_connections_for_external_io", lambda: 0)
    sent = []
    failure = True

    def send(request, *, timeout):
        sent.append(len(request.data))
        if failure:
            if kind == "timeout":
                raise TimeoutError()
            if kind == "temporary_413":
                raise HTTPError(request.full_url, 413, "stub", {"Retry-After": "3"}, None)
            if kind == "malformed_400":
                broken = b'{"error":{"code":"context_length_exceeded","message":"'
                raise HTTPError(request.full_url, 400, "stub", {}, BytesIO(broken))
            if isinstance(kind, int):
                raise HTTPError(request.full_url, kind, "stub", {}, BytesIO(b'{"error":{"code":"invalid_request_error"}}'))
        finish = "length" if failure and kind == "truncated" else "stop"
        content = "" if failure and kind == "empty" else "{}"
        return BytesIO(json.dumps({"choices": [{"message": {"content": content}, "finish_reason": finish}]}).encode())

    monkeypatch.setattr(deepseek_gateway.request, "urlopen", send)
    gateway = deepseek_gateway.DeepSeekGateway(api_keys=["one", "two"])
    gateway.request_slots = BoundedSemaphore(1)
    receipts = []
    kwargs = dict(prompt="Проверка", stage="generation", schema=None, routing_key="m8-offline",
                  execution={"timeout_seconds": 1, "max_tokens": 1, "max_attempts": 2},
                  validate=json.loads, corrections={}, receipts=receipts)
    with pytest.raises((deepseek_gateway.LlmGatewayError, UnicodeEncodeError)):
        m8._validated_response(gateway, body="\ud800" if kind == "unicode" else "{}", **kwargs)
    assert len(sent) == repeat_count
    assert receipts[0]["dispatched"] == repeat_count
    assert receipts[0]["actual_bytes"] == (sent[0] if sent else None)
    assert [item["outcome"] for item in receipts[0]["transport_attempts"]] == [expected] * repeat_count
    failure = False
    assert m8._validated_response(gateway, body="{}", **kwargs) == {}
    assert gateway.request_slots.acquire(blocking=False)
    try:
        with reserved_slot(gateway.request_slots):
            assert m8._validated_response(gateway, body="{}", **kwargs) == {}
            assert not gateway.request_slots.acquire(blocking=False)
    finally:
        gateway.request_slots.release()


@pytest.mark.parametrize("size,context", [
    (8192, True), (8193, True), (65_535, True), (65_536, True), (65_537, False), (131_072, False),
])
def test_context_error_envelope_read_boundary(size, context):
    from urllib.error import HTTPError
    from Api.m8_input_policy import PROVIDER_CONTEXT_LIMIT, PROVIDER_DIAGNOSTIC_LIMIT, provider_input_error

    prefix, end = b'{"error":{"code":"context_length_exceeded","message":"', b'"}}'
    value = prefix + b'x' * (size - len(prefix) - len(end)) + end
    assert len(value) == size
    error = HTTPError("https://offline.invalid/", 400, "stub", {}, BytesIO(value))
    with error:
        assert provider_input_error(error) == (PROVIDER_CONTEXT_LIMIT if context else PROVIDER_DIAGNOSTIC_LIMIT)
        assert error.fp.tell() == min(size, 65_537)


@pytest.mark.parametrize("payload", [
    b'{"error":{"code":"context_length_exceeded","message":"',
    b'context_length_exceeded',
    b'{"error":{"code":"invalid_request_error","message":"context_length_exceeded"}}',
])
def test_context_error_requires_complete_unambiguous_json(payload):
    from urllib.error import HTTPError
    from Api.m8_input_policy import provider_input_error

    with HTTPError("https://offline.invalid/", 422, "stub", {}, BytesIO(payload)) as error:
        assert provider_input_error(error) is None


def test_diagnostic_parser_recursion_limit_stops_work(monkeypatch):
    from types import SimpleNamespace
    from urllib.error import HTTPError
    from Api import m8_input_policy as policy

    def exceeds_parser_budget(payload):
        raise RecursionError()

    monkeypatch.setattr(policy, "json", SimpleNamespace(loads=exceeds_parser_budget))
    with HTTPError("https://offline.invalid/", 400, "stub", {}, BytesIO(b"{}")) as error:
        assert policy.provider_input_error(error) == policy.PROVIDER_DIAGNOSTIC_LIMIT


def test_retry_after_precedes_large_diagnostic_classification():
    from urllib.error import HTTPError
    from Api.m8_input_policy import provider_input_error

    value = b'{"error":{"code":"context_length_exceeded"}}'.ljust(75_000)
    with HTTPError("https://offline.invalid/", 422, "stub", {"Retry-After": "3"}, BytesIO(value)) as error:
        assert provider_input_error(error) is None
        assert error.fp.tell() == 0


@pytest.mark.parametrize("full_w02", [False, True])
def test_wire_deduplicates_valid_references_without_changing_review(full_w02, monkeypatch):
    from Api import m8_descriptive_report as m8
    from tests.assessment_report_fixture import ControlledReportGateway

    results, resolved = _full_m8_wire_fixture()
    answers = ControlledReportGateway()
    wire = m8.load_wire_package(m8.WIRE_FULL_W02_PACKAGE if full_w02 else m8.WIRE_PACKAGE)
    reviewed = []
    for variant in ("single", "repeated", "unknown", "distinct"):
        def response(messages):
            body = json.loads(messages[1]["content"])
            output = json.loads(answers.chat(messages))
            if "candidate" not in body:
                refs = output["claims"][0]["basis_refs"]
                if variant == "repeated":
                    refs.extend(refs[:])
                elif variant == "unknown":
                    refs.extend([refs[0], "unknown-basis"])
                elif variant == "distinct":
                    other = body["bases"][1]["ref"]
                    refs[:] = [other, refs[0], other]
            return json.dumps(output)

        gateway, captured, _ = _offline_m8_wire(monkeypatch, response)
        outcome = generate(results, resolved, gateway=gateway, wire_package=wire)
        if variant == "unknown":
            assert outcome["failure_code"] == "M8_DESCRIPTION_BASIS_MISMATCH" and len(captured) == 1
            continue
        assert outcome["status"] == "ready" and len(captured) == 2
        reviewed.append(captured[1])
        if variant == "distinct":
            bases = outcome["input"]["bases"]
            assert outcome["claims"][0]["basis_refs"] == [bases[1]["ref"], bases[0]["ref"]]
    assert reviewed[0] == reviewed[1] and reviewed[2] != reviewed[0]


def test_unavailable_m8_provider_has_preparation_receipt_without_body_size():
    from types import SimpleNamespace

    results, resolved = inputs()
    receipts = []
    outcome = generate(results, resolved, gateway=SimpleNamespace(enabled=False), receipts=receipts)
    assert outcome['status'] == 'failed' and outcome['failure_stage'] == 'generation'
    assert receipts == [{'stage': 'generation', 'attempt': 1, 'actual_bytes': None,
                         'dispatched': 0, 'transport_attempts': [], 'result': 'RuntimeError'}]
