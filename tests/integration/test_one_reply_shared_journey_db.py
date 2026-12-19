"""Путь от выбора программы до PDF через штатное знакомство. Нет готового М4."""
import json
from uuid import uuid4

import pytest

from Api.assessment import one_reply, storage
from Api.m8_descriptive_report import _profile_context
from scripts.release_specialist_test import publish_test_one_reply
from tests.assessment_assignment_fixtures import payload
from tests.integration import test_one_reply_journey_db as journey
from tests import one_reply_m6
from tests.one_reply_stand import controlled_as, issue, or_db, organization
from tests.one_reply_support import FUNCTION

pytestmark = pytest.mark.integration

DUTIES = "Метка обязанностей. Ведёт отдельный журнал поручений."
ANSWER_MARKS = ["Метка задач", "Метка решений", "Метка ограничений"]


def test_superadmin_choice_self_confirmation_and_eight_replies(or_db, monkeypatch):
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
        assert choice["version"] == "2.4" and choice["planned_total"] == 8
        assert choice["execution_contract"] == "one_reply_v1"
        assert "assessment_execution" not in choice["source_refs_json"]
        s.assignment = issue(s, program, s.participant, "test-24-issue")
        path = f"/users/{s.participant}/acquaintance"
        initial = payload(s.owner.get(path))
        offer = initial["one_reply_mandate"]
        assert offer["position"] == "" and offer["assignment_id"] == s.assignment
        briefing = initial["readiness"]["briefing"]
        payload(s.owner.post(path + "/consent", json={"version": briefing["consent_version"]}))
        answers = {f"answer_{i}": mark.rjust(size, "я")
                   for i, (mark, size) in enumerate(zip(ANSWER_MARKS, (999, 1000, 1001), strict=True), 1)}
        oversized = "я" * 4000 + "Сверх формы"
        draft = payload(s.owner.put(path + "/answers", json={"answers": {"answer_1": oversized}}))
        assert draft["answers_json"]["answer_1"] == oversized
        submit = {"answers": answers, "confirm": True}
        initial_mandate = {"revision": offer["revision"], "assignment_id": s.assignment,
                           "confirmed_cases": [case["id"] for case in offer["cases"]]}
        assert payload(s.owner.put(path + "/answers", json={**submit, "one_reply_mandate": initial_mandate}),
                       409)["detail"] == "ONE_REPLY_PROFILE_CONFIRMATION_REQUIRED"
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
        offer = payload(s.owner.get(path))["one_reply_mandate"]
        assert offer["position"] == FUNCTION and offer["assignment_id"] == s.assignment
        assert len(offer["cases"]) == 8 and all(set(x) == {"id", "condition"} for x in offer["cases"])
        assert [case["id"] for case in offer["cases"]] == initial_mandate["confirmed_cases"]
        mandate = {"revision": offer["revision"], "assignment_id": s.assignment,
                   "confirmed_cases": [case["id"] for case in offer["cases"]]}
        for candidate, code in (
            (None, "ONE_REPLY_PROFILE_CONFIRMATION_REQUIRED"),
            ({**mandate, "revision": "0"*64}, "ONE_REPLY_MANDATE_STALE"),
            (initial_mandate, "ONE_REPLY_MANDATE_STALE"),
            ({**mandate, "assignment_id": s.assignment+1}, "ONE_REPLY_MANDATE_STALE"),
            ({**mandate, "confirmed_cases": mandate["confirmed_cases"][:-1]}, "ONE_REPLY_PROFILE_CONFIRMATION_REQUIRED"),
        ):
            body = {**submit, "one_reply_mandate": candidate}
            assert payload(s.owner.put(path + "/answers", json=body), 409)["detail"] == code
        assert not payload(s.owner.get(path))["mandatory_complete"]
        with s.connect() as c:
            fresh = c.execute("SELECT plan_json,profile_id FROM assessments WHERE assignment_id=%s", (s.assignment,)).fetchone()
            assert fresh == {"plan_json": None, "profile_id": None}
        submit["one_reply_mandate"] = mandate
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
            saved_mandate = profile["one_reply_mandate"]
            assert saved_mandate["function"] == FUNCTION
            assert saved_mandate["revision"] == mandate["revision"]
            assert saved_mandate["assignment_id"] == s.assignment
            assert plan["profile"]["sources"]["role_profile"] == plan["role"]["id"]
            assert saved_mandate["confirmed_cases"] == [entry["source"]["ref"]["checksum"] for entry in plan["route"]]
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
        class VerifyReport(one_reply_m6.OneReplyReportGateway):
            def chat(self, messages, **kwargs):
                content = messages[1]["content"]
                body = json.loads(content)
                assert [item["text"] for item in body.get("evidence", body)["context"][:3]] == [
                    answer[:1000] for answer in answers.values()]
                assert all(value not in content for value in [DUTIES, member_email, saved_mandate["revision"]])
                return super().chat(messages, **kwargs)

        def verify_m6(request, job):
            body = json.loads(request[1]["content"].split("\n")[-1])
            assert body["context"] == {"role": {key: plan["role"][key] for key in ("code", "name")}}
            assert body["as"]["recording"]["history"]
            assert all(value not in str(request) for value in [DUTIES, member_email, *ANSWER_MARKS])
            return one_reply_m6.evaluate(request, job)

        def verify_preparation(request, job):
            assert all(value not in str(request) for value in [DUTIES, member_email, *ANSWER_MARKS])
            if job["kind"] == "prepare":
                assert json.loads(request[0]["content"])["allowed_context"]["function"] == FUNCTION
            return controlled_as(request, job)

        monkeypatch.setattr(one_reply_m6, "OneReplyReportGateway", VerifyReport)
        monkeypatch.setattr(journey, "evaluate", verify_m6)
        journey.written(s, verify_preparation)
