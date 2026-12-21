"""Withdrawal is exact, leaves historical receipts readable, and cannot issue work."""
from hashlib import sha256
from unittest.mock import Mock

import pytest

from Api import assessment_assignment_sources as sources, assessment_programs as programs
from Api import m5_catalog_integrity as catalogs, m5_one_reply_catalog, specialist_publication, telegram_channel
from Api.assessment import assignment, retirement
from Api.integration_assessment_configurations import list_published_configurations
from Api.m5_case_runtime import checksum
from scripts import release_specialist_test as release


LEGACY = {"code": "specialist_pilot", "version": "2.3"}
CURRENT = {"program_code": "specialist_pilot", "program_version": "2.3",
           "program_status": "published", "program_definition_id": 7, "assignment_ref": "specialist-pilot",
           "source_refs_json": {"assessment_execution": {
               "schema_version": 1, "catalog_checksum": "catalog",
               "route": [{"id": "test", "version": "1", "checksum": "case"}],
               "timing": {"time_budget_seconds": 10, "calendar_window_seconds": 20}}}}


def test_installation_rejected_before_connection(monkeypatch):
    monkeypatch.setattr(release, "_require_test_environment", lambda: "test")
    for call in (
        lambda: specialist_publication.import_passports(None),
        lambda: specialist_publication.publish(None, publisher=1, role_id=2, route=[], reason="test"),
        lambda: programs.publish_definition(None, program=LEGACY, role_ids=[1], publisher_user_id=1),
        release.preview,
    ):
        with pytest.raises(ValueError, match=retirement.ERROR):
            call()
    with pytest.raises(SystemExit) as missing_release:
        release.main(["--publish", "--publisher-user-id", "1"])
    assert missing_release.value.code == 2
    assert release.preview(one_reply=True)["program"] == "specialist_pilot@2.4"
    monkeypatch.delenv("AGENT4K_ISOLATED_STAND", raising=False)
    with pytest.raises(PermissionError, match="ONE_REPLY_SYNTHETIC_STAND_REQUIRED"):
        specialist_publication.import_passports(None, package_version=m5_one_reply_catalog.PACKAGE_VERSION)


def test_generic_catalog_publisher_blocks_fresh_legacy_install_and_preserves_receipt(monkeypatch):
    plan = {"package_id": "m5-specialist-passports", "package_version": "1.0.0", "publishable": True}
    monkeypatch.setattr(catalogs, "publication_plan", lambda *args, **kwargs: plan)
    request = dict(catalog_id="specialist-pilot", catalog_version="1.4.7", decision_basis="test", published_by=1)
    c = Mock()
    c.execute.return_value.fetchone.return_value = None

    def publish(**extra):
        return catalogs.publish_catalog(c, **request, case_version_ids=[3], package_db_id=2,
                                        idempotency_key="publish", usage_scope="assessment", **extra)

    for dry_run in (True, False):
        with pytest.raises(ValueError, match=retirement.ERROR):
            publish(dry_run=dry_run)
    c.execute.return_value.fetchone.return_value = {
        "id": 18, "manifest_json": {}, "request_hash": checksum({**plan, **request}), "manifest_checksum": "h",
    }
    assert publish() == {"dry_run": False, "idempotent": True, "catalog_db_id": 18, "manifest_checksum": "h"}


def test_no_choices_or_issuance_even_if_historical_connection_is_current(monkeypatch):
    # The resolved binding's code is the configuration code. Program identity is explicit.
    connection = {**CURRENT, "code": "specialist_pilot_v2_3"}
    assert assignment.supports_program(connection)
    assert not programs.assignable(connection)
    projection = programs.public_program(connection)
    assert projection["available_for_new_assignments"] is False
    assert "runtime_kind" not in projection and "assessment_execution" not in projection["source_refs_json"]
    assert "assessment_execution" in connection["source_refs_json"]
    monkeypatch.setattr(programs, "current_connection", lambda *args, **kwargs: connection)
    assert programs.assignment_options(None, organization_id=1) == {"roles": [], "configurations": []}
    for action in (programs.resolve, programs.validate_questionnaire_assignment):
        with pytest.raises(ValueError, match="PROGRAM_NOT_AVAILABLE_FOR_NEW_ASSIGNMENTS"):
            action(Mock(), organization_id=1, assignment_ref="specialist-pilot")
    with pytest.raises(ValueError, match="PROGRAM_NOT_AVAILABLE_FOR_NEW_ASSIGNMENTS"):
        assignment.record_assignment(None, {"assignment_ref": "specialist-pilot"}, connection)


