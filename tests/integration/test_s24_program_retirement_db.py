"""Rehearse addressed retirement with PostgreSQL immutability and row locks."""
from copy import deepcopy
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest

from Api import assessment_program_retirement as service, assessment_programs as programs
from Api import m5_one_reply_catalog as bank
from Api import org_access
from Api.assessment import one_reply
from Api.assessment.assignment import _verified_program
from tests.integration.test_arch30_program_definition_db import _SOURCE_REFS, program_db


pytestmark = pytest.mark.integration


@pytest.fixture
def inventory_db(program_db, monkeypatch):
    c, unrelated = program_db
    c.execute("UPDATE assessment_program_definitions SET status='retired' WHERE id=%s", (unrelated,))
    c.execute("ALTER TABLE users ADD COLUMN email TEXT")
    c.execute("UPDATE users SET email='synthetic-' || id || '@example.test'")
    c.execute("""ALTER TABLE m5_catalogs ADD COLUMN catalog_id TEXT DEFAULT 'synthetic-catalog',
        ADD COLUMN catalog_version TEXT, ADD COLUMN manifest_checksum TEXT DEFAULT 'fixture-catalog'""")
    c.execute("UPDATE m5_catalogs SET catalog_version=%s", (bank.RELEASE_CATALOG_VERSION,))
    c.execute("""CREATE TABLE user_platform_roles
        (user_id BIGINT,platform_role_id BIGINT,revoked_at TIMESTAMPTZ,organization_id BIGINT);
        CREATE TABLE platform_role_permissions (platform_role_id BIGINT,permission_id BIGINT);
        CREATE TABLE platform_permissions (id BIGINT,code TEXT);
        CREATE TABLE configured_access_suppressions (email TEXT,access_kind TEXT,organization_code TEXT);
        INSERT INTO user_platform_roles VALUES(1,1,NULL,NULL);
        INSERT INTO platform_role_permissions VALUES(1,1);
        INSERT INTO platform_permissions VALUES(1,'configuration.publish');
        CREATE TABLE assessments (assessment_id UUID PRIMARY KEY,assignment_id BIGINT,program_definition_id BIGINT
            REFERENCES assessment_program_definitions(id),program_checksum TEXT,plan_json JSONB,plan_checksum TEXT,
            status TEXT,catalog_version_id BIGINT);
        CREATE TABLE organization_assessment_assignments (id BIGINT PRIMARY KEY,status TEXT,revoked_at TIMESTAMPTZ);
        CREATE TABLE assessment_work (id UUID,assessment_id UUID,state TEXT,attempt INTEGER);
        CREATE TABLE m8_results (id UUID,assessment_id UUID);
        CREATE TABLE m8_result_revisions (id UUID,results_id UUID,payload_checksum TEXT);
        CREATE TABLE m8_reports (id UUID,result_revision_id UUID,c67_checksum TEXT);
        CREATE TABLE organization_invitations
            (organization_id BIGINT,used_at TIMESTAMPTZ,revoked_at TIMESTAMPTZ,expires_at TIMESTAMPTZ);
        CREATE TABLE organization_assessment_assignment_operation_results (request_json JSONB);
        CREATE TABLE assessment_definition_audit_log
            (entity_type TEXT,entity_id BIGINT,action TEXT,actor_user_id BIGINT,before_json JSONB,after_json JSONB,comment TEXT);
        INSERT INTO assessment_role_profiles VALUES (41,'student');
        INSERT INTO assessment_role_profile_versions VALUES (51,41,'1','published','1.1','{}',NOW())""")
    monkeypatch.setattr(org_access.settings, "superadmin_emails_raw", "synthetic-1@example.test")
    monkeypatch.setattr(one_reply, "validate", lambda *_args: None)

    def add(code, version, ref, role_id, action, refs):
        name = f"synthetic release {code}@{version}"
        checksum = programs.definition_checksum(code=code, version=version, name=name, assignment_ref=ref,
            mode="dialogue", configuration_id=30, catalog_version_id=20, role_version_ids=[role_id],
            source_refs=refs)
        ident = c.execute("""INSERT INTO assessment_program_definitions
            (code,version,name,assignment_ref,mode,status,assessment_configuration_id,catalog_version_id,
             source_refs_json,definition_checksum,published_by_user_id)
            VALUES(%s,%s,%s,%s,'dialogue','draft',30,20,%s,%s,1) RETURNING id""",
            (code, version, name, ref, Jsonb(refs), checksum)).fetchone()["id"]
        c.execute("INSERT INTO assessment_program_allowed_roles VALUES(%s,%s,0)", (ident, role_id))
        c.execute("UPDATE assessment_program_definitions SET status='published' WHERE id=%s", (ident,))
        return {"id": ident, "code": code, "version": version, "definition_checksum": checksum,
                "action": action, "basis": "Каталог синтетического стенда"}

    final = deepcopy(_SOURCE_REFS)
    final["assessment_execution"]["package"] = {"version": bank.RELEASE_PACKAGE_VERSION}
    final["assessment_execution"]["admission"] = "shared_test"
    kept = add("specialist_pilot", bank.RELEASE_PROGRAM_VERSION, "specialist-pilot", 50, "keep_specialist", final)
    student = add("student_pilot", "3.4", "student-pilot", 51, "keep_student", _SOURCE_REFS)
    old = add("specialist_pilot", "2.2", "specialist-pilot", 50, "retire_pre_24_specialist", _SOURCE_REFS)
    prior_student = add("student_pilot", "3.3", "student-pilot", 51, "retire_older_student", _SOURCE_REFS)
    programs.connect(c, organization_id=10, program_definition_id=old["id"], actor_user_id=1,
                     operation_id="synthetic-existing-link")
    c.execute("INSERT INTO organization_assessment_assignments VALUES(81,'active',NULL)")
    assessment_id = uuid4()
    c.execute("""INSERT INTO assessments VALUES(%s,81,%s,%s,%s,'synthetic-plan','planned',20)""",
        (assessment_id, old["id"], old["definition_checksum"],
         Jsonb({"program": {"checksum": old["definition_checksum"]}})))
    c.commit()
    return c, [kept, student, old, prior_student], assessment_id


