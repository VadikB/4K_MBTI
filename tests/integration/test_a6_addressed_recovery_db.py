import json
from uuid import uuid4

import pytest

from Api import m5_addressed_scenario, m5_battery_scenario, m5_scenario_runtime as runtime
from Api.llm.deepseek_gateway import LlmGatewayError, LlmResponse
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from tests.integration.test_m5_battery_scenario_db import TurnGateway, matched, prepare_and_start, specialist
from tests.integration.test_m5_battery_v04_db import V04Gateway, start_case, v04
from tests.integration.test_m10_product_path_db import product_db


pytestmark = pytest.mark.integration
FRAGMENTS = {
    "C1": "C1, сможете подготовить тестовый контур до 12 июня?",
    "C2": "C2, можете подтвердить окно двух работников?",
    "C3": "C3, хватит ли вам журнала и протокола условий?",
}


class RoutingGateway(TurnGateway):
    def __init__(self, *, spec="06", ambiguous=False):
        super().__init__({"E01_DISCUSS": matched(speaker_ids=list(FRAGMENTS))},
                         control="CONTINUE", recipients=list(FRAGMENTS))
        self.spec = spec
        self.ambiguous = ambiguous
        self.calls = []
        self.reply_speaker = "R_AUTHOR"

    def chat_with_trace(self, messages, *, routing_key, **params):
        request = json.loads(messages[-1]["content"])
        self.calls.append(request)
        sent = {"provider": "deepseek", "endpoint": "https://api.deepseek.com/chat/completions",
                "model": "deepseek-flash", "parameters": params, "messages": messages}
        condition = request.get("condition")
        if self.spec == "06" and isinstance(condition, str):
            if "Границы явных обращений" not in condition:
                raise LlmGatewayError("DeepSeek response was truncated", sent=sent,
                                      provider={"finish_reason": "length", "usage": {"completion_tokens": 300}})
            verdict = {"code": "UNKNOWN"} if self.ambiguous else matched(fragments=[
                {"text": fragment, "recipient_ids": [speaker]} for speaker, fragment in FRAGMENTS.items()
            ])
            response = json.dumps({**verdict, "basis": "Проверка границ"})
        elif self.spec == "08" and isinstance(condition, str):
            response = json.dumps({"basis": "Явное обращение", **matched(fragments=[
                {"text": request["message"], "recipient_ids": [self.reply_speaker]},
            ])})
        elif self.spec == "08" and (condition or {}).get("passport_rule", {}).get("ID") == "E04_CLARIFY":
            assert request["response_contract"]["details_by_code"] == {"MATCH": {"required": ["speaker_ids"]}}
            assert "allowed_facts" not in condition
            response = json.dumps({"basis": "Рабочий вопрос", **matched(speaker_ids=[self.reply_speaker])})
        else:
            response = self.chat(messages)
        return LlmResponse(content=response, sent=sent, provider={"finish_reason": "stop"})


def command(product_db, as_id, payload, text, gateway):
    operations = payload["ai_operations"]
    return {
        "assessment_situation_id": as_id, "request_id": str(uuid4()), "turn_id": str(uuid4()), "content": text,
        "semantic_adapter": DeepSeekSemanticAdapter(gateway, operation=operations["semantic_decision"]),
        "character_adapter": DeepSeekCharacterAdapter(gateway, operation=operations["character_response"]),
        "connection_factory": product_db,
    }


@pytest.mark.parametrize("ambiguous", [False, True])
def test_retry_spec06_saved_truncation_without_replaying_the_turn(product_db, v04, monkeypatch, ambiguous):
    cycle, session = start_case(product_db, v04[0][0], 6)
    as_id, saved = prepare_and_start(product_db, cycle, session, V04Gateway())
    gateway = RoutingGateway(ambiguous=ambiguous)
    submit = command(product_db, as_id, saved["execution_payload"], "\n".join(FRAGMENTS.values()), gateway)
    with monkeypatch.context() as legacy:
        legacy.setattr(m5_battery_scenario, "_audience_response_truncated", lambda _decision: False)
        with pytest.raises(m5_addressed_scenario.SemanticTurnError, match="SEMANTIC_ADAPTER_ERROR"):
            runtime.submit_turn_detached(**submit)
    with product_db() as db:
        situation = db.execute("SELECT * FROM m5_assessment_situations WHERE assessment_situation_id=%s", (as_id,)).fetchone()
        operation = db.execute("SELECT * FROM m5_turn_operations WHERE request_id=%s", (submit["request_id"],)).fetchone()
        assert runtime.can_retry_saved_battery_turn(db, situation=situation, operation=operation)
    gateway.calls.clear()
    accepted = runtime.submit_turn_detached(**submit)
    replies = [event["payload_json"]["speaker_id"] for event in accepted["events"]]
    assert replies == (["FACILITATOR"] if ambiguous else list(FRAGMENTS))
    assert {call["character"]["character_id"]: call["assessee_turn"]["content"]
            for call in gateway.character_calls} == ({} if ambiguous else FRAGMENTS)
    routes = [call for call in gateway.calls if isinstance(call.get("condition"), str)]
    assert len(routes) == 1 and "Границы явных обращений" in routes[0]["condition"]
    with product_db() as db:
        before = runtime.trace(db, as_id)
    assert sum(str(turn["turn_id"]) == submit["turn_id"] for turn in before["turns"]) == 1
    call_count = len(gateway.calls)
    assert runtime.submit_turn_detached(**submit) == {**accepted, "idempotent": True}
    assert len(gateway.calls) == call_count
    with product_db() as db:
        assert runtime.trace(db, as_id) == before


