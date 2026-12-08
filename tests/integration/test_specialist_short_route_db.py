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

from Api import (
    auth_service, cycle_review_store, m10_orchestration, m5_scenario_runtime,
    m7_completion, m7_cycle_planner, org_access, routes,
)
from Api import product_cycle_preparation_queue as preparation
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
from tests.integration.test_m5_spec02_v010_product_db import (
    candidate_program, confirm_profile, create_assignment, prepare_and_open, release_db,  # noqa: F401
)
from tests.integration.test_m10_product_path_db import (
    AssessmentGateway, EvidenceGateway, RecordedAdmissionGateway, _resolve_interim_for_finish,
)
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


def _drain_report(factory):
    with factory() as connection:
        handoffs = connection.execute("SELECT handoff_id,envelope_json FROM m5_c45_handoffs WHERE mode='final'").fetchall()
    opportunities = {str(row["handoff_id"]): {target["indicator_id"]
                     for target in row["envelope_json"]["conditional_opportunities"] if target["status"] == "DELIVERED"}
                     for row in handoffs}
    admission, evidence = RecordedAdmissionGateway(), QuotedEvidenceGateway()
    assessment = ShortRouteAssessmentGateway(opportunities)
    for _ in range(35):
        changed = m10_orchestration.advance_once(connection_factory=factory, gateway=admission)
        with factory() as connection:
            evidence_jobs = connection.execute("SELECT id FROM m6_processing_requests WHERE status='queued'").fetchall()
            assessment_jobs = connection.execute("SELECT id FROM m6_assessment_requests WHERE status='queued'").fetchall()
            ready = connection.execute("SELECT 1 FROM m10_pipeline_runs WHERE stage='report_ready'").fetchone()
        for job in evidence_jobs:
            run_evidence(job["id"], connection_factory=factory, gateway=evidence)
        for job in assessment_jobs:
            run_assessment(job["id"], connection_factory=factory, gateway=assessment)
        if ready:
            return
        if not (changed or evidence_jobs or assessment_jobs):
            break
    pytest.fail("Short route processing did not reach report_ready")


