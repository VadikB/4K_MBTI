"""Synthetic PostgreSQL coverage for the AC8 portion of the migration."""

from hashlib import sha256
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from Api.assessment import legacy_cleanup, legacy_cleanup_ac8
from tests.assessment_assignment_fixtures import payload, release_db  # noqa: F401
from tests.integration.test_assessment_program_assignment_http_db import (
    assignment_context,  # noqa: F401
    confirm_questionnaire,
    connect_program,
    sign_in,
)


pytestmark = pytest.mark.integration


@pytest.fixture
def scenario(release_db, assignment_context, request):
    context = assignment_context
    same_org = getattr(request, "param", False)
    participant, current_participant = context.participants
    with TestClient(context.app) as admin, TestClient(context.app) as root:
        sign_in(admin, context.administrator)
        sign_in(root, context.publisher)
        active_connection = connect_program(root, context, context.program["id"], "ac8-supported")
        questionnaire = confirm_questionnaire(admin, context)
        current_request = {
            "user_ids": [current_participant], "assignment_ref": context.program["assignment_ref"],
            "program_definition_id": context.program["id"], "operation_id": "ac8-preserved-receipt",
        }
        issued = None
        if not same_org:
            [issued] = payload(admin.post(context.assign_path, json=current_request))["items"]
            assert issued["status"] == "assigned"
    with release_db() as connection:
        # The target bootstrap can already be free of Cycle. Recreate only the
        # old relation needed to exercise the exact source/FK in this fixture.
        connection.execute("""
            CREATE TABLE IF NOT EXISTS m5_cycles (
                id BIGSERIAL PRIMARY KEY, cycle_id UUID UNIQUE, owner_user_id BIGINT NOT NULL,
                organization_id BIGINT, assignment_id BIGINT, personalized_profile_id BIGINT NOT NULL,
                profile_ref_json JSONB NOT NULL, selected_role_ref_json JSONB NOT NULL,
                target_set_json JSONB NOT NULL, target_set_checksum TEXT NOT NULL, time_budget_seconds INTEGER NOT NULL,
                calendar_window_seconds INTEGER NOT NULL, parameter_sources_json JSONB NOT NULL,
                usage_scope TEXT NOT NULL, status TEXT NOT NULL, created_by BIGINT NOT NULL,
                CONSTRAINT m5_cycles_assignment_id_fk FOREIGN KEY(assignment_id)
                    REFERENCES organization_assessment_assignments(id) ON DELETE RESTRICT)
            """)
        assignment = connection.execute("""
            INSERT INTO organization_assessment_assignments
                (organization_id, recipient_user_id, assignment_ref, created_by_user_id, questionnaire_revision_id,
                 status, operation_id, request_fingerprint)
            VALUES (%s,%s,%s,%s,%s,'active','ac8-legacy-web','synthetic') RETURNING id
            """, (context.organization, participant, context.program["assignment_ref"], context.publisher,
                  questionnaire)).fetchone()["id"]
        binding = connection.execute("""
            INSERT INTO organization_assessment_source_bindings
                (assignment_id, questionnaire_revision_id, assessment_configuration_id, role_profile_version_id,
                 assigned_by_user_id, operation_id)
            VALUES (%s,%s,%s,%s,%s,'ac8-legacy-web') RETURNING id
            """, (assignment, questionnaire, context.legacy_configuration_id, context.legacy_role_id,
                  context.publisher)).fetchone()["id"]
        profile = connection.execute("""
            SELECT id, checksum FROM assessment_personalized_profiles
            WHERE user_id=%s AND organization_id=%s AND assessment_configuration_id=%s
            """, (participant, context.organization, context.legacy_configuration_id)).fetchone()
        profile_ref = {"id": f'assessment_personalized_profiles:{profile["id"]}', "version": "1",
                       "checksum": profile["checksum"]}
        connection.execute("""
            INSERT INTO m5_cycles(cycle_id,owner_user_id,organization_id,assignment_id,personalized_profile_id,
                profile_ref_json,selected_role_ref_json,target_set_json,target_set_checksum,time_budget_seconds,
                calendar_window_seconds,parameter_sources_json,usage_scope,status,created_by)
            VALUES(%s,%s,%s,%s,%s,%s,'{}','[]','synthetic',7200,259200,'{}','assessment','calculated',%s)
            """, (uuid4(), participant, context.organization, assignment, profile["id"], Jsonb(profile_ref),
                  context.publisher))
        old_program = connection.execute("""
            SELECT id FROM assessment_program_definitions
            WHERE assessment_configuration_id=%s AND NOT (source_refs_json ? 'assessment_execution')
            """, (context.legacy_configuration_id,)).fetchone()["id"]
        other = connection.execute("""
            INSERT INTO organizations(code,name) VALUES('ac8-second','Синтетическая соседняя организация') RETURNING id
            """).fetchone()["id"]
        legacy_organization = context.organization if same_org else other
        if same_org:
            # The supported connection was needed to publish the synthetic
            # questionnaire. The historical source fixture starts without it.
            connection.execute("DELETE FROM organization_assessment_program_connections WHERE id=%s",
                               (active_connection["connection_id"],))
        historical_connection = connection.execute("""
            INSERT INTO organization_assessment_program_connections
                (organization_id,program_definition_id,connected_by_user_id,operation_id,request_fingerprint)
            VALUES(%s,%s,%s,'ac8-obsolete-link',%s) RETURNING id
            """, (legacy_organization, old_program, context.publisher,
                  sha256(f"{legacy_organization}:{old_program}".encode()).hexdigest())
        ).fetchone()["id"]
    return {
        "assignment": assignment, "binding": binding, "historical_connection": historical_connection,
        "other": other, "old_program": old_program, "active_connection": active_connection["connection_id"],
        "current_assignment": issued["assignment_id"] if issued else None, "current_request": current_request,
        "organization": context.organization, "profile": profile["id"],
    }


