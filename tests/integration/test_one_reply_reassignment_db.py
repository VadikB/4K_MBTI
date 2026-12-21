"""Прежняя анкета остаётся в истории. Для новой выдачи участник подтверждает только три ответа."""
import pytest

from Api import m5_one_reply_catalog as catalog, m8_descriptive_report, participant_profile
from Api.assessment import one_reply, one_reply_confirmation, one_reply_templates
from Api.m8_descriptive_report import _profile_context
from tests.assessment_assignment_fixtures import payload
from tests.integration.test_one_reply_journey_db import drive, read, step, submit
from tests.integration.test_one_reply_program_db import student
from tests.one_reply_stand import ANSWERS, controlled_as, install_archived_shared, issue, or_db, organization, user
from tests.one_reply_support import FUNCTION


pytestmark = pytest.mark.integration


def _submit(form):
    assert "one_reply_mandate" not in form
    return {"answers": ANSWERS, "confirm": True, "expected_answers_revision": form["state"]["answers_revision"]}


def test_new_assignment_requires_fresh_mandate_even_with_same_answers(or_db, monkeypatch):
    # Имя сценария входит в обязательную квитанцию UI-05/06. В текущей форме
    # проверяем свежую ревизию ответов, а прежние полномочия читаем только из истории.
    def simulated_test(connection):
        one_reply.require_stand(connection)
        return "shared_test"

    monkeypatch.setattr(one_reply, "admission", lambda: "shared_test")
    monkeypatch.setattr(one_reply, "require_environment", simulated_test)
    with or_db() as c:
        program = install_archived_shared(c, or_db.publisher, monkeypatch)
    with organization(or_db, monkeypatch, program) as s:
        path = f"/users/{s.participant}/acquaintance"
        answers = path + "/answers"
        member = {"email": "training-member@example.test", "full_name": "Синтетический специалист",
                  "role_description": FUNCTION}
        payload(s.admin.post(s.path + "/members", json=member))
        first = issue(s, program, s.participant, "test-24-first")
        initial = payload(s.owner.get(path))
        payload(s.owner.post(path + "/consent", json={"version": initial["readiness"]["briefing"]["consent_version"]}))
        original = _submit(payload(s.owner.get(path)))
        with s.connect() as c:
            scope = one_reply_confirmation.scope(c, s.participant, initial["readiness"])
            offer = one_reply_confirmation.public(scope, FUNCTION)
        old_form = {"assignment_id": first, "revision": offer["revision"],
                    "confirmed_cases": [case["id"] for case in offer["cases"]]}
        submitted = {"answers": ANSWERS, "confirm": True, "one_reply_mandate": old_form}
        assert payload(s.owner.put(answers, json=submitted), 409)["detail"] == "ONE_REPLY_MANDATE_STALE"
        corporate_answers = participant_profile.corporate_answers

        def historical_answers(items):
            return {**corporate_answers(items), "decision_situations": {
                "function": FUNCTION, "assignment_id": first, "revision": offer["revision"],
                "conditions_checksum": one_reply_confirmation.CONDITIONS_SHA256,
                "confirmed_cases": [item["sha256"] for item in catalog.trusted_manifest()["cases"]], "facts": {},
            }}

        # Один профиль формата 2.2.33. Повтор читается штатным кодом после снятия подмены.
        with monkeypatch.context() as legacy:
            legacy.setattr(participant_profile, "corporate_answers", historical_answers)
            legacy.setattr(m8_descriptive_report, "freeze_w02_wire", lambda _content: {})
            payload(s.owner.put(answers, json=original))
        payload(s.owner.put(answers, json=submitted))
        invalid = {**old_form, "revision": "0" * 64}
        assert payload(s.owner.put(answers, json={**submitted, "one_reply_mandate": invalid}),
                       409)["detail"] == "ONE_REPLY_MANDATE_STALE"
        assert payload(s.owner.post(path + "/resolve-profile"))["mandatory_complete"]
        with s.connect() as c:
            before = c.execute("SELECT profile_id,plan_checksum,plan_json FROM assessments WHERE assignment_id=%s",
                               (first,)).fetchone()
            assert before["profile_id"] and before["plan_checksum"]
            assert "m8_descriptive_wire" not in before["plan_json"]
            historical = before["plan_json"]["profile"]
            assert "one_reply_mandate" not in historical["content"]["user_context"]
            assert historical["content"]["user_context"]["decision_situations"]["function"] == FUNCTION
            assert _profile_context(historical)[1]["text"] == ANSWERS["answer_2"]
        payload(s.admin.post(f"{s.assign_path}/{first}/cancel", json={"operation_id": "test-24-cancel"}))
        second = issue(s, program, s.participant, "test-24-second")
        current = payload(s.owner.get(path))
        assert second != first and current["assignment_id"] == second
        assert not current["mandatory_complete"] and current["state"]["answers_confirmed_at"] is None
        assert current["state"]["answers_json"] == ANSWERS
        assert payload(s.owner.put(answers, json=submitted), 409)["detail"] == "ONE_REPLY_MANDATE_STALE"
        assert payload(s.owner.put(answers, json=original), 409)["detail"].startswith("W02_ANSWERS_STALE")
        payload(s.owner.post(path + "/resolve-profile"), 409)
        data = _submit(current)
        with monkeypatch.context() as foreign_scope:
            with organization(or_db, foreign_scope, program, code="foreign") as foreign:
                foreign_id = issue(foreign, program, foreign.participant, "test-24-foreign")
                foreign_path = f"/users/{foreign.participant}/acquaintance"
                foreign_state = payload(foreign.owner.get(foreign_path))
                payload(foreign.owner.post(foreign_path + "/consent", json={
                    "version": foreign_state["readiness"]["briefing"]["consent_version"]}))
                assert foreign_id != second
                assert payload(foreign.owner.put(foreign_path + "/answers", json=data),
                               409)["detail"].startswith("W02_ANSWERS_STALE")
                foreign_data = {**submitted, "one_reply_mandate": {**old_form, "assignment_id": foreign_id}}
                assert payload(foreign.owner.put(foreign_path + "/answers", json=foreign_data),
                               409)["detail"] == "ONE_REPLY_MANDATE_STALE"
                assert not payload(foreign.owner.get(foreign_path))["mandatory_complete"]
        payload(s.admin.post(s.path + "/members", json={**member, "role_description": "Руководитель проекта"}))
        assert payload(s.owner.put(answers, json=data), 409)["detail"].startswith("W02_ANSWERS_STALE")
        latest = payload(s.owner.get(path))
        assert latest["state"]["answers_revision"] != data["expected_answers_revision"]
        assert latest["state"]["profile_revision"] != current["state"]["profile_revision"]
        # Квитанция повтора сохранённого поля не должна незаметно подтвердить новую должность.
        replay = payload(s.owner.put(answers, json={**data, "confirm": False}))
        assert replay["profile_revision"] == latest["state"]["profile_revision"]
        data = _submit(latest)
        long_answer = "  " + "я" * 3995 + "Я  "
        assert len(long_answer) == 4000
        data["answers"] = {**ANSWERS, "answer_3": long_answer}

        def reject(*args, **kwargs):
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
        payload(s.admin.post(s.path + "/members", json={**member, "role_description": "Координатор проекта"}))
        payload(s.owner.put(answers, json=data))
        payload(s.owner.put(answers, json={"answers": ANSWERS, "confirm": True}), 409)
        assert payload(s.owner.post(path + "/resolve-profile"))["mandatory_complete"]
        assert payload(s.owner.get(path))["state"]["answers_json"] == data["answers"]
        with s.connect() as c:
            assert c.execute("SELECT profile_id,plan_checksum,plan_json FROM assessments WHERE assignment_id=%s",
                             (first,)).fetchone() == before
            row = c.execute("SELECT profile_id,plan_json FROM assessments WHERE assignment_id=%s",
                            (second,)).fetchone()
            assert row["profile_id"] != before["profile_id"]
            assert row["plan_json"]["m8_descriptive_wire"]["version"] == "1.1.0"
            user = row["plan_json"]["profile"]["content"]["user_context"]
            assert "one_reply_mandate" not in user
            assert user["acquaintance_answers"]["assignment_id"] == second
            assert user["position_or_status"] == "Руководитель проекта"
            assert user["decision_situations"] == ANSWERS["answer_2"]
            assert user["constraints_and_interactions"] == long_answer
            assert [item["raw_answer"] for item in user["acquaintance_answers"]["items"]] == list(data["answers"].values())


