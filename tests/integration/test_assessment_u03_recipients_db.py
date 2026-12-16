"""Recipient authority, command replay and historical recovery through Assessment HTTP."""

import json
from uuid import UUID, uuid4

import pytest

from Api.assessment import compiled_as, incidents, storage, worker
from tests.assessment_assignment_fixtures import payload, release_db  # noqa: F401
from tests.integration.test_assessment_assignment_db import _controlled_as
from tests.integration.test_assessment_recovery_db import (
    _card,
    _process,
    _target,
    _work,
    s02_open_first,  # noqa: F401
    scenario,  # noqa: F401
)
from tests.integration.test_assessment_runtime_db import drain


pytestmark = pytest.mark.integration
TURN = "Уточните, пожалуйста, срок решения."
WRITTEN = "Письменный итог синтетической проверки."


def _read(scenario):
    return payload(scenario.owner.get(scenario.url + "/runtime"))


def _command(scenario, value, *, client=None):
    return (client or scenario.owner).post(scenario.url + "/runtime/commands", json=value)


def _scope(view, kind, key):
    current = view["current_situation"]
    return {"request_id": key, "kind": kind, "expected_position": view["position"],
            "situation_id": current["situation_id"], "expected_revision": current["revision"]}


def _answer(view, key, recipients, *, kind="turn", text=TURN):
    return {**_scope(view, kind, key), "turn_id": str(uuid4()), "text": text, "recipients": recipients}


def _receipt(scenario, request_id):
    return payload(scenario.owner.get(scenario.url + "/runtime/receipt", params={"request_id": request_id}))


def _assert_options(view, case, roles, defaults):
    current = view["current_situation"]
    assert current["case_id"] == case and current["state"] == "active"
    assert set(current["recipient_options"]) == {"turn", "submit"}
    for kind in ("turn", "submit"):
        options = current["recipient_options"][kind]
        assert sorted(options["allowed"]) == sorted([*roles, "participant"])
        assert options["default"] == defaults
    return current


def _snapshot(scenario):
    with scenario.connect() as connection:
        row = storage.assessment(connection, scenario.identity, lock=False)
        situation = storage.current(connection, row)
        actions = connection.execute("""SELECT * FROM assessment_actions WHERE assessment_id=%s ORDER BY id""",
                                     (scenario.identity,)).fetchall()
        work = connection.execute("""SELECT * FROM assessment_work WHERE assessment_id=%s ORDER BY id""",
                                  (scenario.identity,)).fetchall()
        intervals = connection.execute("""SELECT * FROM assessment_clock_intervals WHERE assessment_id=%s ORDER BY id""",
                                       (scenario.identity,)).fetchall()
        attempts = connection.execute("""SELECT a.id FROM assessment_llm_attempts a JOIN assessment_work w ON a.work_id=w.id
            WHERE w.assessment_id=%s ORDER BY a.id""", (scenario.identity,)).fetchall()
        history = storage.history(connection, situation["situation_id"])
        return row, situation, history, actions, work, intervals, attempts


def _turns(scenario, situation_id):
    with scenario.connect() as connection:
        return [entry for entry in storage.history(connection, situation_id) if entry["kind"] == "turn"]


def _advance(scenario, position):
    view = _read(scenario)
    while view["position"] < position:
        advance_from = view["position"]
        if view["state"] == "active":
            payload(_command(scenario, _scope(view, "submit", f"u03-close-{advance_from}")))
        drain(scenario.connect, provider=_controlled_as, at=scenario.clock.now)
        between = _read(scenario)
        assert between["position"] == advance_from + 1 and between["state"] == "between"
        view = payload(_command(scenario, _scope(between, "next", f"u03-open-{between['position']}")))
    return view


