"""Письменный Specialist 2.4: лента и вход М8 из одного сохранённого плана."""
from copy import deepcopy
import json
import os

import pytest

from Api import m5_one_reply_catalog as bank, m8_descriptive_report, specialist_publication
from Api.assessment import m6, one_reply, one_reply_presentation, one_reply_templates, participant_opening, results, storage, submission
from Api.m5_case_runtime import checksum
from tests.assessment_assignment_fixtures import ROOT, payload
from scripts.release_specialist_test import install_working_on_stand, publish_test_one_reply
from tests.integration.test_one_reply_journey_db import drive, read, step, submit
from tests.one_reply_m6 import evaluate
from tests.one_reply_stand import ANSWERS, controlled_as, issue, or_db, organization, prepare  # noqa: F401
from tests.one_reply_support import FUNCTION


pytestmark = pytest.mark.integration


def _publish_release(connect, monkeypatch):
    """Штатная публикация 2.4.1 при изолированной проверке контура."""
    def corporate_on_owned_stand(connection):
        one_reply.require_stand(connection)
        return "shared_test"

    assert one_reply.admission() == "synthetic_only"
    monkeypatch.setattr(one_reply, "admission", lambda: "shared_test")
    monkeypatch.setattr(one_reply, "require_environment", corporate_on_owned_stand)
    with connect() as connection:
        return publish_test_one_reply(connection, publisher=connect.publisher, principal="test-operator")


def _install_background_with_presentation(connect, monkeypatch):
    """Сохранить прежние проверки черновой разметки только на синтетическом стенде."""
    assert one_reply.admission() == "synthetic_only"
    build_program = specialist_publication._program

    def pinned_program(connection, source, keys, baseline, config, catalog):
        program = build_program(connection, source, keys, baseline, config, catalog)
        execution = program["source_refs_json"]["assessment_execution"]
        execution[one_reply_presentation.FIELD] = one_reply_presentation.REF
        return program

    with monkeypatch.context() as publication, connect() as connection:
        publication.setattr(specialist_publication, "_program", pinned_program)
        return install_working_on_stand(connection, publisher=connect.publisher,
                                        package_version=bank.BACKGROUND_PACKAGE_VERSION)


def _prepare_assessment(s, answers):
    payload(s.admin.post(s.path + "/members", json={
        "email": "training-member@example.test", "full_name": "Синтетический участник",
        "role_description": FUNCTION, "job_instructions": "Ведёт журнал поручений и согласует сроки.",
    }))
    path = f"/users/{s.participant}/acquaintance"
    initial = payload(s.owner.get(path))
    assert initial["assignment_id"] == s.assignment and "one_reply_mandate" not in initial
    payload(s.owner.post(path + "/consent", json={
        "version": initial["readiness"]["briefing"]["consent_version"],
    }))
    consent = payload(s.owner.get(path))["state"]
    confirmed = payload(s.owner.put(path + "/answers", json={
        "answers": answers, "confirm": True, "expected_answers_revision": consent["answers_revision"],
    }))
    assert confirmed["answers_confirmed_at"] and confirmed["answers_json"] == answers
    assert payload(s.owner.post(path + "/resolve-profile"))["late_readiness"]["status"] == "ready_to_prepare"
    prepared = payload(s.owner.post(f"/users/assessment/assignments/{s.assignment}/prepare"))
    s.identity = prepared["assessment_id"]
    s.url = f"/users/assessment/{s.identity}"