def test_pause_new_m4_profiles_preserves_started_assessment(or_db, monkeypatch):
    def simulated_test(connection):
        one_reply.require_stand(connection)
        return "shared_test"

    monkeypatch.setattr(one_reply, "admission", lambda: "shared_test")
    monkeypatch.setattr(one_reply, "require_environment", simulated_test)
    with or_db() as c:
        program = install_archived_shared(c, or_db.publisher, monkeypatch)
        replacement = student(c, or_db.publisher)

    with organization(or_db, monkeypatch, program) as s:
        with s.connect() as c:
            pending_user = user(c, s.organization, "pause-awaiting-profile")
        for email in ("training-member@example.test", "pause-awaiting-profile@example.test"):
            payload(s.admin.post(s.path + "/members", json={
                "email": email, "full_name": "Синтетический специалист", "role_description": FUNCTION,
            }))

        started = issue(s, program, s.participant, "pause-started")
        pending = issue(s, program, pending_user, "pause-pending")
        pending_owner = s.signed_in(pending_user)
        paths = {s.participant: (s.owner, f"/users/{s.participant}/acquaintance"),
                 pending_user: (pending_owner, f"/users/{pending_user}/acquaintance")}
        forms = {}
        for uid, (client, path) in paths.items():
            state = payload(client.get(path))
            payload(client.post(path + "/consent", json={"version": state["readiness"]["briefing"]["consent_version"]}))
            forms[uid] = payload(client.get(path))

        payload(s.owner.put(paths[s.participant][1] + "/answers", json=_submit(forms[s.participant])))
        s.identity = payload(s.owner.post(f"/users/assessment/assignments/{started}/prepare"))["assessment_id"]
        s.url = f"/users/assessment/{s.identity}"
        payload(s.owner.post(s.url + "/runtime/prepare"))
        drive(s, ["prepare", "review"], controlled_as)
        current = step(s, "start", 0)["current_situation"]
        draft = "Синтетический черновик до остановки выдачи."
        payload(s.owner.put(s.url + "/runtime/" + current["situation_id"] + "/draft",
                            json={"expected_version": current["draft"].get("version", 0),
                                  "expected_revision": current["revision"], "text": draft}))
        with s.connect() as c:
            frozen = c.execute("SELECT profile_id,plan_json,plan_checksum FROM assessments WHERE assignment_id=%s",
                               (started,)).fetchone()

        payload(s.platform.put(s.path + "/assessment-program", json={
            "program_definition_id": replacement["program_id"], "operation_id": "pause-switch-program",
        }))
        assert payload(s.admin.post(s.assign_path, json={
            "user_ids": [pending_user], "assignment_ref": "specialist-pilot",
            "program_definition_id": program["program_id"], "operation_id": "pause-reject-new-24",
        }), 409)["detail"] == "PROGRAM_ASSIGNMENT_REF_MISMATCH"

        pending_path = paths[pending_user][1]
        still_pending = payload(pending_owner.get(pending_path))
        assert still_pending["assignment_id"] == pending
        assert _submit(still_pending) == _submit(forms[pending_user])
        payload(s.admin.post(f"{s.assign_path}/{pending}/cancel", json={"operation_id": "pause-cancel-pending"}))
        assert payload(pending_owner.put(pending_path + "/answers", json=_submit(forms[pending_user])), 409)[
            "detail"] == "W02_ACQUAINTANCE_NOT_READY"
        assert payload(s.admin.post(f"{s.assign_path}/{started}/cancel", json={"operation_id": "pause-protect-started"}),
                       409)["detail"] == "ASSIGNMENT_ALREADY_STARTED"

        restored = read(s)["current_situation"]
        assert restored["situation_id"] == current["situation_id"] and restored["draft"]["text"] == draft
        assert submit(s, restored)["state"] == "between"
        with s.connect() as c:
            assert c.execute("SELECT profile_id,plan_json,plan_checksum FROM assessments WHERE assignment_id=%s",
                             (started,)).fetchone() == frozen
            assert c.execute("SELECT profile_id,plan_json FROM assessments WHERE assignment_id=%s",
                             (pending,)).fetchone() == {"profile_id": None, "plan_json": None}
            assert not c.execute("SELECT 1 FROM participant_acquaintance_confirmations WHERE user_id=%s",
                                 (pending_user,)).fetchone()
