"""Receipt and draft consistency through the actual participant HTTP routes."""

from uuid import uuid4

import pytest

from Api.assessment import storage
from tests.assessment_assignment_fixtures import payload, release_db  # noqa: F401
from tests.integration.test_assessment_recovery_db import (
    _accept_turn,
    _current_snapshot,
    _fail,
    _operator_request,
    _process,
    _work,
    s02_open_first,  # noqa: F401
    scenario,  # noqa: F401
)


pytestmark = pytest.mark.integration
TEXT = "Синтетическое уточнение по рабочей заявке."


def _read(scenario):
    return payload(scenario.owner.get(scenario.url + "/runtime"))


def _receipt(scenario, request_id, *, client=None):
    return (client or scenario.owner).get(scenario.url + "/runtime/receipt", params={"request_id": request_id})


def _check_receipt(scenario, request_id, kind=None):
    response = _receipt(scenario, request_id)
    expected = {"request_id": request_id, "accepted": kind is not None}
    if kind is not None:
        expected["kind"] = kind
    assert payload(response) == expected
    assert response.headers["Cache-Control"] == "no-store"


def _draft_url(scenario):
    return f"{scenario.url}/runtime/{scenario.current['situation_id']}/draft"


def _draft(scenario, revision, version, *, text=TEXT):
    return {"text": text, "recipients": ["participant"], "edit_id": str(uuid4()),
            "expected_revision": revision, "expected_version": version}


def _save(scenario, draft):
    return payload(scenario.owner.put(_draft_url(scenario), json=draft))


def _command(scenario, value):
    return scenario.owner.post(scenario.url + "/runtime/commands", json=value)


def _scope(view, kind, request_id):
    situation = view["current_situation"]
    return {"request_id": request_id, "kind": kind, "expected_position": view["position"],
            "situation_id": situation["situation_id"], "expected_revision": situation["revision"]}


@pytest.mark.parametrize("kind", ["turn", "submit"])
def test_read_only_receipt_confirms_original_turn_or_submit_and_exact_replay(scenario, kind):
    view = _read(scenario)
    current = view["current_situation"]
    revision = current["revision"]
    version = current["draft"].get("version", 0)
    draft = _save(scenario, _draft(scenario, revision, version))
    command = {**_scope(view, kind, f"u02-uncertain-{kind}"), "turn_id": str(uuid4()),
               "text": draft["text"], "recipients": draft["recipients"],
               "draft_edit_id": draft["edit_id"], "draft_version": version}
    # The PUT committed, but its latest version is still unknown to the sender.
    request_id = command["request_id"]
    before = _current_snapshot(scenario)
    _check_receipt(scenario, request_id)
    assert _current_snapshot(scenario) == before
    result = payload(_command(scenario, command))
    recorded = _current_snapshot(scenario)
    _check_receipt(scenario, request_id, kind)
    assert _current_snapshot(scenario) == recorded
    assert payload(_command(scenario, command)) == result
    assert _current_snapshot(scenario) == recorded
    assert _command(scenario, {**command, "text": "Изменённая повторная доставка"}).status_code == 409

    with scenario.connect() as connection:
        history = storage.history(connection, current["situation_id"])
        reply, = (entry for entry in history if entry["kind"] == "turn" and entry["author"] == "participant")
        assert (reply["id"], reply["text"], reply["payload"]["request_id"]) == (command["turn_id"], TEXT, request_id)
        saved = connection.execute("""SELECT revision,draft_json FROM assessment_situations WHERE situation_id=%s""",
                                   (current["situation_id"],)).fetchone()
        assert saved == {"revision": revision + 1, "draft_json": {"version": draft["version"] + 1}}
        counts = connection.execute("""SELECT a.state, count(w.id) AS work_count FROM assessment_actions a
            LEFT JOIN assessment_work w ON w.action_id=a.id WHERE a.assessment_id=%s AND a.request_id=%s
            GROUP BY a.id""", (scenario.identity, request_id)).fetchall()
        assert counts == ([{"state": "pending", "work_count": 1}] if kind == "turn"
                          else [{"state": "completed", "work_count": 0}])
    denied = _receipt(scenario, request_id, client=scenario.admin)
    assert denied.status_code == 404 and denied.headers["Cache-Control"] == "no-store"
    assert set(denied.json()) == {"detail"}


