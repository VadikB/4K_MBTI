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
    c.execute("""INSERT INTO m5_catalogs
        (id,status,usage_scope,catalog_id,catalog_version,manifest_checksum)
        VALUES(7,'published','assessment','edu-catalog','1.0','fixture-edu-catalog')""")
    c.execute("""INSERT INTO assessment_configurations
        (id,code,status,catalog_version_id,methodology_version_id,scenario_version_id,prompt_bundle_checksum,name)
        VALUES(203,'edu-config','published',7,1,1,'fixture-edu-prompts','Учебная конфигурация')""")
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
    monkeypatch.setattr(one_reply, "require_environment", lambda _connection: "shared_test")
    monkeypatch.setattr(one_reply, "validate", lambda *_args: None)

    def add(ident, code, version, ref, role_id, action, refs, *, config_id=30, catalog_id=20):
        name = f"synthetic release {code}@{version}"
        checksum = programs.definition_checksum(code=code, version=version, name=name, assignment_ref=ref,
            mode="dialogue", configuration_id=config_id, catalog_version_id=catalog_id, role_version_ids=[role_id],
            source_refs=refs)
        c.execute("""INSERT INTO assessment_program_definitions
            (id,code,version,name,assignment_ref,mode,status,assessment_configuration_id,catalog_version_id,
             source_refs_json,definition_checksum,published_by_user_id)
            VALUES(%s,%s,%s,%s,%s,'dialogue','draft',%s,%s,%s,%s,1)""",
            (ident, code, version, name, ref, config_id, catalog_id, Jsonb(refs), checksum))
        c.execute("INSERT INTO assessment_program_allowed_roles VALUES(%s,%s,0)", (ident, role_id))
        c.execute("UPDATE assessment_program_definitions SET status='published' WHERE id=%s", (ident,))
        return {"id": ident, "code": code, "version": version, "definition_checksum": checksum,
                "action": action, "basis": "Каталог синтетического стенда"}

    final = deepcopy(_SOURCE_REFS)
    final["assessment_execution"]["package"] = {"version": bank.RELEASE_PACKAGE_VERSION}
    final["assessment_execution"]["admission"] = "shared_test"
    edu_refs = deepcopy(_SOURCE_REFS)
    edu_refs["assessment_execution"]["catalog_checksum"] = "fixture-edu-catalog"
    kept = add(2, "specialist_pilot", bank.RELEASE_PROGRAM_VERSION, "specialist-pilot", 50, "keep_specialist", final)
    student = add(4, "student_pilot", "1.0", "student-pilot", 51, "keep_student", _SOURCE_REFS)
    old = add(5, "specialist_pilot", "2.2", "specialist-pilot", 50, "retire_pre_24_specialist", _SOURCE_REFS)
    prior_student = add(6, "student_pilot", "0.9", "student-pilot", 51, "retire_older_student", _SOURCE_REFS)
    ordinary = add(7, "specialist_pilot", "2.3", "specialist-pilot", 50, "retire_pre_24_specialist", edu_refs,
                   config_id=203, catalog_id=7)
    edu = add(8, "specialist_pilot", "2.3-edu", "specialist-pilot", 50, "keep_specialist_edu", edu_refs,
              config_id=203, catalog_id=7)
    programs.connect(c, organization_id=10, program_definition_id=old["id"], actor_user_id=1,
                     operation_id="synthetic-existing-link")
    c.execute("INSERT INTO organization_assessment_assignments VALUES(81,'active',NULL),(82,'active',NULL)")
    assessment_id, completed = uuid4(), uuid4()
    recorded_program = Jsonb({"program": {"checksum": old["definition_checksum"]}})
    c.execute("""INSERT INTO assessments VALUES
        (%s,81,%s,%s,%s,'synthetic-plan','planned',20),
        (%s,82,%s,%s,%s,'synthetic-closed-plan','collection_closed',20)""",
        (assessment_id, old["id"], old["definition_checksum"], recorded_program,
         completed, old["id"], old["definition_checksum"], recorded_program))
    result_id, revision_id = uuid4(), uuid4()
    c.execute("INSERT INTO m8_results VALUES(%s,%s)", (result_id, completed))
    c.execute("INSERT INTO m8_result_revisions VALUES(%s,%s,'synthetic-result')", (revision_id, result_id))
    c.execute("INSERT INTO m8_reports VALUES(%s,%s,'synthetic-report')", (uuid4(), revision_id))
    c.commit()
    return c, [kept, edu, student, old, prior_student, ordinary], assessment_id