def _migrate(connection, scenario):
    cleanup = legacy_cleanup_ac8.plan(connection)
    assert tuple(item.id for item in cleanup.assignments) == (scenario["assignment"],)
    assert tuple(item.id for item in cleanup.connections) == (scenario["historical_connection"],)
    _retire_cycle(connection, scenario)
    return legacy_cleanup_ac8.apply(connection, cleanup)


def _retire_cycle(connection, scenario):
    connection.execute("DELETE FROM m5_cycles WHERE assignment_id=%s", (scenario["assignment"],))
    connection.execute("ALTER TABLE m5_cycles DROP CONSTRAINT m5_cycles_assignment_id_fk RESTRICT")


def _current_state(connection, scenario):
    return connection.execute("""
        SELECT to_jsonb(a) AS assessment, to_jsonb(q) AS assignment, to_jsonb(c) AS connection
        FROM assessments a JOIN organization_assessment_assignments q ON q.id=a.assignment_id
        JOIN organization_assessment_program_connections c ON c.organization_id=q.organization_id AND c.is_current
        WHERE a.assignment_id=%s AND c.id=%s
        """, (scenario["current_assignment"], scenario["active_connection"])).fetchone()


def test_removes_only_proven_ac8_rows_and_releases_both_keys(release_db, assignment_context, scenario):
    context = assignment_context
    old_user = context.participants[0]
    with release_db() as connection:
        before = _current_state(connection, scenario)
        assert before is not None
        assert _migrate(connection, scenario) == {"assignments": 1, "connections": 1, "bindings": 1}
        assert _current_state(connection, scenario) == before
        assert connection.execute("SELECT 1 FROM organization_assessment_assignments WHERE id=%(assignment)s",
                                  scenario).fetchone() is None
        assert connection.execute("SELECT 1 FROM organization_assessment_source_bindings WHERE id=%(binding)s",
                                  scenario).fetchone() is None
        assert connection.execute("""
            SELECT 1 FROM organization_assessment_program_connections WHERE id=%(historical_connection)s
            """, scenario).fetchone() is None
        assert connection.execute("SELECT 1 FROM assessment_program_definitions WHERE id=%(old_program)s",
                                  scenario).fetchone() is not None
        none_orphaned = connection.execute("""
            SELECT NOT EXISTS (SELECT 1 FROM organization_assessment_source_bindings b
                LEFT JOIN organization_assessment_assignments a ON a.id=b.assignment_id WHERE a.id IS NULL) AS valid
            """).fetchone()["valid"]
        assert none_orphaned
    with TestClient(context.app) as admin, TestClient(context.app) as root:
        sign_in(admin, context.administrator)
        sign_in(root, context.publisher)
        [restored] = payload(admin.post(context.assign_path, json=scenario["current_request"]))["items"]
        assert restored["assignment_id"] == scenario["current_assignment"]
        [issued] = payload(admin.post(context.assign_path, json={
            **scenario["current_request"], "user_ids": [old_user], "operation_id": "ac8-after-migration",
        }))["items"]
        assert issued["status"] == "assigned" and issued["assignment_id"] != scenario["assignment"]
        response = payload(root.put(f'/users/admin/organizations/{scenario["other"]}/assessment-program', json={
            "program_definition_id": context.program["id"], "operation_id": "ac8-new-connection",
        }))["connection"]
        assert response["connection_id"] != scenario["historical_connection"]


