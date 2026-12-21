from Api import telegram_channel as channel
import pytest


@pytest.mark.parametrize("field", ["email", "phone", "contacts", "agent4k_user_id"])
def test_project_context_rejects_contact_fields_before_database(field):
    value = {"schema_version": 1, "kind": "educational_project_assessment_context",
             "participant": {field: "synthetic-forbidden"}}
    with pytest.raises(ValueError, match="CONTACT_IDENTITY_FORBIDDEN"):
        channel.prepare(None, snapshot=value, snapshot_checksum=channel.checksum(value),
                        organization_id=17)


def test_existing_educational_assessment_does_not_read_new_admission_catalog(monkeypatch):
    snapshot = {"schema_version": 1, "kind": "educational_project_assessment_context",
                "assignment_ref": "old-project", "participant": {"external_subject_ref": "synthetic"},
                "role": {"agent4k_role_profile_version_id": 45, "agent4k_role_profile_checksum": "frozen-role"}}
    digest = channel.checksum(snapshot)
    persisted = {"id": 80, "assignment_ref": "old-project", "snapshot_checksum": digest,
                 "organization_id": 17, "recipient_user_id": 99, "archived_at": None,
                 "assessment_assignment_id": 72, "external_cycle_id": None}

    class Connection:
        def execute(self, query, _params):
            self.result = persisted if "FROM external_educational_contexts WHERE" in query else None
            return self

        def fetchone(self):
            return self.result

    def forbidden(*_args, **_kwargs):
        raise AssertionError("A persisted assignment must not use new admission")

    monkeypatch.setattr(channel.telegram_subjects, "load", lambda *_args: {"runtime_owner_id": 99})
    monkeypatch.setattr(channel, "load_published_role_profile", lambda *_args: {"checksum": "frozen-role"})
    monkeypatch.setattr(channel, "list_published_configurations", forbidden)
    monkeypatch.setattr(channel.assessment_programs, "resolve", forbidden)
    monkeypatch.setattr(channel, "_read_assignment_assessment", lambda _c, ident, owner: (ident, owner) == (72, 99))
    monkeypatch.setattr(channel.acquaintance, "preparation_scope",
                        lambda _c, **_kwargs: {"assignment_id": 72})
    value = channel.prepare(Connection(), snapshot=snapshot, snapshot_checksum=digest, organization_id=17)
    assert value["assignment_id"] == 72 and value["status"] == "preparing"
    assert value["preparation_request"] == {"assignment_id": 72}

    monkeypatch.setattr(channel, "_read_assignment_assessment", lambda *_args: None)
    with pytest.raises(ValueError, match="ASSIGNMENT_EXECUTION_UNAVAILABLE"):
        channel.prepare(Connection(), snapshot=snapshot, snapshot_checksum=digest, organization_id=17)


def test_existing_educational_program_connection_receipt_still_replays(monkeypatch):
    class Connection:
        def execute(self, _query, params):
            self.previous = params == (17, "confirmed")
            return self

        def fetchone(self):
            return {"present": True} if self.previous else None

    monkeypatch.setattr(channel, "_active_context", lambda *_args: {"organization_id": 17})
    monkeypatch.setattr(channel, "_compatible_programs", lambda *_args: [])
    monkeypatch.setattr(channel, "service_actor", lambda *_args: 21)
    monkeypatch.setattr(channel.assessment_programs, "connect",
                        lambda _c, **_kwargs: {"program_code": "student_pilot", "program_version": "1.0"})
    assert channel.connect_program(Connection(), assignment_ref="old-project",
                                   program_definition_id=72, operation_id="confirmed")["status"] == "connected"
    with pytest.raises(ValueError, match="EDUCATIONAL_CONTEXT_PROGRAM_NOT_COMPATIBLE"):
        channel.connect_program(Connection(), assignment_ref="old-project", program_definition_id=72, operation_id="new")


def test_changed_project_preview_cannot_be_confirmed(monkeypatch):
    monkeypatch.setattr(channel, "context", lambda *args, **kwargs: {
        "archived_at": None, "organization_id": 17, "runtime_assignment_ref": "canonical", "snapshot_checksum": "a" * 64})
    old = {"C02a": {"participant_text": "Synthetic reviewed purpose"}}
    changed = {"C02a": {"participant_text": "Synthetic changed purpose"}}

    class Connection:
        def execute(self, sql, params):
            assert params == (21, 17, "canonical", "project-snapshot:" + "a" * 64)
            return self

        def fetchone(self):
            return {"answers_json": changed}

    def forbidden(*args, **kwargs):
        raise AssertionError("Changed preview must never be published")

    monkeypatch.setattr(channel.questionnaire_sources, "confirm", forbidden)
    monkeypatch.setattr(channel, "service_actor", forbidden)
    with pytest.raises(ValueError, match="PROJECT_CONTEXT_PREVIEW_MISMATCH"):
        channel.confirm_project_context(Connection(), assignment_ref="external", revision_id=21,
                                        preview_checksum=channel.checksum(old))


def test_project_preview_uses_frozen_project_and_explicit_owner_terms(monkeypatch):
    project = {
        "code": "SYNTH-1",
        "name": "Synthetic project",
        "business_problem": "Synthetic task",
        "expected_result": "Synthetic outcome",
        "description": "Synthetic description",
        "stages": [],
    }
    snapshot = {
        "project": project,
        "course": {"name": "Synthetic course", "cohort": "pytest"},
    }
    row = {
        "archived_at": None,
        "organization_id": 17,
        "runtime_assignment_ref": "canonical",
        "snapshot_json": snapshot,
        "snapshot_checksum": "a" * 64,
    }
    monkeypatch.setattr(channel, "context", lambda *args, **kwargs: row)
    monkeypatch.setattr(channel, "service_actor", lambda *args: 42)
    calls = []

    def save(c, **kwargs):
        calls.append(kwargs)
        return {"id": 21, "answers_json": kwargs["answers"]}

    monkeypatch.setattr(channel.questionnaire_sources, "save_preview", save)
    monkeypatch.setattr(
        channel.questionnaire_sources, "public_revision", lambda row: {"id": row["id"]}
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("Preview must never publish/confirm context")

    monkeypatch.setattr(channel.questionnaire_sources, "confirm", forbidden)
    terms = {
        "context_type": "Synthetic project",
        "purpose": "Owner purpose",
        "results_usage": "Owner usage",
        "case_reality_level": "Owner reality",
        "name_usage_rules": "Owner rule",
    }
    value = channel.preview_project_context(
        None, assignment_ref="external", terms=terms
    )
    assert value["project_snapshot_checksum"] == "a" * 64
    assert calls[0]["assignment_ref"] == "canonical"
    assert calls[0]["channel"] == "external_form"
    answers = calls[0]["answers"]
    assert answers["C01"]["name"] == project["name"]
    assert answers["C01"]["industry"] == snapshot["course"]["name"]
    import json

    activity = json.loads(answers["C01"]["activity_description"])
    assert activity["business_problem"] == project["business_problem"]
    assert activity["expected_result"] == project["expected_result"]
    assert answers["C02a"]["participant_text"] == terms["purpose"]
    assert answers["C03"]["participant_text"] == terms["results_usage"]
    assert answers["C17"]["organization_name_usage_rules"] == terms["name_usage_rules"]
    assert snapshot == {
        "project": project,
        "course": {"name": "Synthetic course", "cohort": "pytest"},
    }
