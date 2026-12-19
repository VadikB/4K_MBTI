"""Путь от выбора программы до PDF через штатное знакомство. Нет готового М4."""
import pytest

from Api.assessment import one_reply, storage
from scripts.release_specialist_test import publish_test_one_reply
from tests.assessment_assignment_fixtures import payload
from tests.integration.test_one_reply_journey_db import written
from tests.one_reply_stand import ANSWERS, controlled_as, issue, or_db, organization
from tests.one_reply_support import FUNCTION

pytestmark = pytest.mark.integration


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
        with s.connect() as c:
            c.execute("UPDATE users SET job_description=%s WHERE id=%s", (FUNCTION, s.participant))
        options = payload(s.platform.get("/users/admin/organizations"))["assessment_programs"]
        choice, = [p for p in options if p["id"] == program["program_id"]]
        assert choice["version"] == "2.4" and choice["planned_total"] == 8
        assert choice["execution_contract"] == "one_reply_v1"
        assert "assessment_execution" not in choice["source_refs_json"]
        s.assignment = issue(s, program, s.participant, "test-24-issue")
        path = f"/users/{s.participant}/acquaintance"
        initial = payload(s.owner.get(path))
        offer = initial["one_reply_mandate"]
        assert offer["position"] == FUNCTION and offer["assignment_id"] == s.assignment
        assert len(offer["cases"]) == 8 and all(set(x) == {"id", "condition"} for x in offer["cases"])
        payload(s.owner.post(path + "/consent", json={"version": initial["readiness"]["briefing"]["consent_version"]}))
        submit = {"answers": ANSWERS, "confirm": True}
        mandate = {"revision": offer["revision"], "assignment_id": s.assignment,
                   "confirmed_cases": [case["id"] for case in offer["cases"]]}
        for candidate, code in (
            (None, "ONE_REPLY_PROFILE_CONFIRMATION_REQUIRED"),
            ({**mandate, "revision": "0"*64}, "ONE_REPLY_MANDATE_STALE"),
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
        assert "one_reply_mandate" not in payload(s.owner.get(path))
        prepared = payload(s.owner.post(f"/users/assessment/assignments/{s.assignment}/prepare"))
        s.identity = prepared["assessment_id"]
        s.url = f"/users/assessment/{s.identity}"
        assert payload(s.owner.post(s.url + "/runtime/prepare"))["state"] == "preparing"
        with s.connect() as c:
            plan = storage.assessment(c, s.identity)["plan_json"]
            assert plan["admission"] == "shared_test"
            profile = plan["profile"]["content"]["user_context"]
            assert profile["decision_situations"]["function"] == FUNCTION
            assert len(profile["decision_situations"]["confirmed_cases"]) == 8
            with monkeypatch.context() as outside:
                from Api.assessment import worker
                outside.setattr(one_reply, "admission", lambda: "synthetic_only")
                outside.setattr(one_reply, "require_environment", lambda _: "synthetic_only")
                job = c.execute("SELECT id FROM assessment_work WHERE assessment_id=%s AND state='queued'",
                                (s.identity,)).fetchone()
                assert job and worker.claim(c, job["id"]) is None
                with pytest.raises(PermissionError, match="ONE_REPLY_ENVIRONMENT_MISMATCH"):
                    storage.assessment(c, s.identity)
        written(s, controlled_as)
