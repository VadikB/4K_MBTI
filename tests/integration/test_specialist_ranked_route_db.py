"""Published Specialist 2.2, three profile controls and the public start path."""

import json
import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import auth_service, m7_cycle_planner, org_access, routes
from Api import product_cycle_preparation_queue as preparation
from Api import web_session_service as sessions
from Api.llm import deepseek_gateway
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from tests.integration.test_m5_spec02_v010_product_db import (
    candidate_program, confirm_profile, create_assignment, prepare_and_open, release_db,  # noqa: F401
)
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


@pytest.mark.integration
@pytest.mark.parametrize(("name", "excluded", "count", "alarm"), [
    ("full", set(), 39, False),
    ("without-spec09", {SPEC09}, 39, True),
    ("without-spec02", {SPEC02}, 32, True),
])
def test_published_program_ranks_only_cases_with_new_targets(
    release_db, candidate_program, monkeypatch, name, excluded, count, alarm,
):
    organization, admin = candidate_program
    with release_db() as connection:
        participant = connection.execute(
            "INSERT INTO users(email,full_name) VALUES(%s,%s) RETURNING id",
            (f"ranked-{name}@example.test", "Синтетический участник"),
        ).fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
            VALUES(%s,%s,'member','admin_add')""", (organization, participant))
        publisher = connection.execute(
            "SELECT id FROM users WHERE email=%s", (LOCAL_SUPERADMIN_EMAIL,),
        ).fetchone()["id"]
    for module in (routes, preparation, sessions, auth_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    monkeypatch.setattr(org_access, "configured_superadmin_emails", lambda: {LOCAL_SUPERADMIN_EMAIL})
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    gateway = RouteVariantGateway(excluded)
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)
    source = PROFILES["sales"]["user_context"]
    answers = {
        "answer_1": source["regular_tasks"] if SPEC02 not in excluded else "Веду реестр рабочих заявок и сверяю комплектность.",
        "answer_2": source["decision_situations"] if SPEC02 not in excluded else "Переношу в карточку принятое решение.",
        "answer_3": source["constraints_and_interactions"] if SPEC02 not in excluded else "Итог утверждает руководитель.",
    }
    if SPEC09 not in excluded:
        answers["answer_1"] += " " + WORK_09
        answers["answer_3"] += " " + AUTHORITY_09
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as organizer, TestClient(app) as client, TestClient(app) as superadmin:
        for http, user in ((organizer, admin), (client, participant), (superadmin, publisher)):
            http.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(user))
        assignment = create_assignment(organizer, organization, participant)
        acquaintance = confirm_profile(client, participant, answers)
        cycle, runtime = prepare_and_open(client, acquaintance)
        with release_db() as connection:
            plan = m7_cycle_planner.read_plan(connection, cycle)["plan"]
        snapshot = plan["pilot_plan_binding"]["admission_snapshot"]
        requirements = snapshot["review"]["payload"]["route_requirements"]
        assert requirements == {"minimum_target_count": 39, "required_target_ids": requirements["required_target_ids"]}
        assert plan["specialist_preparation_policy_ref"]["version"] == "1.2"
        coverage = plan["route_coverage"]
        expected = set(FULL_ROUTE) if SPEC02 not in excluded else set(FULL_ROUTE) - {SPEC02} | {SPEC09}
        assert set(coverage["selected_case_ids"]) == expected
        assert len(coverage["selected_case_ids"]) == runtime["participant_progress"]["planned_total"] == 8
        assert coverage["available_required_target_count"] == count
        if count == 39:
            assert coverage["selected_case_ids"] == FULL_ROUTE
        assert coverage["alarm_required"] is alarm
        omitted, = coverage["excluded_cases"]
        assert omitted["case_id"] == (SPEC02 if SPEC02 in excluded else SPEC09)
        assert omitted["reason_code"] == ("case_profile_data_insufficient" if excluded else "targets_already_covered")
        support = "/users/admin/support/preparation"
        listing = payload(superadmin.get(support, params={"organization_id": organization}))
        rows = [item for item in listing["items"] if item.get("assignment_id") == assignment]
        assert bool(rows) is alarm
        details = [payload(superadmin.get(f"{support}/{row['reference']}")) for row in rows]
        if alarm:
            route, = [row for row in details if row["kind"] == "route"]
            deficit, = [row for row in details if row["kind"] == "deficit"]
            assert route["outcome"] == "started" and deficit["case_id"] == omitted["case_id"]
            assert route["coverage"]["available_required_target_count"] == count
        if directory := os.getenv("SPECIALIST_ROUTE_VARIANTS_EVIDENCE"):
            folder = Path(directory)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{name}.json").write_text(json.dumps({
                "scope": "LOCAL_CONTROLLED", "assignment_id": assignment, "cycle_id": cycle,
                "policy_ref": plan["specialist_preparation_policy_ref"], "requirements": requirements,
                "coverage": coverage, "alarms": details,
            }, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
