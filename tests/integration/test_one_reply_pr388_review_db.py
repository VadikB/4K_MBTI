"""Регрессии №01А через HTTP, изолированную PostgreSQL и настоящий PDF."""
import json
from io import BytesIO

import pytest
from pypdf import PdfReader

from Api.assessment import one_reply, storage
from Api.m8_descriptive_report import WIRE_FULL_W02_PACKAGE, load_wire_package
from tests import one_reply_m6
from tests.assessment_assignment_fixtures import payload
from tests.integration import test_one_reply_journey_db as journey
from tests.one_reply_stand import ANSWERS, controlled_as, install_archived_shared, issue, or_db, organization
from tests.one_reply_support import FUNCTION

pytestmark = pytest.mark.integration
CONTACT = "w02-only@example.invalid"


@pytest.fixture
def w02(or_db, monkeypatch):
    def simulated_test(c):
        one_reply.require_stand(c)
        return "shared_test"

    monkeypatch.setattr(one_reply, "admission", lambda: "shared_test")
    monkeypatch.setattr(one_reply, "require_environment", simulated_test)
    with or_db() as c:
        program = install_archived_shared(c, or_db.publisher, monkeypatch)
    with organization(or_db, monkeypatch, program) as s:
        s.assignment = issue(s, program, s.participant, "review-issue")
        payload(s.admin.post(s.path + "/members", json={
            "email": "training-member@example.test", "full_name": "Синтетический участник",
            "role_description": FUNCTION,
        }))
        s.acquaintance = f"/users/{s.participant}/acquaintance"
        initial = payload(s.owner.get(s.acquaintance))
        assert initial["assignment_id"] == s.assignment and "one_reply_mandate" not in initial
        payload(s.owner.post(s.acquaintance + "/consent", json={
            "version": initial["readiness"]["briefing"]["consent_version"],
        }))
        s.consent = payload(s.owner.get(s.acquaintance))["state"]
        yield s


def _confirm(s, state, answers):
    return payload(s.owner.put(s.acquaintance + "/answers", json={
        "answers": answers, "confirm": True,
        "expected_answers_revision": state["answers_revision"],
    }))


def test_old_tab_cannot_overwrite_saved_w02(w02):
    s = w02
    route = s.acquaintance + "/answers"
    first_body = {"answers": ANSWERS, "confirm": False}
    initial = payload(s.owner.put(route, json=first_body))
    assert initial["answers_json"] == ANSWERS
    current = {**ANSWERS, "answer_1": "Свежая правка из новой вкладки."}
    edit = {"answers": current, "confirm": False, "expected_answers_revision": initial["answers_revision"]}
    saved = payload(s.owner.put(route, json=edit))
    assert saved["answers_json"] == current and saved["answers_revision"] != initial["answers_revision"]
    assert payload(s.owner.put(route, json=edit))["answers_revision"] == saved["answers_revision"]
    receipt = payload(s.owner.put(route, json={
        "answers": {"answer_3": initial["answers_json"]["answer_3"]}, "confirm": False,
        "expected_answers_revision": initial["answers_revision"],
    }))
    assert receipt["answers_json"] == current and receipt["answers_revision"] == saved["answers_revision"]
    assert receipt["updated_at"] == saved["updated_at"]

    old = {**first_body, "answers": {**ANSWERS, "answer_2": "Текст, введённый в старой вкладке."}}
    assert payload(s.owner.put(route, json={**old, "expected_answers_revision": initial["answers_revision"]}),
                   409)["detail"].startswith("W02_ANSWERS_STALE:")
    response = s.owner.put(route, json=old)
    with s.connect() as c:
        persisted = c.execute("SELECT answers_json FROM participant_acquaintance_states WHERE user_id=%s",
                              (s.participant,)).fetchone()["answers_json"]
    assert (response.status_code, persisted) == (409, current)
    assert response.json()["detail"].startswith("W02_ANSWERS_STALE:")
    assert payload(s.owner.get(s.acquaintance))["state"]["answers_revision"] == saved["answers_revision"]

    # Повтор без ревизии со всеми уже принятыми значениями не меняет квитанцию.
    assert payload(s.owner.put(route, json={"answers": current, "confirm": False}))["answers_revision"] == saved["answers_revision"]
    # Даже если три текста уже сохранены, чужая вкладка не может подтвердить их без текущей ревизии.
    for fields in ({}, {"expected_answers_revision": initial["answers_revision"]}):
        body = {"answers": current, "confirm": True, **fields}
        assert payload(s.owner.put(route, json=body), 409)["detail"].startswith("W02_ANSWERS_STALE")
    assert not payload(s.owner.get(s.acquaintance))["mandatory_complete"]
    corrected = {**current, "answer_2": old["answers"]["answer_2"]}
    rebased = payload(s.owner.put(route, json={"answers": corrected, "confirm": False,
                                             "expected_answers_revision": saved["answers_revision"]}))
    confirmed = _confirm(s, rebased, corrected)
    assert confirmed["answers_confirmed_at"] and confirmed["answers_json"] == corrected
    assert _confirm(s, rebased, corrected)["answers_confirmed_at"] == confirmed["answers_confirmed_at"]
    identity = payload(s.owner.post(f"/users/assessment/assignments/{s.assignment}/prepare"))["assessment_id"]
    with s.connect() as c:
        before = storage.assessment(c, identity)
    assert payload(s.owner.put(route, json=old), 409)["detail"].startswith("W02_ANSWERS_FROZEN:")
    with s.connect() as c:
        after = storage.assessment(c, identity)
        assert before["profile_id"] == after["profile_id"]
        assert before["plan_checksum"] == after["plan_checksum"]
        context = after["plan_json"]["profile"]["content"]["user_context"]
        assert "one_reply_mandate" not in context and context["acquaintance_answers"]["assignment_id"] == s.assignment
        assert [context[k] for k in ("regular_tasks", "decision_situations", "constraints_and_interactions")] == list(corrected.values())


