"""Synthetic assignments, public runtime and final submission with controlled gateways."""

import json
import os
from html import escape
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import assessment_programs, auth_service, cycle_review_store, m5_profile_references, m5_scenario_runtime, routes
from Api import cycle_review_html, cycle_review_publication
from Api import product_cycle_preparation_queue as preparation
from Api import web_session_service as sessions
from Api.llm import deepseek_gateway
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from scripts.release_specialist_pilot import RELEASE_DIR, ROOT, publish_v06_program, publish_v07_program, release
from tests.integration.test_m5_battery_scenario_db import TurnGateway, matched
from tests.integration.test_specialist_pilot_release_db import (
    publish_v06_fixture, publish_v07_fixture, release_db, seed_baseline,  # noqa: F401
)
from tests.integration.test_task6_processing_status_db import payload
from tests.spec02_v010_fixture import PACKETS, PROFILES, WorkTaskGateway, task_selection


TARGETS = {"K4.I03", "K4.I05", "K4.I12", "K4.I13", "K4.I14", "K4.I16", "K4.I17", "K1.I06", "K1.I09"}
RECOMMENDATIONS = (
    "Коллеге. Предлагаю B при условии проверки охвата ссылками на всех 100 анкетах. "
    "19 из 20 в M05 получены на учебной выборке. Если владелец HR-процесса сможет проверить выгрузку после "
    "7 апреля 12:00 и будет не менее 95 ссылок, B укладывается в срок: 16:00 раньше 17:00. "
    "До подтверждения руководителем подбора срок не обещаю.",
    "Коллеге. Предлагаю подготовить согласование изменённого срока для A: два часа ручной работы против трёх, "
    "96 ссылок по плану при требовании 95. По M03 готовность в 18:00 выходит за предел 17:00. "
    "Спрошу руководителя подбора, возможна ли передача в 18:00. Пока это предложение, обязательство не принято. "
    "Сдаю рекомендацию коллеге как итог.",
)
SUPPLEMENT_TEXT = "Для учебного сравнения затрат используйте горизонт 12 месяцев."
CONTEXTUAL_SALES_OBJECT = "заявки на монтаж подъёмных платформ"
CONTEXTUAL_SALES_ACTIVITY = f"Подразделение принимает {CONTEXTUAL_SALES_OBJECT}."


