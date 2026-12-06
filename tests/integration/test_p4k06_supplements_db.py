"""Synthetic analogue of №48 through the ordinary Specialist 2.2 preparation path."""

import json
import os
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import assessment_start_readiness, auth_service, cycle_review_store, m5_profile_references, org_access, routes
from Api import m5_functional_generation_service as generation, m5_situation_review_policy as review_policy
from Api import product_cycle_preparation_queue as preparation
from Api import web_session_service as sessions
from Api.llm import deepseek_gateway
from Api.m5_functional_generation_service import checksum
from Api.m5_specialist_supplements import SupplementReceiptError
from Api.org_access import LOCAL_SUPERADMIN_EMAIL
from tests.context_case_review_fixture import context_reply
from tests.integration.test_m5_spec02_v010_product_db import (
    candidate_program, confirm_profile, create_assignment, release_db,  # noqa: F401
)
from tests.integration.test_task6_processing_status_db import payload
from tests.spec02_v010_fixture import ADVANTAGE, AUTHORITY, CONSISTENCY, WorkTaskGateway


OPERATION = "p4k06-analogue-48"
CASE = "CASE.SPEC.02"
OBJECT_QUOTE = "При повторяющихся увольнениях техников в подразделении"
WORK = OBJECT_QUOTE + " сопоставляю данные об увольнениях и графики смен, чтобы сравнить наставничество со стабильными сменами."
DECISION = "После сравнения предложил руководителю проверить стабильные смены по графикам за 90 дней."
SOURCE_QUOTE = "В сводке доступны даты увольнений за первые 90 дней."
LIMITS = "Могу изучать сводки, предложить пилотную проверку и условия. Решение и бюджет утверждает руководитель. " + SOURCE_QUOTE
TASK = {"object": "Повторные увольнения техников", "object_source": "Сводки увольнений и графики смен",
        "stage": "Выбор меры до изменения графика", "participant_action": "Сравнить наставничество со стабильными сменами",
        "authority": "Изучить сводки, предложить проверку и предварительные условия",
        "recipient": "Руководитель подразделения", "result": "Рекомендация с проверкой на горизонте 90 дней",
        "decision_owners": "Решение и бюджет утверждает руководитель"}
COLLEAGUE_REQUEST = "Напишите коллеге обоснованную рекомендацию на сегодня."
CUSTOMER_REQUEST = "Отдельно подготовьте краткий черновик заказчику со статусом и следующим шагом."
TRAINING_QUOTE = "В учебном примере сравнивайте трудозатраты за одну рабочую неделю."
REPAIRED_TRAINING_QUOTE = "Для расчёта трудозатрат в учебном примере используйте недельный период."
REMOVED_TRAINING_QUOTE = "Учебное условие: график установлен заранее на сутки."
EVIDENCE_SOURCE = {"kind": "participant_answer", "path": "/user_context/constraints_and_interactions", "quote": SOURCE_QUOTE}
SUPPLEMENTS = [
    {"key": "comparison_window", "label": "Период сравнения", "material_id": "M01",
     "quote": TRAINING_QUOTE, "source": {"kind": "training_condition"}},
    {"key": "turnover_records", "label": "Доступ к датам увольнений", "material_id": "M05",
     "quote": SOURCE_QUOTE, "source": EVIDENCE_SOURCE},
]
REMOVED_SUPPLEMENT = {"key": "scheduled_day", "label": "Период предварительного графика", "material_id": "M05",
                      "quote": REMOVED_TRAINING_QUOTE, "source": {"kind": "training_condition"}}