@pytest.mark.parametrize(("repeat", "source_contact", "report_contact"), [
    (1, CONTACT, CONTACT.upper()),
    (80, CONTACT, CONTACT.upper()),
    (80, "+7 (000) 555-01-99", "+70005550199"),
    (80, "8 (000) 555-01-99", "80005550199"),
], ids=["email-short", "email-after-1000", "phone-after-1000", "phone-compact-in-report"])
def test_w02_contact_stays_in_m8_input_and_out_of_api_and_pdf(w02, repeat, source_contact, report_contact,
                                                            monkeypatch, caplog):
    caplog.set_level("INFO", logger="Api.m8_descriptive_report")
    s = w02
    quantities = "Созвон 10.12.2026 10:00. Бюджет 1 200 000 000 рублей."
    source_paragraph = f"Для связи {source_contact}. Две задачи в неделю. {quantities}"
    context = f"Для связи {source_contact}. 2 задачи в неделю. {quantities}"
    explanation = f"Обозначен порядок передачи задач. Для связи {report_contact}. 2 задачи в неделю."
    answer = "Согласование. " * repeat + source_paragraph
    answers = {**ANSWERS, "answer_1": answer}
    _confirm(s, s.consent, answers)
    s.identity = payload(s.owner.post(f"/users/assessment/assignments/{s.assignment}/prepare"))["assessment_id"]
    s.url = f"/users/assessment/{s.identity}"
    assert payload(s.owner.post(s.url + "/runtime/prepare"))["state"] == "preparing"
    seen = []

    class EchoContact(one_reply_m6.OneReplyReportGateway):
        def chat(self, messages, **kwargs):
            body = json.loads(messages[1]["content"])
            evidence = body.get("evidence", body)
            seen.append([item["text"] for item in evidence["context"] if item["ref"].startswith("user_context.")])
            original = super().chat(messages, **kwargs)
            if "candidate" in body:
                return original
            output = json.loads(original)
            basis = next(basis for basis in body["bases"] if basis["fragments"])
            shared = {"skill_ids": [basis["skill_id"]], "limitation_refs": []}
            output["claims"][:0] = [
                {**shared, "kind": "context", "basis_refs": [], "context_refs": ["user_context.regular_tasks"],
                 "text": context},
                {**shared, "kind": "explanation", "basis_refs": [basis["ref"]], "context_refs": [],
                 "text": explanation},
            ]
            return json.dumps({**output, "summary_claim_indexes": [0, 1]}, ensure_ascii=False)

    monkeypatch.setattr(one_reply_m6, "OneReplyReportGateway", EchoContact)

    def check_archived_request(request, job):
        assert "participant_context" not in json.loads(request[0]["content"])
        assert source_contact not in str(request)
        return controlled_as(request, job)

    owner_url, report = journey.written(s, check_archived_request)
    customer_url = "/users/admin/m8-access/reports/" + report["id"]
    with s.connect() as c:
        plan = storage.assessment(c, s.identity)["plan_json"]
        saved = c.execute("SELECT c67_json FROM m8_reports WHERE id=%s", (report["id"],)).fetchone()["c67_json"]
    stored = saved["descriptive"]
    assert stored["status"] == "ready" and stored["wire"] == plan["m8_descriptive_wire"]
    assert stored["wire"] == load_wire_package(WIRE_FULL_W02_PACKAGE)[1]
    assert stored["input"]["context"][0]["text"] == answer
    assert seen == [list(answers.values())] * 2
    assert stored["summary"] == [context, explanation]
    quote = next(claim["text"] for claim in stored["claims"] if claim["kind"] == "quote")

    exposed = []
    for client, url, owner in ((s.owner, owner_url, True), (s.admin, customer_url, False)):
        api = payload(client.get(url))
        assert payload(client.get(url)) == api
        descriptive = api["c67"]["descriptive"]
        assert descriptive["status"] == "ready" and "input" not in descriptive
        expected = [context.replace(source_contact, "[контакт скрыт]"),
                    explanation.replace(report_contact, "[контакт скрыт]")]
        assert descriptive["summary"] == expected
        assert [item["text"] for item in descriptive["claims"][:2]] == expected
        quotes = [claim["text"] for claim in descriptive["claims"] if claim["kind"] == "quote"]
        assert quotes == ([quote] if owner else [])
        if not owner:
            assert quote not in json.dumps(api, ensure_ascii=False)
        assert api["c67"]["coverage"] == report["c67"]["coverage"]
        assert [skill["score"] for skill in api["c67"]["skills"]] == [skill["score"] for skill in report["c67"]["skills"]]
        exposed.append((url, json.dumps(api, ensure_ascii=False)))
        for _ in range(2):
            pdf = client.get(url + "/pdf")
            assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
            text = " ".join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages)
            normalized = " ".join(text.split())
            assert "Обозначен порядок передачи задач" in normalized
            assert "2 задачи в неделю." in normalized
            assert quantities in normalized
            assert (" ".join(quote.split()) in normalized) == owner
            exposed.append((url + "/pdf", "".join(text.split())))
    assert len(seen) == 2
    with s.connect() as c:
        assert c.execute("SELECT c67_json FROM m8_reports WHERE id=%s", (report["id"],)).fetchone()["c67_json"] == saved
    contacts = {source_contact.casefold(), report_contact.casefold()}
    assert all(value not in caplog.text.casefold() for value in contacts)
    assert [channel for channel, content in exposed if any(
        "".join(value.split()) in "".join(content.casefold().split()) for value in contacts)] == []