@pytest.mark.parametrize(("alternate_version", "alternate_status"), [
    (m5_one_reply_catalog.PROGRAM_VERSION, "published"),
    (m5_one_reply_catalog.PROGRAM_VERSION, "retired"),
    (m5_one_reply_catalog.RELEASE_PROGRAM_VERSION, "published"),
], ids=["early-published", "early-retired", "final-published"])
def test_web_assignment_requires_exact_choice_when_a_written_edition_shares_the_ref(
    monkeypatch, alternate_version, alternate_status,
):
    educational = {**CURRENT, "program_definition_id": 8, "program_version": "synthetic-education",
                   "assessment_configuration_id": 203, "catalog_version_id": 7}
    monkeypatch.setattr(programs, "current_connection", lambda *_args, **_kwargs: educational)
    c = Mock()
    roles = [{"role_profile_version_id": 30, "role_status": "published", "role_code": "specialist_expert"}]
    configuration = {"code": "education", "status": "published", "catalog_version_id": 7,
                     "catalog_status": "published", "catalog_usage_scope": "assessment",
                     "catalog_organization_id": None}

    def execute(query, parameters):
        cursor = Mock()
        if "FROM assessment_program_definitions" in query:
            assert parameters[:2] == ("specialist-pilot", m5_one_reply_catalog.PROGRAM_CODE)
            found = alternate_version in parameters and f"'{alternate_status}'" in query
            cursor.fetchone.return_value = {"id": 9} if found else None
        elif "FROM assessment_program_allowed_roles" in query:
            cursor.fetchall.return_value = roles
        else:
            cursor.fetchone.return_value = configuration
        return cursor

    c.execute.side_effect = execute
    with pytest.raises(ValueError, match="PROGRAM_SOURCE_SELECTION_STALE"):
        programs.resolve(c, organization_id=1, assignment_ref="specialist-pilot",
                         require_unambiguous_program=True)
    c.reset_mock()
    with pytest.raises(ValueError, match="PROGRAM_SOURCE_SELECTION_STALE"):
        programs.resolve(c, organization_id=1, assignment_ref="specialist-pilot", program_definition_id=9,
                         require_unambiguous_program=True)
    c.execute.assert_not_called()
    resolved = programs.resolve(c, organization_id=1, assignment_ref="specialist-pilot", program_definition_id=8,
                                require_unambiguous_program=True)
    assert (resolved["program_definition_id"], resolved["assessment_configuration_id"],
            resolved["catalog_version_id"]) == (8, 203, 7)
    assert programs.resolve(c, organization_id=1, assignment_ref="specialist-pilot") == resolved


def test_catalog_and_telegram_keep_unrelated_programs_and_shared_configurations(monkeypatch):
    historical = {**LEGACY, "id": 7, "source_refs_json": CURRENT["source_refs_json"]}
    student = {**historical, "id": 8, "code": "student_pilot"}
    assert programs.assignable(student)
    c = Mock()
    c.execute.return_value.fetchall.return_value = [historical, student]
    monkeypatch.setattr(programs, "_base_role_capabilities", lambda *args, **kwargs: [])
    assert [row["id"] for row in programs.list_published(c)] == [8]
    monkeypatch.setattr(telegram_channel, "_compatible_programs", lambda *_: [historical, student])
    assert [row["id"] for row in telegram_channel.program_options(c, {})] == [8]
    config = {"code": "shared", "name": "Shared", "methodology_version_id": 1, "scenario_version_id": 2,
              "catalog_version_id": 3, "prompt_bundle_checksum": "hash", "methodology_code": "m",
              "methodology_version": 1, "is_default": False}
    c.execute.return_value.fetchall.return_value = [
        {**config, "id": i, "linked_programs": linked}
        for i, linked in enumerate(([historical], [student], [historical, student], None))
    ]
    assert [row["id"] for row in list_published_configurations(c)] == [1, 2, 3]


def test_connection_and_source_receipts_precede_new_admission(monkeypatch):
    from Api import retired_assessment_operations

    monkeypatch.setattr(retired_assessment_operations, "read", lambda *args, **kwargs: None)
    c = Mock()
    args = dict(organization_id=1, actor_user_id=5, operation_id="same")
    prior = {"request_fingerprint": sha256(b"1:7").hexdigest()}
    c.execute.return_value.fetchone.side_effect = [prior, CURRENT, None, {**LEGACY, "status": "published"}]
    assert programs.connect(c, program_definition_id=7, **args) == CURRENT
    with pytest.raises(ValueError, match="PROGRAM_NOT_AVAILABLE"):
        programs.connect(c, program_definition_id=7, **{**args, "operation_id": "new"})

    assigned = {"assignment_ref": "specialist-pilot", "recipient_user_id": 6}
    saved = {"assessment_configuration_id": 2, "role_profile_version_id": 3, "questionnaire_revision_id": 4}
    c.execute.return_value.fetchone.side_effect = [assigned, saved, assigned, None]
    binding = dict(assignment_id=8, configuration_id=2, role_version_id=3, questionnaire_revision_id=4,
                   program_binding=CURRENT, new_assignment=True)
    assert sources.bind(c, **args, **binding) == saved
    with pytest.raises(ValueError, match="PROGRAM_NOT_AVAILABLE_FOR_NEW_ASSIGNMENTS"):
        sources.bind(c, **{**args, "operation_id": "new"}, **binding)


@pytest.mark.parametrize("status", ["awaiting_profile", "planned", "active", "collection_closed"])
def test_open_dialogue_hidden_and_freeze_refused_closed_assignment_readable(monkeypatch, status):
    monkeypatch.setattr(assignment, "schema_available", lambda c: True)
    plan = None if status == "awaiting_profile" else {"program": LEGACY, "route": [], "timing": {}, "catalog": {}}
    c = Mock()
    c.execute.return_value.fetchone.return_value = {
        **LEGACY, "assignment_id": 1, "assessment_id": "id", "status": status, "position": 0,
        "elapsed_seconds": 0, "plan_json": plan, "plan_checksum": checksum(plan), "program_checksum": "h",
        "profile_id": 3,
    }
    args = dict(assignment_id=1, owner_user_id=2)
    result = assignment.read_assignment(c, **args)
    if status == "collection_closed":
        assert result["program"] == {**LEGACY, "checksum": "h"}
        assert result["status"] == status
    else:
        assert result is None
        with pytest.raises(ValueError, match=retirement.ERROR):
            assignment.freeze_confirmed(c, **args, profile_id=3)
    with pytest.raises(ValueError, match=retirement.ERROR):
        assignment.prepare_assignment(c, **args)