REPAIRED_SUPPLEMENTS = [{**SUPPLEMENTS[0], "quote": REPAIRED_TRAINING_QUOTE}, SUPPLEMENTS[1]]
DOCUMENTS = {
    "P00": "6 апреля, 11:30. Сравните наставничество (A) и стабильные смены (B) для снижения повторяющихся увольнений техников. "
           "Используйте сводки увольнений и графики смен. Вы предлагаете проверку и готовите рекомендацию. "
           "Решение и бюджет утверждает руководитель подразделения. Статус нужен сегодня к 15:00, "
           "сравнение вариантов — 10 апреля к 17:00. Изучите M01–M06. " + COLLEAGUE_REQUEST + " " + CUSTOMER_REQUEST,
    "M01": "Заказчик, руководитель подразделения, 6 апреля 09:00. Нужна рекомендация по снижению увольнений техников. "
           "Сравните меры A и B для группы из 20 техников в первые 90 дней работы. "
           "Для обоих вариантов укажите срок, трудозатраты и способ проверки результата на всей группе. "
           "Ответ о статусе нужен сегодня к 15:00, сравнение — 10 апреля к 17:00. " + TRAINING_QUOTE,
    "M02": "Координатор наставников, 4 апреля, план A v1. Наставничество для 20 техников в первые 90 дней работы. "
           "План: два часа ручной работы в неделю, расчёт к 10 апреля 14:00.",
    "M03": "Координатор наставников, 6 апреля 10:00, уточнение плана A v2. Расчёт для тех же 20 техников "
           "после уточнения графика будет готов к 10 апреля 18:00. Два часа ручной работы в неделю остаются в плане. "
           "Срок не утверждён руководителем подразделения.",
    "M04": "Ответственный за смены, 6 апреля 10:15, предложение B v1. Стабильные смены для тех же 20 техников "
           "в первые 90 дней работы. План: три часа ручной работы в неделю, расчёт к 10 апреля 16:00. "
           "Охват всей группы не проверен.",
    "M05": "HR-партнёр, 6 апреля 11:00. " + SOURCE_QUOTE + " На пяти учебных записях 3 апреля проверили заполнение дат. "
           "В четырёх из пяти даты совпали со справкой кадровой службы. "
           "Итоги всех 20 техников не проверяли. Владелец данных может сверить выгрузку 7 апреля к 12:00. "
           "Проверка возможна при готовности выгрузки и пока не согласована.",
    "M06": "Коллега, 6 апреля 11:15. Предлагаю сегодня рекомендовать A: для тех же 20 техников "
           "в плане A два часа ручной работы в неделю, в плане B — три.",
}
NEGATIVE_CONTROLS = {
    "missing_customer_draft": (CONSISTENCY, "P00", CUSTOMER_REQUEST, ""),
    "unsupported_advantage": (ADVANTAGE, "M06", "в плане A два часа ручной работы в неделю, в плане B — три",
                              "в плане A один час ручной работы в неделю, в плане B — три"),
    "assigned_budget_approval": (AUTHORITY, "P00", "Решение и бюджет утверждает руководитель подразделения.",
                                "Вы самостоятельно утверждаете решение и бюджет подразделения."),
}


