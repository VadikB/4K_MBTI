"""Capture comparable SPEC.03 h1 requests and optionally send only E01_UPDATE."""

import argparse
import json
from pathlib import Path

from Api.cycle_execution_manifest import BATTERY_V07_CASE_PACKAGE, BATTERY_V07_SCENARIO_PACKAGE, ROOT
from Api.m5_battery_contract import load_scenario
from Api.m5_battery_scenario import plan_turn
from Api.m5_passport_generation import load_bank_case
from Api.m5_rule_engine import DeepSeekSemanticAdapter, _call_with_trace


class ReachedUpdate(Exception):
    pass


class CaptureUpdate:
    def __init__(self, adapter, prefix):
        self.adapter = adapter
        self.prefix = prefix

    def decide(self, *, rule, text, turn_id, context):
        key = rule["rule_id"]
        if key == "E01_UPDATE":
            self.rule = rule
            self.messages, self.request = self.adapter._request(rule, text, context)
            raise ReachedUpdate
        # Reuse the two prior observed decisions only to reach the original decision boundary.
        return self.adapter._read_decision(rule, turn_id, self.prefix[key])


def build_comparison(receipt_path: Path):
    receipt = json.loads(receipt_path.read_text())
    turn = receipt["turns"][0]
    calls = [(call, json.loads(call["messages"][1]["content"])) for call in receipt["calls"]
             if call["turn"] == 1 and call["routing_key"].startswith("m5-semantic:")]
    before_call, before = next((call, request) for call, request in calls
                               if isinstance(request["condition"], dict)
                               and request["condition"].get("passport_rule", {}).get("ID") == "E01_UPDATE")
    control, = [call for call, request in calls if "CONTINUE" in request["allowed_codes"]]
    audience, = [call for call, request in calls if "fragments" in
                 request["response_contract"]["details_by_code"].get("MATCH", {}).get("required", ())]
    adapter = DeepSeekSemanticAdapter(operation=receipt["ai_operations"]["semantic_decision"])

    case, _ = load_bank_case("CASE.SPEC.03", ROOT / BATTERY_V07_CASE_PACKAGE)
    design = load_scenario(case, ROOT / BATTERY_V07_SCENARIO_PACKAGE)
    context = before["factual_context"]
    design.update(concrete_materials=context["data"]["public_materials"], concrete_facts={})
    state = {"disclosed_materials": context["state"]["material_ids_already_available"],
             "dialogue_history": context["state"]["prior_turns"]}
    payload = {"case_id": case["case_id"], "runtime_rules": {"battery_scenario": design}, "characters": [
        {"character_id": speaker, "closed_card": {"Имя": role["name"]}}
        for speaker, role in context["state"]["roles"].items()
    ]}
    prefix = {request["condition"]["passport_rule"]["ID"]: call["response"] for call, request in calls
              if isinstance(request["condition"], dict) and "passport_rule" in request["condition"]}
    prefix.update(SCENARIO_CONTROL=control["response"], SCENARIO_AUDIENCE=audience["response"])
    captured = CaptureUpdate(adapter, prefix)
    try:
        plan_turn(payload, state, text=turn["text"], turn_id=turn["turn_id"], semantic=captured, character=None)
    except ReachedUpdate:
        pass
    else:
        raise ValueError("The historical decisions did not reach E01_UPDATE")
    if (captured.messages[0] != before_call["messages"][0]
            or {key: value for key, value in captured.request.items() if key != "condition"}
            != {key: value for key, value in before.items() if key != "condition"}):
        raise ValueError("E01_UPDATE requests differ outside the rule condition")
    # Keep the archived order of context fields as well, so only the condition changes in the probe.
    after_request = {**before, "condition": captured.request["condition"]}
    after = [captured.messages[0], {"role": "user", "content": json.dumps(after_request, ensure_ascii=False)}]
    control_request = {**after_request, "message": "Согласен."}
    agreement = [after[0], {"role": "user", "content": json.dumps(control_request, ensure_ascii=False)}]
    probes = {"before": before_call["messages"], "after": after, "agreement": agreement}
    return adapter, captured.rule, turn["turn_id"], probes, before_call


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path, help="№04 dialogue-SPEC.03-baseline.json")
    parser.add_argument("--llm", action="store_true", help="Send three synthetic requests to deepseek-flash")
    args = parser.parse_args()
    adapter, rule, turn_id, probes, historical = build_comparison(args.receipt)
    result = {"model": adapter.operation["model"], "requests": probes,
              "historical": {"messages_checksum": historical["messages_checksum"],
                             "decision": json.loads(historical["response"])},
              "live": {"status": "NOT_RUN", "reason": "--llm was not requested"}}
    if args.llm and not adapter.gateway.enabled:
        result["live"]["reason"] = "DeepSeek gateway credentials are unavailable"
    elif args.llm:
        result["live"] = {"status": "RUN", "decisions": {}}
        for label, messages in probes.items():
            raw, trace = _call_with_trace(adapter.gateway, messages, operation=adapter.operation,
                                         routing_key=f"p4k09-spec03:{label}")
            decision = adapter._read_decision(rule, turn_id, raw)
            result["live"]["decisions"][label] = {"code": decision.code, "basis": decision.basis,
                                                   "details": decision.details,
                                                   "provider": trace["provider"]}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