@pytest.mark.parametrize("scenario", [True], indirect=True, ids=["same-organization"])
def test_ac8_keeps_the_proven_old_profile_and_releases_both_keys_in_one_organization(
        release_db, assignment_context, scenario):
    context = assignment_context
    with release_db() as connection:
        profile = connection.execute("SELECT to_jsonb(p) AS saved FROM assessment_personalized_profiles p WHERE id=%(profile)s",
                                     scenario).fetchone()["saved"]
        with connection.transaction(force_rollback=True):
            connection.execute("""
                INSERT INTO assessment_personalized_profiles
                    (user_id,organization_id,assessment_configuration_id,organization_context_version_id,
                     role_profile_version_id,user_context_version_id,status,content_json,provenance_json,checksum)
                SELECT user_id,organization_id,assessment_configuration_id,organization_context_version_id,
                       role_profile_version_id,user_context_version_id,status,content_json,provenance_json,'ac8-unproven-profile'
                FROM assessment_personalized_profiles WHERE id=%(profile)s
                """, scenario)
            with pytest.raises(legacy_cleanup_ac8.CleanupBlocked, match="AC8_CONNECTION_HAS_PROTECTED_DEPENDENCY"):
                legacy_cleanup_ac8.plan(connection)
        with connection.transaction(force_rollback=True):
            connection.execute("""
                INSERT INTO preparation_observations(source,operation_id,attempt_token,kind,stage,status,scope_json)
                VALUES('assessment_incident','ac8-profile-reference','synthetic','assessment_case','running','pending',%s)
                """, (Jsonb({"profile_ref": {"id": f'assessment_personalized_profiles:{scenario["profile"]}'}}),))
            with pytest.raises(legacy_cleanup_ac8.CleanupBlocked, match="AC8_CONNECTION_HAS_PROTECTED_DEPENDENCY"):
                legacy_cleanup_ac8.plan(connection)
        assert _migrate(connection, scenario) == {"assignments": 1, "connections": 1, "bindings": 1}
        assert connection.execute("SELECT to_jsonb(p) AS saved FROM assessment_personalized_profiles p WHERE id=%(profile)s",
                                  scenario).fetchone()["saved"] == profile
        assert connection.execute("SELECT 1 FROM organization_assessment_program_connections WHERE id=%(historical_connection)s",
                                  scenario).fetchone() is None
    with TestClient(context.app) as admin, TestClient(context.app) as root:
        sign_in(admin, context.administrator)
        sign_in(root, context.publisher)
        connect_program(root, context, context.program["id"], "ac8-supported-after-cleanup")
        [issued] = payload(admin.post(context.assign_path, json={
            **scenario["current_request"], "user_ids": [context.participants[0]], "operation_id": "ac8-reissued-same-org",
        }))["items"]
        assert issued["status"] == "assigned" and issued["assignment_id"] != scenario["assignment"]


def test_ac8_stops_on_unknown_ownership_and_rolls_back_both_removals(release_db, scenario):
    with release_db() as connection:
        before = _current_state(connection, scenario)
        with connection.transaction(force_rollback=True):
            connection.execute("DELETE FROM m5_cycles WHERE assignment_id=%s", (scenario["assignment"],))
            with pytest.raises(legacy_cleanup_ac8.CleanupBlocked, match="AC8_UNPROVEN_ASSIGNMENT"):
                legacy_cleanup_ac8.plan(connection)
        with pytest.raises(psycopg.errors.DivisionByZero), connection.transaction():
            _migrate(connection, scenario)
            connection.execute("SELECT 1 / 0")
        assert _current_state(connection, scenario) == before
        for table, key in (
            ("organization_assessment_assignments", "assignment"),
            ("organization_assessment_source_bindings", "binding"),
            ("organization_assessment_program_connections", "historical_connection"),
        ):
            # Table names come from this fixed test matrix.
            assert connection.execute(f"SELECT 1 FROM {table} WHERE id=%s", (scenario[key],)).fetchone() is not None
        assert connection.execute("SELECT 1 FROM m5_cycles WHERE assignment_id=%s", (scenario["assignment"],)).fetchone()
        assert connection.execute("""
            SELECT tgenabled FROM pg_trigger WHERE tgrelid='organization_assessment_source_bindings'::regclass
              AND tgname='assignment_source_binding_immutable'
            """).fetchone()["tgenabled"] == "O"