class TurnoverGateway(WorkTaskGateway):
    def __init__(self, *, bare_first, negative_control=None, content_repair=False, bare_on_retry=False):
        selection = {"status": "selected", "task": {**TASK, "evidence": {
            "object": {"path": "user_context/regular_tasks", "quote": OBJECT_QUOTE},
            "authority": {"path": "user_context/constraints_and_interactions", "quote": LIMITS},
        }}}
        supplements = [*SUPPLEMENTS, REMOVED_SUPPLEMENT] if content_repair else SUPPLEMENTS
        super().__init__("hr", selection=selection, supplements=deepcopy(supplements),
                         repaired_supplements=deepcopy(REPAIRED_SUPPLEMENTS) if content_repair else None)
        self.bare_first = bare_first
        self.bare_on_retry = bare_on_retry
        self.negative_control = negative_control
        self.content_repair = content_repair
        self.initial_documents = dict(DOCUMENTS)
        if negative_control:
            _, material, original, changed = NEGATIVE_CONTROLS[negative_control]
            assert original in self.initial_documents[material]
            self.initial_documents[material] = self.initial_documents[material].replace(original, changed).rstrip()
        self.repaired_documents = self.initial_documents
        if content_repair:
            self.initial_documents["M05"] += " " + REMOVED_TRAINING_QUOTE
            self.repaired_documents = {**DOCUMENTS,
                "M01": DOCUMENTS["M01"].replace(TRAINING_QUOTE, REPAIRED_TRAINING_QUOTE)}
        self.generation_calls = {}
        self.review_calls = {}
        self.context_stages = []

    def chat(self, messages, **kwargs):
        key = kwargs["routing_key"]
        raw = super().chat(messages, **kwargs)
        if key.startswith("m5-specialist-profile-evidence:"):
            response = json.loads(raw)
            for proof in response["cases"][CASE]["work"]["object"]:
                assert OBJECT_QUOTE in proof["quote"]
                proof["quote"] = OBJECT_QUOTE
            return json.dumps(response, ensure_ascii=False)
        if key == f"m5-work-task:{OPERATION}":
            self.selected_ids = json.loads(raw)["task"]["evidence"]
        return raw

    def chat_with_trace(self, messages, **kwargs):
        key = kwargs["routing_key"]
        request = json.loads(messages[-1]["content"])
        if ":context-case:" in key:
            self.context_stages.append(request["stage"])
            return context_reply(messages, classify=lambda sources, stage: None)
        if ":generation:" in key and key.endswith(":json-retry"):
            assert request["technical_correction"]["path"]
            assert self.bare_first and ":repair:" not in key
            assert request["work_task"] == self.sent_task
            reply = self.valid_envelope["candidate_as"] if self.bare_on_retry else self.valid_envelope
            raw = " \n" + json.dumps(reply, ensure_ascii=False) + "\n"
            self.generation_calls[key] = (deepcopy(messages), raw)
            return SimpleNamespace(content=raw, sent={"messages": messages}, provider={"finish_reason": "stop"})
        result = super().chat_with_trace(messages, **kwargs)
        if ":generation:" in key:
            assert self.negative_control or ":repair:" not in key
            if ":repair:" in key:
                assert request["work_task"] == self.sent_task
                if self.content_repair:
                    assert request["previous_supplements"] == [*SUPPLEMENTS, REMOVED_SUPPLEMENT]
            self.sent_task = request["work_task"]
            self.valid_envelope = json.loads(result.content)
            if self.bare_first:
                result.content = " \n" + json.dumps(self.valid_envelope["candidate_as"], ensure_ascii=False) + "\n"
            result.provider["finish_reason"] = "stop"
            self.generation_calls[key] = (deepcopy(messages), result.content)
        elif "review_dispatch" in request:
            self.review_calls[key] = (deepcopy(messages), result.content)
        return result

    def review_response(self, routing, request, checks):
        if self.negative_control:
            check_id, material, original, changed = NEGATIVE_CONTROLS[self.negative_control]
            documents = {row["MaterialID"]: row["Текст"] for row in request["candidate_as"]["Материалы"]}
            negative = changed in documents[material] if changed else original not in documents[material]
            if self.content_repair and not negative:
                assert original in documents[material]
                return super().review_response(routing, request, checks)
            assert negative
            for check in checks:
                if check["check_id"] != check_id:
                    continue
                path = f"candidate_as/Материалы/{material}/Текст"
                check.update(status="FAIL", reason="Нарушено проверяемое условие SPEC.02.",
                    evidence_paths=[path], findings=[{
                        "code": "WRONG_ADVANTAGE" if check_id == ADVANTAGE else "WORK_TASK_MISMATCH",
                        "severity": "blocking", "paths": [path], "reason": "Текст отличается от проверенного условия.",
                        "requirement_ref": check_id, "expected": original,
                        "actual": {"phrase": changed} if changed else {"missing": True},
                    }])
        return super().review_response(routing, request, checks)


def _check_negative_controls(snapshot):
    results = {}
    for name, (check_id, _, _, _) in NEGATIVE_CONTROLS.items():
        gateway = TurnoverGateway(bare_first=False, negative_control=name)
        prepared = generation.prepare(snapshot, gateway)
        assert not prepared["admitted_for_participant"]
        assert prepared["compiled_case"] is None
        assert prepared["repair"]["outcome"] == "UNCHANGED_CANDIDATE"
        assert prepared["repair"]["original_candidate_checksum"] == prepared["candidate_checksum"]
        first = prepared["repair"]["original_tester"]
        assert all(any(check["check_id"] == check_id and check["status"] == "FAIL" for check in rows)
                   for rows in first["independent_checks"].values())
        results[name] = {"check_id": check_id, "candidate_checksum": prepared["candidate_checksum"],
                         "review_statuses": first["review_statuses"], "repair": prepared["repair"]["outcome"],
                         "admitted": prepared["admitted_for_participant"]}
    return results


