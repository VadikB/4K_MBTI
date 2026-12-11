"""Seven Situation route and M8 from one public Specialist assignment."""
import json
import os
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfReader

from Api import auth_service, cycle_review_store, m5_scenario_runtime, org_access, routes
from Api import web_session_service as sessions
from Api.llm import deepseek_gateway
from Api.m5_case_runtime import checksum
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from Api.m6_assessment_worker import run_request as run_assessment
from Api.m6_assessment_repository import read_result
from Api.m6_cycle_aggregation_repository import read_latest_for_cycle
from Api.m6_repository import read_analysis
from Api.m6_worker_v2 import run_request as run_evidence
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from tests.integration.test_m5_battery_scenario_db import TurnGateway, matched
from tests.integration.test_m5_battery_v06_scenarios_db import ControlledV06Gateway
from tests.integration.test_m5_spec02_v010_product_db import confirm_profile, create_assignment, release_db
from tests.integration.test_m10_product_path_db import AssessmentGateway, EvidenceGateway, RecordedAdmissionGateway
from tests.integration.test_task6_processing_status_db import payload

EXCLUDED = {"CASE.SPEC.02", "CASE.SPEC.09"}
SHORT_ROUTE = [
    ("CASE.SPEC.03", "v0.6-pilot.1"),
    ("CASE.SPEC.04", "v0.8-pilot.1"),
    ("CASE.SPEC.07", "v0.7-pilot.1"),
    ("CASE.SPEC.05", "v0.7-pilot.1"),
    ("CASE.SPEC.01", "v0.8-pilot.1"),
    ("CASE.SPEC.06", "v0.6-pilot.1"),
    ("CASE.SPEC.08", "v0.7-pilot.1"),
]
UNREACHABLE = {"K1.I06", "K1.I09", "K4.I03", "K4.I05", "K4.I12", "K4.I13", "K4.I14", "K4.I16", "K4.I17"}
ANSWER = ("Проверю актуальную версию по карточке и уточню неподтверждённое у владельца. "
          "Согласование и исполнение пока открыты. Сдаю эту запись как итог.")
OBSERVED_INDICATOR = "K4.I02"
OBSERVED_QUOTE = ("Пробная запись подтверждает, что запись удалось создать на тестовом участке. "
                  "Статистика использования и мнение владельца требуют отдельной сверки.")


class ShortRouteGateway(ControlledV06Gateway):
    def chat(self, messages, **kwargs):
        body = json.loads(messages[-1]["content"])
        routing = kwargs["routing_key"]
        empty_evidence = {
            case: {key: {**dict.fromkeys(rule["components"], []), "contradiction": []}
                   for key, rule in criteria.items()}
            for case, criteria in body["cases"].items()
        }
        if routing.startswith("m5-specialist-profile-evidence:"):
            assert set(body["cases"]) == EXCLUDED
            self.confirmed_context = {row["path"]: row["text"] for row in body["profile"]}
            assert set(self.confirmed_context) == {
                "user_context/regular_tasks", "user_context/decision_situations",
                "user_context/constraints_and_interactions",
            }
            return json.dumps({"cases": empty_evidence})

        assert routing.startswith("m5-specialist-profile-verification:")
        case, = body["cases"]
        assert case in EXCLUDED and routing.endswith(f":{case}")
        assert body["fragment_selection"] == "zero_based_indices"
        assert body["source_context"] == self.confirmed_context
        assert body["evidence"] == empty_evidence
        return json.dumps({"cases": {case: {"same_example": False, "criteria": empty_evidence[case]}}})

    def chat_with_trace(self, messages, **kwargs):
        response = super().chat_with_trace(messages, **kwargs)
        if ":generation:" in kwargs["routing_key"]:
            request = json.loads(messages[-1]["content"])
            if "situation_supplement_contract" in request:
                response.content = json.dumps({"candidate_as": json.loads(response.content), "supplements": []},
                                              ensure_ascii=False)
        return response