@pytest.mark.integration
def test_participant_completes_short_specialist_route_and_gets_supported_report(
    release_db, candidate_program, monkeypatch,
):
    organization, admin = candidate_program
    with release_db() as connection:
        participant = connection.execute("INSERT INTO users(email,full_name) VALUES(%s,%s) RETURNING id",
            ("short-route@example.test", "Синтетический участник")).fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
            VALUES(%s,%s,'member','admin_add')""", (organization, participant))
        publisher = connection.execute("SELECT id FROM users WHERE email=%s", (LOCAL_SUPERADMIN_EMAIL,)).fetchone()["id"]
    for module in (routes, preparation, sessions, auth_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    monkeypatch.setattr(org_access, "configured_superadmin_emails", lambda: {LOCAL_SUPERADMIN_EMAIL})
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    gateway = ShortRouteGateway()
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)
    submit = m5_scenario_runtime.submit_turn_detached

    def submit_controlled(**command):
        with release_db() as connection:
            row = connection.execute(
                "SELECT execution_payload_json FROM m5_assessment_situations WHERE assessment_situation_id=%s",
                (command["assessment_situation_id"],),
            ).fetchone()
        operations = row["execution_payload_json"]["ai_operations"]
        transport = (TurnGateway({"E01_EXPLAIN": matched(speaker_ids=["FACILITATOR"])}, control="CONTINUE", responses={
            "FACILITATOR": "В M01 зафиксирована пробная запись. Предел проверки указан в M01.",
        }) if command["content"].startswith("Какие сведения") else TurnGateway({}, control="FINAL"))
        return submit(**{**command, "semantic_adapter": DeepSeekSemanticAdapter(
            transport, operation=operations["semantic_decision"]),
            "character_adapter": DeepSeekCharacterAdapter(transport, operation=operations["character_response"])})

    monkeypatch.setattr(m5_scenario_runtime, "submit_turn_detached", submit_controlled)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as organizer, TestClient(app) as client, TestClient(app) as superadmin:
        for http, user in ((organizer, admin), (client, participant), (superadmin, publisher)):
            http.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(user))
        assignment = create_assignment(organizer, organization, participant)
        acquaintance = confirm_profile(client, participant, {
            "answer_1": "Переношу готовые итоги проверки заявок в журнал и сверяю комплектность.",
            "answer_2": "В итоговой карточке отмечаю, поступили ли все обязательные документы.",
            "answer_3": "Владелец процесса принимает решение и подтверждает его заказчику.",
        })
        cycle, runtime = prepare_and_open(client, acquaintance)
        path = f"/users/assessment/cycles/{cycle}/runtime"
        m7 = f"/users/assessment/m7/cycles/{cycle}"
        initial = runtime
        assert payload(client.get(path))["current_situation"] == initial["current_situation"]
        assert runtime["participant_progress"]["planned_total"] == 7

        with release_db() as connection:
            plan = m7_cycle_planner.read_plan(connection, cycle)["plan"]
            pinned = connection.execute("""SELECT id,catalog_ref_json,execution_manifest_json FROM m5_cycles
                WHERE cycle_id=%s""", (cycle,)).fetchone()
            assert cycle_review_store.for_cycle(connection, pinned["id"]) is None
        program = plan["pilot_plan_binding"]["program_ref"]
        assert (program["code"], program["version"]) == ("specialist_pilot", "2.2")
        catalog = pinned["catalog_ref_json"]
        assert (catalog["id"], catalog["version"], catalog["package_version"]) == (
            "specialist-pilot", "1.4.6", "0.10-pilot.1",
        )
        pinned_policy = pinned["execution_manifest_json"]["runtime_refs"]["specialist_preparation_policy_ref"]
        assert pinned_policy == plan["specialist_preparation_policy_ref"]
        assert pinned_policy["version"] == "1.4"
        coverage = plan["route_coverage"]
        assert len(coverage["battery_cases"]) == 9
        assert [(row["case_id"], row["case_version"]) for row in coverage["selected_cases"]] == SHORT_ROUTE
        assert len(coverage["required_target_ids"]) == 39
        assert set(coverage["missing_required_target_ids"]) == UNREACHABLE
        planned_ids = {row["indicator_id"] for row in plan["planned_target_set"]}
        assert planned_ids == set(coverage["required_target_ids"]) - UNREACHABLE
        excluded_targets = {indicator for case in coverage["battery_cases"] if case["case_id"] in EXCLUDED
                            for indicator in case["target_ids"]}
        still_available = {indicator: [case["case_id"] for case in coverage["selected_cases"]
                                      if indicator in case["target_ids"]]
                           for indicator in sorted(excluded_targets & planned_ids)}
        assert still_available == {"K1.I01": ["CASE.SPEC.01"], "K1.I16": ["CASE.SPEC.04"], "K1.I17": ["CASE.SPEC.03"]}
        assert coverage["available_required_target_count"] == 30
        assert {case["case_id"] for case in coverage["excluded_cases"]} == EXCLUDED
        assert {case["reason_code"] for case in coverage["excluded_cases"]} == {"case_profile_data_insufficient"}

        support = "/users/admin/support/preparation"
        listing = payload(superadmin.get(support, params={"organization_id": organization}))
        alarm, = [item for item in listing["items"] if item["kind"] == "route" and item["assignment_id"] == assignment]
        detail = payload(superadmin.get(f"{support}/{alarm['reference']}"))
        assert detail["status"] == "alarm" and detail["outcome"] == "started"
        assert detail["coverage"]["missing_required_target_ids"] == coverage["missing_required_target_ids"]
        assert organizer.get(f"{support}/{alarm['reference']}").status_code == 403
        assert client.get(support).status_code == 403

        worker = preparation.product_cycle_preparation_queue
        finished_ids = []
        issued = []
        sent_turns = []
        for position, (expected_case, expected_version) in enumerate(SHORT_ROUTE, start=1):
            situation = runtime["current_situation"]["assessment_situation_id"]
            with release_db() as connection:
                selected = connection.execute("""SELECT p.case_id,p.case_version,v.case_id AS stored_case_id,
                    v.case_version AS stored_case_version,s.snapshot_checksum FROM m7_route_positions p
                    JOIN m5_assessment_situations s ON s.id=p.current_as_db_id
                    JOIN m5_case_versions v ON v.id=s.case_version_id
                    WHERE s.assessment_situation_id=%s AND p.position_no=%s""", (situation, position)).fetchone()
            assert (selected["case_id"], selected["case_version"]) == (expected_case, expected_version)
            assert (selected["stored_case_id"], selected["stored_case_version"]) == (expected_case, expected_version)
            issued.append({"position_no": position, "assessment_situation_id": situation, **selected})
            submit_path = f"/users/assessment/m5/situations/{situation}/turns"
            if expected_case == "CASE.SPEC.07":
                question = {
                    "request_id": "short-route-clarify-material", "turn_id": str(uuid4()),
                    "content": "Какие сведения действительно подтверждены в материалах?",
                }
                explanation = payload(client.post(submit_path, json=question))
                sent_turns.append({"assessment_situation_id": situation, **question})
                assert any(event["event_type"] == "character_response" for event in explanation["events"])
            answer = {
                "request_id": f"short-route-answer:{position}", "turn_id": str(uuid4()),
                "content": f"{OBSERVED_QUOTE} {ANSWER}" if expected_case == "CASE.SPEC.07" else ANSWER,
            }
            output = payload(client.post(submit_path, json=answer))
            sent_turns.append({"assessment_situation_id": situation, **answer})
            assert any(event["event_type"] == "scenario_completed" for event in output["events"]), output
            with release_db() as connection:
                _resolve_interim_for_finish(connection, release_db, situation, user_id=participant)
            finished = payload(client.post(m7 + "/finish-situation", json={"idempotency_key": f"short-finish:{position}"}))
            assert finished["handoff_id"]
            finished_ids.append(finished["handoff_id"])
            if position == len(SHORT_ROUTE):
                break
            job = worker._claim()
            assert job["operation_id"] == "next:" + situation
            worker._process(job)
            pending = payload(client.get(path))
            assert pending["next_presentation"], pending.get("preparation_operation")
            runtime = payload(client.post(m7 + "/present-next", json=pending["next_presentation"]), 201)["runtime"]

        closed = payload(client.get(path))
        assert closed["status"]["collection_status"] == "collection_closed"
        assert closed["status"]["close_reason"] == "user_completed_scenario"
        assert [row["status"] for row in closed["situations"]] == ["closed"] * 7
        with release_db() as connection:
            completion = m7_completion.read_c46(connection, cycle)
            saved_turns = connection.execute("""SELECT s.assessment_situation_id::text,t.turn_id::text,
                    t.request_id,t.content_text AS content
                FROM m5_dialogue_turns t JOIN m5_assessment_situations s ON s.id=t.assessment_situation_db_id
                JOIN m7_route_positions p ON p.current_as_db_id=s.id JOIN m5_cycles c ON c.id=s.cycle_db_id
                WHERE c.cycle_id=%s AND t.speaker_type='assessee' ORDER BY p.position_no,t.sequence_no""", (cycle,)).fetchall()
        assert saved_turns == sent_turns
        c46 = completion["payload_json"]
        assert [row["handoff_id"] for row in c46["assessment_situations"]] == finished_ids
        assert c46["plan"]["route_coverage"] == coverage

        _drain_report(release_db)
        status = payload(client.get(f"/users/assessment/m8/cycles/{cycle}/status"))
        assert status["results_status"] == status["report_status"] == "ready"
        assert status["pipeline_stage"] == "report_ready"
        report_url = f"/users/assessment/m8/reports/{status['report_id']}"
        report_response = payload(client.get(report_url))
        report = report_response["c67"]
        assert payload(client.get(report_url))["c67"] == report
        program_plan = report["coverage_context"]["program_plan"]
        assert (program_plan["numerator"], program_plan["denominator"]) == (30, 39)
        assert report["coverage_context"]["not_a_score"] is True
        assert set(program_plan["missing_required_target_ids"]) == UNREACHABLE
        assert report["partial_result"]["progress"]["completed"] == 7
        assert report["partial_result"]["progress"]["interrupted"] == 0
        assert report["partial_result"]["plan_completed"] is True
        opportunity = report["coverage"]["cycle_plan"]["opportunities"]
        observed = report["coverage"]["cycle_plan"]["indicator_assessments"]
        assert opportunity["denominator"] == observed["denominator"] == 30
        assert observed["numerator"] == 1 <= opportunity["numerator"]
        assert report["coverage"]["full_m2"]["indicator_assessments"]["denominator"] == 61
        skills = [skill for skill in report["skills"] if any(reason["code"] == "program_route_gap"
                   for reason in skill["presentation"]["reasons"])]
        assert skills
        with release_db() as connection:
            analyzed = connection.execute("""SELECT situation.assessment_situation_id::text,
                    situation.snapshot_checksum, handoff.handoff_id::text, handoff.boundary_sequence,
                    handoff.envelope_checksum, revision.id::text AS evidence_revision_id,
                    revision.output_hash, revision.output_json
                FROM m6_analysis_revisions revision
                JOIN m6_processing_requests request ON request.id=revision.request_id
                JOIN m5_c45_handoffs handoff ON handoff.handoff_id=request.handoff_id
                JOIN m5_assessment_situations situation ON situation.id=request.as_db_id
                JOIN m5_cycles cycle ON cycle.id=situation.cycle_db_id
                WHERE cycle.cycle_id=%s AND request.mode='final_as' AND request.status='succeeded'""", (cycle,)).fetchall()
            calculation = read_latest_for_cycle(connection, cycle)
            stored_ia = connection.execute("""SELECT assessment.indicator_id
                FROM m6_indicator_assessments assessment
                JOIN m5_assessment_situations situation ON situation.id=assessment.as_db_id
                JOIN m5_cycles cycle ON cycle.id=situation.cycle_db_id
                WHERE cycle.cycle_id=%s AND assessment.indicator_id=ANY(%s)""",
                (cycle, sorted(UNREACHABLE))).fetchall()
            persisted_report = connection.execute("""SELECT report.c67_json,report.c67_checksum,
                    result.calculation_id::text,result.composition_checksum
                FROM m8_reports report JOIN m8_result_revisions result ON result.id=report.result_revision_id
                JOIN m8_results history ON history.id=result.results_id JOIN m5_cycles cycle ON cycle.id=history.cycle_db_id
                WHERE cycle.cycle_id=%s AND report.id=%s AND report.status='ready'""", (cycle, status["report_id"])).fetchone()
        assert len(analyzed) == 7
        assert {row["assessment_situation_id"] for row in analyzed} == {row["assessment_situation_id"] for row in issued}
        evidence, = [item for row in analyzed for item in row["output_json"]["evidence"]]
        assert evidence["indicator_id"] == OBSERVED_INDICATOR
        fragment, = [item for row in analyzed for item in row["output_json"]["fragments"] if item["id"] in evidence["fragment_ids"]]
        assert fragment["quote"] == OBSERVED_QUOTE
        quoted_turn, = [row for row in saved_turns if OBSERVED_QUOTE in row["content"]]
        assert fragment["turn_id"] == quoted_turn["turn_id"]
        c56 = calculation["c56"]
        assert persisted_report["calculation_id"] == calculation["id"]
        assert persisted_report["composition_checksum"] == c56["composition_checksum"] == completion["composition_checksum"]
        c67 = persisted_report["c67_json"]
        assert checksum(c67) == persisted_report["c67_checksum"]
        assert c67["coverage"] == c56["coverage"]
        planned_assessments = c67["coverage"]["cycle_plan"]["indicator_assessments"]
        assert planned_assessments["included_ids"] == [OBSERVED_INDICATOR]
        assert {key: planned_assessments[key] for key in observed} == observed
        saved_program_plan = c67["coverage_context"]["program_plan"]
        assert {key: saved_program_plan[key] for key in program_plan} == program_plan
        full = c56["coverage"]["full_m2"]
        assert not stored_ia
        assert UNREACHABLE.isdisjoint(row["indicator_id"] for row in c56["observations"])
        assert UNREACHABLE.isdisjoint(row["indicator_id"] for row in c56["admissions"])
        assert UNREACHABLE.isdisjoint(row["indicator_id"] for row in c56["indicator_contributions"])
        contributed, = c56["indicator_contributions"]
        assert (contributed["indicator_id"], contributed["score"]["value"]) == (OBSERVED_INDICATOR, 1.0)
        observation, = [row for row in c56["observations"] if row["revision_id"] in contributed["included_revision_ids"]]
        assert observation["outcome"] == "L1"
        assert observation["assessment_situation_id"] == quoted_turn["assessment_situation_id"]
        supported, = [row for row in analyzed if row["output_json"]["evidence"]]
        assert supported["assessment_situation_id"] == observation["assessment_situation_id"]
        insufficient = [
            {"assessment_situation_id": row["assessment_situation_id"], "indicator_id": row["indicator_id"],
             "ia_revision_id": row["revision_id"], "outcome": row["outcome"], "opportunity": row["opportunity"]}
            for row in c56["observations"] if row["outcome"] == "INSUFFICIENT_EVIDENCE"
        ]
        assert insufficient and all(row["opportunity"] == "PRESENT" for row in insufficient)
        assert {row["indicator_id"] for row in insufficient} <= planned_ids
        assert {row["ia_revision_id"] for row in insufficient}.isdisjoint(contributed["included_revision_ids"])
        with release_db() as connection:
            same_calculation = read_latest_for_cycle(connection, cycle)
            same_evidence = read_analysis(connection, supported["evidence_revision_id"])
            lineage = connection.execute("""SELECT ia.assessment_revision_id::text, c54.id::text AS c54_revision_id,
                    request.evidence_revision_id::text, c54.handoff_id::text, turn.turn_id::text,
                    turn.sequence_no AS turn_sequence, turn.speaker_type, event.event_id::text,
                    event.event_key, event.sequence_no AS event_sequence
                FROM m6_indicator_assessment_revisions ia
                JOIN m6_assessment_revisions assessment ON assessment.id=ia.assessment_revision_id
                JOIN m6_assessment_requests request ON request.id=assessment.request_id
                JOIN m6_c54_revisions c54 ON c54.assessment_revision_id=assessment.id
                JOIN m5_dialogue_turns turn ON turn.assessment_situation_db_id=ia.as_db_id AND turn.turn_id=%s
                JOIN m5_scenario_events event ON event.assessment_situation_db_id=ia.as_db_id
                    AND event.event_type='scenario_completed' AND event.event_key='transition:turn:' || turn.turn_id::text
                WHERE ia.id=%s""", (fragment["turn_id"], observation["revision_id"])).fetchone()
            same_assessment = read_result(connection, lineage["assessment_revision_id"])
        assert same_calculation["c56"] == c56 and same_calculation["id"] == calculation["id"]
        assert same_evidence["analysis"] == supported["output_json"]
        assert same_assessment["input"]["evidence_revision_id"] == supported["evidence_revision_id"] == lineage["evidence_revision_id"]
        assert str(same_assessment["c54"]["id"]) == lineage["c54_revision_id"]
        saved_ia, = [row for row in same_assessment["indicator_assessments"]
                     if str(row["revision_id"]) == observation["revision_id"]]
        assert any(ref["kind"] == "evidence" and ref["id"] == evidence["id"]
                   for ref in saved_ia["content_json"]["refs"])
        assert lineage["handoff_id"] == supported["handoff_id"]
        assert lineage["turn_id"] == fragment["turn_id"] and lineage["speaker_type"] == "assessee"
        assert lineage["turn_sequence"] < lineage["event_sequence"] <= supported["boundary_sequence"]
        assert all(UNREACHABLE <= set(full[field]["missing_ids"])
                   for field in ("opportunities", "indicator_assessments", "admissible_contributions"))
        persisted_presentations = [skill["presentation"] for skill in c67["skills"]]
        assert {gap["indicator_id"] for view in persisted_presentations for gap in view.get("program_route_gaps", [])} == UNREACHABLE
        assert all(UNREACHABLE.isdisjoint(view["included_indicator_ids"]) for view in persisted_presentations)
        final_pdf = client.get(report_url + "/pdf")
        assert final_pdf.status_code == 200 and final_pdf.content.startswith(b"%PDF")
        pdf_text = "\n".join(page.extract_text() for page in PdfReader(BytesIO(final_pdf.content)).pages)
        assert "30/39" in pdf_text and f"{observed['numerator']}/30" in pdf_text
        assert all(indicator in pdf_text for indicator in coverage["missing_required_target_ids"])
        missing_ia_copy = "По части запланированных признаков нет обоснованной итоговой оценки."
        assert any(reason["code"] == "NO_INTERPRETABLE_IA" and reason["message"] == missing_ia_copy
                   for skill in skills for reason in skill["presentation"]["reasons"])
        assert all("Причину ограничения пока не удалось уточнить" not in reason["message"]
                   for skill in skills for reason in skill["presentation"]["reasons"])
        assert missing_ia_copy in " ".join(pdf_text.split())
        assert "Причину ограничения пока не удалось уточнить" not in " ".join(pdf_text.split())
        repeated = payload(superadmin.get(support, params={"organization_id": organization}))
        assert [item["reference"] for item in repeated["items"] if item["kind"] == "route"] == [alarm["reference"]]
        if directory := os.getenv("SPECIALIST_SHORT_ROUTE_EVIDENCE"):
            output = Path(directory)
            output.mkdir(parents=True, exist_ok=True)
            (output / "route.json").write_text(json.dumps({
                "scope": "LOCAL_CONTROLLED", "assignment_id": assignment, "cycle_id": cycle,
                "program": program, "catalog": catalog, "policy_ref": pinned_policy,
                "issued": issued, "saved_participant_turns": saved_turns,
                "still_available_from_other_cases": still_available,
                "initial_runtime": initial, "route_coverage": coverage, "route_alarm": detail, "problems": listing,
                "program_plan": program_plan, "observed": report["coverage"],
                "completion": report["partial_result"], "affected_skills": skills,
                "m8_status": {key: status[key] for key in ("pipeline_stage", "results_status", "report_status")},
                "persisted_versions": {"c46_revision_id": completion["id"],
                    "composition_checksum": completion["composition_checksum"], "c56_calculation_id": calculation["id"],
                    "c67_report_id": status["report_id"], "c67_checksum": persisted_report["c67_checksum"]},
                "evidence": evidence, "evidence_fragment": fragment, "numeric_contribution": contributed,
                "m6_omitted_indicators": [
                    {"indicator_id": indicator, "observation_opportunity": False,
                     "evidence": False, "indicator_assessment": False, "numeric_contribution": False, "l0": False}
                    for indicator in sorted(UNREACHABLE)
                ],
            }, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
            (output / "report-http.json").write_text(json.dumps(report_response, ensure_ascii=False, indent=2)
                                                    + "\n", encoding="utf-8")
            (output / "report.pdf").write_bytes(final_pdf.content)
        if directory := os.getenv("P4K11_SHORT_RECEIPT_DIR"):
            output = Path(directory)
            output.mkdir(parents=True, exist_ok=True)
            receipt = {
                "fixture": "synthetic", "marked_run": False, "cycle_id": cycle, "issued": issued,
                "excluded_cases": sorted(EXCLUDED), "unreachable_indicators": sorted(UNREACHABLE),
                "plan": [30, 39], "observed": observed["numerator"], "opportunities": opportunity["numerator"],
                "insufficient_in_presented_situations": insufficient,
                "supported": {key: value for key, value in supported.items() if key != "output_json"},
                "lineage": lineage, "evidence_id": evidence["id"], "fragment": fragment,
                "indicator_assessment": {"indicator_id": OBSERVED_INDICATOR, "outcome": observation["outcome"],
                                         "revision_id": observation["revision_id"]},
                "contribution": contributed, "calculation_id": calculation["id"],
                "repeat_read": {"evidence": True, "assessment": True, "calculation": True, "c67": True},
            }
            (output / "short-route.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2, default=str) + "\n",
                                                    encoding="utf-8")
