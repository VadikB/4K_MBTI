"""Preparation failures, review decisions and route exclusions observed over HTTP."""

import json
import os
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import assessment_start_readiness, auth_service, m5_scenario_runtime, m7_cycle_planner, org_access
from Api import preparation_observation, routes
from Api import product_cycle_preparation_queue as preparation
from Api import web_session_service as sessions
from Api.llm import deepseek_gateway
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from tests.context_case_review_fixture import context_reply
from tests.integration.test_m5_battery_scenario_db import TurnGateway
from tests.integration.test_m5_spec02_v010_product_db import (
    candidate_program, confirm_profile, create_assignment, release_db,  # noqa: F401
)
from tests.integration.test_m7_cycle_planner_db import admit_case, db as planner_db, setup as planner_setup  # noqa: F401
from tests.integration.test_p4k06_supplements_db import DECISION, LIMITS, WORK, TurnoverGateway
from tests.integration.test_specialist_short_route_db import ShortRouteGateway, _resolve_interim_for_finish
from tests.integration.test_task6_processing_status_db import payload
from tests.spec02_v010_fixture import PROFILES, WorkTaskGateway
from scripts.build_m5_case_package import OUTPUT as PLANNER_FIXTURE


pytestmark = pytest.mark.integration
SPEC02 = "CASE.SPEC.02"
SPEC03 = "CASE.SPEC.03"
PREPARE = "/users/assessment/cycles/prepare"
START = "/users/assessment/cycles/start"
SUPPORT = "/users/admin/support/preparation"
KEY = "p4k07-admission"
SKILLS = ["K1", "K2", "K3", "K4"]
PROHIBITION = "Рабочие варианты не сравниваю. Переношу в журнал только решение руководителя."


def receipt(name, data):
    if directory := os.getenv("P4K07_EVIDENCE"):
        path = Path(directory) / f"{name}.json"
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


class ProfileGateway(ShortRouteGateway):
    def __init__(self, *, contradicted):
        super().__init__()
        self.contradicted = contradicted
        self.generated = []

    def chat(self, messages, **kwargs):
        response = json.loads(super().chat(messages, **kwargs))
        if self.contradicted and kwargs["routing_key"].endswith(f":{SPEC02}"):
            data = json.loads(messages[-1]["content"])
            path = "user_context/regular_tasks"
            assert data["source_context"][path] == PROHIBITION
            response["cases"][SPEC02]["context_contradictions"] = {
                "work": [{"field": "regular_tasks", "path": path, "quote": PROHIBITION}]
            }
        return json.dumps(response, ensure_ascii=False)

    def chat_with_trace(self, messages, **kwargs):
        key = kwargs["routing_key"]
        if ":context-case:" in key:
            return context_reply(messages, classify=lambda sources, stage: None)
        if ":generation:" in key:
            self.generated.append(key)
        return super().chat_with_trace(messages, **kwargs)


class WorkTaskFailureGateway(WorkTaskGateway):
    def __init__(self, *, attempts):
        super().__init__("sales")
        self.budget = deepseek_gateway.OperationBudget(attempts, 60)
        self.work_task_calls = []

    def operation_budget(self, key):
        assert key == f"m5-work-task:{KEY}"
        return self.budget

    def chat_with_trace(self, messages, *, operation_budget, **kwargs):
        assert operation_budget is self.budget
        operation_budget.reserve()
        return SimpleNamespace(content=self.chat(messages, **kwargs))

    def chat(self, messages, **kwargs):
        key = kwargs["routing_key"]
        if key == f"m5-work-task:{KEY}:reference-retry":
            fields = json.loads(messages[-1]["content"])["invalid_evidence_fields"]
            assert fields == ["object"]
            self.work_task_calls.append("reference-retry")
            return json.dumps({"evidence": {"object": "unbound"}})
        assert not key.startswith("m5-work-task-verification:")
        response = super().chat(messages, **kwargs)
        if key == f"m5-work-task:{KEY}":
            self.work_task_calls.append("selection")
            response = json.loads(response)
            response["task"]["evidence"]["object"] = "unbound"
            return json.dumps(response)
        return response