class C2TransportGateway(RoutingGateway):
    def __init__(self):
        super().__init__(spec="transport")
        self.recipients = ["C2"]
        self.rules = {"E01_DISCUSS": matched(speaker_ids=["C2"])}
        self.fail_limit = True

    def chat_with_trace(self, messages, *, routing_key, **params):
        condition = json.loads(messages[-1]["content"]).get("condition")
        if self.fail_limit and isinstance(condition, dict) and condition.get("passport_rule", {}).get("ID") == "E02_LIMIT":
            sent = {"provider": "deepseek", "endpoint": "https://api.deepseek.com/chat/completions",
                    "model": "deepseek-flash", "parameters": params, "messages": messages}
            raise LlmGatewayError("DeepSeek network failure", sent=sent,
                                  provider={"transport_attempts": [{"attempt": 1, "outcome": "network_error"}]})
        result = super().chat_with_trace(messages, routing_key=routing_key, **params)
        if isinstance(condition, str) or isinstance(condition, dict) and "finish" in condition:
            # A different process can serialize the same factual context with another object-key order.
            user = {**messages[-1], "content": json.dumps(json.loads(messages[-1]["content"]), sort_keys=True)}
            return LlmResponse(content=result.content, sent={**result.sent, "messages": [messages[0], user]},
                               provider=result.provider)
        return result


@pytest.mark.parametrize("recovery", ["success", "legacy_audience", "second_network_failure", "local_preflight"])
def test_spec06_resumes_saved_c2_after_network_failure(product_db, v04, monkeypatch, recovery):
    cycle, session = start_case(product_db, v04[0][0], 6)
    as_id, saved = prepare_and_start(product_db, cycle, session, V04Gateway())
    question = "C2, могут ли двое работников участвовать 14 июня с 14:00 до 18:00?"
    gateway = C2TransportGateway()
    submit = command(product_db, as_id, saved["execution_payload"], question, gateway)

    def retry_allowed():
        with product_db() as db:
            situation = db.execute("SELECT * FROM m5_assessment_situations WHERE assessment_situation_id=%s",
                                   (as_id,)).fetchone()
            operation = db.execute("SELECT * FROM m5_turn_operations WHERE request_id=%s", (submit["request_id"],)).fetchone()
            return runtime.can_retry_saved_battery_turn(db, situation=situation, operation=operation)

    with monkeypatch.context() as prior:
        if recovery == "legacy_audience":
            make_request = DeepSeekSemanticAdapter._request

            def without_routing_context(self, rule, text, context):
                state = context["state"]
                if rule["rule_id"] == "SCENARIO_AUDIENCE":
                    state = {key: value for key, value in state.items() if key != "audience_routing"}
                return make_request(self, rule, text, {**context, "state": state})

            prior.setattr(DeepSeekSemanticAdapter, "_request", without_routing_context)
        with pytest.raises(m5_addressed_scenario.SemanticTurnError, match="SEMANTIC_ADAPTER_ERROR"):
            runtime.submit_turn_detached(**submit)
    assert retry_allowed()
    assert not gateway.character_calls
    gateway.calls.clear()
    if recovery == "second_network_failure":
        with pytest.raises(m5_addressed_scenario.SemanticTurnError, match="SEMANTIC_ADAPTER_ERROR"):
            runtime.submit_turn_detached(**submit)
        assert not retry_allowed()
        with pytest.raises(ValueError, match="M5_SAVED_TURN_RETRY_UNAVAILABLE"):
            runtime.submit_turn_detached(**submit)
        assert not gateway.calls and not gateway.character_calls
        return
    if recovery == "local_preflight":
        def fail_preflight(*_args, **_kwargs):
            raise ValueError("Legacy checkpoint validation failure")

        with monkeypatch.context() as prior:
            prior.setattr(DeepSeekSemanticAdapter, "restore_decision", fail_preflight)
            with pytest.raises(ValueError, match="Legacy checkpoint validation failure"):
                runtime.submit_turn_detached(**submit)
        assert not gateway.calls and retry_allowed()

    gateway.fail_limit = False
    accepted = runtime.submit_turn_detached(**submit)
    reply, = accepted["events"]
    assert reply["payload_json"]["speaker_id"] == "C2"
    assert reply["payload_json"]["recipient_ids"] == ["assessee"]
    recipient, = gateway.character_calls
    assert recipient["character"]["character_id"] == "C2"
    assert recipient["assessee_turn"]["content"] == question
    resumed_rules = [call["condition"]["passport_rule"]["ID"] for call in gateway.calls if "condition" in call]
    assert resumed_rules[0] == "E02_LIMIT"
    call_count = len(gateway.calls)
    with product_db() as db:
        applied = runtime.trace(db, as_id)
        prefix = db.execute("""
            SELECT attempt_no,accepted_result_ref FROM m5_ai_attempts
            WHERE action_key IN (%s,%s) ORDER BY action_key
        """, (submit["request_id"] + ":SCENARIO_CONTROL", submit["request_id"] + ":SCENARIO_AUDIENCE")).fetchall()
    assert len(prefix) == 2 and all(row["attempt_no"] == 1 and row["accepted_result_ref"] for row in prefix)
    assert sum(str(turn["turn_id"]) == submit["turn_id"] for turn in applied["turns"]) == 1
    # Treat the first HTTP response as lost and fetch the same receipt twice.
    for _ in range(2):
        assert runtime.submit_turn_detached(**submit) == {**accepted, "idempotent": True}
    assert len(gateway.calls) == call_count
    with product_db() as db:
        assert runtime.trace(db, as_id) == applied