def test_preview_apply_and_replay_preserve_history(inventory_db):
    c, scope, assessment_id = inventory_db
    kept, edu, student, old, prior_student, ordinary = scope
    reviewed = service.preview(c, scope=scope)
    assert reviewed["blockers"] == []
    before = next(row for row in reviewed["programs"] if row["id"] == old["id"])
    assert before["current_orgs_requiring_review"] == 1
    assert before["result_revisions"] == before["reports"] == 1
    c.commit()
    result = service.apply(c, reviewed=reviewed, actor_user_id=1)
    assert result["changed"] == [old["id"], prior_student["id"], ordinary["id"]]
    after = next(row for row in result["inventory"]["programs"] if row["id"] == old["id"])
    assert after["assessment_fingerprint"] == before["assessment_fingerprint"]
    c.commit()
    assert {row["id"] for row in programs.list_assignable(c)} == {kept["id"], edu["id"], student["id"]}
    c.execute("INSERT INTO organizations VALUES(11)")
    connected_final = programs.connect(c, organization_id=10, program_definition_id=kept["id"],
                                       actor_user_id=1, operation_id="connect-written")
    connected_edu = programs.connect(c, organization_id=11, program_definition_id=edu["id"],
                                     actor_user_id=1, operation_id="connect-education")
    assert connected_final["program_definition_id"] == kept["id"]
    assert connected_edu["program_definition_id"] == edu["id"]
    for org, target, configuration, catalog in [(10, kept, 30, 20), (11, edu, 203, 7)]:
        selected = programs.resolve(c, organization_id=org, assignment_ref="specialist-pilot",
                                    program_definition_id=target["id"])
        assert selected["assessment_configuration_id"] == configuration
        assert selected["catalog_version_id"] == catalog
    with pytest.raises(ValueError, match="PROGRAM_SOURCE_SELECTION_STALE"):
        programs.resolve(c, organization_id=11, assignment_ref="specialist-pilot", program_definition_id=kept["id"])
    with pytest.raises(ValueError, match="PROGRAM_SOURCE_SELECTION_STALE"):
        programs.resolve(c, organization_id=10, assignment_ref="specialist-pilot", program_definition_id=edu["id"])
    historical = c.execute("SELECT * FROM assessments WHERE assessment_id=%s", (assessment_id,)).fetchone()
    assert historical["plan_checksum"] == "synthetic-plan"
    verified = _verified_program(c, historical, {"assessment_configuration_id": 30, "role_profile_version_id": 50})
    assert verified["status"] == "retired"
    assert verified["definition_checksum"] == old["definition_checksum"]
    with pytest.raises(ValueError, match="PROGRAM_SOURCE_SELECTION_STALE"):
        programs.resolve(c, organization_id=10, assignment_ref="specialist-pilot", program_definition_id=old["id"])
    with pytest.raises(ValueError, match="PROGRAM_NOT_AVAILABLE"):
        programs.connect(c, organization_id=10, program_definition_id=old["id"], actor_user_id=1,
                         operation_id="synthetic-new-link")
    old_receipt = programs.connect(c, organization_id=10, program_definition_id=old["id"], actor_user_id=1,
                                   operation_id="synthetic-existing-link")
    assert old_receipt["program_definition_id"] == old["id"]
    assert programs.public_program(old_receipt)["available_for_new_assignments"] is False
    c.commit()
    assert service.apply(c, reviewed=reviewed, actor_user_id=1)["changed"] == []
    assert c.execute("SELECT count(*) AS total FROM assessment_definition_audit_log").fetchone()["total"] == 3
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


def test_education_edition_cannot_be_replaced_or_retired_by_a_reviewed_plan(inventory_db):
    c, scope, _ = inventory_db
    reviewed = service.preview(c, scope=scope)
    outdated = {key: value for key, value in reviewed.items() if key != "policy_version"}
    with pytest.raises(ValueError, match="PROGRAM_RETIREMENT_REVIEWED_PREVIEW_REQUIRED"):
        service.apply(c, reviewed=outdated, actor_user_id=1)
    c.rollback()
    with pytest.raises(ValueError, match="PROGRAM_RETIREMENT_PROTECT_EXACTLY_THREE"):
        service.preview(c, scope=[item for item in scope if item["id"] != 8])
    c.rollback()

    swapped = deepcopy(scope)
    next(item for item in swapped if item["id"] == 8)["action"] = "retire_pre_24_specialist"
    next(item for item in swapped if item["id"] == 7)["action"] = "keep_specialist_edu"
    plan = service.preview(c, scope=swapped)
    assert {"id": 8, "reason": "EDUCATION_PROGRAM_PROTECTED"} in plan["blockers"]
    assert {"id": 7, "reason": "PROTECTED_PROGRAM_UNASSIGNABLE"} in plan["blockers"]
    c.commit()
    with pytest.raises(ValueError, match="PROGRAM_RETIREMENT_BLOCKED"):
        service.apply(c, reviewed={**plan, "blockers": []}, actor_user_id=1)
    c.rollback()
    assert c.execute("SELECT status FROM assessment_program_definitions WHERE id=8").fetchone()["status"] == "published"
    assert c.execute("SELECT count(*) AS total FROM assessment_definition_audit_log").fetchone()["total"] == 0


def test_changed_education_dependency_blocks_retirement_and_audit_replay(inventory_db):
    c, scope, _ = inventory_db
    reviewed = service.preview(c, scope=scope)
    c.execute("UPDATE assessment_configurations SET status='draft' WHERE id=203")
    c.commit()
    with pytest.raises(ValueError, match="PROGRAM_RETIREMENT_BLOCKED"):
        service.apply(c, reviewed=reviewed, actor_user_id=1)
    c.rollback()
    assert c.execute("SELECT count(*) AS total FROM assessment_definition_audit_log").fetchone()["total"] == 0

    c.execute("UPDATE assessment_configurations SET status='published' WHERE id=203")
    c.commit()
    assert service.apply(c, reviewed=reviewed, actor_user_id=1)["changed"]
    c.commit()
    c.execute("UPDATE assessment_configurations SET status='draft' WHERE id=203")
    c.commit()
    with pytest.raises(ValueError, match="PROGRAM_RETIREMENT_BLOCKED"):
        service.apply(c, reviewed=reviewed, actor_user_id=1)
    c.rollback()
    assert c.execute("SELECT status FROM assessment_program_definitions WHERE id=8").fetchone()["status"] == "published"
