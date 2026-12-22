"""Исторические транспортные квитанции и текущая техническая коррекция M8."""

from Api.cycle_review_html import _model_calls, _verified_messages
from Api.llm.contracts import LlmResponse
from Api.m8_descriptive_report import _validated_response


def test_repeated_operation_keys_do_not_share_validation():
    scope = {"operation_id": "same", "role": "tester", "request_key": "same"}
    events = [
        {"id": 1, "kind": "request_prepared", "body": {},
         "scope": {**scope, "operation_attempt": 1, "attempt_token": "1"}},
        {"id": 2, "kind": "model_validation", "body": {"code": "PROVIDER_JSON_INVALID"},
         "scope": {"attempt_id": 1}},
        {"id": 3, "kind": "request_prepared", "body": {},
         "scope": {**scope, "operation_attempt": 2, "attempt_token": "2"}},
    ]
    first, second = _model_calls({"events": events})
    assert first[2] == [{"code": "PROVIDER_JSON_INVALID"}]
    assert second[2] == []
    assert _verified_messages(first[1]) is None


def test_m8_corrects_the_rejected_output_with_one_additional_call():
    calls, receipts = [], []

    class Gateway:
        def chat_with_trace(self, messages, **options):
            calls.append((messages, options))
            text = "{}" if options["routing_key"].endswith(":technical-correction") else "bad"
            return LlmResponse(text, {"messages": messages}, {"model": "fixture"})

    def validate(raw):
        if raw == "bad":
            raise ValueError("M8_DESCRIPTION_FORMAT_INVALID")
        return {"status": "accepted"}

    result = _validated_response(Gateway(), prompt="instruction", body="{}", schema={},
        execution={"timeout_seconds": 1, "max_tokens": 64, "max_attempts": 2},
        routing_key="m8-description:revision", stage="generation", validate=validate,
        corrections={"M8_DESCRIPTION_FORMAT_INVALID": "правка"}, receipts=receipts)
    assert result == {"status": "accepted"}
    first, second = calls
    assert first[1]["routing_key"] == "m8-description:revision"
    assert second[1]["routing_key"] == "m8-description:revision:technical-correction"
    assert first[0][1] == second[0][1]
    assert "правка" in second[0][0]["content"]
    assert [item["attempt"] for item in receipts] == [1, 2]
    assert all(item["actual_bytes"] is None and item["dispatched"] is None for item in receipts)
