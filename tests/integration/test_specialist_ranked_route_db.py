"""Published Specialist 2.2, three profile controls and the public start path."""

import json
import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import auth_service, org_access, routes
from Api import web_session_service as sessions
from Api.llm import deepseek_gateway
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from tests.integration.test_m5_spec02_v010_product_db import confirm_profile, create_assignment, release_db
from tests.integration.test_specialist_short_route_db import ShortRouteGateway
from tests.integration.test_task6_processing_status_db import payload
from tests.spec02_v010_fixture import PROFILES, WorkTaskGateway
from tests.unit.test_specialist_program_route import FULL_ROUTE, SPEC02, SPEC09


WORK_09 = "Лично оцениваю пробный коммерческий расчёт будущего коллеги: проверяю источники и обоснование цены."
AUTHORITY_09 = "Рекомендую кандидата руководителю продаж, который принимает решение о найме."


class RouteVariantGateway(ShortRouteGateway):
    def __init__(self, excluded):
        super().__init__()
        self.spec02 = WorkTaskGateway("sales")
        self.excluded = excluded

    def chat(self, messages, **kwargs):
        routing = kwargs["routing_key"]
        if routing.startswith(("m5-work-task:", "m5-work-task-verification:")):
            return self.spec02.chat(messages, **kwargs)
        request = json.loads(messages[-1]["content"])
        if routing.startswith("m5-specialist-profile-evidence:"):
            candidates = json.loads(self.spec02.chat(messages, **kwargs))["cases"]
            for case in self.excluded:
                for group in candidates[case].values():
                    for component in group:
                        group[component] = []
            if SPEC09 not in self.excluded:
                sources = {row["field"]: row for row in request["profile"]}
                for criterion, field, quote in (("work", "regular_tasks", WORK_09),
                                                ("authority", "constraints_and_interactions", AUTHORITY_09)):
                    source = sources[field]
                    assert quote in source["text"]
                    for component in candidates[SPEC09][criterion]:
                        if component != "contradiction":
                            candidates[SPEC09][criterion][component] = [
                                {"field": field, "path": source["path"], "quote": quote},
                            ]
            return json.dumps({"cases": candidates}, ensure_ascii=False)
        assert routing.startswith("m5-specialist-profile-verification:")
        return json.dumps({"cases": {
            case: {"same_example": case not in self.excluded,
                   "criteria": {criterion: {component: list(range(len(fragments))) for component, fragments in group.items()}
                                for criterion, group in evidence.items()}}
            for case, evidence in request["evidence"].items()
        }})

    def chat_with_trace(self, messages, **kwargs):
        request = json.loads(messages[-1]["content"])
        if (request.get("case") or request.get("candidate_as") or {}).get("CaseID") == SPEC02:
            return self.spec02.chat_with_trace(messages, **kwargs)
        return super().chat_with_trace(messages, **kwargs)
