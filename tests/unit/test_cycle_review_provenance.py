"""Profile origins and evidence levels for the actual messages in each call."""

import json
from contextlib import nullcontext
from types import SimpleNamespace

from Api import cycle_review_capture as capture
from Api import cycle_review_provenance as provenance
from Api.cycle_review_html import _call_provenance, _model_calls, _provenance
from Api.llm.contracts import LlmResponse


def test_context_proof_tracks_the_field_and_distinguishes_preparation_from_delivery(monkeypatch):
    events = []
    profile = {"id": 8, "checksum": "m4", "content_json": {
        "user_context": {"regular_tasks": "Да", "decision_situations": "Да"},
        "organization_context": {"activity_description": "Сервис"},
    }}
    queries = []
    monkeypatch.setattr(provenance, "_profile", lambda *_args: queries.append("loaded") or profile)
    monkeypatch.setattr(capture.store, "put", lambda _connection, _run_no, value: capture.store.digest(value.encode()))

    def append(_connection, _run_no, kind, scope, body):
        ident = len(events) + 1
        events.append({"kind": kind, "id": ident, "scope": scope, "body": body})
        return ident

    monkeypatch.setattr(capture.store, "append", append)
    prepared = [{"role": "user", "content": json.dumps({"sources": {
        "context": {"user_context": {"regular_tasks": "Да"}},
        "selection": {"user_context": {"decision_situations": "Да"}},
    }})}]
    sent = [{"role": "user", "content": json.dumps({"sources": {
        "context": {"user_context": {"decision_situations": "Да"}},
    }})}]

    def traced(messages, **_options):
        capture.transport_started(1, {"messages": messages}, 3)
        capture.transport_finished(1, "timeout")
        capture.transport_started(2, {"messages": sent}, 3)
        capture.transport_finished(2, "http_error", status=429)
        return LlmResponse("{}", {}, {})

    scope = {"role": "context_review", "frozen_profile_id": 8}
    with capture.observing({"run_no": "run"}, nullcontext, **scope):
        capture.invoke(SimpleNamespace(chat=lambda *_args: "{}"), prepared, role="context_review")
        capture.invoke(SimpleNamespace(chat_with_trace=traced), prepared, role="context_review", trace=True)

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