def test_spec01_rejects_complete_wrong_audience_preserves_draft_and_replays_accepted_key_after_transition(scenario, monkeypatch):
    view = _read(scenario)
    current = _assert_options(view, "CASE.SPEC.01", ["customer"], ["customer"])
    assert [actor["id"] for actor in current["actors"]] == ["customer"]
    assert _read(scenario)["current_situation"]["recipient_options"] == current["recipient_options"]
    draft_url = f"{scenario.url}/runtime/{current['situation_id']}/draft"
    choices = {"turn": ["customer", "draft_author"], "submit": ["participant"]}
    draft = payload(scenario.owner.put(draft_url, json={
        "expected_version": current["draft"].get("version", 0), "expected_revision": current["revision"],
        "edit_id": str(uuid4()), "recipients": choices["turn"], "recipient_choices": choices, "text": TURN,
    }))
    assert draft["text"] == TURN and draft["recipient_choices"] == choices
    before = _snapshot(scenario)
    wakes = []
    with monkeypatch.context() as patch:
        patch.setattr(worker.dispatcher, "notify", lambda: wakes.append("wake"))
        invalid = [("turn", recipients) for recipients in (["draft_author"], ["outsider"], ["customer", "draft_author"],
                                                            ["customer", "outsider"], ["customer", "customer"])]
        invalid.append(("submit", ["participant", "draft_author"]))
        for index, (kind, recipients) in enumerate(invalid):
            key = f"u03-rejected-recipient-{index}"
            response = _command(scenario, _answer(view, key, recipients, kind=kind))
            assert response.status_code == 409 and response.json()["detail"] == "ASSESSMENT_AUDIENCE_INVALID"
            assert _receipt(scenario, key) == {"request_id": key, "accepted": False}
    assert not wakes and _snapshot(scenario) == before
    assert _read(scenario)["current_situation"]["draft"] == draft

    accepted = _answer(view, "u03-accepted-customer", ["customer"])
    first = payload(_command(scenario, accepted))
    assert first["accepted"] and first["state"] == "pending"
    drain(scenario.connect, provider=_controlled_as, at=scenario.clock.now)
    ready = _read(scenario)
    assert ready["pending_action"] is None
    assert _receipt(scenario, accepted["request_id"]) == {
        "request_id": accepted["request_id"], "accepted": True, "kind": "turn",
    }
    submitted = _answer(ready, "u03-written-self", ["participant"], kind="submit", text=WRITTEN)
    between = payload(_command(scenario, submitted))
    assert between["position"] == 1 and between["state"] == "between"
    next_view = payload(_command(scenario, _scope(between, "next", "u03-next-after-written")))
    _assert_options(next_view, "CASE.SPEC.02", ["facilitator"], ["facilitator"])
    unchanged = _snapshot(scenario)
    replayed = payload(_command(scenario, accepted))
    with scenario.connect() as connection:
        old = connection.execute("""SELECT state,result_json FROM assessment_actions WHERE id=%s""",
                                 (first["action_id"],)).fetchone()
        assert old == {"state": "completed", "result_json": replayed}
        history = storage.history(connection, current["situation_id"])
        saved = [item for item in history if item["kind"] == "turn" and item["author"] == "participant"]
        assert [(item["text"], item["recipients"]) for item in saved] == [(TURN, ["customer"]), (WRITTEN, ["participant"])]
    assert _receipt(scenario, accepted["request_id"])["accepted"]
    conflict = _command(scenario, {**accepted, "recipients": ["draft_author"]})
    assert conflict.status_code == 409 and conflict.json()["detail"] == "ASSESSMENT_ACTION_IDEMPOTENCY_CONFLICT"
    assert _command(scenario, accepted, client=scenario.admin).status_code == 404
    assert _snapshot(scenario) == unchanged


def _respond(scenario, view, key, recipients, *, provider=_controlled_as):
    current = view["current_situation"]
    before = len(_turns(scenario, current["situation_id"]))
    accepted = _answer(view, key, recipients)
    result = payload(_command(scenario, accepted))
    assert result["accepted"]
    dialogue = _work(scenario, view["position"], "dialogue")
    assert str(dialogue["action_id"]) == result["action_id"] and dialogue["payload"]["recipients"] == recipients
    drain(scenario.connect, provider=provider, at=scenario.clock.now)
    latest = _read(scenario)
    assert latest["pending_action"] is None and latest["position"] == view["position"]
    own, *replies = _turns(scenario, current["situation_id"])[before:]
    assert own["author"] == "participant" and own["recipients"] == recipients
    expected_replies = [member for member in recipients if member != "participant"]
    assert [entry["author"] for entry in replies if entry["author"] != "system"] == expected_replies
    return latest


def test_specialist_facilitators_individual_and_group_follow_real_frozen_dialogue(scenario):
    second = _advance(scenario, 1)
    _assert_options(second, "CASE.SPEC.02", ["facilitator"], ["facilitator"])
    _respond(scenario, second, "u03-facilitator-spec02", ["facilitator"])
    third = _advance(scenario, 2)
    _assert_options(third, "CASE.SPEC.03", ["C1", "C2", "C3"], ["C1", "C2", "C3"])
    after_one = _respond(scenario, third, "u03-one-colleague", ["C2"])
    after_group = _respond(scenario, after_one, "u03-two-colleagues", ["C1", "C2"])
    without_reply = _respond(scenario, after_group, "u03-no-respondent", [])
    assert without_reply["state"] == "active"
    seventh = _advance(scenario, 6)
    _assert_options(seventh, "CASE.SPEC.07", ["facilitator"], ["facilitator"])
    _respond(scenario, seventh, "u03-facilitator-spec07", ["facilitator"])


