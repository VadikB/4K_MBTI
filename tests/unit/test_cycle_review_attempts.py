"""Exact attempt identity for transport receipts, validation and retries."""

from types import SimpleNamespace

import pytest

from Api import cycle_review_capture as capture
from Api.cycle_review_html import _model_calls, _verified_messages
from Api.llm.contracts import LlmResponse
from Api.m5_rule_engine import DeepSeekSemanticAdapter
from Api.m6_validation_retry import call_and_validate
from Api.m8_descriptive_report import _validated_response


@pytest.fixture
def journal(monkeypatch):
    events = []

    def append(kind, body, **scope):
        active = capture._scope.get()
        ident = len(events) + 1
        events.append({"id": ident, "kind": kind, "body": body, "scope": {**(active.refs if active else {}), **scope}})
        return ident

    def exchange(kind, messages, details, **scope):
        if messages is not None:
            scope["messages"] = messages
        return append(kind, details, **scope)

    monkeypatch.setattr(capture, "record", append)
    monkeypatch.setattr(capture, "record_exchange", exchange)
    return events


def test_repeated_operation_keys_do_not_share_validation(journal):
    messages = [{"role": "user", "content": "{}"}]
    gateway = SimpleNamespace(chat=lambda *_args, **_kwargs: "{}")
    for number in (1, 2):
        with capture.observing({"run_no": "run"}, None, operation_id="same",
                               operation_attempt=number, attempt_token=str(number)):
            capture.invoke(gateway, messages, role="tester", routing_key="same")
            if number == 1:
                capture.record_processing({"code": "PROVIDER_JSON_INVALID"}, attempt_id=capture.last_attempt_id())
    first, second = _model_calls({"events": journal})
    assert first[2] == [{"code": "PROVIDER_JSON_INVALID"}]
    assert second[2] == []
    assert _verified_messages(first[1]) is None


def test_m8_correction_links_exact_attempt_and_uses_the_receipt(journal):
    class Gateway:
        def chat_with_trace(self, messages, **options):
            text = "{}" if options["routing_key"].endswith(":technical-correction") else "bad"
            return LlmResponse(text, {"request_id": "trusted-gateway"}, {"model": "fixture", "messages": messages})

    def validate(raw):
        if raw == "bad":
            raise ValueError("M8_DESCRIPTION_FORMAT_INVALID")
        return {"status": "accepted"}

    with capture.observing({"run_no": "run"}, None):
        result = _validated_response(Gateway(), prompt="instruction", body="{}", schema={},
            execution={"timeout_seconds": 1, "max_tokens": 64, "max_attempts": 2},
            routing_key="m8-description:revision", validate=validate,
            corrections={"M8_DESCRIPTION_FORMAT_INVALID": "правка"})
    assert result == {"status": "accepted"}
    first, second = _model_calls({"events": journal})
    assert (first[0]["scope"]["call_attempt"], second[0]["scope"]["call_attempt"]) == (1, 2)
    assert second[0]["scope"]["retry_of_attempt_id"] == first[0]["id"]
    assert first[2][0]["code"] == "M8_DESCRIPTION_FORMAT_INVALID"
    assert second[2] == [{"status": "accepted", "kind": "m8_validation"}]
    assert _verified_messages(second[1]) == second[0]["scope"]["messages"]


def test_m6_validation_retry_binds_rejected_and_accepted_attempts(journal, monkeypatch):
    def call(gateway, messages, *, routing_key, capture_refs, **_kwargs):
        raw = capture.invoke(gateway, messages, role="m6", routing_key=routing_key, capture_refs=capture_refs)
        return raw, {"identity_status": "sent_matches_snapshot"}

    def validate(value):
        if not value:
            raise ValueError("M6_TEST_REJECTED")
        return value

    monkeypatch.setattr("Api.m6_validation_retry._call_with_trace", call)
    responses = iter(("{}", '{"ok": true}'))
    gateway = SimpleNamespace(chat=lambda *_args, **_kwargs: next(responses))
    with capture.observing({"run_no": "run"}, None):
        result, _ = call_and_validate(gateway=gateway, messages=[{"role": "system", "content": "rule"},
                {"role": "user", "content": "{}"}], operation={}, routing_key="m6:test", validate=validate,
                max_attempts=2, retry_instruction="проверь формат")
    first, second = _model_calls({"events": journal})
    assert result["ok"] is True
    assert second[0]["scope"]["retry_of_attempt_id"] == first[0]["id"]
    assert first[2][0]["status"] == "rejected"
    assert second[2] == [{"attempt_no": 2, "status": "accepted"}]



def test_semantic_correction_keeps_exact_failed_and_accepted_turn_attempts(journal):
    responses = iter(("{", '{"code":"FINAL","basis":"Участник завершил ход."}'))
    adapter = DeepSeekSemanticAdapter(SimpleNamespace(enabled=True, chat=lambda *args, **kwargs: next(responses)))
    rule = {"rule_id": "SCENARIO_CONTROL", "allowed_codes": ["CONTINUE", "FINAL"], "true_codes": ["CONTINUE"]}
    decisions = []
    for attempt in (1, 2):
        with capture.observing({"run_no": "run"}, None, phase="dialogue", operation_id="request", turn_id="turn",
                               operation_attempt=attempt, attempt_token=f"attempt-{attempt}"):
            decisions.append(adapter.decide(rule=rule, text="Завершаю.", turn_id="turn", context={}))

    first, second = _model_calls({"events": journal})
    assert first[0]["scope"]["request_key"] == second[0]["scope"]["request_key"]
    for row, decision, attempt, status in (
        (first, decisions[0], 1, "rejected"), (second, decisions[1], 2, "accepted"),
    ):
        prepared, exchanges, validations = row
        assert prepared["scope"]["operation_attempt"] == attempt
        assert prepared["scope"]["call_attempt"] == 1
        assert prepared["scope"]["rule_id"] == rule["rule_id"]
        result, = exchanges
        assert result["scope"]["attempt_id"] == prepared["id"]
        receipt, = validations
        assert receipt["status"] == status
        assert receipt["code"] == decision.code
        assert receipt["basis"] == decision.basis
    assert (decisions[0].code, decisions[1].code) == ("SEMANTIC_OUTPUT_INVALID", "FINAL")