@pytest.fixture
def clients(release_db, candidate_program, monkeypatch):
    organization, administrator = candidate_program
    with release_db() as connection:
        participant = connection.execute("INSERT INTO users(email,full_name) VALUES(%s,%s) RETURNING id",
            ("p4k07-admission@example.test", "Синтетический участник")).fetchone()["id"]
        connection.execute("INSERT INTO organization_memberships(organization_id,user_id,role,admission_source) "
            "VALUES(%s,%s,'member','admin_add')", (organization, participant))
        publisher = connection.execute("SELECT id FROM users WHERE email=%s", (LOCAL_SUPERADMIN_EMAIL,)).fetchone()["id"]
    for module in (routes, preparation, sessions, auth_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    monkeypatch.setattr(org_access, "configured_superadmin_emails", lambda: {LOCAL_SUPERADMIN_EMAIL})
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as admin, TestClient(app) as client, TestClient(app) as support:
        for http, user in ((admin, administrator), (client, participant), (support, publisher)):
            http.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(user))
        yield admin, client, support, organization, participant


def prepare(client):
    command = {"idempotency_key": KEY, "selected_skills": SKILLS}
    assert payload(client.post(PREPARE, json=command), 202)["operation_id"] == KEY
    worker = preparation.product_cycle_preparation_queue
    job = worker._claim()
    assert job["operation_id"] == KEY
    worker._process(job)
    status = payload(client.get(f"{PREPARE.rsplit('/', 1)[0]}/preparation/{KEY}"))
    assert payload(client.post(PREPARE, json=command), 202)["operation_id"] == KEY
    assert worker._claim() is None
    return status


def support_items(support, organization):
    return payload(support.get(SUPPORT, params={"organization_id": organization}))["items"]


@pytest.mark.parametrize(("contradicted", "fit", "reason"), [
    (False, "clarification_required", "case_profile_data_insufficient"),
    (True, "incompatible", "case_not_applicable"),
])
def test_profile_exclusion_keeps_reason_and_selects_first_admitted_case(
    release_db, clients, monkeypatch, contradicted, fit, reason,
):
    admin, client, support, organization, participant = clients
    gateway = ProfileGateway(contradicted=contradicted)
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)
    assignment = create_assignment(admin, organization, participant)
    answers = {"answer_1": PROHIBITION if contradicted else "Веду журнал карточек.",
               "answer_2": "Отмечаю полноту записей.",
               "answer_3": "Решение утверждает руководитель."}
    questionnaire = confirm_profile(client, participant, answers)
    before = payload(client.get(questionnaire))
    status = prepare(client)
    assert status["status"] == "completed", status
    saved = payload(client.get(questionnaire))
    cycle = saved["prepared_plan"]["cycle_id"]
    opened = payload(client.post(START, json={"cycle_id": cycle, "idempotency_key": "p4k07-open"}), 201)
    replayed = payload(client.post(START, json={"cycle_id": cycle, "idempotency_key": "p4k07-open"}), 201)
    situation = opened["runtime"]["current_situation"]["assessment_situation_id"]
    assert replayed["runtime"]["current_situation"]["assessment_situation_id"] == situation
    assert len(gateway.generated) == 1
    with release_db() as connection:
        plan = m7_cycle_planner.read_plan(connection, cycle)
        coverage = plan["plan"]["route_coverage"]
        issue = next(item for item in plan["plan"]["catalog"] if item["case_id"] == SPEC02)["profile_fit"]
        selected = connection.execute("""SELECT p.case_id,p.position_no FROM m7_route_positions p
            JOIN m5_assessment_situations s ON s.id=p.current_as_db_id WHERE s.assessment_situation_id=%s""",
            (situation,)).fetchone()
        counts = connection.execute("""SELECT count(DISTINCT c.id) AS cycles, count(s.id) AS situations
            FROM m5_cycles c LEFT JOIN m5_assessment_situations s ON s.cycle_db_id=c.id WHERE c.assignment_id=%s""",
            (assignment,)).fetchone()
    assert issue["status"] == fit and issue["stage"] == "18/profile_fit"
    assert {item["status"] for item in issue["issues"]} >= {"contradicted" if contradicted else "unspecified"}
    assert selected == {"case_id": SPEC03, "position_no": 1}
    assert counts == {"cycles": 1, "situations": 1}
    assert coverage["available_required_target_count"] == 30
    exclusion = next(row for row in coverage["excluded_cases"] if row["case_id"] == SPEC02)
    assert {"reason_code": reason, "status": fit}.items() <= exclusion.items()
    items = support_items(support, organization)
    deficit, = [item for item in items if item["kind"] == "deficit" and item["case_id"] == SPEC02]
    detail = payload(support.get(f"{SUPPORT}/{deficit['reference']}"))
    assert detail["preparation_reference"] == preparation_observation.reference("cycle", KEY)
    assert detail["outcome"] == "excluded" and detail["selection"] == {
        "status": fit, "reason_code": reason, "stage": "18/profile_fit",
    }
    assert {item["reference"] for item in items} == {item["reference"] for item in support_items(support, organization)}
    assert before["readiness"]["briefing"]["questions"] == saved["readiness"]["briefing"]["questions"]
    receipt(f"profile-{fit}", {"operation_id": KEY, "cycle_id": cycle, "situation_id": situation,
        "selected": selected, "outcome": detail["outcome"], "selection": detail["selection"],
        "first_http": 201, "required_targets": coverage["required_target_count"],
        "reachable_targets": coverage["available_required_target_count"], "counts": counts})