def test_w02_organization_name_follows_pinned_context(or_db, monkeypatch):
    program = _publish_release(or_db, monkeypatch)
    with organization(or_db, monkeypatch, program) as s:
        s.assignment = issue(s, program, s.participant, "w02-organization-name")
        member = {"email": "training-member@example.test", "full_name": "Синтетический участник",
                  "role_description": FUNCTION}
        payload(s.admin.post(s.path + "/members", json=member))
        path = f"/users/{s.participant}/acquaintance"
        ready = payload(s.owner.get(path))["readiness"]
        consent = payload(s.owner.post(path + "/consent", json={"version": ready["briefing"]["consent_version"]}))
        payload(s.owner.put(path + "/answers", json={
            "answers": ANSWERS, "confirm": False, "expected_answers_revision": consent["answers_revision"],
        }))
        initial = payload(s.owner.get(path))
        stale = {"answers": ANSWERS, "confirm": True,
                 "expected_answers_revision": initial["state"]["answers_revision"]}

        position = "Координатор проекта"
        payload(s.admin.post(s.path + "/members", json={**member, "role_description": position}))
        before = payload(s.owner.get(path))
        fields = {item["key"]: item["value"] for item in before["readiness"]["briefing"]["provided_participant_fields"]}
        assert fields["position"] == position
        for key in ("profile_revision", "answers_revision"):
            assert before["state"][key] != initial["state"][key]
        refused = payload(s.owner.put(path + "/answers", json=stale), 409)
        assert refused["detail"].startswith("W02_ANSWERS_STALE:")
        assert not payload(s.owner.get(path))["mandatory_complete"]

        pinned = before["readiness"]
        new_name = "Новое имя синтетической организации"
        questionnaire = (ROOT / "assessment_definitions/questionnaires/corporate/0.1/example.synthetic.csv")
        original_csv = questionnaire.read_text(encoding="utf-8")
        renamed_csv = original_csv.replace("C01,name,Синтетическая организация", f"C01,name,{new_name}", 1)
        assert renamed_csv != original_csv
        draft = payload(s.admin.post(s.path + "/questionnaire/preview", json={
            "assignment_ref": pinned["assignment_ref"], "idempotency_key": "w02-rename-organization",
            "channel": "csv", "source_author": "Синтетическая организация", "csv_text": renamed_csv,
        }), 201)
        payload(s.admin.post(s.path + f"/questionnaire/{draft['id']}/confirm", json={"recipients": ["participant"]}))

        after = payload(s.owner.get(path))
        for key in ("organization_id", "questionnaire_revision_id", "organization_context_version_id", "organization_name"):
            assert after["readiness"][key] == pinned[key]
        for key in ("profile_revision", "answers_revision"):
            assert after["state"][key] == before["state"][key]
        assert after["assignment_id"] == before["assignment_id"] == s.assignment
        assert not after["mandatory_complete"] and pinned["organization_name"] != new_name
        confirmed = payload(s.owner.put(path + "/answers", json={
            **stale, "expected_answers_revision": before["state"]["answers_revision"],
        }))
        assert confirmed["answers_confirmed_at"] and confirmed["answers_json"] == ANSWERS
        with s.connect() as c:
            assert c.execute("SELECT name FROM organizations WHERE id=%s", (s.organization,)).fetchone()["name"] == new_name
            row = c.execute("SELECT status,plan_json FROM assessments WHERE assignment_id=%s", (s.assignment,)).fetchone()
        profile = row["plan_json"]["profile"]
        assert row["status"] == "planned" and payload(s.owner.get(path))["mandatory_complete"]
        assert profile["sources"]["organization_context"] == pinned["organization_context_version_id"]
        assert profile["content"]["organization_context"]["name"] == pinned["organization_name"]


def _m8_input(plan, assessment_id):
    # Вход сборщика до М6 и отчёта. Профиль и обе привязки прочитаны из плана.
    dependencies = results.freeze_report_dependencies(plan)
    snapshot = plan["profile"]
    result = {"cycle_id": assessment_id, "revision_id": "synthetic-input-probe", "results": {
        "results_version": "assessment-results/1.0.0", "plan": plan, "report_dependencies": dependencies,
        "assessed_skill_profile": [], "personalized_profile_snapshot": {
            "ref": {key: snapshot[key] for key in ("id", "checksum")}, "content": snapshot["content"],
        },
    }}
    path = results.ROOT / dependencies["paths"]["description"]
    wire_files, wire_ref = results.report_wire_package(result, path)
    assert wire_ref == plan["m8_descriptive_wire"]
    report_package = m8_descriptive_report.load_package(path)
    model_input, _ = m8_descriptive_report.build_input(
        result, {"cycle_id": assessment_id, "results_revision_id": result["revision_id"]},
        contract_version=f"m8-descriptive-report/{report_package['manifest']['version']}",
        context_policy=m8_descriptive_report._context_policy(wire_files),
    )
    return model_input