@pytest.mark.parametrize("later_text", [TEXT, "Более новая правка участника."])
def test_matching_content_does_not_consume_newer_draft_edit_and_late_put_cannot_restore_old_text(scenario, later_text):
    view = _read(scenario)
    current = view["current_situation"]
    revision, version = current["revision"], current["draft"].get("version", 0)
    original = _save(scenario, _draft(scenario, revision, version))
    later = _save(scenario, _draft(scenario, revision, original["version"], text=later_text))
    payload(_command(scenario, {**_scope(view, "turn", "u02-original-draft"),
        "text": original["text"], "recipients": original["recipients"],
        "draft_edit_id": original["edit_id"], "draft_version": original["version"],
    }))

    after = _read(scenario)["current_situation"]
    assert after["draft"] == {**later, "version": later["version"] + 1}
    stale = scenario.owner.put(_draft_url(scenario), json=_draft(scenario, revision, after["draft"]["version"]))
    assert stale.status_code == 409 and stale.json()["detail"] == "ASSESSMENT_REVISION_CONFLICT"
    old_client = _draft(scenario, after["revision"], original["version"])
    del old_client["expected_revision"]
    rejected = scenario.owner.put(_draft_url(scenario), json=old_client)
    assert rejected.status_code == 409 and rejected.json()["detail"] == "DRAFT_VERSION_CONFLICT"
    assert _read(scenario)["current_situation"]["draft"] == after["draft"]
    freshest = _save(scenario, _draft(scenario, after["revision"], after["draft"]["version"], text="Следующая правка."))
    assert _read(scenario)["current_situation"]["draft"] == freshest


def test_draft_conflict_and_repeated_cas_preserve_the_other_tab_and_do_not_accept_an_answer(scenario):
    tab = scenario.signed_in(scenario.participant)
    view = _read(scenario)
    other_view = payload(tab.get(scenario.url + "/runtime"))
    assert other_view["current_situation"] == view["current_situation"]
    current = view["current_situation"]
    revision, version = current["revision"], current["draft"].get("version", 0)
    saved_choices = {"turn": ["customer"], "submit": ["participant"]}
    local_choices = {"turn": ["participant"], "submit": ["customer"]}
    local = {**_draft(scenario, revision, version, text="Вариант второй вкладки."),
             "recipient_choices": local_choices, "recipients": local_choices["turn"]}
    path = _draft_url(scenario)
    _, _, *before = _current_snapshot(scenario)

    def competing(text, expected_version):
        return _save(scenario, {**_draft(scenario, revision, expected_version, text=text),
                                "recipient_choices": saved_choices, "recipients": saved_choices["turn"]})

    def reject(expected_version, stored):
        response = tab.put(path, json={**local, "expected_version": expected_version})
        assert payload(response, 409) == {"detail": "DRAFT_VERSION_CONFLICT"}
        assert payload(tab.get(scenario.url + "/runtime"))["current_situation"]["draft"] == stored

    first = competing("Первый сохранённый вариант.", version)
    reject(version, first)
    second = competing("Новая правка первой вкладки.", first["version"])
    reject(first["version"], second)
    resolved = payload(tab.put(path, json={**local, "expected_version": second["version"]}))
    assert resolved == {"version": second["version"] + 1, "edit_id": local["edit_id"],
                        "text": local["text"], "recipients": local["recipients"], "recipient_choices": local_choices}
    after = _read(scenario)["current_situation"]
    assert after["draft"] == resolved and after["revision"] == revision
    _, _, *unchanged = _current_snapshot(scenario)
    assert unchanged == before

    denied = scenario.admin.put(path, json={**local, "expected_version": resolved["version"]})
    assert denied.status_code == 404 and set(denied.json()) == {"detail"}
    assert _read(scenario)["current_situation"]["draft"] == resolved


def test_s02_participant_receipt_is_visible_and_operator_receipt_is_private(scenario):
    accepted = _accept_turn(scenario)
    _fail(scenario, _work(scenario, 0, "dialogue"))
    _process(scenario, _work(scenario, 1, "prepare"))
    background = _fail(scenario, _work(scenario, 1, "review"))
    operator_path, operator_request = _operator_request(scenario, background, "u02-operator-key")
    payload(scenario.platform.post(operator_path, json=operator_request))
    _check_receipt(scenario, operator_request["request_id"])

    view = _read(scenario)
    value = {**_scope(view, "retry", "u02-participant-key"), **view["retry_target"]}
    before = _current_snapshot(scenario)
    _check_receipt(scenario, value["request_id"])
    assert _current_snapshot(scenario) == before
    retry = payload(_command(scenario, value))
    assert retry["pending_action"] == {"id": accepted["action_id"], "state": "pending"}
    _check_receipt(scenario, value["request_id"], "retry")

    with scenario.connect() as connection:
        connection.execute("""UPDATE organization_assessment_assignments SET status='revoked',revoked_at=%s
            WHERE id=%s""", (scenario.clock.now, scenario.assignment))
    revoked = _receipt(scenario, value["request_id"])
    assert revoked.status_code == 404 and revoked.headers["Cache-Control"] == "no-store"
    assert set(revoked.json()) == {"detail"}