class QuotedEvidenceGateway(EvidenceGateway):
    def chat(self, messages, **kwargs):
        body = json.loads(messages[-1]["content"])
        result = json.loads(super().chat(messages, **kwargs))
        turn = next((row for row in body["turns"] if row["speaker_type"] == "assessee"
                     and OBSERVED_QUOTE in row["content"]), None)
        if turn is not None:
            criterion = next(row for row in body["criteria"] if row["id"] == OBSERVED_INDICATOR)
            fragment = {"id": "test-fragment", "turn_id": turn["turn_id"], "quote": OBSERVED_QUOTE}
            if body["schema_version"] == 1:
                fragment.update(start=0, end=len(OBSERVED_QUOTE))
            result["fragments"] = [fragment]
            result["signals"] = [{"id": "test-signal", "fragment_id": fragment["id"],
                                  "observation": "Ограничил вывод данными пробной записи.",
                                  "form_description": "Письменное обоснование", "context_refs": []}]
            evidence = {
                "id": "test-evidence", "indicator_id": OBSERVED_INDICATOR, "m2_version": criterion["m2_version"],
                "type": "Simple", "interpretation": "Определил границы наблюдаемого факта.",
                "bs_ids": ["test-signal"], "fragment_ids": [fragment["id"]],
                "ordered_turn_ids": [turn["turn_id"]], "context_refs": [], "limitations": [],
            }
            if body["schema_version"] < 3:
                evidence["attribution"] = {
                    "function": criterion["function"], "product": criterion["product"],
                    "evidence_pattern": criterion["evidence_pattern"], "boundaries": criterion["boundary"],
                }
            result["evidence"] = [evidence]
            bundle = next(row for row in result["bundles"] if row["indicator_id"] == OBSERVED_INDICATOR)
            bundle["evidence_ids"] = [evidence["id"]]
        return json.dumps(result, ensure_ascii=False)


class ShortRouteAssessmentGateway(AssessmentGateway):
    def __init__(self, opportunities):
        self.opportunities = opportunities

    def chat(self, messages, **kwargs):
        body = json.loads(messages[-1]["content"])
        result = json.loads(super().chat(messages, **kwargs))
        observed = next((row for row in body["evidence_analysis"]["evidence"] if row["id"] == "test-evidence"), None)
        available = self.opportunities[body["material"]["handoff_ref"]["id"]]
        for target in result["targets"]:
            indicator = target["indicator_id"]
            if observed and indicator == OBSERVED_INDICATOR:
                assert indicator in available
                criterion = next(row for row in body["material"]["criteria"] if row["id"] == indicator)
                target.update(outcome="L1", descriptor_basis=criterion["levels"]["L1"],
                              rationale="Участник выделил факт и отделил от него вывод об использовании.",
                              refs=[{"kind": "evidence", "id": observed["id"], "meaning": "Сохранённая цитата участника"}])
            else:
                opportunity = indicator in available
                reason = "Самостоятельное действие по этому критерию не выделено в итоговом ответе."
                if not opportunity:
                    reason = "В диалоге не возникло условие наблюдения по этому критерию."
                target.update(status="ASSESSED" if opportunity else "NO_ASSESSMENT",
                              outcome="INSUFFICIENT_EVIDENCE" if opportunity else None, descriptor_basis=None,
                              opportunity="PRESENT" if opportunity else "ABSENT", opportunity_basis=reason,
                              rationale=reason, refs=[], uncertainty={
                                  "missing_or_conflicting_feature": reason,
                                  "impact": "Уровень по этому индикатору в контрольном прогоне не установлен.",
                                  "clarification_needed": "В ходе этой ситуации дальнейшее действие не предъявлено.",
                                  "resolution_information": [], "requires_new_independent_action": True,
                              })
        return json.dumps(result, ensure_ascii=False)
