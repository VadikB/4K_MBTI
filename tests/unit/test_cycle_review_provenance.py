"""Profile origins and evidence levels for the actual messages in each call."""

import json
from hashlib import sha256

from tests.legacy_execution import cycle_review_provenance as provenance
from Api.cycle_review_html import _call_provenance, _model_calls, _provenance


def test_context_proof_tracks_the_field_and_distinguishes_preparation_from_delivery(monkeypatch):
    events = []
    profile = {"id": 8, "checksum": "m4", "content_json": {
        "user_context": {"regular_tasks": "Да", "decision_situations": "Да"},
        "organization_context": {"activity_description": "Сервис"},
    }}
    queries = []
    monkeypatch.setattr(provenance, "_profile", lambda *_args: queries.append("loaded") or profile)
    prepared = [{"role": "user", "content": json.dumps({"sources": {
        "context": {"user_context": {"regular_tasks": "Да"}},
        "selection": {"user_context": {"decision_situations": "Да"}},
    }})}]
    sent = [{"role": "user", "content": json.dumps({"sources": {
        "context": {"user_context": {"decision_situations": "Да"}},
    }})}]

    scope = {"role": "context_review", "frozen_profile_id": 8}
    cache = {}

    def saved_exchange(kind, messages, details, **references):
        event_scope = {**scope, **references}
        if messages is not None:
            event_scope["provenance"] = provenance.capture(None, "run", event_scope, messages, cache=cache)
            event_scope["messages"] = [
                {"role": message["role"], "content_sha256": sha256(message["content"].encode()).hexdigest()}
                for message in messages
            ]
        events.append({"id": len(events) + 1, "kind": kind, "scope": event_scope, "body": details})

    saved_exchange("request_prepared", prepared, {})
    saved_exchange("request_prepared", prepared, {})
    saved_exchange("transport_started", prepared, {}, attempt_id=2, transport_attempt=1)
    saved_exchange("transport_finished", None, {"outcome": "timeout"}, attempt_id=2, transport_attempt=1)
    saved_exchange("transport_started", sent, {}, attempt_id=2, transport_attempt=2)
    saved_exchange("transport_finished", None, {"outcome": "http_error"}, attempt_id=2, transport_attempt=2)

    assert len(queries) == 1
    prepared_call, delivered_call = _model_calls({"events": events})
    assert prepared_call[0]["scope"]["provenance"]["bindings"] == [{
        "field": "/user_context/regular_tasks", "message": 0,
        "address": "/sources/context/user_context/regular_tasks", "transform": "projection",
    }]
    prepared_html = _call_provenance(*prepared_call[:2])
    delivered_html = _call_provenance(*delivered_call[:2])
    assert "Запрос подготовлен" in prepared_html
    assert "Передача подтверждена" not in prepared_html
    assert "Передача подтверждена · транспортная попытка 2" in delivered_html
    assert "Доставка не подтверждена · транспортная попытка 1" in delivered_html
    assert "/sources/context/user_context/decision_situations" in delivered_html
    assert "отсутствуют в зафиксированной проекции" in delivered_html
    snapshot = {"context": {"profile": profile}, "events": events}
    report = _provenance(snapshot, [prepared_call, delivered_call])
    assert "Регулярные задачи" in report and "Ситуации принятия решений" in report
    assert 'href="#attempt-field-' in report
    assert 'href="#profile-field-' in delivered_html
    assert 'href="#message-' in delivered_html


def test_unknown_projection_does_not_infer_origin_from_same_text(monkeypatch):
    profile = {"id": 8, "checksum": "m4", "content_json": {"user_context": {"regular_tasks": "Да"}}}
    monkeypatch.setattr(provenance, "_profile", lambda *_args: profile)
    messages = [{"role": "user", "content": '{"related_text": "Да"}'}]
    proof = provenance.capture(None, "run", {"role": "context_review"}, messages)
    assert proof["coverage"] == "undetermined"
    assert proof["bindings"] == []


def test_m8_keeps_the_exact_truncated_value_with_list_item_address(monkeypatch):
    profile = {"id": 8, "checksum": "m4", "content_json": {"user_context": {"regular_tasks": ["", " " + "Я" * 1001]}}}
    monkeypatch.setattr(provenance, "_profile", lambda *_args: profile)
    messages = [{"role": "user", "content": json.dumps({"evidence": {"context": [
        {"ref": "user_context.regular_tasks", "text": "Я" * 1000},
    ]}})}]
    proof = provenance.capture(None, "run", {"role": "m8-description-validation"}, messages)
    assert proof["coverage"] == "profile_projection"
    assert proof["bindings"] == [{
        "field": "/user_context/regular_tasks/1",
        "message": 0,
        "address": "/evidence/context/0/text",
        "transform": "strip_and_limit_1000",
        "value": "Я" * 1000,
    }]