@pytest.mark.parametrize(("attempts", "reason"), [(1, "OPERATION_ATTEMPT_LIMIT"),
    (2, "M5_BATTERY_WORK_TASK_EVIDENCE_INVALID")])
def test_work_task_technical_failure_is_not_projected_as_profile_deficit(
    release_db, clients, monkeypatch, attempts, reason,
):
    admin, client, support, organization, participant = clients
    gateway = WorkTaskFailureGateway(attempts=attempts)
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)
    assignment = create_assignment(admin, organization, participant)
    source = PROFILES["sales"]["user_context"]
    acquaintance = confirm_profile(client, participant, {"answer_1": source["regular_tasks"],
        "answer_2": source["decision_situations"], "answer_3": source["constraints_and_interactions"]})
    status = prepare(client)
    assert status["status"] == "failed" and status["retry_allowed"] is False, status
    assert gateway.budget.used == attempts and len(gateway.work_task_calls) == attempts
    assert not payload(client.get(acquaintance)).get("prepared_plan")
    with release_db() as connection:
        operation = connection.execute("""SELECT error_code,error_message,result_json,attempts FROM
            product_cycle_preparation_operations WHERE operation_id=%s""", (KEY,)).fetchone()
        assert not connection.execute("SELECT 1 FROM m5_cycles WHERE assignment_id=%s", (assignment,)).fetchone()
    assert operation["error_message"] == reason and operation["attempts"] == 1
    assert operation["result_json"] == {"stage": "18/work_task"}
    projected = support_items(support, organization)
    assert not any(item.get("kind") in {"route", "deficit"} for item in projected)
    receipt(f"work-task-{attempts}", {"operation_id": KEY, "stage": operation["result_json"]["stage"],
        "technical_code": reason, "operation_error": operation["error_code"], "model_attempts": attempts,
        "cycles": 0, "situations": 0, "public": status, "route_or_deficit_alarm": False})