@pytest.mark.parametrize("scenario", ["student"], indirect=True)
def test_student_facilitator_and_addressed_group_use_the_student_passport(scenario):
    first = _read(scenario)
    _assert_options(first, "CASE.STUD.01", ["FACILITATOR", "NINA", "TIMUR"], ["NINA", "TIMUR"])
    _respond(scenario, first, "u03-student-group", ["NINA", "TIMUR"], provider=_student_event("R03", "reply"))
    second = _advance(scenario, 1)
    current = _assert_options(second, "CASE.STUD.02", ["FACILITATOR"], ["FACILITATOR"])
    assert "M04" not in current["materials"]
    wrongly_cased = _command(scenario, _answer(second, "u03-facilitator-wrong-id", ["facilitator"]))
    assert wrongly_cased.status_code == 409 and wrongly_cased.json()["detail"] == "ASSESSMENT_AUDIENCE_INVALID"
    delivered = _respond(scenario, second, "u03-student-fixed-delivery", ["participant"],
                         provider=_student_event("R01", "delivery"))
    assert delivered["current_situation"]["materials"]["M04"] == "Тестовый материал M04"
    with scenario.connect() as connection:
        history = storage.history(connection, current["situation_id"])
        material, = [item for item in history if item["kind"] == "material" and item["payload"]["material_id"] == "M04"]
        assert material["author"] == "FACILITATOR" and material["recipients"] == ["participant"]
    _respond(scenario, delivered, "u03-student-facilitator", ["FACILITATOR"])


def _student_event(rule_id, mode):
    def provider(messages, job):
        result = _controlled_as(messages, job)
        if job["kind"] == "dialogue" and job["payload"]["phase"] == "after_participant":
            action = json.loads(messages[0]["content"])["action"]
            available = action["allowed_actions"]
            assert available[rule_id]["mode"] == mode
            if mode == "delivery":
                assert not any(rule["mode"] in {"reply", "forward"} for rule in available.values())
            current_turn = action["current_turn"]
            result["content"] = json.dumps({"intent": "continue", "actions": [{
                "rule_id": rule_id, "basis": [{"history_id": current_turn["id"], "quote": current_turn["text"]}],
            }]})
        return result

    return provider


def _open_historical_body(scenario, monkeypatch):
    assemble = compiled_as.assemble

    def historical(source, value):
        candidate = assemble(source, value)
        candidate["body"]["actors"].append({"id": "draft_author", "name": "Автор черновика", "role": "Автор документа",
            "source_quote": "Автор черновика M02 представлен документом", "active": False, "initial_items": []})
        candidate["body"]["default_recipients"] = [*candidate["body"]["default_recipients"], "draft_author"]
        return candidate

    with monkeypatch.context() as patch:
        patch.setattr(compiled_as, "assemble", historical)
        _process(scenario, _work(scenario, 0, "prepare"))
    _process(scenario, _work(scenario, 0, "review"))
    return payload(_command(scenario, _scope(_read(scenario), "start", "u03-open-frozen-legacy")))


def _seed_historical_failure(scenario, view, recipients):
    previous = _answer(view, "u03-original-historical-turn", recipients)
    stored = {key: value for key, value in previous.items() if key != "request_id"}
    with scenario.connect() as connection:
        row = storage.assessment(connection, scenario.identity)
        situation = storage.current(connection, row)
        sid = situation["situation_id"]
        action_id = storage.new_action(connection, row, previous["request_id"], stored, situation_id=sid, state="failed")
        storage.event(connection, sid, "turn", scenario.clock.now, author="participant", recipients=recipients,
                      text=TURN, payload={"request_id": previous["request_id"], "submission": False},
                      identity=UUID(previous["turn_id"]))
        connection.execute("UPDATE assessment_situations SET revision=revision+1 WHERE situation_id=%s", (sid,))
        connection.execute("""INSERT INTO assessment_clock_intervals
            (id,assessment_id,situation_id,kind,operation_id,started_at) VALUES(%s,%s,%s,'blocking',%s,%s)""",
                           (uuid4(), scenario.identity, sid, action_id, scenario.clock.now))
        work = storage.enqueue(connection, row, kind="dialogue", key=f"dialogue:{action_id}", situation_id=sid,
            action_id=action_id, payload={"phase": "after_participant", "text": TURN, "recipients": recipients})
        failed = connection.execute("""UPDATE assessment_work SET state='failed',attempt=3,error_code='AS_UNADDRESSED_RESPONSE'
            WHERE id=%s RETURNING *""", (work["id"],)).fetchone()
        incidents.work_state(connection, failed, "failed", code="AS_UNADDRESSED_RESPONSE",
                             at=scenario.clock.now, situation=situation)
        incidents.deliver(connection)
    return previous, failed


