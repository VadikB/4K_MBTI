"""Exact Specialist 2.2 routes from confirmed profiles through participant HTTP."""

import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import auth_service, m5_scenario_runtime, m7_completion, m7_cycle_planner, org_access, routes
from Api import product_cycle_preparation_queue as preparation
from Api import web_session_service as sessions
from Api.llm import deepseek_gateway
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from tests.integration.test_m10_product_path_db import _resolve_interim_for_finish
from tests.integration.test_m5_battery_scenario_db import TurnGateway
from tests.integration.test_m5_spec02_v010_product_db import (
    candidate_program, confirm_profile, create_assignment, prepare_and_open, release_db,  # noqa: F401
)
from tests.integration.test_specialist_ranked_route_db import AUTHORITY_09, WORK_09, RouteVariantGateway
from tests.integration.test_task6_processing_status_db import payload
from tests.spec02_v010_fixture import PROFILES


SPEC02, SPEC09 = "CASE.SPEC.02", "CASE.SPEC.09"
FULL = (2, 3, 4, 7, 5, 1, 6, 8)
WITHOUT_02 = (3, 4, 7, 5, 9, 6, 1, 8)
MISSING_WITHOUT_02 = {"K1.I06", "K1.I09", "K4.I03", "K4.I05", "K4.I13", "K4.I14", "K4.I17"}
VERSIONS = {
    f"CASE.SPEC.{number:02d}": f"v0.{edition}-pilot.1"
    for number, edition in enumerate((8, 10, 6, 8, 7, 6, 7, 7, 7), start=1)
}
ANSWER = (
    "Проверю актуальную версию по карточке и уточню неподтверждённое у владельца. "
    "Итоги для заказчика и окончательное решение оставляю на согласование руководителю. "
    "Сдаю письменную рекомендацию как итог."
)


class RouteGateway(RouteVariantGateway):
    def chat_with_trace(self, messages, **kwargs):
        if ":context-case:" in kwargs["routing_key"]:
            return SimpleNamespace(content='{"findings":[]}', sent={"messages": messages, "model": "p4k07-controlled"},
                                   provider={"finish_reason": "stop"})
        return super().chat_with_trace(messages, **kwargs)


def _confirmed_answers(excluded):
    source = PROFILES["sales"]["user_context"]
    answers = {
        "answer_1": source["regular_tasks"] if SPEC02 not in excluded else "Веду реестр и сверяю комплектность.",
        "answer_2": source["decision_situations"] if SPEC02 not in excluded else "Переношу принятое решение в карточку.",
        "answer_3": source["constraints_and_interactions"] if SPEC02 not in excluded else "Итог утверждает руководитель.",
    }
    if SPEC09 not in excluded:
        answers["answer_1"] += " " + WORK_09
        answers["answer_3"] += " " + AUTHORITY_09
    return answers


def _delivery(connection, situation):
    return connection.execute("""
        SELECT p.position_no, p.case_id, p.case_version AS planned_case_version,
               cv.case_version, s.execution_payload_json
        FROM m7_route_positions p
        JOIN m5_assessment_situations s ON s.id=p.current_as_db_id
        JOIN m5_case_versions cv ON cv.id=s.case_version_id AND cv.case_id=p.case_id
        WHERE s.assessment_situation_id=%s
    """, (situation,)).fetchone()