@pytest.mark.parametrize("mode", ["standard", "advisory"])
@pytest.mark.parametrize("variant", ["invalid-envelope", "negative-review"])
def test_first_as_respects_server_and_review_decisions(release_db, clients, monkeypatch, mode, variant):
    admin, client, _, organization, participant = clients
    invalid = variant == "invalid-envelope"
    gateway = TurnoverGateway(bare_first=invalid, bare_on_retry=invalid,
        negative_control=None if invalid else "unsupported_advantage")
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)
    assignment = create_assignment(admin, organization, participant, situation_review_mode=mode,
                                   activity_description="Компания обслуживает производственное оборудование.")
    confirm_profile(client, participant, {"answer_1": WORK, "answer_2": DECISION, "answer_3": LIMITS})
    status = prepare(client)
    allowed = mode == "advisory" and not invalid
    assert status["status"] == ("completed" if allowed else "failed"), status
    with release_db() as connection:
        operation = connection.execute("""SELECT error_code,result_json,attempts FROM
            product_cycle_preparation_operations WHERE operation_id=%s""", (KEY,)).fetchone()
        cycle, = connection.execute("SELECT id,cycle_id,execution_manifest_json FROM m5_cycles WHERE assignment_id=%s",
                                    (assignment,)).fetchall()
        appearances = connection.execute("SELECT execution_payload_json FROM m5_assessment_situations WHERE cycle_db_id=%s",
                                         (cycle["id"],)).fetchall()
    cycle_id = str(cycle["cycle_id"])
    assert cycle["execution_manifest_json"]["runtime_refs"]["situation_review"] == {"version": "1", "mode": mode}
    assert operation["attempts"] == 1 and len(gateway.generation_calls) == 2
    if invalid:
        assert not gateway.review_calls and operation["result_json"]["stage"] == "functional_materials"
        assert operation["error_code"] == "M5_SPECIALIST_SUPPLEMENT_RECEIPT_INVALID"
        decision = operation["result_json"]["supplement_failure"]
    else:
        assert gateway.review_calls
        trace = (appearances[0]["execution_payload_json"]["ai_operations"]["functional_personalization"]
                 if allowed else operation["result_json"]["generated"])
        assert trace["repair"]["outcome"] == "UNCHANGED_CANDIDATE"
        decision = trace["admission_decision"]
        assert decision["server_failures"] == [] and decision["standard"]["admitted"] is False
        assert decision["actual"] == {"admitted": allowed,
            "reason": "ADVISORY_REVIEW" if allowed else "STANDARD_REVIEW_BLOCKED"}
    assert len(appearances) == int(allowed)
    started = client.post(START, json={"cycle_id": cycle_id, "idempotency_key": "p4k07-mode-open"})
    assert started.status_code == (201 if allowed else 409)
    if allowed:
        runtime = started.json()["runtime"]
        assert runtime["cycle_id"] == cycle_id and runtime["current_situation"]["status"] == "active"
    receipt(f"first-{variant}-{mode}", {"operation_id": KEY, "cycle_id": cycle_id, "mode": mode,
        "decision": decision, "generation_calls": len(gateway.generation_calls), "review_calls": len(gateway.review_calls),
        "saved_as": len(appearances), "start_http": started.status_code})