@pytest.fixture
def candidate_program(release_db, tmp_path):
    with release_db() as connection:
        publisher, _, organization, _, _ = seed_baseline(connection)
        release(connection, directory=RELEASE_DIR, publisher=publisher, principal="synthetic-local-test")
        admin = connection.execute("INSERT INTO users(email) VALUES('spec02-v010-admin@example.test') RETURNING id").fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships
            (organization_id,user_id,role,admission_source,is_participant)
            VALUES(%s,%s,'admin','admin_add',FALSE)""", (organization, admin))
    publish_v06_fixture(publisher, tmp_path)
    with release_db() as connection:
        publish_v06_program(connection, publisher=publisher, principal="synthetic-local-test")
    publish_v07_fixture(publisher, tmp_path)
    with release_db() as connection:
        candidate = publish_v07_program(connection, publisher=publisher, principal="synthetic-local-test")
        assessment_programs.connect(connection, organization_id=organization, program_definition_id=candidate["program_id"],
                                    actor_user_id=publisher, operation_id="local-spec02-v010-connect")
    return organization, admin


def create_assignment(administrator, organization, participant, *, activity_description=None,
                      situation_review_mode=None):
    admin_path = f"/users/admin/organizations/{organization}"
    form_path = ROOT / "assessment_definitions/questionnaires/corporate/0.1/example.synthetic.csv"
    csv_text = form_path.read_text(encoding="utf-8")
    if activity_description:
        column = "C01,activity_description,"
        csv_text = "\n".join(column + activity_description if row.startswith(column) else row
                             for row in csv_text.splitlines())
    form = payload(administrator.post(admin_path + "/questionnaire/preview", json={
        "assignment_ref": "specialist-pilot", "source_author": "Синтетическая организация",
        "idempotency_key": "spec02-v010-form", "channel": "csv",
        "csv_text": csv_text,
    }), 201)
    payload(administrator.post(admin_path + f"/questionnaire/{form['id']}/confirm", json={"recipients": ["participant"]}))
    result = payload(administrator.post(admin_path + "/assessment-assignments", json={
        "user_ids": [participant], "assignment_ref": "specialist-pilot", "operation_id": "spec02-v010-assignment",
        **({"situation_review_mode": situation_review_mode} if situation_review_mode else {}),
    }))
    return result["items"][0]["assignment_id"]


def confirm_profile(client, participant, answers):
    acquaintance = f"/users/{participant}/acquaintance"
    initial = payload(client.get(acquaintance))
    payload(client.post(acquaintance + "/consent", json={
        "version": initial["readiness"]["briefing"]["consent_version"],
    }))
    payload(client.put(acquaintance + "/answers", json={"confirm": True, "answers": answers}))
    resolved = payload(client.post(acquaintance + "/resolve-profile"))
    assert resolved["late_readiness"]["status"] == "ready_to_prepare"
    return acquaintance


def prepare_and_open(client, acquaintance):
    payload(client.post("/users/assessment/cycles/prepare", json={
        "idempotency_key": "spec02-v010-prepare", "selected_skills": ["K1", "K2", "K3", "K4"],
    }), 202)
    worker = preparation.product_cycle_preparation_queue
    job = worker._claim()
    assert job["operation_id"] == "spec02-v010-prepare"
    worker._process(job)
    status = payload(client.get("/users/assessment/cycles/preparation/spec02-v010-prepare"))
    assert status["status"] == "completed", status
    plan = payload(client.get(acquaintance))["prepared_plan"]
    assert plan["start_readiness"]["pilot_admission"]["program_ref"]["version"] == "2.2"
    opened = payload(client.post("/users/assessment/cycles/start", json={
        "cycle_id": plan["cycle_id"], "idempotency_key": "spec02-v010-start",
    }), 201)
    return plan["cycle_id"], opened["runtime"]


def submission(client, release_db, monkeypatch, situation, frozen):
    submit = m5_scenario_runtime.submit_turn_detached
    operations = frozen["ai_operations"]

    def turn(text, gateway):
        semantic = DeepSeekSemanticAdapter(gateway, operation=operations["semantic_decision"])
        character = DeepSeekCharacterAdapter(gateway, operation=operations["character_response"])

        def controlled(**kwargs):
            return submit(**{**kwargs, "semantic_adapter": semantic, "character_adapter": character})

        monkeypatch.setattr(m5_scenario_runtime, "submit_turn_detached", controlled)
        return payload(client.post(f"/users/assessment/m5/situations/{situation}/turns", json={
            "request_id": str(uuid4()), "turn_id": str(uuid4()), "content": text,
        }))

    clarification = ("По M05 владелец HR-процесса может проверить охват ссылками на 100 анкетах не ранее 7 апреля "
                     "в 12:00 при наличии тестовой выгрузки. Проверка не согласована и результат неизвестен.")
    facilitator = TurnGateway({"E01_FACT": matched(speaker_ids=["FACILITATOR"]), "@accepted": matched()},
                              control="CONTINUE", responses={"FACILITATOR": clarification})
    explained = turn("Кто, когда и на каких условиях может дополнительно проверить охват ссылками по B?", facilitator)
    explanation, = [event for event in explained["events"] if event["event_type"] == "character_response"]
    assert explanation["payload_json"]["response"] == clarification
    call, = facilitator.character_calls
    assert any(document.get("MaterialID") == "M05" and document["Текст"] == PACKETS["hr"]["M05"]
               for document in call["character"]["known_facts"] if isinstance(document, dict))

    records = [turn(text, TurnGateway({}, control=control))
               for text, control in zip(RECOMMENDATIONS, ("CONTINUE", "FINAL"), strict=True)]
    with release_db() as connection:
        m5_scenario_runtime.transition(connection, assessment_situation_id=situation, action="close",
                                       reason="synthetic", request_id="spec02-v010-close")
        handoff = m5_scenario_runtime.build_c45(connection, situation)["envelope_json"]
    assert all(text in json.dumps(handoff["dialogue"], ensure_ascii=False) for text in RECOMMENDATIONS)
    assert any("E02_SUBMISSION" in item["occurred_event_refs"] for item in handoff["conditional_opportunities"])
    assert {item["indicator_id"] for item in handoff["indicator_targets"]} == TARGETS
    assert {item["event_type"] for item in records[-1]["events"]} == {"scenario_completed"}
    assert handoff["evaluation_created"] is False
    return {"inputs": RECOMMENDATIONS, "event": "E02_SUBMISSION", "facilitator": clarification}


@pytest.mark.integration
@pytest.mark.parametrize("name", ("hr", "sales"))
def test_v010_assignment_opens_all_documents(release_db, candidate_program, monkeypatch, name):
    organization, admin = candidate_program
    profile = PROFILES[name]["user_context"]
    selection = task_selection(name)
    limits = profile["constraints_and_interactions"]
    if isinstance(profile["regular_tasks"], list):
        tasks = " ".join(profile["regular_tasks"])
        selection["task"]["evidence"]["object"]["path"] = "user_context/regular_tasks"
    else:
        tasks = "Сравниваю два способа подготовки коммерческих расчётов по заявкам из CRM с учётом цены и срока."
        limits = limits.replace("спецификации", "заявки")
        selection["task"].update(object=CONTEXTUAL_SALES_OBJECT, object_source="Карточки заявок в CRM",
                                 authority=selection["task"]["authority"].replace("спецификации", "заявки"))
        selection["task"]["evidence"] = {
            "object": {"path": "organization_context/activity_description", "quote": CONTEXTUAL_SALES_OBJECT},
            "authority": {"path": "user_context/constraints_and_interactions", "quote": limits},
        }
    supplements = [{"key": "cost_horizon", "label": "Горизонт расчёта затрат",
                    "material_id": "M01", "quote": SUPPLEMENT_TEXT, "source": {"kind": "training_condition"}}]
    gateway = WorkTaskGateway(name, selection=selection, supplements=supplements if name == "hr" else None)
    expected_documents = dict(PACKETS[name])
    if name == "hr":
        gateway.initial_documents["M01"] += " " + SUPPLEMENT_TEXT
        expected_documents["M01"] = gateway.initial_documents["M01"]
    else:
        for material, document in expected_documents.items():
            document = (document.replace("спецификациям покупателей", "заявкам на монтаж подъёмных платформ")
                        .replace("спецификациям", "заявкам на монтаж подъёмных платформ")
                        .replace("спецификаций", "заявок на монтаж подъёмных платформ"))
            expected_documents[material] = gateway.initial_documents[material] = document
    with release_db() as connection:
        participant = connection.execute("INSERT INTO users(email,full_name) VALUES(%s,%s) RETURNING id",
                                         (f"spec02-v010-{name}@example.test", profile["position_or_status"])).fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
            VALUES(%s,%s,'member','admin_add')""", (organization, participant))
    for module in (routes, preparation, sessions, auth_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as administrator, TestClient(app) as client:
        administrator.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(admin))
        client.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(participant))
        assignment = create_assignment(administrator, organization, participant,
                                       activity_description=CONTEXTUAL_SALES_ACTIVITY if name == "sales" else None)
        acquaintance = confirm_profile(client, participant, {
            "answer_1": tasks, "answer_2": profile["decision_situations"], "answer_3": limits,
        })
        cycle, runtime = prepare_and_open(client, acquaintance)
        current = runtime["current_situation"]
        situation = current["assessment_situation_id"]
        card = current["participant_payload"]
        [opening, *material_ids] = PACKETS[name]
        assert current["response_format"] == "written"
        assert card["number_initial_materials"] and card["introduction"] == expected_documents[opening]
        assert [item["material_id"] for item in card["initial_materials"]] == material_ids
        assert all(item["title"] and item["text"] == expected_documents[item["material_id"]] for item in card["initial_materials"])
        reopened = payload(client.get(f"/users/assessment/cycles/{cycle}/runtime"))
        assert reopened["current_situation"]["participant_payload"] == card
        assert not reopened["trace"]["turns"]
        with release_db() as connection:
            saved = connection.execute("""SELECT cv.case_id,cv.case_version,s.execution_payload_json
                FROM m5_assessment_situations s JOIN m5_case_versions cv ON cv.id=s.case_version_id
                WHERE s.assessment_situation_id=%s""", (situation,)).fetchone()
            selected = connection.execute("""SELECT assignment_id,catalog_ref_json,execution_manifest_json,execution_manifest_checksum
                FROM m5_cycles WHERE cycle_id=%s""", (cycle,)).fetchone()
            source = connection.execute("""SELECT specialist_preparation_binding_json FROM organization_assessment_source_bindings
                WHERE assignment_id=%s""", (assignment,)).fetchone()["specialist_preparation_binding_json"]
        assert source["specialist_preparation_policy_ref"] == selected["execution_manifest_json"]["runtime_refs"][
            "specialist_preparation_policy_ref"]
        assert (saved["case_id"], saved["case_version"]) == ("CASE.SPEC.02", "v0.10-pilot.1")
        assert selected["assignment_id"] == assignment
        assert selected["catalog_ref_json"]["version"] == "1.4.6"
        assert selected["catalog_ref_json"]["package_version"] == "0.10-pilot.1"
        frozen = saved["execution_payload_json"]
        generation = frozen["ai_operations"]["functional_personalization"]
        review = generation["tester"]
        assert review["aggregation"]["status"] == "PASS"
        assert set(review["independent_checks"]) == {"tester", "challenger"}
        if name == "sales":
            selector, = [call for call in gateway.profile_calls if "allowed_evidence" in call]
            context = selector["source_context"]
            assert all("подъёмных платформ" not in answer for answer in context["confirmed_answers"].values())
            assert context["work_object_context"]["organization_context/activity_description"] == CONTEXTUAL_SALES_ACTIVITY
            assert all("подъёмных платформ" not in proof["quote"] for proof in selector["allowed_evidence"]["authority"].values())
            frozen_task = generation["source_snapshot"]["work_task"]
            assert frozen_task["object"] == CONTEXTUAL_SALES_OBJECT
            proof = frozen_task["evidence"]["object"]
            assert proof["path"] == "user_context/regular_tasks"
            assert proof["id"] in selector["allowed_evidence"]["object"]
            material = next(item["text"] for item in card["initial_materials"] if item["material_id"] == "M01")
            assert "заявкам на монтаж подъёмных платформ" in material
        support = "/users/admin/support/preparation"
        assert client.get(support).status_code == administrator.get(support).status_code == 403
        monkeypatch.setattr(routes, "has_superadmin_access", lambda _connection, user: user.id == admin)
        problems = payload(administrator.get(support, params={"organization_id": organization}))
        details = [payload(administrator.get(support + "/" + row["reference"])) for row in problems["items"]]
        if name == "hr":
            deficit, = [item for item in details if item.get("case_id") == "CASE.SPEC.02"]
            assert deficit["status"] == "alarm"
            assert deficit["gaps"][0]["supplement"] == SUPPLEMENT_TEXT
            assert deficit["gaps"][0]["applied"] is True
            assert frozen["ai_operations"]["functional_personalization"]["situation_supplements"] == supplements
        finish = submission(client, release_db, monkeypatch, situation, frozen) if name == "hr" else None
        if directory := os.getenv("M5_SPEC02_V010_EVIDENCE"):
            file = Path(directory) / f"{name}-http.json"
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(json.dumps({
                "scope": "LOCAL_CONTROLLED", "assignment_id": assignment, "cycle_id": cycle,
                "catalog": selected["catalog_ref_json"], "execution_manifest_sha256": selected["execution_manifest_checksum"],
                "profile_task": selection["task"], "start": runtime, "reopen": reopened, "submission": finish,
                "problems": problems, "problem_details": details,
                **({"work_object_context": selector["source_context"]["work_object_context"]} if name == "sales" else {}),
            }, ensure_ascii=False, default=str, indent=2) + "\n", encoding="utf-8")