def test_corporate_w02_and_presentation_share_one_saved_assessment(or_db, monkeypatch, tmp_path):
    markers = ("Метка из журнала поручений", "Метка из карты решений", "Метка из журнала согласований")
    lead = "Уточняю условия у коллег и сверяю записи 🚀."
    prefix = (lead + " ") * 24
    answers = dict(zip(("answer_1", "answer_2", "answer_3"), (
        prefix + markers[0], f"Принимаю решение о сроках. {markers[1]}", f"Согласую изменения. {markers[2]}",
    ), strict=True))
    prefix_units = len(prefix.encode("utf-16-le")) // 2
    answer_units = len(answers["answer_1"].encode("utf-16-le")) // 2
    assert 1000 < prefix_units < answer_units <= 4000
    program = _publish_release(or_db, monkeypatch)
    with organization(or_db, monkeypatch, program) as s:
        s.assignment = issue(s, program, s.participant, "ui-presentation-w02")
        _prepare_assessment(s, answers)

        with s.connect.fresh() as connection:
            row = storage.assessment(connection, s.identity, lock=False)
            plan = row["plan_json"]
            assert row["assignment_id"] == s.assignment
            assert row["program_definition_id"] == plan["program"]["id"] == program["program_id"]
            assert plan["program"]["version"] == bank.RELEASE_PROGRAM_VERSION
            assert plan["admission"] == "shared_test" and plan["catalog"]["package"]["version"] == bank.RELEASE_PACKAGE_VERSION
            assert checksum(plan) == row["plan_checksum"] and len(plan["route"]) == 8
            assert plan["material_presentation"] == one_reply_presentation.REF
            assert plan["material_presentation"]["version"] == "1.2.0"
            assert plan["submission_contract"] == submission.CONTRACT
            assert plan["participant_opening"] == participant_opening.CONTRACT
            _, expected_wire = m8_descriptive_report.load_wire_package(m8_descriptive_report.WIRE_FULL_W02_PACKAGE)
            assert plan["m8_descriptive_wire"] == expected_wire and expected_wire["version"] == "1.1.0"
            profile = plan["profile"]["content"]["user_context"]
            assert "one_reply_mandate" not in profile and profile["acquaintance_answers"]["assignment_id"] == s.assignment
        context = {item["ref"]: item["text"] for item in _m8_input(plan, s.identity)["context"]}
        keys = ("regular_tasks", "decision_situations", "constraints_and_interactions")
        assert [context[f"user_context.{key}"] for key in keys] == list(answers.values())

        assert payload(s.owner.post(s.url + "/runtime/prepare"))["state"] == "preparing"
        assert [job["kind"] for job in drive(s, ["prepare", "review"], controlled_as)] == ["prepare", "review"]
        before = read(s)
        hidden = before["current_situation"]
        assert hidden["state"] == "ready" and hidden["materials"] == [] and hidden["reply_to"] is None
        assert "presentation" not in hidden

        opened = step(s, "start", 0)
        reread = read(s)
        assert opened["assessment_id"] == reread["assessment_id"] == s.identity
        assert all(view["submission_contract"] == submission.CONTRACT and view["accepted_answers"] == 0
                   for view in (before, opened, reread))
        case = opened["current_situation"]
        assert case == reread["current_situation"]
        assert case["case_id"] == hidden["case_id"] == "CASE.SPEC.01"
        fragments = case["presentation"]["fragments"]
        assert case["presentation"]["version"] == plan["material_presentation"]["version"]
        assert list(dict.fromkeys(part["material_id"] for part in fragments)) == ["P00", "M01", "M03", "M02", "M04"]
        assert [part["material_id"] for part in fragments if part["kind"] == "assignment"] == ["P00"]
        assert [part["material_id"] for part in fragments if part.get("first_reply")] == ["M04"]
        assert len(case["materials"]) == 5 and sum(card["question"] for card in case["materials"]) == 1
        assert "submit" in opened["allowed_actions"]
        participant_wire = json.dumps([before, opened, reread], ensure_ascii=False)
        assert all(marker not in participant_wire for marker in (lead, *markers))

        if os.getenv("P4K_UI03_04_LIVE_BROWSER") == "1":
            from tests.ui03_04_live_browser import check_live_written_browser

            receipt = check_live_written_browser(s, situation=case["situation_id"], markers=(lead, *markers))
            (tmp_path / "live-written-browser.json").write_text(json.dumps({
                **receipt, "m8_descriptive_wire": expected_wire["version"],
                "program_version": plan["program"]["version"], "saved_plan": row["plan_checksum"],
            }) + "\n", encoding="utf-8")

        answer = "  Синтетический ответ с сохранением пробелов.\n"
        between = step(s, "submit", 0, text=answer)
        previous = between["previous_situation"]
        assert previous["materials"] == case["materials"] and previous["presentation"] == case["presentation"]
        assert previous["accepted_reply"] == answer
        assert "presentation" not in between["current_situation"]
        assert between["current_situation"]["materials"] == []