def test_spec08_clarification_uses_the_speakers_material_scope_without_fact_ids(product_db, v04):
    cycle, session = start_case(product_db, v04[0][0], 8)
    as_id, saved = prepare_and_start(product_db, cycle, session, V04Gateway())
    gateway = RoutingGateway(spec="08")
    for role, question, has_fragment in [
        ("R_AUTHOR", "R_AUTHOR, проверьте границы оценки по актуальному заключению.", True),
        ("R_RECIPIENT", "R_RECIPIENT, подтверждён ли внешний срок запуска?", False),
    ]:
        gateway.reply_speaker = role
        submit = command(product_db, as_id, saved["execution_payload"], question, gateway)
        accepted = runtime.submit_turn_detached(**submit)
        reply, = accepted["events"]
        assert reply["payload_json"]["speaker_id"] == role
        assert reply["payload_json"]["scenario_event_id"] == "E04_CLARIFY"
        request = gateway.character_calls[-1]
        m02, = [item for item in request["character"]["known_facts"] if item.get("MaterialID") == "M02"]
        assert ("[Актуальный профильный фрагмент]" in m02["Текст"]) is has_fragment
        assert not request["context"]["opened_materials"]
        assert runtime.submit_turn_detached(**submit) == {**accepted, "idempotent": True}


def test_fact_based_reply_rejects_empty_foreign_and_unavailable_ids(product_db, v04):
    cycle, session = start_case(product_db, v04[0][0], 1)
    as_id, saved = prepare_and_start(product_db, cycle, session, V04Gateway())
    payload = saved["execution_payload"]
    gateway = RoutingGateway(spec="01")
    for verdict, count in [
        (matched(speaker_ids=["CUSTOMER"], fact_ids=["F01"]), 1),
        ({"code": "UNKNOWN"}, 0),
        (matched(speaker_ids=["CUSTOMER"], fact_ids=["F05"]), 0),
        (matched(speaker_ids=["CUSTOMER"], fact_ids=["F99"]), 0),
        (matched(speaker_ids=["OTHER"], fact_ids=["F01"]), 0),
    ]:
        gateway.rules = {"E02_REPLY": verdict}
        submit = command(product_db, as_id, payload, "Заказчик, уточните, что подтверждено.", gateway)
        accepted = runtime.submit_turn_detached(**submit)
        assert len(accepted["events"]) == count
    gateway.rules = {"E02_REPLY": matched(speaker_ids=["CUSTOMER"], fact_ids=[])}
    submit = command(product_db, as_id, payload, "Какие сведения доступны?", gateway)
    with pytest.raises(m5_addressed_scenario.SemanticTurnError, match="SEMANTIC_OUTPUT_INVALID"):
        runtime.submit_turn_detached(**submit)
    assert len(gateway.character_calls) == 1