class NextGateway(ShortRouteGateway):
    def __init__(self, variant):
        super().__init__()
        self.variant = variant
        self.active = False
        self.next_generations = []
        self.next_reviews = []
        self.candidate = None

    def chat_with_trace(self, messages, **kwargs):
        key = kwargs["routing_key"]
        if ":context-case:" in key:
            return context_reply(messages, classify=lambda sources, stage: None)
        if not self.active:
            return super().chat_with_trace(messages, **kwargs)
        if ":generation:" not in key:
            self.next_reviews.append(key)
            return super().chat_with_trace(messages, **kwargs)

        self.next_generations.append(key)
        request = json.loads(messages[-1]["content"])
        if key.endswith(":json-retry"):
            assert request["technical_correction"]["path"]
            corrected = deepcopy(self.candidate)
            if self.variant == "changed-as":
                corrected["candidate_as"]["Материалы"][0]["Текст"] += " Изменение в техническом повторе."
            return SimpleNamespace(content=json.dumps(corrected, ensure_ascii=False), sent={"messages": messages},
                                   provider={"finish_reason": "stop"})

        response = super().chat_with_trace(messages, **kwargs)
        if self.variant == "negative-review":
            packet = json.loads(response.content)
            round_name = "repair" if ":repair:" in key else "initial"
            packet["candidate_as"]["AssessmentSituationID"] = str(uuid5(NAMESPACE_URL, f"p4k07-next-{round_name}"))
            response.content = json.dumps(packet, ensure_ascii=False)
            return response
        self.candidate = json.loads(response.content)
        if self.variant == "changed-as":
            first = {"as": self.candidate["candidate_as"], "supplements": []}
        else:
            quote = "В учебном примере период проверки составляет одну неделю."
            material = next(row for row in self.candidate["candidate_as"]["Материалы"] if row["MaterialID"] == "M01")
            material["Текст"] += " " + quote
            self.candidate["supplements"] = [{"key": "window", "label": "Период проверки", "material_id": "M01",
                "quote": quote, "source": {"kind": "training_condition"}}]
            first = deepcopy(self.candidate)
            first["supplements"][0]["source"] = {"type": "training_condition"}
        response.content = json.dumps(first, ensure_ascii=False)
        return response

    def review_response(self, routing, request, checks):
        if self.active and self.variant == "negative-review":
            for check in checks:
                check_id = check["check_id"]
                if check_id == "common.professional_consistency":
                    path = "candidate_as/Материалы/M01/Текст"
                    text = next(row["Текст"] for row in request["candidate_as"]["Материалы"]
                                if row["MaterialID"] == "M01")
                    check.update(status="FAIL", reason="Управляемое блокирующее заключение.", evidence_paths=[path],
                        findings=[{"code": "WORK_TASK_MISMATCH", "severity": "blocking", "paths": [path],
                            "reason": "Требуется сверка рабочей задачи.", "requirement_ref": check_id,
                            "expected": "Требуется уточнить рабочую задачу.", "actual": {"phrase": text[:70]}}])
        return super().review_response(routing, request, checks)


def finish_first(client, release_db, monkeypatch, cycle, situation, participant):
    with release_db() as connection:
        operations = connection.execute("SELECT execution_payload_json->'ai_operations' AS operations FROM "
            "m5_assessment_situations WHERE assessment_situation_id=%s", (situation,)).fetchone()["operations"]
    submit = m5_scenario_runtime.submit_turn_detached
    turn = TurnGateway({}, control="FINAL")
    monkeypatch.setattr(m5_scenario_runtime, "submit_turn_detached", lambda **command: submit(**{
        **command, "semantic_adapter": DeepSeekSemanticAdapter(turn, operation=operations["semantic_decision"]),
        "character_adapter": DeepSeekCharacterAdapter(turn, operation=operations["character_response"]),
    }))
    reply = payload(client.post(f"/users/assessment/m5/situations/{situation}/turns", json={
        "request_id": "p4k07-first-answer", "turn_id": str(uuid4()),
        "content": "Сверю карточку у владельца процесса. Сдаю рекомендацию.",
    }))
    assert any(event["event_type"] == "scenario_completed" for event in reply["events"])
    with release_db() as connection:
        _resolve_interim_for_finish(connection, release_db, situation, user_id=participant)
    m7 = f"/users/assessment/m7/cycles/{cycle}"
    response = payload(client.post(m7 + "/finish-situation", json={"idempotency_key": "p4k07-finish-first"}))
    assert response["handoff_id"]
    return m7