@pytest.mark.integration
@pytest.mark.parametrize(("name", "excluded", "numbers", "missing"), [
    ("both-applicable", set(), FULL, set()),
    ("without-spec09", {SPEC09}, FULL, set()),
    ("without-spec02", {SPEC02}, WITHOUT_02, MISSING_WITHOUT_02),
], ids=["both-applicable", "without-spec09", "without-spec02"])
def test_published_route_is_delivered_in_exact_order(release_db, candidate_program, monkeypatch,
                                                     name, excluded, numbers, missing):
    organization, admin = candidate_program
    with release_db() as connection:
        participant = connection.execute(
            "INSERT INTO users(email,full_name) VALUES(%s,%s) RETURNING id",
            (f"p4k07-{name}@example.test", "Синтетический участник"),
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
    gateway = RouteGateway(excluded)
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)
    submit = m5_scenario_runtime.submit_turn_detached

    def submit_controlled(**command):
        with release_db() as connection:
            row = _delivery(connection, command["assessment_situation_id"])
        operations = row["execution_payload_json"]["ai_operations"]
        transport = TurnGateway({}, control="FINAL")
        return submit(**{
            **command,
            "semantic_adapter": DeepSeekSemanticAdapter(transport, operation=operations["semantic_decision"]),
            "character_adapter": DeepSeekCharacterAdapter(transport, operation=operations["character_response"]),
        })

    monkeypatch.setattr(m5_scenario_runtime, "submit_turn_detached", submit_controlled)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as organizer, TestClient(app) as client, TestClient(app) as superadmin:
        for http, user in ((organizer, admin), (client, participant), (superadmin, publisher)):
            http.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(user))
        assignment = create_assignment(organizer, organization, participant)
        acquaintance = confirm_profile(client, participant, _confirmed_answers(excluded))
        cycle, runtime = prepare_and_open(client, acquaintance)
        with release_db() as connection:
            plan = m7_cycle_planner.read_plan(connection, cycle)["plan"]
            frozen = connection.execute("""SELECT catalog_ref_json,execution_manifest_json,
                execution_manifest_checksum FROM m5_cycles WHERE cycle_id=%s AND assignment_id=%s
            """, (cycle, assignment)).fetchone()
        program = plan["pilot_plan_binding"]["program_ref"]
        assert (program["code"], program["version"]) == ("specialist_pilot", "2.2")
        catalog = frozen["catalog_ref_json"]
        assert (catalog["id"], catalog["version"], catalog["package_version"]) == (
            "specialist-pilot", "1.4.6", "0.10-pilot.1",
        )
        policy = frozen["execution_manifest_json"]["runtime_refs"]["specialist_preparation_policy_ref"]
        assert policy == plan["specialist_preparation_policy_ref"] and policy["version"] == "1.4"

        coverage = plan["route_coverage"]
        expected = [f"CASE.SPEC.{number:02d}" for number in numbers]
        assert coverage["selected_case_ids"] == expected
        assert runtime["participant_progress"]["planned_total"] == len(expected)
        assert {row["case_id"]: row["case_version"] for row in coverage["battery_cases"]} == VERSIONS
        route_cases = {row["case_id"]: row for row in coverage["selected_cases"]}
        targets = {target for row in route_cases.values() for target in row["target_ids"]}
        required = set(coverage["required_target_ids"])
        requirements = plan["pilot_plan_binding"]["admission_snapshot"]["review"]["payload"]["route_requirements"]
        assert required == set(requirements["required_target_ids"])
        assert len(required) == coverage["minimum_target_count"] == requirements["minimum_target_count"] == 39
        assert set(coverage["missing_required_target_ids"]) == required - targets == missing
        assert coverage["available_required_target_count"] == len(required & targets) == 39 - len(missing)
        assert coverage["alarm_required"] is bool(excluded)
        omitted, = coverage["excluded_cases"]
        assert omitted["case_id"] == (SPEC02 if SPEC02 in excluded else SPEC09)
        assert omitted["reason_code"] == ("case_profile_data_insufficient" if excluded else "targets_already_covered")
        omitted_definition, = [row for row in coverage["battery_cases"] if row["case_id"] == omitted["case_id"]]
        overlap = set(omitted_definition["target_ids"]) & targets
        retained_by = {indicator: [case for case, row in route_cases.items() if indicator in row["target_ids"]]
                       for indicator in sorted(overlap)}
        if SPEC02 in excluded:
            assert retained_by == {"K4.I12": [SPEC09], "K4.I16": [SPEC09]}
        else:
            assert retained_by == {"K1.I01": ["CASE.SPEC.01"], "K1.I16": ["CASE.SPEC.04"],
                                   "K1.I17": ["CASE.SPEC.03"], "K4.I12": [SPEC02], "K4.I16": [SPEC02]}

        support = "/users/admin/support/preparation"
        listing = payload(superadmin.get(support, params={"organization_id": organization}))["items"]
        alarms = [payload(superadmin.get(f"{support}/{row['reference']}")) for row in listing
                  if row["assignment_id"] == assignment and row["kind"] in {"route", "deficit"}]
        if excluded:
            signal, = [row for row in alarms if row["kind"] == "route"]
            deficit, = [row for row in alarms if row["kind"] == "deficit"]
            assert signal["outcome"] == "started"
            assert signal["coverage"]["missing_required_target_ids"] == sorted(missing)
            assert deficit["case_id"] == omitted["case_id"]
            assert deficit["outcome"] == "excluded"
            assert deficit["selection"]["reason_code"] == omitted["reason_code"]
            assert deficit["selection"]["status"] == "clarification_required"
        else:
            assert not alarms

        path = f"/users/assessment/cycles/{cycle}/runtime"
        m7 = f"/users/assessment/m7/cycles/{cycle}"
        worker = preparation.product_cycle_preparation_queue
        delivered = []
        for position, case_id in enumerate(expected, start=1):
            current = runtime["current_situation"]
            situation = current["assessment_situation_id"]
            assert payload(client.get(path))["current_situation"]["participant_payload"] == current["participant_payload"]
            with release_db() as connection:
                saved = _delivery(connection, situation)
            assert (saved["position_no"], saved["case_id"], saved["case_version"]) == (
                position, case_id, VERSIONS[case_id],
            )
            assert saved["planned_case_version"] == route_cases[case_id]["case_version"] == saved["case_version"]
            generation = saved["execution_payload_json"]["ai_operations"]["functional_personalization"]
            card = current["participant_payload"]
            assert card["introduction"] and card["initial_materials"]

            turn = payload(client.post(f"/users/assessment/m5/situations/{situation}/turns", json={
                "request_id": f"p4k07-answer:{position}", "turn_id": str(uuid4()), "content": ANSWER,
            }))
            assert any(row["event_type"] == "scenario_completed" for row in turn["events"])
            with release_db() as connection:
                _resolve_interim_for_finish(connection, release_db, situation, user_id=participant)
            finish = payload(client.post(m7 + "/finish-situation", json={"idempotency_key": f"p4k07-finish:{position}"}))
            assert finish["handoff_id"]
            delivered.append({"position": position, "case_id": case_id, "case_version": saved["case_version"],
                              "assessment_situation_id": situation, "handoff_id": finish["handoff_id"],
                              "candidate_sha256": generation["candidate_checksum"]})
            if position == len(expected):
                break

            job = worker._claim()
            assert job["operation_id"] == "next:" + situation
            worker._process(job)
            pending = payload(client.get(path))
            assert pending["next_presentation"], pending.get("preparation_operation")
            delivered[-1]["next_operation"] = job["operation_id"]
            runtime = payload(client.post(m7 + "/present-next", json=pending["next_presentation"]), 201)["runtime"]

        closed = payload(client.get(path))
        assert closed["status"]["collection_status"] == "collection_closed"
        assert [row["status"] for row in closed["situations"]] == ["closed"] * len(expected)
        assert len({row["assessment_situation_id"] for row in delivered}) == len(expected)
        with release_db() as connection:
            c46 = m7_completion.read_c46(connection, cycle)["payload_json"]
        assert c46["plan"]["route_coverage"] == coverage
        assert [row["handoff_id"] for row in c46["assessment_situations"]] == [row["handoff_id"] for row in delivered]

        if directory := os.getenv("P4K07_ROUTE_MATRIX_EVIDENCE"):
            file = Path(directory) / f"{name}.json"
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(json.dumps({
                "scope": "LOCAL_CONTROLLED", "assignment_id": assignment, "cycle_id": cycle,
                "program": program, "catalog": catalog, "policy": policy,
                "execution_manifest_sha256": frozen["execution_manifest_checksum"], "coverage": coverage,
                "overlapping_targets_retained_by": retained_by, "alerts": alarms, "delivered": delivered,
                "collection_status": closed["status"]["collection_status"],
            }, default=str, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
