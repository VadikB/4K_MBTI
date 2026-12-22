"""Путь от выбора программы до PDF через штатное знакомство. Нет готового М4."""
import json
from io import BytesIO
from uuid import uuid4

import pytest
from pypdf import PdfReader

from Api.assessment import (
    one_reply, one_reply_confirmation, one_reply_presentation, participant_opening, passport, storage, submission,
)
from Api.m8_descriptive_report import _profile_context, WIRE_FULL_W02_PACKAGE, load_wire_package
from scripts.release_specialist_test import publish_test_one_reply
from tests.assessment_assignment_fixtures import payload
from tests.integration import test_one_reply_journey_db as journey
from tests import one_reply_m6
from tests.one_reply_stand import controlled_as, issue, or_db, organization
from tests.one_reply_support import FUNCTION

pytestmark = pytest.mark.integration

DUTIES = "Метка обязанностей. Ведёт отдельный журнал поручений."
ANSWER_MARKS = ["Метка задач", "Метка решений", "Метка ограничений"]


def test_superadmin_choice_self_confirmation_and_eight_replies(or_db, monkeypatch, caplog):
    # На одноразовой БД моделируем только идентичность TEST. Сохраняем проверку
    # принадлежности реального подключения и запрет внешних вызовов.
    def simulated_test(c):
        one_reply.require_stand(c)
        return "shared_test"

    monkeypatch.setattr(one_reply, "admission", lambda: "shared_test")
    monkeypatch.setattr(one_reply, "require_environment", simulated_test)
    with or_db() as c:
        program = publish_test_one_reply(c, publisher=or_db.publisher, principal="test-operator")
        assert not c.execute("SELECT id FROM organization_assessment_program_connections").fetchall()

    with organization(or_db, monkeypatch, program) as s:
        options = payload(s.platform.get("/users/admin/organizations"))["assessment_programs"]
        choice, = [p for p in options if p["id"] == program["program_id"]]
        assert choice["version"] == "2.4.1" and choice["name"] == "Специалист 2.4" and choice["planned_total"] == 8
        assert choice["execution_contract"] == "one_reply_v1"
        assert "assessment_execution" not in choice["source_refs_json"]
        s.assignment = issue(s, program, s.participant, "test-24-issue")
        path = f"/users/{s.participant}/acquaintance"
        initial = payload(s.owner.get(path))
        assert "one_reply_mandate" not in initial and initial["assignment_id"] == s.assignment
        briefing = initial["readiness"]["briefing"]
        assert len(briefing["question_schema"]["questions"]) == 3
        assert not next(item["value"] for item in briefing["provided_participant_fields"] if item["key"] == "position")
        payload(s.owner.post(path + "/consent", json={"version": briefing["consent_version"]}))
        consent = payload(s.owner.get(path))["state"]
        answers = {f"answer_{i}": mark.rjust(size, "я")
                   for i, (mark, size) in enumerate(zip(ANSWER_MARKS, (999, 1000, 1001), strict=True), 1)}
        before = consent["answers_revision"]
        oversized = "я" * 3998 + "😀\r\n"
        edge = "я" * 3997 + "😀\r\n"
        assert payload(s.owner.put(path + "/answers", json={"answers": {"answer_1": oversized, "answer_2": "Не записано"}}),
                       409)["detail"].startswith("W02_ANSWER_TOO_LONG_1:")
        assert payload(s.owner.get(path))["state"]["answers_json"] == {}
        draft = payload(s.owner.put(path + "/answers", json={"answers": {"answer_1": edge},
                        "expected_answers_revision": before}))
        assert draft["answers_json"] == {"answer_1": edge.replace("\r\n", "\n")}
        stale = {"answers": {"answer_1": "Не заменяет принятый текст"}, "expected_answers_revision": before}
        assert payload(s.owner.put(path + "/answers", json=stale), 409)["detail"].startswith("W02_ANSWERS_STALE:")
        assert payload(s.owner.get(path))["state"]["answers_json"] == draft["answers_json"]
        with s.connect() as c:
            # Earlier application versions accepted this draft through the same HTTP route.
            c.execute("UPDATE participant_acquaintance_states SET answers_json=%s::jsonb WHERE user_id=%s",
                      (json.dumps({"answer_1": oversized}), s.participant))
        historical = payload(s.owner.get(path))["state"]
        assert historical["answers_json"]["answer_1"] == oversized
        submit = {"answers": answers, "confirm": True, "expected_answers_revision": historical["answers_revision"]}
        assert payload(s.owner.put(path + "/answers", json=submit), 409)["detail"] == "ONE_REPLY_PROFILE_CONFIRMATION_REQUIRED"
        payload(s.owner.post(f"/users/assessment/assignments/{s.assignment}/prepare"), 409)

        issue_path = f"{s.path}/members/{s.participant}/issues"
        receipt = payload(s.owner.post(path + "/issues", json={
            "message": "Поле: Должность\nНужно внести должность.",
            "operation_id": str(uuid4()), "assignment_id": s.assignment,
            "questionnaire_revision_id": initial["readiness"]["questionnaire_revision_id"],
        }), 201)
        assert any(item["id"] == receipt["id"] for item in payload(s.admin.get(issue_path))["items"])
        payload(s.admin.post(f'{issue_path}/{receipt["id"]}/claim'))
        member_email = "training-member@example.test"
        payload(s.admin.post(s.path + "/members", json={
            "email": member_email, "full_name": "Синтетический участник",
            "role_description": FUNCTION, "job_instructions": DUTIES,
        }))
        payload(s.admin.post(f'{issue_path}/{receipt["id"]}/reply', json={"message": "Должность внесена."}))
        assert any(item["id"] == receipt["id"] for item in payload(s.owner.get(path + "/issues"))["items"])
        ready = payload(s.owner.get(path))
        assert "one_reply_mandate" not in ready and ready["assignment_id"] == s.assignment
        fields = ready["readiness"]["briefing"]["provided_participant_fields"]
        assert next(item["value"] for item in fields if item["key"] == "position") == FUNCTION
        assert ready["state"]["answers_revision"] != historical["answers_revision"]
        assert payload(s.owner.put(path + "/answers", json=submit), 409)["detail"].startswith("W02_ANSWERS_STALE")
        submit["expected_answers_revision"] = ready["state"]["answers_revision"]
        missing_revision = {"answers": answers, "confirm": True}
        assert payload(s.owner.put(path + "/answers", json=missing_revision), 409)["detail"].startswith("W02_ANSWERS_STALE")
        # Даже корректно оформленная старая анкета не создаёт новый профиль с полномочиями.
        with s.connect() as c:
            scope = one_reply_confirmation.scope(c, s.participant, ready["readiness"])
            offer = one_reply_confirmation.public(scope, FUNCTION)
        mandate = {"revision": offer["revision"], "assignment_id": s.assignment,
                   "confirmed_cases": [case["id"] for case in offer["cases"]]}
        assert len(mandate["confirmed_cases"]) == 8
        for candidate in (mandate, {**mandate, "revision": "0" * 64}, {**mandate, "assignment_id": s.assignment + 1},
                          {**mandate, "confirmed_cases": mandate["confirmed_cases"][:-1]}):
            body = {**submit, "one_reply_mandate": candidate}
            assert payload(s.owner.put(path + "/answers", json=body), 409)["detail"] == "ONE_REPLY_MANDATE_STALE"
        assert not payload(s.owner.get(path))["mandatory_complete"]
        with s.connect() as c:
            fresh = c.execute("SELECT plan_json,profile_id FROM assessments WHERE assignment_id=%s", (s.assignment,)).fetchone()
            assert fresh == {"plan_json": None, "profile_id": None}
        premature = {**submit, "answers": {"answer_2": answers["answer_2"], "answer_3": answers["answer_3"]}}
        assert payload(s.owner.put(path + "/answers", json=premature), 409)["detail"].startswith("W02_ANSWER_TOO_LONG_1:")
        assert payload(s.owner.get(path))["state"]["answers_json"]["answer_1"] == oversized
        for _ in range(2):
            payload(s.owner.put(path + "/answers", json=submit))
            assert payload(s.owner.post(path + "/resolve-profile"))["late_readiness"]["status"] == "ready_to_prepare"
        reloaded = payload(s.owner.get(path))
        assert "one_reply_mandate" not in reloaded
        assert reloaded["state"]["answers_json"] == answers
        prepared = payload(s.owner.post(f"/users/assessment/assignments/{s.assignment}/prepare"))
        s.identity = prepared["assessment_id"]
        s.url = f"/users/assessment/{s.identity}"
        assert payload(s.owner.post(s.url + "/runtime/prepare"))["state"] == "preparing"
        with s.connect() as c:
            plan = storage.assessment(c, s.identity)["plan_json"]
            assert plan["admission"] == "shared_test"
            assert program["mechanism"]["as_prompt_package"] == passport.prompts("2.8.0")["ref"]
            assert plan["as_prompt_package"] == passport.prompts("2.9.1")["ref"]
            assert plan[one_reply_presentation.FIELD] == program["material_presentation"]
            assert plan["calculation_rule"] == program["mechanism"]["calculation_rule"]
            assert submission.enabled(plan) and participant_opening.enabled(plan)
            assert plan["m8_descriptive_wire"] == load_wire_package(WIRE_FULL_W02_PACKAGE)[1]
            profile = plan["profile"]["content"]["user_context"]
            assert profile["position_or_status"] == FUNCTION
            assert profile["admin_duties"] == DUTIES
            assert profile["participant_record_sources"] == {"position_or_status": "user_role_profiles.raw_position",
                                                             "admin_duties": "user_role_profiles.raw_duties"}
            assert [profile[key] for key in ("regular_tasks", "decision_situations", "constraints_and_interactions")] == list(answers.values())
            assert [(item["key"], item["question_version"], item["raw_answer"])
                    for item in profile["acquaintance_answers"]["items"]] == [
                (question["key"], briefing["question_schema"]["version"], answer)
                for question, answer in zip(briefing["question_schema"]["questions"], answers.values(), strict=True)
            ]
            assert "one_reply_mandate" not in profile and "confirmed_cases" not in profile
            assert profile["acquaintance_answers"]["assignment_id"] == s.assignment
            assert plan["profile"]["sources"]["role_profile"] == plan["role"]["id"]
            assert len(plan["route"]) == 8
            assert [item["text"] for item in _profile_context(plan["profile"])[:3]] == [
                answer[:1000] for answer in answers.values()]
            with monkeypatch.context() as outside:
                from Api.assessment import worker
                outside.setattr(one_reply, "admission", lambda: "synthetic_only")
                outside.setattr(one_reply, "require_environment", lambda _: "synthetic_only")
                job = c.execute("SELECT id FROM assessment_work WHERE assessment_id=%s AND state='queued'",
                                (s.identity,)).fetchone()
                assert job and worker.claim(c, job["id"]) is None
                with pytest.raises(PermissionError, match="ONE_REPLY_ENVIRONMENT_MISMATCH"):
                    storage.assessment(c, s.identity)
        report_calls = []

        class VerifyReport(one_reply_m6.OneReplyReportGateway):
            def chat(self, messages, **kwargs):
                report_calls.append(kwargs["routing_key"])
                content = messages[1]["content"]
                body = json.loads(content)
                assert [item["text"] for item in body.get("evidence", body)["context"][:3]] == [
                    answer for answer in answers.values()]
                assert all(value not in content for value in [DUTIES, member_email, "one_reply_mandate", "confirmed_cases"])
                return super().chat(messages, **kwargs)

        def verify_m6(request, job):
            body = json.loads(request[1]["content"].split("\n")[-1])
            assert body["context"] == {"role": {key: plan["role"][key] for key in ("code", "name")}}
            assert body["as"]["recording"]["history"]
            assert all(value not in str(request) for value in [DUTIES, member_email, *ANSWER_MARKS])
            return one_reply_m6.evaluate(request, job)

        def verify_preparation(request, job):
            assert all(value not in str(request) for value in [DUTIES, member_email])
            body = json.loads(request[0]["content"])
            if job["kind"] == "prepare":
                assert body["allowed_context"] == {"function": FUNCTION, "locked": {"функция": FUNCTION}}
                assert body.pop("participant_context") == {
                    "regular_tasks": answers["answer_1"], "decision_situations": answers["answer_2"],
                    "constraints_and_interactions": answers["answer_3"],
                }
            else:
                assert job["kind"] == "review"
                assert body["instruction"].startswith("Проверь только последствия подстановок")
            assert "participant_context" not in body
            assert not any(mark in str((body, request[1:])) for mark in ANSWER_MARKS)
            return controlled_as(request, job)

        monkeypatch.setattr(one_reply_m6, "OneReplyReportGateway", VerifyReport)
        monkeypatch.setattr(journey, "evaluate", verify_m6)
        url, report = journey.written(s, verify_preparation, background_m6=True)
        with s.connect() as c:
            saved = c.execute("SELECT c67_json FROM m8_reports WHERE id=%s", (report["id"],)).fetchone()["c67_json"]
            assert saved["descriptive"]["wire"] == plan["m8_descriptive_wire"]
            assert [item["text"] for item in saved["descriptive"]["input"]["context"][:3]] == list(answers.values())
        notes = report["c67"]["coverage_context"]["assessment_plan"]["interpretation_notes"]
        assert notes and notes == saved["coverage_context"]["assessment_plan"]["interpretation_notes"]
        assert not any(reason["code"] == "written_coverage"
                       for reason in report["c67"]["partial_result"]["limitation_reasons"])
        assert "input" not in report["c67"]["descriptive"]
        assert not any(mark in json.dumps(report, ensure_ascii=False) for mark in ANSWER_MARKS)
        assert payload(s.owner.get(url)) == report
        customer = "/users/admin/m8-access/reports/" + report["id"]
        customer_view = payload(s.admin.get(customer))
        assert "input" not in customer_view["c67"]["descriptive"]
        assert not any(mark in json.dumps(customer_view, ensure_ascii=False) for mark in ANSWER_MARKS)
        assert s.signed_in(None).get(url).status_code in (401, 403, 404)
        for client, route in ((s.owner, url), (s.admin, customer)):
            response = client.get(route + "/pdf")
            assert response.status_code == 200
            text = " ".join(page.extract_text() for page in PdfReader(BytesIO(response.content)).pages)
            assert text and not any(mark in text for mark in [*ANSWER_MARKS, DUTIES, member_email])
        with s.connect() as c:
            assert {row["channel"] for row in c.execute("SELECT channel FROM m8_report_access_events WHERE report_id=%s",
                                                     (report["id"],))} == {"api", "pdf"}
        assert len(report_calls) == 2
        assert not any(mark in caplog.text for mark in [*ANSWER_MARKS, DUTIES, member_email])