@pytest.mark.parametrize(("variant", "mode", "allowed"), [
    ("source-corrected", "standard", True),
    ("changed-as", "standard", False),
    ("changed-as", "advisory", False),
    ("negative-review", "standard", False),
    ("negative-review", "advisory", True),
])
def test_next_as_does_not_skip_or_pass_when_admission_blocks(
    release_db, clients, monkeypatch, variant, mode, allowed,
):
    admin, client, _, organization, participant = clients
    gateway = NextGateway(variant)
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)
    create_assignment(admin, organization, participant, situation_review_mode=mode)
    questionnaire = confirm_profile(client, participant, {"answer_1": "Веду журнал карточек.",
        "answer_2": "Отмечаю полноту записей.", "answer_3": "Решение утверждает руководитель."})
    assert prepare(client)["status"] == "completed"
    cycle = payload(client.get(questionnaire))["prepared_plan"]["cycle_id"]
    opened = payload(client.post(START, json={"cycle_id": cycle, "idempotency_key": "p4k07-first"}), 201)
    first = opened["runtime"]["current_situation"]["assessment_situation_id"]
    m7 = finish_first(client, release_db, monkeypatch, cycle, first, participant)
    gateway.active = True
    operation_id = f"next:{first}"
    worker = preparation.product_cycle_preparation_queue
    job = worker._claim()
    assert job["operation_id"] == operation_id
    worker._process(job)
    status = payload(client.get(f"/users/assessment/cycles/preparation/{operation_id}"))
    assert status["status"] == ("completed" if allowed else "failed"), status
    path = f"/users/assessment/cycles/{cycle}/runtime"
    pending = payload(client.get(path))
    assert bool(pending["next_presentation"]) is allowed
    presented = payload(client.post(m7 + "/present-next", json=pending["next_presentation"]), 201) if allowed else None
    with release_db() as connection:
        plan = m7_cycle_planner.read_plan(connection, cycle)
        operation = connection.execute("""SELECT error_code,result_json,attempts FROM
            product_cycle_preparation_operations WHERE operation_id=%s""", (operation_id,)).fetchone()
        rows = connection.execute("""SELECT p.case_id,p.position_no,s.status,s.assessment_situation_id,
              s.snapshot_checksum,s.execution_payload_json->'ai_operations'->'functional_personalization' AS trace
            FROM m7_route_positions p JOIN m5_assessment_situations s ON s.id=p.current_as_db_id
            WHERE p.cycle_db_id=(SELECT id FROM m5_cycles WHERE cycle_id=%s)
            ORDER BY p.position_no""", (cycle,)).fetchall()
    assert operation["attempts"] == 1 and len(gateway.next_generations) == 2
    assert (rows[0]["case_id"], rows[0]["position_no"], rows[0]["status"],
            str(rows[0]["assessment_situation_id"])) == (SPEC03, 1, "closed", first)
    assert len(rows) == 1 + int(allowed)
    assert plan["plan"]["route_coverage"]["available_required_target_count"] == 30
    if allowed:
        assert rows[1]["case_id"] == "CASE.SPEC.04" and rows[1]["position_no"] == 2
        assert presented["runtime"]["current_situation"]["assessment_situation_id"] == str(rows[1]["assessment_situation_id"])
    else:
        assert status["retry_allowed"] is False
    if variant == "changed-as":
        assert not gateway.next_reviews
        assert operation["result_json"]["stage"] == "functional_materials"
        decision = operation["result_json"]["supplement_failure"]
        assert decision["reason"] == "TECHNICAL_CORRECTION_CHANGED_AS"
    else:
        assert gateway.next_reviews
        trace = rows[1]["trace"] if allowed else operation["result_json"]["generated"]
        decision = trace["admission_decision"]
        assert decision["server_failures"] == []
        if variant == "negative-review":
            assert trace["repair"]["outcome"] == "FAIL"
            assert decision["standard"] == {"review_status": "FAIL", "admitted": False}
            assert decision["actual"] == {"admitted": allowed,
                "reason": "ADVISORY_REVIEW" if allowed else "STANDARD_REVIEW_BLOCKED"}
        else:
            assert decision["actual"]["admitted"] and trace["situation_supplements"][0]["source"]["kind"] == "training_condition"
    assert worker._claim() is None
    receipt(f"next-{variant}-{mode}", {"operation_id": operation_id, "cycle_id": cycle, "mode": mode,
        "decision": decision, "generation_calls": len(gateway.next_generations), "review_calls": len(gateway.next_reviews),
        "next_presentation": allowed, "first": first, "route": [{key: row[key] for key in (
            "case_id", "position_no", "status", "assessment_situation_id", "snapshot_checksum")} for row in rows]})