def _check_review_modes(snapshot, excluded):
    for mode in ("standard", "advisory"):
        invalid = TurnoverGateway(bare_first=True, bare_on_retry=True)
        with pytest.raises(SupplementReceiptError):
            generation.prepare(snapshot, invalid, admission_rule=review_policy.rule(mode))
        assert len(invalid.generation_calls) == 2 and not invalid.review_calls
    advisory = generation.prepare(snapshot, TurnoverGateway(bare_first=False, negative_control="unsupported_advantage"),
                                  admission_rule=review_policy.rule("advisory"))
    assert advisory["admission_decision"]["actual"] == {"admitted": True, "reason": "ADVISORY_REVIEW"}
    assert advisory["repair"]["outcome"] == "UNCHANGED_CANDIDATE"
    assert advisory["candidate_checksum"] == excluded["unsupported_advantage"]["candidate_checksum"]
    assert advisory["tester"]["review_statuses"] == excluded["unsupported_advantage"]["review_statuses"]
    return {"server_failure_blocks_both_modes": True, "advisory_original_after_failed_review": advisory["admission_decision"]}


def _review_receipts(tester, candidate_checksum):
    result = []
    for role, name in (("tester", "provider_operation"), ("challenger", "challenger_operation")):
        batches = tester[name]["batches"]
        assert batches
        for batch in batches:
            for call in batch["calls"]:
                dispatch = call["review_dispatch"]
                assert dispatch["candidate_sha256"] == candidate_checksum and dispatch["reviewer"] == role
                result.append(dispatch)
    return result


def _read_history(connection, run, gateway, trace):
    expected = {**gateway.generation_calls, **gateway.review_calls}
    events = cycle_review_store.read_events(connection, run["run_no"])
    contents = cycle_review_store.messages_for(connection, run["run_no"], events)
    calls = {event["scope"]["request_key"]: event for event in events if event["kind"] == "request_prepared"
             and event["scope"]["request_key"] in expected}
    assert calls.keys() == expected.keys()
    for key, event in calls.items():
        original_request, original_response = expected[key]
        assert [{"role": item["role"], "content": contents[item["content_sha256"]]}
                for item in event["scope"]["messages"]] == original_request
        result, = [item for item in events if item["kind"] == "provider_result"
                   and item["scope"]["attempt_id"] == event["id"]]
        assert result["body"]["response_content"] == original_response
    original, corrected = (calls[key] for key in gateway.generation_calls)
    assert corrected["scope"]["retry_of_attempt_id"] == original["id"]
    request = json.loads(expected[corrected["scope"]["request_key"]][0][-1]["content"])
    error_path = request["technical_correction"]["path"]
    assert any(event["kind"] == "model_validation" and event["scope"].get("attempt_id") == original["id"]
               and error_path in json.dumps(event["body"], ensure_ascii=False) for event in events)
    selected, = [event for event in events if event["kind"] == "as_prepared"]
    assert original["id"] < corrected["id"] < selected["id"]
    assert selected["body"]["candidate_checksum"] == trace["candidate_checksum"]
    assert selected["body"]["candidate_as"] == trace["accepted_as"]
    return {"initial_attempt_id": original["id"], "correction_attempt_id": corrected["id"],
            "error_path": error_path, "selected_candidate_checksum": selected["body"]["candidate_checksum"],
            "review_calls": len(gateway.review_calls)}


