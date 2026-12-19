"""Подтверждённые ответы прежнего назначения не подтверждают полномочия нового."""
import pytest

from Api.assessment import one_reply, one_reply_templates
from scripts.release_specialist_test import publish_test_one_reply
from tests.assessment_assignment_fixtures import payload
from tests.one_reply_stand import ANSWERS, issue, or_db, organization
from tests.one_reply_support import FUNCTION


pytestmark = pytest.mark.integration


def _submit(offer):
    return {"answers": ANSWERS, "confirm": True, "one_reply_mandate": {
        "assignment_id": offer["assignment_id"], "revision": offer["revision"],
        "confirmed_cases": [case["id"] for case in offer["cases"]]}}


def test_new_assignment_requires_fresh_mandate_even_with_same_answers(or_db, monkeypatch):
    def simulated_test(connection):
        one_reply.require_stand(connection)
        return "shared_test"

    monkeypatch.setattr(one_reply, "admission", lambda: "shared_test")
    monkeypatch.setattr(one_reply, "require_environment", simulated_test)
    with or_db() as c:
        program = publish_test_one_reply(c, publisher=or_db.publisher, principal="test-operator")
    with organization(or_db, monkeypatch, program) as s:
        path = f"/users/{s.participant}/acquaintance"
        answers = path + "/answers"
        with s.connect() as c:
            c.execute("UPDATE users SET job_description=%s WHERE id=%s", (FUNCTION, s.participant))
        first = issue(s, program, s.participant, "test-24-first")
        initial = payload(s.owner.get(path))
        payload(s.owner.post(path + "/consent", json={"version": initial["readiness"]["briefing"]["consent_version"]}))
        submitted = _submit(initial["one_reply_mandate"])
        payload(s.owner.put(answers, json=submitted))
        with s.connect() as c:
            before = c.execute("SELECT profile_id,plan_checksum FROM assessments WHERE assignment_id=%s",
                               (first,)).fetchone()
            assert before["profile_id"] and before["plan_checksum"]
        payload(s.admin.post(f"{s.assign_path}/{first}/cancel", json={"operation_id": "test-24-cancel"}))
        second = issue(s, program, s.participant, "test-24-second")
        current = payload(s.owner.get(path))
        assert second != first and current["one_reply_mandate"]["assignment_id"] == second
        assert not current["mandatory_complete"] and current["state"]["answers_confirmed_at"] is None
        assert current["state"]["answers_json"] == ANSWERS
        assert payload(s.owner.put(answers, json=submitted), 409)["detail"] == "ONE_REPLY_MANDATE_STALE"
        payload(s.owner.post(path + "/resolve-profile"), 409)
        data = _submit(current["one_reply_mandate"])
        with s.connect() as c:
            c.execute("UPDATE users SET job_description=%s WHERE id=%s", ("Руководитель проекта", s.participant))
        assert payload(s.owner.put(answers, json=data), 409)["detail"] == "ONE_REPLY_MANDATE_STALE"
        data = _submit(payload(s.owner.get(path))["one_reply_mandate"])

        def reject(*args):
            raise ValueError("ONE_REPLY_PROFILE_CONFIRMATION_REQUIRED")

        with monkeypatch.context() as fault:
            fault.setattr(one_reply_templates, "preflight", reject)
            payload(s.owner.put(answers, json=data), 409)
        with s.connect() as c:
            assert not c.execute("SELECT 1 FROM participant_acquaintance_confirmations "
                                 "WHERE answers_json->>'assignment_id'=%s", (str(second),)).fetchone()
            assert not c.execute("SELECT 1 FROM assessments WHERE assignment_id=%s AND profile_id IS NOT NULL",
                                 (second,)).fetchone()
        payload(s.owner.put(answers, json=data))
        payload(s.owner.put(answers, json=data))
        payload(s.owner.put(answers, json={"answers": ANSWERS, "confirm": True}), 409)
        assert payload(s.owner.post(path + "/resolve-profile"))["mandatory_complete"]
        with s.connect() as c:
            assert c.execute("SELECT profile_id,plan_checksum FROM assessments WHERE assignment_id=%s",
                             (first,)).fetchone() == before
            row = c.execute("SELECT profile_id,plan_json FROM assessments WHERE assignment_id=%s",
                            (second,)).fetchone()
            assert row["profile_id"] != before["profile_id"]
            user = row["plan_json"]["profile"]["content"]["user_context"]
            assert user["decision_situations"]["assignment_id"] == second
            assert user["decision_situations"]["function"] == "Руководитель проекта"
            assert [item["raw_answer"] for item in user["acquaintance_answers"]["items"]] == list(ANSWERS.values())