@pytest.mark.parametrize("admitted", [False, True], ids=["empty-plan", "exhausted-route"])
def test_empty_plan_and_exhausted_route_are_distinct_planner_contracts(planner_db, admitted):
    policy = json.loads((PLANNER_FIXTURE / "admission-policy.json").read_text(encoding="utf-8"))
    with planner_db() as connection:
        case = planner_setup(connection, admitted=admitted)
        if admitted:
            admit_case(connection, case)
        plan = m7_cycle_planner.create_plan(connection, personalized_profile_id=7, selected_skills=SKILLS,
                                           created_by=99, key="p4k07-terminal-plan")
        cycle_id = str(plan["cycle_id"])
        cycle = connection.execute("SELECT * FROM m5_cycles WHERE cycle_id=%s", (cycle_id,)).fetchone()
        route = plan["plan"]["route"]
        choose = {"cycle_id": cycle_id, "expected_plan_revision_id": str(plan["revision_id"]),
                  "created_by": 99, "policy": policy}
        before = None
        if admitted:
            assert plan["plan"]["status"] == "LIMITED" and len(route) == 1
            picked = m7_cycle_planner.choose_next(connection, **choose, key="p4k07-terminal-first")
            assert picked["status"] == "SELECTED"
            opened = m7_cycle_planner.present(connection, decision_id=str(picked["id"]), expected_revision=1)
            as_id = str(opened["decision"]["assessment_situation_id"])
            m5_scenario_runtime.transition(connection, assessment_situation_id=as_id, action="scenario_end",
                                           reason="synthetic", request_id="p4k07-terminal-end")
            m5_scenario_runtime.transition(connection, assessment_situation_id=as_id, action="close",
                                           reason="synthetic", request_id="p4k07-terminal-close")
            before = connection.execute("SELECT snapshot_checksum FROM m5_assessment_situations").fetchone()
            stopped = m7_cycle_planner.choose_next(connection, **choose, key="p4k07-terminal-next")
            repeated = m7_cycle_planner.choose_next(connection, **choose, key="p4k07-terminal-next")
            assert stopped["status"] == "NO_ADMISSIBLE_CASE"
            assert stopped["explanation_json"]["code"] == "M7_NO_ADMISSIBLE_CASE"
            assert stopped["id"] == repeated["id"] and not stopped["assigned_as_db_id"]
            assert stopped["facts_json"]["final_ia_target_ids"] == []
            assert connection.execute("SELECT snapshot_checksum FROM m5_assessment_situations").fetchall() == [before]
            reason = stopped["explanation_json"]
        else:
            assert plan["plan"]["status"] == "NO_ROUTE" and not route
            assert plan["decisions"] == [] and plan["plan"]["uncovered_target_ids"]
            with pytest.raises(ValueError, match="NO_ROUTE"):
                assessment_start_readiness.plan_gate(plan["plan"], cycle)
            reason = {"code": "NO_ROUTE", "catalog_reasons": [row["reasons"] for row in plan["plan"]["catalog"]]}
        assert connection.execute("SELECT count(*) AS n FROM m5_assessment_situations").fetchone()["n"] == int(admitted)
        assert connection.execute("SELECT count(*) AS n FROM m5_c54_receipts").fetchone()["n"] == 0
    receipt("planner-exhausted" if admitted else "planner-no-route", {"scope": "planner_contract",
        "cycle_id": cycle_id, "plan_status": plan["plan"]["status"], "reason": reason,
        "route_length": len(route), "saved_as": int(admitted), "saved_ia": 0, "prior_as": before})