def _check_terminal_operation(release_db, gateway, status):
    assert status["status"] == "failed" and status["retry_allowed"] is False
    assert len(gateway.generation_calls) == 2 and not gateway.review_calls
    with release_db() as connection:
        operation = connection.execute("""SELECT attempts, error_code, result_json
            FROM product_cycle_preparation_operations WHERE operation_id=%s""", (OPERATION,)).fetchone()
        failure = operation["result_json"]
        assert operation["attempts"] == 1
        assert operation["error_code"] == "M5_SPECIALIST_SUPPLEMENT_RECEIPT_INVALID"
        assert failure["stage"] == "functional_materials"
        assert failure["supplement_failure"] == {"code": operation["error_code"], "reason": "CANDIDATE_OBJECT_REQUIRED",
                                                  "path": "/candidate_as"}
        saved = connection.execute("""SELECT count(*) AS count FROM m5_assessment_situations s
            JOIN m5_cycles c ON c.id=s.cycle_db_id WHERE c.cycle_id=%s""", (failure["plan"]["cycle_id"],)).fetchone()
        assert saved["count"] == 0
    if directory := os.getenv("P4K06_EVIDENCE"):
        file = Path(directory) / "analogue-48-terminal-bare.json"
        file.write_text(json.dumps({"scope": "LOCAL_CONTROLLED_ANALOGUE_48", "operation_id": OPERATION,
            "cycle_id": failure["plan"]["cycle_id"], "queue_attempts": operation["attempts"], "generation_calls": 2,
            "stage": failure["stage"], "failure": failure["supplement_failure"], "reviews": 0, "saved_situations": 0,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _check_receipt_rejection(release_db, client, gateway, status, variant):
    code = "PILOT_PLAN_FINAL_REPAIR_MISMATCH"
    assert status["status"] == "failed" and status["retry_allowed"] is False
    with release_db() as connection:
        operation = connection.execute("""SELECT attempts, error_message, result_json
            FROM product_cycle_preparation_operations WHERE operation_id=%s""", (OPERATION,)).fetchone()
        failure = operation["result_json"]
        assert operation["attempts"] == 1 and operation["error_message"] == code
        assert failure["stage"] == "functional_handoff"
        decision = failure["generated"]["admission_decision"]
        assert decision["server_failures"] == [{"stage": "functional_handoff", "code": code}]
        assert decision["actual"] == {"admitted": False, "reason": "SERVER_CHECK_FAILED"}
        cycle_id = failure["plan"]["cycle_id"]
        saved = connection.execute("""SELECT count(*) AS count FROM m5_assessment_situations s
            JOIN m5_cycles c ON c.id=s.cycle_db_id WHERE c.cycle_id=%s""", (cycle_id,)).fetchone()
        assert saved["count"] == 0
    start = client.post("/users/assessment/cycles/start", json={
        "cycle_id": cycle_id, "idempotency_key": "p4k06-analogue-48-start",
    })
    assert start.status_code == 409 and start.json()["detail"].startswith("M7_START_NOT_ADMITTED:")
    assert len(gateway.generation_calls) == 2 and len(gateway.review_calls) == 12
    if directory := os.getenv("P4K06_EVIDENCE"):
        file = Path(directory) / f"analogue-48-{variant}.json"
        file.write_text(json.dumps({"scope": "LOCAL_CONTROLLED_ANALOGUE_48", "cycle_id": cycle_id,
            "variant": variant, "stage": failure["stage"], "reason": code, "status": status["status"],
            "start_status": start.status_code, "saved_situations": saved["count"], "context_stages": gateway.context_stages,
            "generation_calls": len(gateway.generation_calls), "review_calls": len(gateway.review_calls),
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@pytest.mark.integration
@pytest.mark.parametrize("variant", ["valid-first-unmarked", "bare-then-correct-marked", "content-repair", "terminal-bare",
                                      "repair-sha-mismatch", "repair-validation-mismatch"])
def test_analogue_48_admits_the_same_verified_as_both_reviewers_received(release_db, candidate_program, monkeypatch, caplog,
                                                                       variant):
    organization, admin = candidate_program
    terminal = variant == "terminal-bare"
    bare_first = variant in {"bare-then-correct-marked", "terminal-bare"}
    receipt_fault = variant in {"repair-sha-mismatch", "repair-validation-mismatch"}
    content_repair = variant == "content-repair" or receipt_fault
    gateway = TurnoverGateway(bare_first=bare_first, bare_on_retry=terminal, content_repair=content_repair,
                              negative_control="unsupported_advantage" if content_repair else None)
    expected_documents = gateway.repaired_documents if content_repair else DOCUMENTS
    expected_supplements = REPAIRED_SUPPLEMENTS if content_repair else SUPPLEMENTS
    actual_snapshots = []
    generate = generation.generate

    def capture(snapshot, supplied_gateway):
        actual_snapshots.append(snapshot)
        return generate(snapshot, supplied_gateway)

    monkeypatch.setattr(generation, "generate", capture)
    if receipt_fault:
        prepare = generation.prepare

        def faulty_prepare(*args, **kwargs):
            data = prepare(*args, **kwargs)
            repair = data["repair"]
            assert repair["repaired_candidate_checksum"] == data["candidate_checksum"] != repair["original_candidate_checksum"]
            assert repair["repaired_deterministic_validation"]["status"] == "PASS"
            if variant == "repair-sha-mismatch":
                repair["repaired_candidate_checksum"] = repair["original_candidate_checksum"]
            else:
                repair["repaired_deterministic_validation"] = {**repair["repaired_deterministic_validation"], "status": "FAIL"}
            return data

        monkeypatch.setattr(generation, "prepare", faulty_prepare)
    with release_db() as connection:
        participant = connection.execute("INSERT INTO users(email,full_name) VALUES(%s,%s) RETURNING id",
            ("p4k06-hr@example.test", "Синтетический HR-партнёр")).fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
            VALUES(%s,%s,'member','admin_add')""", (organization, participant))
        publisher = connection.execute("SELECT id FROM users WHERE email=%s", (LOCAL_SUPERADMIN_EMAIL,)).fetchone()["id"]
    for module in (routes, preparation, sessions, auth_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    monkeypatch.setattr(org_access, "configured_superadmin_emails", lambda: {LOCAL_SUPERADMIN_EMAIL})
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as administrator, TestClient(app) as client, TestClient(app) as support:
        for http, user in ((administrator, admin), (client, participant), (support, publisher)):
            http.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(user))
        assignment = create_assignment(administrator, organization, participant,
                                       activity_description="Компания обслуживает производственное оборудование.")
        run = None
        if variant == "bare-then-correct-marked":
            with release_db() as connection:
                run = cycle_review_store.register(connection, SimpleNamespace(id=publisher, email=LOCAL_SUPERADMIN_EMAIL),
                    assignment_id=assignment, documents=[], release=cycle_review_store.app_release())
        acquaintance = confirm_profile(client, participant, {"answer_1": WORK, "answer_2": DECISION, "answer_3": LIMITS})
        payload(client.post("/users/assessment/cycles/prepare", json={
            "idempotency_key": OPERATION, "selected_skills": ["K1", "K2", "K3", "K4"],
        }), 202)
        worker = preparation.product_cycle_preparation_queue
        job = worker._claim()
        assert job["operation_id"] == OPERATION
        worker._process(job)
        status = payload(client.get(f"/users/assessment/cycles/preparation/{OPERATION}"))
        assert gateway.context_stages == ["selection"] + ["materials"] * (0 if terminal else 2 if content_repair else 1)
        assert "Context case review failed" not in caplog.text
        if terminal:
            _check_terminal_operation(release_db, gateway, status)
            assert WORK not in caplog.text and LIMITS not in caplog.text
            return
        if receipt_fault:
            _check_receipt_rejection(release_db, client, gateway, status, variant)
            assert WORK not in caplog.text and LIMITS not in caplog.text
            return
        assert status["status"] == "completed", status
        plan = payload(client.get(acquaintance))["prepared_plan"]
        assert plan["start_readiness"]["pilot_admission"]["program_ref"]["version"] == "2.2"
        opened = payload(client.post("/users/assessment/cycles/start", json={
            "cycle_id": plan["cycle_id"], "idempotency_key": "p4k06-analogue-48-start",
        }), 201)["runtime"]["current_situation"]
        card = opened["participant_payload"]
        situation = opened["assessment_situation_id"]
        assert card["introduction"] == expected_documents["P00"]
        assert {item["material_id"]: item["text"] for item in card["initial_materials"]} == {
            key: value for key, value in expected_documents.items() if key != "P00"
        }
        assert COLLEAGUE_REQUEST in card["introduction"] and CUSTOMER_REQUEST in card["introduction"]
        assert "Решение и бюджет утверждает руководитель подразделения" in card["introduction"]
        assert all("20 техников" in DOCUMENTS[key] for key in ("M01", "M02", "M03", "M04", "M06"))
        assert all("два часа ручной работы в неделю" in DOCUMENTS[key].lower() for key in ("M02", "M03", "M06"))
        assert "три часа ручной работы в неделю" in DOCUMENTS["M04"] and "в плане B — три" in DOCUMENTS["M06"]
        reopened = payload(client.get(f"/users/assessment/cycles/{plan['cycle_id']}/runtime"))
        assert reopened["current_situation"]["participant_payload"] == card
        support_url = "/users/admin/support/preparation"
        listing = payload(support.get(support_url, params={"organization_id": organization}))["items"]
        rows = [payload(support.get(f"{support_url}/{item['reference']}")) for item in listing]
        gaps = [gap for item in rows if item.get("case_id") == CASE for gap in item.get("gaps", [])]
        expected_gaps = {"comparison_window": (True, expected_supplements[0]["quote"])}
        if content_repair:
            expected_gaps["scheduled_day"] = (False, REMOVED_TRAINING_QUOTE)
        assert len(gaps) == len(expected_gaps)
        assert {gap["key"]: (gap["applied"], gap["supplement"]) for gap in gaps} == expected_gaps

    assert WORK not in caplog.text and LIMITS not in caplog.text
    assert len(gateway.generation_calls) == (2 if bare_first or content_repair else 1)
    with release_db() as connection:
        cycle = connection.execute("SELECT * FROM m5_cycles WHERE cycle_id=%s", (plan["cycle_id"],)).fetchone()
        saved = connection.execute("""SELECT cv.case_id,cv.case_version,cv.content_json, s.execution_payload_json
            FROM m5_assessment_situations s JOIN m5_case_versions cv ON cv.id=s.case_version_id
            WHERE s.assessment_situation_id=%s""", (situation,)).fetchone()
        trace = saved["execution_payload_json"]["ai_operations"]["functional_personalization"]
        catalog = cycle["catalog_ref_json"]
        refs = cycle["execution_manifest_json"]["runtime_refs"]
        assert (catalog["version"], catalog["package_version"]) == ("1.4.6", "0.10-pilot.1")
        assert refs["situation_review"] == {"mode": "standard", "version": "1"}
        assert (saved["case_id"], saved["case_version"]) == (CASE, "v0.10-pilot.1")
        fit = trace["source_snapshot"]["work_task_profile_fit"]
        scope = preparation.profile_evidence_scope_for_cycle(connection, cycle,
            policy_ref=refs["specialist_preparation_policy_ref"], case_id=CASE, fit=fit)
        evidence = gateway.sent_task["evidence"]
        persisted_profile = connection.execute("SELECT content_json FROM assessment_personalized_profiles WHERE id=%s",
                                                (cycle["personalized_profile_id"],)).fetchone()["content_json"]
        for field, fragment in {"object": OBJECT_QUOTE, "authority": LIMITS}.items():
            proof = evidence[field]
            assert m5_profile_references.resolve(persisted_profile, proof["reference"], scope) == fragment
            assert gateway.selected_ids[field] == proof["id"] and proof["quote"] == fragment
        readback = _read_history(connection, run, gateway, trace) if run is not None else None
        if run is None:
            assert connection.execute("SELECT count(*) AS count FROM internal_cycle_review_content").fetchone()["count"] == 0

    assert refs["specialist_preparation_policy_ref"]["version"] == "1.3"
    assert trace["source_snapshot"]["work_task"] == gateway.sent_task
    assert {key: gateway.sent_task[key] for key in TASK} == TASK
    assert trace["admitted_for_participant"]
    assert trace["tester"]["review_statuses"] == {"tester": "PASS", "challenger": "PASS"}
    assert trace["situation_supplements"] == expected_supplements
    assert trace["situation_supplements_checksum"] == checksum(expected_supplements)
    accepted_checksum = trace["candidate_checksum"]
    assert checksum(trace["accepted_as"]) == accepted_checksum
    reviews = [json.loads(messages[-1]["content"]) for messages, _ in gateway.review_calls.values()]
    final_reviews = [request for request in reviews if request["review_dispatch"]["round"] == (2 if content_repair else 1)]
    assert {request["review_dispatch"]["reviewer"] for request in final_reviews} == {"tester", "challenger"}
    assert all(checksum(request["candidate_as"]) == accepted_checksum
               and request["candidate_as"] == trace["accepted_as"]
               and request["work_task"] == gateway.sent_task for request in final_reviews)
    review_dispatches = _review_receipts(trace["tester"], accepted_checksum)
    assert len(review_dispatches) == len(final_reviews)
    original_review_dispatches = []
    if content_repair:
        repair = trace["repair"]
        assert repair["outcome"] == "PASS"
        before_reviews = [request for request in reviews if request["review_dispatch"]["round"] == 1]
        assert {request["review_dispatch"]["reviewer"] for request in before_reviews} == {"tester", "challenger"}
        assert repair["original_candidate_checksum"] != accepted_checksum
        assert all(checksum(request["candidate_as"]) == repair["original_candidate_checksum"]
                   and request["candidate_as"] == repair["original_candidate_as"]
                   and request["work_task"] == gateway.sent_task for request in before_reviews)
        original_review_dispatches = _review_receipts(repair["original_tester"], repair["original_candidate_checksum"])
        assert len(original_review_dispatches) == len(before_reviews)
    else:
        assert trace["repair"] is None and len(reviews) == len(final_reviews)
    gate_options = {"operation_id": OPERATION, "cycle": cycle, "case_version": saved["content_json"], "evidence_scope": scope}
    assessment_start_readiness.functional_gate(trace, **gate_options)
    changed = deepcopy(trace)
    changed["situation_supplements"][1]["source"]["path"] = "/user_context/decision_situations"
    changed["situation_supplements_checksum"] = checksum(changed["situation_supplements"])
    with pytest.raises(ValueError):
        assessment_start_readiness.functional_gate(changed, **gate_options)
    changed = {**trace, "situation_supplements_checksum": "0" * 64}
    with pytest.raises(ValueError, match="SITUATION_SUPPLEMENT_RECEIPT_MISMATCH"):
        assessment_start_readiness.functional_gate(changed, **gate_options)
    if content_repair:
        altered_candidate = deepcopy(trace)
        altered_candidate["repair"]["original_candidate_as"]["Version"] = "99.0"
        with pytest.raises(ValueError, match="SITUATION_SUPPLEMENT_RECEIPT_MISMATCH"):
            assessment_start_readiness.functional_gate(altered_candidate, **gate_options)
        for field in ("original_situation_supplements", "repaired_situation_supplements"):
            altered_supplement = deepcopy(trace)
            altered_supplement["repair"][field][0]["label"] = "Несогласованная запись"
            with pytest.raises(ValueError, match="SITUATION_SUPPLEMENT_RECEIPT_MISMATCH"):
                assessment_start_readiness.functional_gate(altered_supplement, **gate_options)
    snapshot, = actual_snapshots
    negative = _check_negative_controls(snapshot) if variant == "valid-first-unmarked" else {}
    modes = _check_review_modes(snapshot, negative) if negative else {}
    if directory := os.getenv("P4K06_EVIDENCE"):
        file = Path(directory) / f"analogue-48-{variant}.json"
        file.write_text(json.dumps({"scope": "LOCAL_CONTROLLED_ANALOGUE_48", "cycle_id": str(cycle["cycle_id"]),
            "case": CASE, "case_version": saved["case_version"], "operation_id": OPERATION,
            "program_version": plan["start_readiness"]["pilot_admission"]["program_ref"]["version"],
            "catalog_version": catalog["version"], "bank_version": catalog["package_version"],
            "preparation_policy_version": refs["specialist_preparation_policy_ref"]["version"],
            "review_policy": refs["situation_review"],
            "generation_calls": len(gateway.generation_calls), "history_readback": readback,
            "context_stages": gateway.context_stages,
            "candidate_checksum": accepted_checksum, "selection": gateway.selected_ids, "profile_evidence": evidence,
            "review_dispatches": review_dispatches, "original_review_dispatches": original_review_dispatches,
            "review_statuses": trace["tester"]["review_statuses"], "admission": trace["admission_decision"],
            "supplements": expected_supplements, "support_gaps": [{key: gap[key] for key in ("key", "applied")} for gap in gaps],
            "documents": expected_documents, "reopened": True, "tampered_sources_rejected": True,
            "repair": {"outcome": repair["outcome"], "original_m06": gateway.initial_documents["M06"],
                       "original_supplements": repair["original_situation_supplements"]} if content_repair else None,
            "negative_controls": negative, "review_modes": modes,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
