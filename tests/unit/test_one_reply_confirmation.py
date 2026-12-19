"""Подтверждение полномочий участником и граница данных М8."""
from copy import deepcopy
import json
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from Api import m5_one_reply_catalog as catalog
from Api.assessment import one_reply_confirmation as mandate
from Api.m8_descriptive_report import _profile_context
from Api.schemas import AcquaintanceAnswersRequest


POSITION = "Координатор проектов"
SCOPE = {"assignment_id": 41, "owner_user_id": 20, "binding_id": 62,
         "program_checksum": "f" * 64, "profile_id": None}


@pytest.mark.parametrize("admission,assignment_ref,assignment_id", [
    (None, "specialist-pilot", 41), ("synthetic_only", "specialist-pilot", 41),
    ("shared_test", "student-pilot", 41), ("shared_test", "specialist-pilot", None),
])
def test_unrelated_flows_do_not_query_mandate(monkeypatch, admission, assignment_ref, assignment_id):
    monkeypatch.setattr(mandate.one_reply, "admission", lambda: admission)
    readiness = {"assignment_id": assignment_id, "assignment_ref": assignment_ref}
    connection = Mock()
    assert mandate.scope(connection, 20, readiness, lock=True) is None
    connection.execute.assert_not_called()


def test_other_specialist_version_does_not_require_mandate_or_test_target(monkeypatch):
    monkeypatch.setattr(mandate.one_reply, "admission", lambda: "shared_test")
    environment = Mock(side_effect=PermissionError)
    monkeypatch.setattr(mandate.one_reply, "require_environment", environment)
    connection = Mock()
    connection.execute.return_value.fetchone.return_value = {"code": catalog.PROGRAM_CODE, "version": "2.3"}
    readiness = {"assignment_id": 41, "assignment_ref": "specialist-pilot", "organization_id": 1}
    assert mandate.scope(connection, 20, readiness, lock=True) is None
    environment.assert_not_called()


def _reply():
    form = mandate.public(SCOPE, POSITION)
    return {"assignment_id": form["assignment_id"], "revision": form["revision"],
            "confirmed_cases": [item["id"] for item in form["cases"]]}


def test_eight_conditions_only_and_server_owned_passports():
    form = mandate.public(SCOPE, POSITION)
    assert set(form) == {"assignment_id", "position", "revision", "cases"}
    assert form["position"] == POSITION and len(form["cases"]) == 8
    assert all(set(item) == {"id", "condition"} and item["condition"] for item in form["cases"])
    entries = catalog.trusted_manifest()["cases"]
    assert [item["id"] for item in form["cases"]] == [e["case_id"] for e in entries]
    assert all(e["sha256"] not in json.dumps(form) for e in entries)
    reply = _reply()
    reply["confirmed_cases"].reverse()
    decision = mandate.confirmed(SCOPE, POSITION, reply)
    assert decision["function"] == POSITION
    assert decision["confirmed_cases"] == [e["sha256"] for e in entries] and not decision["facts"]
    saved = {**SCOPE, "profile_id": 33, "confirmed_mandate": decision}
    assert mandate.confirmed(saved, POSITION, reply) == decision
    with pytest.raises(ValueError, match=mandate.PROFILE_REQUIRED):
        mandate.confirmed(saved, POSITION, None)
    with pytest.raises(ValueError, match=mandate.STALE):
        mandate.confirmed({**saved, "confirmed_mandate": {**decision, "revision": "changed"}}, POSITION, reply)


@pytest.mark.parametrize("change", [{"owner_user_id": 21}, {"assignment_id": 42}, {"binding_id": 63},
                                    {"program_checksum": "c" * 64}])
def test_cannot_reuse_confirmation_for_different_source(change):
    with pytest.raises(ValueError, match=mandate.STALE):
        mandate.confirmed({**SCOPE, **change}, POSITION, _reply())


def test_stale_position_incomplete_duplicate_unknown_and_missing_mandate():
    reply = _reply()
    with pytest.raises(ValueError, match=mandate.STALE):
        mandate.confirmed(SCOPE, "Координатор обучения", reply)
    for value in (None, "", "mail@example.test"):
        form = mandate.public(SCOPE, value)
        assert form["position"] == ""
        with pytest.raises(ValueError, match=mandate.PROFILE_REQUIRED):
            mandate.confirmed(SCOPE, value, {**reply, "revision": form["revision"]})
    ids = reply["confirmed_cases"]
    for selected in (ids[:-1], [*ids[:-1], ids[0]], [*ids, ids[1]], [*ids[:-1], "CASE.SPEC.08"]):
        with pytest.raises(ValueError, match=mandate.PROFILE_REQUIRED):
            mandate.confirmed(SCOPE, POSITION, {**reply, "confirmed_cases": selected})
    with pytest.raises(ValidationError):
        AcquaintanceAnswersRequest(answers={}, confirm=True, one_reply_mandate={**reply, "position": POSITION})


def test_conditions_verify_bytes_manifest_and_original_m4_constraint(tmp_path, monkeypatch):
    original = json.loads(mandate.CONDITIONS.read_bytes())
    target = tmp_path / "conditions.json"
    monkeypatch.setattr(mandate, "CONDITIONS", target)
    target.write_bytes(b"{}")
    with pytest.raises(ValueError, match=mandate.STALE):
        mandate.public(SCOPE, POSITION)
    for field in ("manifest_sha256", "source_condition", "id"):
        changed = deepcopy(original)
        entry = changed if field == "manifest_sha256" else changed["cases"][0]
        entry[field] = "changed"
        target.write_text(json.dumps(changed), encoding="utf-8")
        monkeypatch.setattr(mandate, "CONDITIONS_SHA256", catalog.digest(target.read_bytes()))
        with pytest.raises(ValueError, match=mandate.STALE):
            mandate.public(SCOPE, POSITION)


def test_description_uses_only_original_decision_answer():
    user = {"decision_situations": mandate.confirmed(SCOPE, POSITION, _reply())}
    profile = {"content": {"user_context": user}}
    assert _profile_context(profile) == []
    answer = "Предлагаю изменение графика."
    user["acquaintance_answers"] = {"items": [
        {"key": "other", "raw_answer": "Другой ответ"},
        {"key": "decision_situations", "raw_answer": answer}]}
    expected = [{"ref": "user_context.decision_situations", "text": answer}]
    assert _profile_context(profile) == expected
    user["decision_situations"] = answer
    assert _profile_context(profile) == expected


def test_legacy_position_and_duties_are_separate():
    from Api.participant_profile import professional_position

    duties = "Рассказ об обязанностях и порядке согласования."
    assert professional_position({"job_description": POSITION, "raw_duties": duties}) == POSITION
    assert professional_position({"job_description": duties, "raw_duties": duties}) is None
    assert professional_position({"raw_position": POSITION, "job_description": duties, "raw_duties": duties}) == POSITION


def test_separated_mandate_does_not_read_legacy_answer():
    from Api.one_reply_profile import read_mandate

    legacy = mandate.confirmed(SCOPE, POSITION, _reply())
    user = {"decision_situations": legacy, "one_reply_mandate": {"schema_version": 2},
            "acquaintance_answers": {"items": [{"key": "decision_situations", "raw_answer": "Устаревший текст"}]}}
    assert read_mandate(user) == (None, None)
    assert _profile_context({"content": {"user_context": user}}) == []
