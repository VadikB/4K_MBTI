"""CASES.md v0.3 through PM-03, the controlled gateway, and PostgreSQL PM-04."""
from copy import deepcopy
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from Api.assessment_contexts import confirm_user_context, create_personalized_profile, create_user_context_draft
from Api.m5_battery_preparation import prepare_next
from Api.m5_functional_generation_service import checksum
from Api.m5_functional_tester import _locate_candidate_path
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from Api.m5_scenario_runtime import build_c45, trace
from Api.m6_input_resolver_v2 import resolve as resolve_m6_handoff
from Api.assessment.presentation import participant_trace
from tests.integration.test_m5_battery_bank_db import install_battery
from tests.unit.test_m5_passport_bank import CaptureGateway

pytestmark = pytest.mark.integration
VERSIONS = ("v0.6", "v0.7", "v0.5", "v0.6", "v0.6", "v0.5", "v0.5", "v0.5", "v0.5")


def reference(number):
    return f"CASE.SPEC.{number:02d}", VERSIONS[number - 1]


def synthetic_as(payload):
    design = payload["scenario_contract"]
    return {
        "AssessmentSituationID": str(uuid4()), "Version": "qa.1", "Название": "Согласование рабочего процесса",
        "Применённые замены": [],
        "Материалы": [{"MaterialID": key, "Название": f"Рабочая запись {key}",
                      "Текст": f"Синтетический материал {key}: проверяем только подтверждённые условия."}
                     for key in design["material_ids"]],
        "Активные персонажи": [
            {"CharacterID": key, "Имя": f"Роль {key}", "Текст": f"Позиция персонажа {key}."} for key in design["roles"]
        ],
        "Закрытые фиксированные факты": [
            {"FactID": key, "Текст": f"Закрытая запись {key}: значение {index + 14}."}
            for index, key in enumerate(design["fact_ids"])
        ],
        "IndicatorObservability": [
            {"IndicatorID": target["indicator_id"], "Конкретное условие": target["event_condition"],
             "Форма проявления": target["observable_action"], "Дефект потери": target["validity_risk"],
             "material_refs": ["M01"], "event_refs": [design["events"][0]["id"]],
             "character_refs": [], "authority_refs": ["participant"]}
            for target in payload["normative_indicator_targets"]
        ],
    }


class PreparationGateway(CaptureGateway):
    def chat_with_trace(self, messages, **kwargs):
        routing = kwargs["routing_key"]
        payload = json.loads(next(message["content"] for message in reversed(messages) if message["role"] == "user"))
        if ":generation:" not in routing:
            if "review_package" not in payload:
                return super().chat_with_trace(messages, **kwargs)
            self.calls.append((routing, deepcopy(messages), payload))
            return self.review(routing, payload)
        self.calls.append((routing, deepcopy(messages), payload))
        result = synthetic_as(payload)
        if self.mode in {"repair", "reject"} and (":repair:" not in routing or self.mode == "reject"):
            result["IndicatorObservability"][0]["Форма проявления"] = ""
        # A provider might return an old field after repair. The sealed value
        # always comes from the exact source, before either reviewer sees it.
        result["Стартовые MaterialIDs"] = ["STALE"]
        result["RuntimeBindings"] = {"STALE": {"delivery_id": "M99"}}
        result["События"] = [{"EventID": "STALE"}]
        return SimpleNamespace(content=json.dumps(result, ensure_ascii=False), sent={},
                               provider={"finish_reason": "stop"})

    def review(self, routing, payload):
        definitions = (payload.get("applicability_plan") or {}).get("required_checks") or payload["protected_checks"]
        candidate = payload["candidate_as"]
        checks = []
        for check in definitions:
            paths = check["finding_evidence_sections"]
            path = next((path for path in paths if (found := _locate_candidate_path(candidate, path)) and found[1]),
                        "candidate_as/CaseID")
            checks.append({"check_id": check["check_id"], "status": "PASS", "reason": "Ответ тестового шлюза",
                           "evidence_paths": [path], "findings": [],
                           "adversarial_review": {"candidate_conflicts": [], "resolution": f"Проверено {path}"}})
        return self.review_response(routing, payload, checks)

    def review_response(self, routing, payload, checks):
        return SimpleNamespace(
            content=json.dumps({"candidate_checksum": payload["candidate_checksum"], "checks": checks}, ensure_ascii=False),
            sent={}, provider={"finish_reason": "stop"},
        )


class TurnGateway:
    enabled = True

    def __init__(self, rules, *, control, recipients=(), responses=None, fragments=None):
        self.rules = rules
        self.control = control
        self.recipients = recipients
        self.responses = responses or {}
        self.fragments = fragments
        self.character_calls = []

    def chat(self, messages, **kwargs):
        data = json.loads(messages[-1]["content"])
        if "character" in data:
            self.character_calls.append(data)
            speaker = data["character"]["character_id"]
            return json.dumps({"response": self.responses.get(speaker, f"{speaker}: это пока не подтверждено.")})
        condition = data["condition"]
        if isinstance(condition, str):
            details = {"fragments": self.fragments or [
                {"text": data["message"], "recipient_ids": list(self.recipients)}
            ]}
            result = {"code": "MATCH", "details": details}
        elif "actual_replies" in data["factual_context"]["data"]:
            result = self.rules.get("@after_replies", {"code": "CONTINUE"})
        elif "finish" in condition:
            result = {"code": self.control}
        elif "participant_trigger" in condition:
            result = self.rules.get("E01_UPDATE", {"code": "NO_MATCH"})
        elif "follow_up" in condition:
            result = self.rules.get("@follow_up:" + condition["event_id"], {"code": "NO_MATCH"})
        elif "reply_evidence" in condition:
            result = self.rules.get("@opened:" + condition["event_id"], {"code": "NO_MATCH"})
        elif "effect" in condition:
            result = self.rules.get("@confirmed:" + condition["event_id"], {"code": "NO_MATCH"})
        elif "passport_rule" not in condition:
            result = self.rules.get("@accepted", {"code": "NO_MATCH"})
        else:
            result = self.rules.get(condition["passport_rule"]["ID"], {"code": "NO_MATCH"})
        return json.dumps({"basis": "Управляемый ответ тестового шлюза", **result}, ensure_ascii=False)


def matched(**details):
    return {"code": "MATCH", **({"details": details} if details else {})}


def ids(events, kind=None):
    return [item["payload_json"].get("scenario_event_id") for item in events
            if kind is None or item["event_type"] == kind]
