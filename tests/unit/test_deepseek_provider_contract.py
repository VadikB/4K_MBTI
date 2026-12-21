import json
from http.client import IncompleteRead

import pytest

from Api.llm.contracts import LlmGatewayError
from Api.llm.deepseek_gateway import DeepSeekGateway
from Api.llm.provider_contract import load_provider_contract

pytestmark = pytest.mark.unit


class Response:
    def __init__(self, value): self.value = value
    def __enter__(self): return self
    def __exit__(self, *_args): return None
    def read(self): return json.dumps(self.value).encode()


def test_product_gateway_captures_declared_json_payload_without_secret(monkeypatch):
    captured = {}
    def urlopen(req, timeout):
        captured.update(json.loads(req.data))
        assert req.data == json.dumps(captured).encode("utf-8")
        assert req.headers["Authorization"] == "Bearer test-secret"
        return Response({"id":"r1","model":"DeepSeek-V4.1-Flash","system_fingerprint":"rev",
                         "choices":[{"message":{"content":"{\"ok\":true}"},"finish_reason":"stop"}],
                         "usage":{"prompt_tokens":3,"completion_tokens":2,"total_tokens":5}})
    monkeypatch.setattr("Api.llm.deepseek_gateway.request.urlopen", urlopen)
    gateway = DeepSeekGateway(api_keys=["test-secret"], base_url="https://api.deepseek.com", model="deepseek-flash")
    result = gateway.chat_with_trace([{"role":"system","content":"Верни JSON."}], temperature=0,
        max_tokens=100, timeout_seconds=30, thinking={"type":"disabled"},
        response_format={"type":"json_object"})
    assert captured["thinking"] == {"type":"disabled"}
    assert captured["response_format"] == {"type":"json_object"}
    assert result.sent["model"] == "deepseek-flash"
    assert "test-secret" not in json.dumps(result.sent)
    assert result.provider["usage"]["total_tokens"] == 5
    assert result.provider["transport_attempts"][0]["attempt"] == 1
    assert result.provider["transport_attempts"][0]["outcome"] == "completed"
    assert result.provider["transport_attempts"][0]["duration_ms"] >= 0


@pytest.mark.parametrize("content,finish_reason,message", [
    ("", "stop", "empty"), ("{\"partial\":", "length", "truncated")])
def test_empty_and_truncated_responses_are_technical_failures(monkeypatch, content, finish_reason, message):
    monkeypatch.setattr("Api.llm.deepseek_gateway.request.urlopen", lambda *_a, **_k: Response({
        "choices":[{"message":{"content":content},"finish_reason":finish_reason}], "usage":{"total_tokens":9}}))
    gateway = DeepSeekGateway(api_keys=["secret"], model="deepseek-flash")
    with pytest.raises(LlmGatewayError, match=message):
        gateway.chat_with_trace([{"role":"user","content":"Return JSON."}], response_format={"type":"json_object"})


@pytest.mark.parametrize(("wire", "interrupt", "outcome"), [
    (b'{"choices":[', False, "invalid_json"),
    (b'{"choices":[]}', False, "invalid_envelope"),
    (b'{"choices":[null]}', False, "invalid_envelope"),
    (b'{"choices":', True, "incomplete_body"),
])
def test_unreadable_completion_preserves_the_wire_body_and_dispatch(monkeypatch, wire, interrupt, outcome):
    class WireResponse(Response):
        def read(self):
            if interrupt:
                raise IncompleteRead(wire, 100)
            return wire

    monkeypatch.setattr("Api.llm.deepseek_gateway.request.urlopen", lambda *_a, **_k: WireResponse(None))
    gateway = DeepSeekGateway(api_keys=["synthetic-control"])
    messages = [{"role": "user", "content": "Return JSON."}]
    with pytest.raises(LlmGatewayError) as failure:
        gateway.chat_with_trace(messages, response_format={"type": "json_object"})
    assert failure.value.sent["messages"] == messages
    assert failure.value.response_content == wire.decode()
    assert failure.value.provider["transport_attempts"][0]["outcome"] == outcome


def test_preflight_discloses_presence_not_secret_and_contract_is_versioned():
    contract = load_provider_contract()
    preflight = DeepSeekGateway(api_keys=["secret"], model="deepseek-flash").preflight(response_format="json_object")
    assert preflight["ready"] is True and preflight["secret_configured"] is True
    assert preflight["contract_version"] == contract["version"]
    assert ': "secret"' not in json.dumps(preflight)


def test_assessment_step_releases_capacity_after_one_transport_attempt(monkeypatch):
    calls=[]
    def fail(*args,**kwargs):
        calls.append(1)
        raise TimeoutError('synthetic timeout')
    monkeypatch.setattr('Api.llm.deepseek_gateway.request.urlopen',fail)
    gateway=DeepSeekGateway(api_keys=['synthetic-one','synthetic-two'])
    with pytest.raises(LlmGatewayError) as failure:
        gateway.chat_with_trace([{'role':'user','content':'Synthetic request'}],transport_attempts_limit=1)
    assert len(calls)==1
    assert len(failure.value.provider['transport_attempts'])==1
    assert gateway.request_slots.acquire(blocking=False)
    gateway.request_slots.release()


@pytest.mark.parametrize("reserved", [False, True], ids=["gateway-slot", "reserved-slot"])
def test_compact_json_encoding_error_preserves_single_slot(monkeypatch, reserved):
    from contextlib import nullcontext

    from Api.llm import deepseek_gateway
    from Api.llm.priority import PrioritySlots, reserved_slot

    sent = []

    def send(request, *, timeout):
        sent.append(request.data)
        return Response({"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]})

    monkeypatch.setattr(deepseek_gateway.request, "urlopen", send)
    monkeypatch.setattr(deepseek_gateway.settings, "deepseek_queue_timeout_seconds", 0.1)
    gateway = DeepSeekGateway(api_keys=["offline-fixture"])
    slots = gateway.request_slots = PrioritySlots(1)
    if reserved:
        assert slots.acquire(blocking=False)
    try:
        with reserved_slot(slots) if reserved else nullcontext():
            broken = [{"role": "user", "content": "Некорректный символ " + chr(0xD800)}]
            with pytest.raises(UnicodeEncodeError) as failure:
                gateway.chat_with_trace(broken, compact_json=True)
            assert failure.value.object[failure.value.start:failure.value.end] == chr(0xD800)
            assert sent == []
            if reserved:
                assert not slots.has_capacity()

            messages = [{"role": "user", "content": "Корректный UTF-8"}]
            assert gateway.chat_with_trace(messages, compact_json=True).content == "{}"
            assert len(sent) == 1
            body = json.loads(sent[0])
            assert body["messages"] == messages
            assert sent[0] == json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            assert slots.has_capacity() is not reserved
    finally:
        if reserved:
            slots.release()
    assert slots.acquire(blocking=False)
    assert not slots.acquire(blocking=False)
    slots.release()
