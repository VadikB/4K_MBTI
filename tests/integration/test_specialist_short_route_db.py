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

from Api import auth_service, m10_orchestration, m5_scenario_runtime, m7_completion, m7_cycle_planner, org_access, routes
from Api import product_cycle_preparation_queue as preparation
from Api import web_session_service as sessions
from Api.llm import deepseek_gateway
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from Api.m6_assessment_worker import run_request as run_assessment
from Api.m6_cycle_aggregation_repository import read_latest_for_cycle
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
        coverage = plan["route_coverage"]
        assert len(coverage["battery_cases"]) == 9
        assert len(coverage["missing_required_target_ids"]) == 9
        assert coverage["available_required_target_count"] == 30
        assert {case["case_id"] for case in coverage["excluded_cases"]} == EXCLUDED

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
        for position, expected_case in enumerate(coverage["selected_case_ids"], start=1):
            situation = runtime["current_situation"]["assessment_situation_id"]
            with release_db() as connection:
                selected = connection.execute("""SELECT p.case_id FROM m7_route_positions p
                    JOIN m5_assessment_situations s ON s.id=p.current_as_db_id
                    WHERE s.assessment_situation_id=%s AND p.position_no=%s""", (situation, position)).fetchone()
            assert selected["case_id"] == expected_case
            submit_path = f"/users/assessment/m5/situations/{situation}/turns"
            if expected_case == "CASE.SPEC.07":
                explanation = payload(client.post(submit_path, json={
                    "request_id": "short-route-clarify-material", "turn_id": str(uuid4()),
                    "content": "Какие сведения действительно подтверждены в материалах?",
                }))
                assert any(event["event_type"] == "character_response" for event in explanation["events"])
            answer_id = str(uuid4())
            output = payload(client.post(submit_path, json={
                "request_id": f"short-route-answer:{position}", "turn_id": answer_id,
                "content": f"{OBSERVED_QUOTE} {ANSWER}" if expected_case == "CASE.SPEC.07" else ANSWER,
            }))
            assert any(event["event_type"] == "scenario_completed" for event in output["events"]), output
            with release_db() as connection:
                _resolve_interim_for_finish(connection, release_db, situation, user_id=participant)
            finished = payload(client.post(m7 + "/finish-situation", json={"idempotency_key": f"short-finish:{position}"}))
            assert finished["handoff_id"]
            finished_ids.append(finished["handoff_id"])
            if position == len(coverage["selected_case_ids"]):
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
            c46 = m7_completion.read_c46(connection, cycle)["payload_json"]
        assert [row["handoff_id"] for row in c46["assessment_situations"]] == finished_ids
        assert c46["plan"]["route_coverage"] == coverage

        _drain_report(release_db)
        status = payload(client.get(f"/users/assessment/m8/cycles/{cycle}/status"))
        report_url = f"/users/assessment/m8/reports/{status['report_id']}"
        report_response = payload(client.get(report_url))
        report = report_response["c67"]
        program_plan = report["coverage_context"]["program_plan"]
        assert (program_plan["numerator"], program_plan["denominator"]) == (30, 39)
        assert report["partial_result"]["progress"]["completed"] == 7
        assert report["partial_result"]["progress"]["interrupted"] == 0
        assert report["partial_result"]["plan_completed"] is True
        opportunity = report["coverage"]["cycle_plan"]["opportunities"]
        observed = report["coverage"]["cycle_plan"]["indicator_assessments"]
        assert opportunity["denominator"] == observed["denominator"] == 30
        assert 0 < observed["numerator"] <= opportunity["numerator"]
        assert report["coverage"]["full_m2"]["indicator_assessments"]["denominator"] == 61
        skills = [skill for skill in report["skills"] if any(reason["code"] == "program_route_gap"
                   for reason in skill["presentation"]["reasons"])]
        assert skills
        with release_db() as connection:
            analyzed = connection.execute("""SELECT revision.output_json FROM m6_analysis_revisions revision
                JOIN m6_processing_requests request ON request.id=revision.request_id
                WHERE request.mode='final_as' AND revision.output_json->'fragments'->0->>'quote'=%s""",
                (OBSERVED_QUOTE,)).fetchone()
            c56 = read_latest_for_cycle(connection, cycle)["c56"]
            stored_ia = connection.execute("""SELECT assessment.indicator_id
                FROM m6_indicator_assessments assessment
                JOIN m5_assessment_situations situation ON situation.id=assessment.as_db_id
                JOIN m5_cycles cycle ON cycle.id=situation.cycle_db_id
                WHERE cycle.cycle_id=%s AND assessment.indicator_id=ANY(%s)""",
                (cycle, coverage["missing_required_target_ids"])).fetchall()
        missing_ids = set(coverage["missing_required_target_ids"])
        full = c56["coverage"]["full_m2"]
        assert not stored_ia
        assert missing_ids.isdisjoint(row["indicator_id"] for row in c56["observations"])
        assert missing_ids.isdisjoint(row["indicator_id"] for row in c56["indicator_contributions"])
        assert all(missing_ids <= set(full[field]["missing_ids"])
                   for field in ("opportunities", "indicator_assessments", "admissible_contributions"))
        fragment, = analyzed["output_json"]["fragments"]
        assert fragment["quote"] == OBSERVED_QUOTE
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
                "initial_runtime": initial, "route_coverage": coverage, "route_alarm": detail, "problems": listing,
                "program_plan": program_plan, "observed": report["coverage"],
                "completion": report["partial_result"], "affected_skills": skills,
                "evidence_fragment": fragment, "m6_omitted_indicators": [
                    {"indicator_id": indicator, "observation_opportunity": False,
                     "indicator_assessment": False, "numeric_contribution": False}
                    for indicator in sorted(missing_ids)
                ],
            }, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
            (output / "report-http.json").write_text(json.dumps(report_response, ensure_ascii=False, indent=2)
                                                    + "\n", encoding="utf-8")
            (output / "report.pdf").write_bytes(final_pdf.content)