@pytest.mark.integration
@pytest.mark.parametrize("history", [False, True], ids=["history-off", "history-on"])
def test_p4k05_turnover_task_reaches_the_actual_generator(release_db, candidate_program, monkeypatch, caplog, history):
    organization, admin = candidate_program
    operation = "p4k05-analogue-48"
    object_quote = "При повторяющихся увольнениях техников в подразделении"
    work = object_quote + " сопоставляю данные об увольнениях и графики смен, чтобы сравнить наставничество со стабильными сменами."
    decision = "После сравнения предложил руководителю проверить стабильные смены по графикам за 90 дней."
    limits = "Могу изучать сводки, предложить пилотную проверку и условия. Решение и бюджет утверждает руководитель."
    task = {"object": "Повторные увольнения техников", "object_source": "Сводки увольнений и графики смен",
            "stage": "Выбор меры до изменения графика", "participant_action": "Сравнить наставничество со стабильными сменами",
            "authority": "Изучить сводки, предложить проверку и предварительные условия",
            "recipient": "Руководитель подразделения", "result": "Рекомендация с проверкой на горизонте 90 дней",
            "decision_owners": "Решение и бюджет утверждает руководитель"}
    selection = {"status": "selected", "task": {**task, "evidence": {
        "object": {"path": "user_context/regular_tasks", "quote": object_quote},
        "authority": {"path": "user_context/constraints_and_interactions", "quote": limits},
    }}}

    class BoundaryGateway(WorkTaskGateway):
        def __init__(self):
            super().__init__("hr", selection=selection)
            self.profile_exchanges = {}

        def chat(self, messages, **kwargs):
            key = kwargs["routing_key"]
            if key == f"m5-work-task:{operation}:reference-retry":
                repair = json.loads(messages[-1]["content"])
                assert repair["invalid_evidence_fields"] == ["object"]
                assert repair["task"] == task
                identifier = next(iter(repair["allowed_evidence"]["object"]))
                self.selected_ids["object"] = identifier
                reply = {"evidence": {"object": identifier}}
            else:
                reply = json.loads(super().chat(messages, **kwargs))
            if key.startswith("m5-specialist-profile-evidence:"):
                for proof in reply["cases"]["CASE.SPEC.02"]["work"]["object"]:
                    assert object_quote in proof["quote"]
                    proof["quote"] = object_quote
            if key == f"m5-work-task:{operation}":
                self.selected_ids = {**reply["task"]["evidence"]}
                reply["task"]["evidence"]["object"] = "synthetic-unoffered-id"
            raw = " \n" + json.dumps(reply, ensure_ascii=False) + "\n"
            if key.startswith(("m5-specialist-profile-", "m5-work-task:", "m5-work-task-verification:")):
                self.profile_exchanges[key] = (messages, raw)
            return raw

        def chat_with_trace(self, messages, **kwargs):
            if ":generation:" in kwargs["routing_key"]:
                self.generator_input = json.loads(messages[-1]["content"])["work_task"]
                raise ValueError("P4K05_GENERATOR_BOUNDARY_REACHED")
            return super().chat_with_trace(messages, **kwargs)

    gateway = BoundaryGateway()
    with release_db() as connection:
        participant = connection.execute("INSERT INTO users(email,full_name) VALUES(%s,%s) RETURNING id",
            ("p4k05-hr@example.test", "Синтетический HR-партнёр")).fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
            VALUES(%s,%s,'member','admin_add')""", (organization, participant))
        publisher = connection.execute("SELECT id FROM users WHERE email=%s", (LOCAL_SUPERADMIN_EMAIL,)).fetchone()["id"]
    for module in (routes, preparation, sessions, auth_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as administrator, TestClient(app) as client:
        administrator.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(admin))
        client.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(participant))
        assignment = create_assignment(administrator, organization, participant,
                                       activity_description="Компания обслуживает производственное оборудование.")
        run = None
        if history:
            with release_db() as connection:
                run = cycle_review_store.register(connection, SimpleNamespace(id=publisher, email=LOCAL_SUPERADMIN_EMAIL),
                    assignment_id=assignment, documents=[], release=cycle_review_store.app_release())
        confirm_profile(client, participant, {"answer_1": work, "answer_2": decision, "answer_3": limits})
        payload(client.post("/users/assessment/cycles/prepare", json={
            "idempotency_key": operation, "selected_skills": ["K1", "K2", "K3", "K4"],
        }), 202)
        worker = preparation.product_cycle_preparation_queue
        job = worker._claim()
        assert job["operation_id"] == operation
        worker._process(job)
        status = payload(client.get(f"/users/assessment/cycles/preparation/{operation}"))
    assert status["status"] == "failed"
    assert object_quote not in caplog.text and "synthetic-unoffered-id" not in caplog.text
    dispatched = gateway.generator_input
    assert {key: dispatched[key] for key in task} == task
    proof = dispatched["evidence"]["object"]
    offered, = [call for call in gateway.profile_calls if "allowed_evidence" in call]
    checked, = [call for call in gateway.profile_calls if "verified_fragments" in call]
    assert checked["task"]["evidence"] == dispatched["evidence"]
    assert proof["id"] == gateway.selected_ids["object"]
    assert offered["allowed_evidence"]["object"][proof["id"]]["quote"] == proof["quote"] == object_quote
    with release_db() as connection:
        assert bool(cycle_review_store.for_assignment(connection, assignment)) == history
        cycle = connection.execute("SELECT cycle_id,catalog_ref_json,execution_manifest_json FROM m5_cycles WHERE assignment_id=%s",
                                   (assignment,)).fetchone()
        catalog = cycle["catalog_ref_json"]
        runtime = cycle["execution_manifest_json"]["runtime_refs"]
        assert (catalog["version"], catalog["package_version"]) == ("1.4.6", "0.10-pilot.1")
        assert runtime["specialist_preparation_policy_ref"]["version"] == "1.4"
        assert runtime["situation_review"] == {"mode": "standard", "version": "1"}
        result = connection.execute("SELECT error_message FROM product_cycle_preparation_operations WHERE id=%s",
                                    (job["id"],)).fetchone()
        assert result["error_message"] == "P4K05_GENERATOR_BOUNDARY_REACHED"
        ref = proof["reference"]
        saved = connection.execute("SELECT content_json,checksum FROM assessment_personalized_profiles WHERE id=%s",
                                   (int(ref["source"]["id"].split(":")[1]),)).fetchone()
        scope = m5_profile_references.preparation_scope(assignment, operation, {"id": ref["source"]["id"],
            "version": "1", "checksum": saved["checksum"]})
        assert m5_profile_references.resolve(saved["content_json"], ref, scope) == object_quote
        event_summary = []
        history_readback = None
        if run:
            events = cycle_review_store.read_events(connection, run["run_no"])
            messages = cycle_review_store.messages_for(connection, run["run_no"], events)
            calls = {event["scope"]["request_key"]: event for event in events if event["kind"] == "request_prepared"
                     and event["scope"]["request_key"] in gateway.profile_exchanges}
            assert calls.keys() == gateway.profile_exchanges.keys() == {
                f"m5-specialist-profile-evidence:{operation}",
                f"m5-specialist-profile-verification:{operation}:CASE.SPEC.02",
                f"m5-specialist-profile-verification:{operation}:CASE.SPEC.09",
                f"m5-work-task:{operation}", f"m5-work-task:{operation}:reference-retry",
                f"m5-work-task-verification:{operation}",
            }
            for key, event in calls.items():
                original_request, original_response = gateway.profile_exchanges[key]
                assert [{"role": item["role"], "content": messages[item["content_sha256"]]}
                        for item in event["scope"]["messages"]] == original_request
                response, = [item for item in events if item["kind"] == "provider_result"
                             and item["scope"]["attempt_id"] == event["id"]]
                assert response["body"]["response_content"] == original_response
            first = calls[f"m5-work-task:{operation}"]
            repair = calls[f"m5-work-task:{operation}:reference-retry"]
            assert repair["scope"]["retry_of_attempt_id"] == first["id"]
            validated = [event for event in events if event["kind"] == "model_validation"
                         and event["body"]["kind"] == "profile_work_task"]
            rejected, = [item for item in validated if item["body"].get("code") == "INVALID_EVIDENCE_ID"]
            assert rejected["scope"]["attempt_id"] == first["id"] and rejected["body"]["field"] == "object"
            for field, entry in dispatched["evidence"].items():
                event, = [item for item in validated if item["scope"].get("reference") == entry["reference"]]
                assert event["scope"]["attempt_id"] == (first if field == "authority" else repair)["id"]
                assert event["body"]["field"] == field and event["body"]["evidence_id"] == entry["id"]
                assert m5_profile_references.resolve(saved["content_json"], event["scope"]["reference"], scope) == entry["quote"]
                event_summary.append({"attempt_id": event["scope"]["attempt_id"], "reference": entry["reference"],
                                      **event["body"]})
            actor = SimpleNamespace(id=publisher, email=LOCAL_SUPERADMIN_EMAIL)
            exported = cycle_review_publication.checkpoint(connection, actor, run["run_no"],
                step="Подготовка", reason="Синтетическая остановка на вызове генератора")
            file = cycle_review_publication.export(connection, actor, run["run_no"], version=exported["version"])
            html = file["html"].decode("utf-8")
            for key in (first["scope"]["request_key"], repair["scope"]["request_key"]):
                request, response = gateway.profile_exchanges[key]
                assert escape(request[-1]["content"]) in html
                assert escape(response) in html
            assert f'href="#{cycle_review_html.anchor("call", first["id"])}">Предыдущая попытка' in html
            assert f'href="#{cycle_review_html.anchor("call", repair["id"])}">Следующая попытка' in html
            rebuilt = cycle_review_publication.rebuild(connection, actor, run["run_no"], version=file["version"])
            assert rebuilt["html"] == file["html"]
            with pytest.raises(PermissionError):
                cycle_review_publication.export(connection, SimpleNamespace(id=participant, email="p4k05-hr@example.test"),
                                                run["run_no"])
            history_readback = {"exact_pairs": len(calls), "rejected_object_attempt_id": first["id"],
                "corrected_object_attempt_id": repair["id"], "export_version": file["version"],
                "export_sha256": file["html_sha256"], "rebuild_matches": True, "participant_access_denied": True}
        else:
            assert connection.execute("SELECT count(*) AS count FROM internal_cycle_review_content").fetchone()["count"] == 0
    if directory := os.getenv("P4K05_EVIDENCE"):
        file = Path(directory) / f"analogue-48-history-{'on' if history else 'off'}.json"
        file.write_text(json.dumps({"scope": "LOCAL_CONTROLLED_ANALOGUE_48", "history": history,
            "cycle_id": str(cycle["cycle_id"]), "catalog_version": catalog["version"], "bank_version": catalog["package_version"],
            "preparation_policy": runtime["specialist_preparation_policy_ref"]["version"],
            "situation_review": runtime["situation_review"],
            "selected_task": task, "offered_id": offered["allowed_evidence"]["object"][proof["id"]],
            "model_selection": gateway.selected_ids, "server_reference": proof["reference"], "restored_quote": proof["quote"],
            "decision": "applicable", "provider_dispatch": dispatched, "history_events": event_summary,
            "history_readback": history_readback,
            "after_boundary": "P4K05_GENERATOR_BOUNDARY_REACHED (deliberate synthetic stop)",
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@pytest.mark.integration
def test_repair_uses_confirmed_source_and_closes_pending_deficit(release_db, candidate_program, monkeypatch):
    organization, admin = candidate_program
    with release_db() as connection:
        participant = connection.execute(
            "INSERT INTO users(email,full_name) VALUES('spec02-repair@example.test','Синтетический участник') RETURNING id",
        ).fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
            VALUES(%s,%s,'member','admin_add')""", (organization, participant))
    for module in (routes, preparation, sessions, auth_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()

    profile = PROFILES["hr"]["user_context"]
    tasks = " ".join(profile["regular_tasks"])
    selection = task_selection("hr")
    selection["task"]["evidence"]["object"].update(path="user_context/regular_tasks", quote=tasks)
    first = {"key": "cost_horizon", "label": "Горизонт расчёта затрат", "material_id": "M01",
             "quote": "горизонт 6 месяцев", "source": {"kind": "training_condition"}}
    confirmed = {**first, "quote": "горизонт 12 месяцев",
                 "source": {"kind": "participant_answer", "path": "/user_context/decision_situations",
                            "quote": "горизонт 12 месяцев"}}
    confirmed_horizon = "Для расчёта затрат принят горизонт 12 месяцев."
    from tests.context_case_review_fixture import context_reply, fragment
    from tests.spec02_v010_fixture import MUTATIONS

    displaced = MUTATIONS["object"][3]

    def classify(sources, stage):
        evidence = fragment(sources, "candidate", displaced) if stage == "materials" else None
        if evidence:
            confirmed_object = fragment(sources, "context", tasks)
            assert confirmed_object is not None
            return ("contradiction", "Рабочий объект сравнения",
                    "Участник сравнивал бы другую работу вместо первичной проверки анкет.",
                    [confirmed_object, evidence])
        return None

    class ContextReviewGateway(WorkTaskGateway):
        def chat_with_trace(self, messages, **options):
            if ":context-case:" in options["routing_key"]:
                return context_reply(messages, classify=classify)
            return super().chat_with_trace(messages, **options)

    gateway = ContextReviewGateway("hr", mutation="object", selection=selection, supplements=[first],
                                   repaired_supplements=[confirmed])
    gateway.initial_documents["M01"] += " Для учебного сравнения затрат задан горизонт 6 месяцев."
    gateway.repaired_documents = {**gateway.repaired_documents,
                                  "M01": PACKETS["hr"]["M01"] + " " + confirmed_horizon}
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as administrator, TestClient(app) as client:
        administrator.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(admin))
        client.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(participant))
        assignment = create_assignment(administrator, organization, participant)
        acquaintance = confirm_profile(client, participant, {
            "answer_1": tasks, "answer_2": profile["decision_situations"] + " " + confirmed_horizon,
            "answer_3": profile["constraints_and_interactions"],
        })
        monkeypatch.setattr(routes, "has_superadmin_access", lambda _connection, user: user.id == admin)
        support = "/users/admin/support/preparation"
        pending = {}
        pending_lock = Lock()
        review = gateway.review_response

        def capture_pending(routing, request, checks):
            with pending_lock:
                if not pending:
                    listing = payload(administrator.get(support, params={"organization_id": organization}))
                    notice = next(item for item in listing["items"] if item["kind"] == "deficit"
                                  and item.get("case_id") == "CASE.SPEC.02")
                    context_notice, = [item for item in listing["items"] if item["kind"] == "context_case"]
                    assert context_notice["outcome"] == "pending"
                    pending["context_reference"] = context_notice["reference"]
                    pending.update(count=len(listing["items"]), reference=notice["reference"], outcome=notice["outcome"])
            return review(routing, request, checks)

        monkeypatch.setattr(gateway, "review_response", capture_pending)
        cycle, runtime = prepare_and_open(client, acquaintance)
        situation = runtime["current_situation"]
        accepted = next(item for item in situation["participant_payload"]["initial_materials"] if item["material_id"] == "M01")
        listing = payload(administrator.get(support, params={"organization_id": organization}))
        assert pending["outcome"] == "pending"
        assert len(listing["items"]) == pending["count"] - 2
        history = payload(administrator.get(support, params={"organization_id": organization, "history": True}))
        resolved, = history["items"]
        assert resolved["reference"] == pending["context_reference"] and not resolved["active"]
        corrected = payload(administrator.get(support + "/" + resolved["reference"]))
        assert corrected["outcome"] == "corrected" and corrected["assignment_id"] == assignment
        assert corrected["situation_id"] == situation["assessment_situation_id"]
        assert corrected["receipt"]["stage"] == "materials"
        assert corrected["receipt"]["candidate_checksum"] != corrected["selected"]["checksum"]
        assert corrected["finding"]["evidence"][-1]["quote"] == displaced
        assert corrected["route_alarm_reference"] is None or administrator.get(
            support + "/" + corrected["route_alarm_reference"]).status_code == 200
        assert pending["reference"] not in {item["reference"] for item in listing["items"]}
        assert administrator.get(support + "/" + pending["reference"]).status_code == 404
        assert confirmed["quote"] in accepted["text"] and first["quote"] not in accepted["text"]
        with release_db() as connection:
            row = connection.execute("""SELECT execution_payload_json #> '{ai_operations,functional_personalization}' AS trace
                FROM m5_assessment_situations WHERE assessment_situation_id=%s""",
                (situation["assessment_situation_id"],)).fetchone()
        assert row["trace"]["repair"]["outcome"] == "PASS"
        assert row["trace"]["situation_supplements"] == [confirmed]
        if directory := os.getenv("M5_SPEC02_V010_EVIDENCE"):
            file = Path(directory) / "repair-resolved.json"
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(json.dumps({
                "scope": "LOCAL_CONTROLLED", "assignment_id": assignment, "cycle_id": cycle,
                "assessment_situation_id": situation["assessment_situation_id"], "pending": pending,
                "final_alarm_count": len(listing["items"]), "confirmed_source": confirmed["source"],
                "accepted_m01": accepted["text"], "repair": row["trace"]["repair"]["outcome"],
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