def test_preview_apply_and_replay_preserve_history(inventory_db):
    c, scope, assessment_id = inventory_db
    kept, student, old, prior_student = scope
    reviewed = service.preview(c, scope=scope)
    assert reviewed["blockers"] == []
    assert next(row for row in reviewed["programs"] if row["id"] == old["id"])["current_orgs_requiring_review"] == 1
    c.commit()
    result = service.apply(c, reviewed=reviewed, actor_user_id=1)
    assert result["changed"] == [old["id"], prior_student["id"]]
    c.commit()
    assert {row["id"] for row in programs.list_assignable(c)} == {kept["id"], student["id"]}
    historical = c.execute("SELECT * FROM assessments WHERE assessment_id=%s", (assessment_id,)).fetchone()
    assert historical["plan_checksum"] == "synthetic-plan"
    verified = _verified_program(c, historical, {"assessment_configuration_id": 30, "role_profile_version_id": 50})
    assert verified["status"] == "retired"
    assert verified["definition_checksum"] == old["definition_checksum"]
    connection = programs.current_connection(c, organization_id=10)
    assert connection["program_definition_id"] == old["id"]
    assert programs.public_program(connection)["available_for_new_assignments"] is False
    with pytest.raises(ValueError, match="PROGRAM_NOT_AVAILABLE_FOR_NEW_ASSIGNMENTS"):
        programs.resolve(c, organization_id=10, assignment_ref="specialist-pilot", program_definition_id=old["id"])
    with pytest.raises(ValueError, match="PROGRAM_NOT_AVAILABLE"):
        programs.connect(c, organization_id=10, program_definition_id=old["id"], actor_user_id=1,
                         operation_id="synthetic-new-link")
    assert programs.connect(c, organization_id=10, program_definition_id=old["id"], actor_user_id=1,
                            operation_id="synthetic-existing-link")["connection_id"] == connection["connection_id"]
    c.commit()
    assert service.apply(c, reviewed=reviewed, actor_user_id=1)["changed"] == []
    assert c.execute("SELECT count(*) AS total FROM assessment_definition_audit_log").fetchone()["total"] == 2
    c.commit()


def test_no_apply_with_stale_dependencies_or_without_permission(inventory_db):
    c, scope, assessment_id = inventory_db
    reviewed = service.preview(c, scope=scope)
    c.commit()
    with pytest.raises(PermissionError, match="configuration.publish"):
        service.apply(c, reviewed=reviewed, actor_user_id=2)
    c.rollback()
    c.execute("INSERT INTO assessment_work VALUES(%s,%s,'queued',0)", (uuid4(), assessment_id))
    c.commit()
    with pytest.raises(ValueError, match="PROGRAM_RETIREMENT_PLAN_STALE"):
        service.apply(c, reviewed=reviewed, actor_user_id=1)
    c.rollback()
    assert c.execute("SELECT count(*) AS total FROM assessment_definition_audit_log").fetchone()["total"] == 0


def test_apply_waits_for_new_assignment_and_rolls_back_middle_failure(inventory_db):
    c, scope, _ = inventory_db
    reviewed = service.preview(c, scope=scope)
    schema = c.execute("SELECT current_schema() AS name").fetchone()["name"]
    c.commit()
    with psycopg.connect(c.info.dsn, row_factory=dict_row) as other:
        other.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
        programs.resolve(other, organization_id=10, assignment_ref="specialist-pilot")
        c.execute("SET LOCAL lock_timeout TO '50ms'")
        with pytest.raises(psycopg.errors.LockNotAvailable):
            service.apply(c, reviewed=reviewed, actor_user_id=1)
        c.rollback()
    c.execute("ALTER TABLE assessment_definition_audit_log ADD CHECK (comment<>'retire_older_student')")
    c.commit()
    with pytest.raises(psycopg.errors.CheckViolation):
        service.apply(c, reviewed=reviewed, actor_user_id=1)
    c.rollback()
    assert service.preview(c, scope=scope) == reviewed
    assert c.execute("SELECT count(*) AS total FROM assessment_definition_audit_log").fetchone()["total"] == 0