def test_background_m6_and_presentation_share_one_saved_assessment(or_db, monkeypatch):
    assert one_reply.admission() == "synthetic_only"
    program = _install_background_with_presentation(or_db, monkeypatch)
    with organization(or_db, monkeypatch, program) as s:
        s.assignment = issue(s, program, s.participant, "ui-presentation-background")
        prepare(s)
        with s.connect.fresh() as connection:
            row = storage.assessment(connection, s.identity, lock=False)
            plan = row["plan_json"]
            assert row["assignment_id"] == s.assignment
            assert plan["program"]["version"] == bank.BACKGROUND_PROGRAM_VERSION
            assert checksum(plan) == row["plan_checksum"]
            assert plan["execution"]["m6_start"] == "after_as_closed"
            assert plan["admission"] == "synthetic_only"
            assert plan["material_presentation"] == one_reply_presentation.REF

        wrong_policy = deepcopy(plan)
        wrong_policy["execution"]["m6_start"] = "after_collection_closed"
        with pytest.raises(ValueError, match="ASSESSMENT_PROGRAM_SCOPE_MISMATCH"):
            one_reply_templates.prepare_input(wrong_policy, 0, "wrong-policy")
        wrong_layout = deepcopy(plan)
        wrong_layout["material_presentation"]["checksum"] = "0" * 64
        with pytest.raises(ValueError, match="ONE_REPLY_PRESENTATION_REFERENCE_INVALID"):
            one_reply_templates.prepare_input(wrong_layout, 0, "wrong-layout")

        assert [x["kind"] for x in drive(s, ["prepare", "review"], controlled_as)] == ["prepare", "review"]
        hidden = read(s)["current_situation"]
        assert hidden["state"] == "ready" and hidden["materials"] == []
        assert "presentation" not in hidden

        first = step(s, "start", 0)["current_situation"]
        assert first["situation_id"] == hidden["situation_id"]
        assert first["presentation"]["version"] == "1.2.0"
        assert list(dict.fromkeys(part["material_id"] for part in first["presentation"]["fragments"])) == [
            "P00", "M01", "M03", "M02", "M04",
        ]
        assert submit(s, first)["accepted_answers"] == 1
        assert [x["kind"] for x in drive(s, ["prepare", "review"], controlled_as)] == ["prepare", "review"]
        next_view = step(s, "next", 1)
        assert next_view["state"] == "active" and next_view["assessment_id"] == s.identity
        assert next_view["current_situation"]["presentation"]["version"] == "1.2.0"

        with s.connect() as connection:
            m6.fanout_pending(connection)
        assert len(drive(s, ["m6_indicator"], evaluate)) == 3
        packet = payload(s.platform.get(s.url + "/m6"))
        assert packet["assessment_id"] == s.identity
        assert packet["accepted_pairs"] == 3 and not packet["collection_closed"]
        assert [item["as_id"] for item in packet["closed_as"]] == [first["situation_id"]]
        assert read(s)["current_situation"] == next_view["current_situation"]