def test_ac8_preserves_a_current_dependency_on_an_old_assignment_key(release_db, scenario):
    with release_db() as connection:
        preserved = _current_state(connection, scenario)
        observation = connection.execute("""
            INSERT INTO preparation_observations
                (source, operation_id, attempt_token, kind, stage, scope_json)
            VALUES('assessment_incident','ac8-protected','synthetic','assessment_case','running',%s)
            RETURNING id
            """, (Jsonb({"assignment_id": scenario["assignment"],
                       "organization_id": scenario["organization"]}),)).fetchone()["id"]
        with pytest.raises(legacy_cleanup_ac8.CleanupBlocked, match="AC8_ASSIGNMENT_HAS_PROTECTED_DEPENDENCY"), \
                connection.transaction():
            legacy_cleanup_ac8.plan(connection)
        assert _current_state(connection, scenario) == preserved
        assert connection.execute("SELECT 1 FROM preparation_observations WHERE id=%s", (observation,)).fetchone()
        assert connection.execute("SELECT 1 FROM organization_assessment_assignments WHERE id=%(assignment)s",
                                  scenario).fetchone()
        assert connection.execute("""
            SELECT 1 FROM organization_assessment_program_connections WHERE id=%(historical_connection)s
            """, scenario).fetchone()


def test_ac8_requires_explicit_removal_of_the_proven_review_before_assignment(release_db, scenario):
    with release_db() as connection:
        connection.execute("""
            INSERT INTO internal_cycle_review_runs(run_no,assignment_id,owner_user_id,cycle_id)
            SELECT 'ac8-legacy-review',assignment_id,owner_user_id,cycle_id FROM m5_cycles WHERE assignment_id=%s
            """, (scenario["assignment"],))
        cleanup = legacy_cleanup_ac8.plan(connection, retired_review_runs=["ac8-legacy-review"])
        _retire_cycle(connection, scenario)
        with pytest.raises(legacy_cleanup_ac8.CleanupBlocked, match="AC8_LEGACY_REVIEW_OR_OBSERVATION_STILL_PRESENT"):
            legacy_cleanup_ac8.apply(connection, cleanup)
        assert connection.execute("""
            DELETE FROM internal_cycle_review_runs WHERE run_no='ac8-legacy-review' RETURNING run_no
            """).fetchone()["run_no"] == "ac8-legacy-review"
        assert legacy_cleanup_ac8.apply(connection, cleanup) == {"assignments": 1, "connections": 1, "bindings": 1}


def test_legacy_observation_with_current_assignment_scope_blocks_cleanup(release_db, scenario):
    with release_db() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS m5_assessment_situations (
                id BIGSERIAL PRIMARY KEY, assessment_situation_id UUID NOT NULL UNIQUE,
                cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id))
            """)
        source = connection.execute("""
            SELECT cycle_id, owner_user_id FROM m5_cycles WHERE assignment_id=%(assignment)s
            """, scenario).fetchone()
        scope = {"organization_id": scenario["organization"], "assignment_id": scenario["assignment"],
                 "user_id": source["owner_user_id"]}
        observation = connection.execute("""
            INSERT INTO preparation_observations(source,operation_id,attempt_token,kind,stage,status,scope_json)
            VALUES('report',%s,'synthetic','report','unknown','completed',%s) RETURNING id
            """, (str(source["cycle_id"]), Jsonb(scope))).fetchone()["id"]
        tables = legacy_cleanup._tables(connection)
        assert legacy_cleanup._observation_ids(connection, tables) == [observation]
        for conflict in ({"assignment_id": scenario["current_assignment"]}, {"organization_id": scenario["other"]}):
            connection.execute("UPDATE preparation_observations SET scope_json=%s WHERE id=%s",
                               (Jsonb({**scope, **conflict}), observation))
            with pytest.raises(ValueError, match="LEGACY04_OBSERVATION_SOURCE_UNKNOWN"):
                legacy_cleanup._observation_ids(connection, tables)