@pytest.mark.parametrize("s02_open_first", [False])
@pytest.mark.parametrize("lawful", [True, False])
def test_historical_passive_actor_retains_history_and_only_lawful_work_can_recover(scenario, monkeypatch, lawful):
    opened = _open_historical_body(scenario, monkeypatch)
    current = _assert_options(opened, "CASE.SPEC.01", ["customer"], ["customer"])
    with scenario.connect() as connection:
        historical = storage.current(connection, storage.assessment(connection, scenario.identity))
        assert historical["generated_json"]["body"]["default_recipients"] == ["customer", "draft_author"]
        assert historical["input_json"]["as_structure"]["default"] == ["customer"]
    fresh = _command(scenario, _answer(opened, "u03-new-invalid-legacy", ["customer", "draft_author"]))
    assert fresh.status_code == 409 and fresh.json()["detail"] == "ASSESSMENT_AUDIENCE_INVALID"

    recipients = ["customer"] if lawful else ["customer", "draft_author"]
    prior, work = _seed_historical_failure(scenario, opened, recipients)
    failed = _read(scenario)
    assert failed["pending_action"] == {"id": str(work["action_id"]), "state": "failed"}
    saved = _turns(scenario, current["situation_id"])
    assert saved[-1]["author"] == "participant" and saved[-1]["recipients"] == recipients
    assert _receipt(scenario, prior["request_id"])["accepted"]
    exact_replay = payload(_command(scenario, prior))
    assert exact_replay == {"action_id": str(work["action_id"]), "state": "failed", "accepted": True}
    assert _turns(scenario, current["situation_id"]) == saved
    target = _target(work)
    command = {**_scope(failed, "retry", "u03-historical-retry"), **target}
    if lawful:
        assert failed["retry_target"] == target and "retry" in failed["allowed_actions"]
        receipt = payload(_command(scenario, command))["recovery_receipt"]
        assert receipt["work_id"] == str(work["id"]) and receipt["failure_version"] == work["attempt"]
        _process(scenario, work)
        drain(scenario.connect, provider=_controlled_as, at=scenario.clock.now)
        rows = _turns(scenario, current["situation_id"])
        assert [row for row in rows if row["author"] == "participant"] == [saved[-1]]
        assert [row["author"] for row in rows[len(saved):] if row["author"] != "system"] == ["customer"]
        assert _read(scenario)["pending_action"] is None
    else:
        before = _snapshot(scenario)
        assert failed["retry_target"] is None and "retry" not in failed["allowed_actions"]
        denied = _command(scenario, command)
        assert denied.status_code == 409 and denied.json()["detail"] == "ASSESSMENT_RECOVERY_SOURCE_MISSING"
        assert _receipt(scenario, command["request_id"])["accepted"] is False
        card = _card(scenario, work)
        assert card["recovery"]["state"] == "unavailable" and not card.get("operator_actions")
        denied_operator = scenario.platform.post(f"{scenario.url}/work/{work['id']}/retry", json={
            "problem_reference": card["reference"], "request_id": "u03-illegal-operator-retry", **target,
        })
        assert denied_operator.status_code == 409
        assert denied_operator.json()["detail"] == "ASSESSMENT_RECOVERY_SOURCE_MISSING"
        assert _snapshot(scenario) == before

        # A legacy item already pending when U03 starts is fenced in the worker as well.
        with scenario.connect() as connection:
            connection.execute("UPDATE assessment_actions SET state='pending' WHERE id=%s", (work["action_id"],))
            connection.execute("UPDATE assessment_work SET state='queued' WHERE id=%s", (work["id"],))
        calls = []
        _process(scenario, work, provider=lambda *args: calls.append(args))
        assert not calls and _turns(scenario, current["situation_id"]) == saved
        with scenario.connect() as connection:
            fenced = connection.execute("SELECT state,error_code FROM assessment_work WHERE id=%s",
                                        (work["id"],)).fetchone()
            assert fenced == {"state": "failed", "error_code": "ASSESSMENT_AUDIENCE_INVALID"}
