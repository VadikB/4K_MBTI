"""Проверки разделения общего и личного фрагментов в планировщике M5."""

import json

import pytest

from Api.llm.deepseek_gateway import LlmGatewayError, LlmResponse
from Api.m5_battery_scenario import plan_turn, supports_compact_audience
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from tests.unit.test_p4k12_addressing import ControlledGateway, capture_receipt, scenario


pytestmark = pytest.mark.unit
PUBLIC = "Всем: согласуйте график,"
PRIVATE_FACT = "Резервная смена доступна только утром."
PRIVATE = f"лично C1: {PRIVATE_FACT}"
ROLES = ["C1", "C2", "C3"]


class RoutingGateway(ControlledGateway):
    def __init__(self, fragments, selected, truncate):
        super().__init__(fragments, "MATCH", {
            "E02_TRANSFER": {"recipient_ids": [selected], "text": PRIVATE_FACT},
            "E03_REPLY": {"speaker_ids": [selected]},
        }, "Могу проверить график в своей части.")
        self.truncate = truncate

    def chat_with_trace(self, messages, *, routing_key, **parameters):
        request = json.loads(messages[-1]["content"])
        sent = {"provider": "deepseek", "model": "deepseek-flash", "parameters": parameters,
                "endpoint": "https://api.deepseek.com/chat/completions", "messages": messages}
        if self.truncate and isinstance(request.get("condition"), str):
            self.truncate = False
            self.audience.append(request)
            raise LlmGatewayError("Controlled truncation", sent=sent, provider={"finish_reason": "length"})
        return LlmResponse(content=self.chat(messages), sent=sent, provider={"finish_reason": "stop"})


@pytest.mark.parametrize("truncate", [False, True], ids=["ordinary", "compact-after-length"])
@pytest.mark.parametrize("verified", [False, True], ids=["conflicting", "separate"])
def test_spec03_separates_private_clause_in_both_audience_paths(truncate, verified, request):
    payload, state = scenario(3)
    assert supports_compact_audience(payload)
    text = f"{PUBLIC} {PRIVATE}"
    fragments = ([{"text": PUBLIC, "recipient_ids": ROLES}, {"text": PRIVATE, "recipient_ids": ["C1"]}]
                 if verified else [{"text": text, "recipient_ids": ROLES}])
    selected = "C1" if verified else "C2"
    gateway = RoutingGateway(fragments, selected, truncate)
    plan = plan_turn(payload, state, text=text, turn_id="private-branch",
                     semantic=DeepSeekSemanticAdapter(gateway), character=DeepSeekCharacterAdapter(gateway))
    capture_receipt(request, plan, gateway)

    if truncate:
        assert plan.decisions["SCENARIO_AUDIENCE"][1].ai_trace["provider"]["finish_reason"] == "length"
        assert plan.decisions["SCENARIO_AUDIENCE_RETRY"][1].code == "MATCH"
    else:
        assert plan.decisions["SCENARIO_AUDIENCE"][1].code == "MATCH"
        assert "SCENARIO_AUDIENCE_RETRY" not in plan.decisions
    assert all(PRIVATE_FACT not in text[item["start"]:item["end"]] or item["recipient_ids"] == ["C1"]
               for item in plan.fragments)
    assert all(PRIVATE_FACT not in request["assessee_turn"]["content"]
               or request["character"]["character_id"] == "C1" for request in gateway.character)
    if verified:
        assert [(text[item["start"]:item["end"]], item["recipient_ids"]) for item in plan.fragments] == [
            (PUBLIC, ROLES), (PRIVATE, ["C1"]),
        ]
        assert [(key, transfer.recipient_ids, transfer.text) for key, transfer in plan.transfers] == [
            ("E02_TRANSFER", ("C1",), PRIVATE_FACT),
        ]
    else:
        assert not plan.transfers


def test_qualified_vocative_remains_one_private_fragment():
    payload, state = scenario(3)
    text = "C1, лично вам: резервную дату ещё уточняют."
    gateway = RoutingGateway([{"text": text, "recipient_ids": ["C1"]}], "C1", False)
    plan = plan_turn(payload, state, text=text, turn_id="private-vocative",
                     semantic=DeepSeekSemanticAdapter(gateway), character=DeepSeekCharacterAdapter(gateway))
    assert plan.fragments == [{"start": 0, "end": len(text), "recipient_ids": ["C1"]}]
    assert gateway.character[0]["assessee_turn"]["content"] == text
