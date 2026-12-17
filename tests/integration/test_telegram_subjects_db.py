from contextlib import contextmanager
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest

from Api import telegram_subjects as subjects, telegram_channel as channel, telegram_channel_routes as routes
from tests.assessment_assignment_fixtures import release_db  # noqa: F401
from tests.integration.test_assessment_assignment_db import guard_assessment_sql  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
def db(test_database_url):
    schema = "telegram_subject_pytest_" + uuid4().hex
    c = psycopg.connect(test_database_url, row_factory=dict_row)
    c.execute(
        psycopg.sql.SQL("CREATE SCHEMA {}").format(psycopg.sql.Identifier(schema))
    )
    c.execute(
        psycopg.sql.SQL("SET search_path TO {}").format(psycopg.sql.Identifier(schema))
    )
    c.execute("""CREATE TABLE users(id BIGSERIAL PRIMARY KEY,full_name TEXT,email TEXT,
        role_id BIGINT,job_description TEXT,phone TEXT,company_industry TEXT)""")
    c.execute(
        "CREATE TABLE organizations(id BIGINT PRIMARY KEY,is_active BOOLEAN NOT NULL)"
    )
    c.execute("""CREATE TABLE organization_memberships(organization_id BIGINT,user_id BIGINT,role TEXT,
        admission_source TEXT,admitted_at TIMESTAMP,is_participant BOOLEAN DEFAULT TRUE,UNIQUE(organization_id,user_id))""")
    c.execute(
        """CREATE TABLE organization_assessment_assignments(id BIGSERIAL PRIMARY KEY,
        organization_id BIGINT,recipient_user_id BIGINT,assignment_ref TEXT,created_by_user_id BIGINT,
        questionnaire_revision_id BIGINT,status TEXT,operation_id TEXT,request_fingerprint TEXT,revoked_at TIMESTAMP)"""
    )
    c.execute("""CREATE UNIQUE INDEX assignment_active_unique ON organization_assessment_assignments
        (organization_id,recipient_user_id,assignment_ref) WHERE status='active' AND revoked_at IS NULL""")
    c.execute("""CREATE TABLE assessment_program_definitions(id BIGINT,code TEXT,version TEXT,name TEXT,
        status TEXT,assessment_configuration_id BIGINT,assignment_ref TEXT,definition_checksum TEXT,
        source_refs_json JSONB NOT NULL DEFAULT '{}'::jsonb)""")
    c.execute(
        "CREATE TABLE assessment_program_allowed_roles(program_definition_id BIGINT,role_profile_version_id BIGINT)"
    )
    c.execute("""CREATE TABLE organization_assessment_program_connections(
        organization_id BIGINT,operation_id TEXT,request_fingerprint TEXT)""")
    c.execute("""CREATE TABLE assessments(assessment_id UUID PRIMARY KEY,assignment_id BIGINT UNIQUE,
        owner_user_id BIGINT,program_definition_id BIGINT,program_checksum TEXT,status TEXT DEFAULT 'awaiting_profile',
        position INTEGER DEFAULT 0,elapsed_seconds INTEGER DEFAULT 0,plan_json JSONB,plan_checksum TEXT)""")
    c.execute("CREATE TABLE user_identities(user_id BIGINT,provider TEXT)")
    c.execute("CREATE TABLE web_user_sessions(user_id BIGINT)")
    c.execute("INSERT INTO organizations VALUES(17,TRUE),(18,TRUE)")
    channel.ensure_schema(c)
    c.commit()
    yield c, test_database_url, schema
    c.close()
    with psycopg.connect(test_database_url) as cleanup:
        cleanup.execute(
            psycopg.sql.SQL("DROP SCHEMA {} CASCADE").format(
                psycopg.sql.Identifier(schema)
            )
        )


def test_subject_is_opaque_idempotent_and_not_a_login_account(db):
    c, _, _ = db
    subject = str(uuid4())
    first = subjects.resolve(c, external_subject_ref=subject, organization_id=17)
    second = subjects.resolve(c, external_subject_ref=subject, organization_id=17)
    assert first == {"external_subject_ref": subject, "status": "provisioned"}
    assert second == {"external_subject_ref": subject, "status": "existing"}
    assert c.execute("SELECT count(*) AS n FROM users").fetchone()["n"] == 1
    user = c.execute("SELECT * FROM users").fetchone()
    assert all(
        user[x] is None
        for x in ("email", "role_id", "job_description", "phone", "company_industry")
    )
    assert c.execute("SELECT count(*) AS n FROM user_identities").fetchone()["n"] == 0
    assert c.execute("SELECT count(*) AS n FROM web_user_sessions").fetchone()["n"] == 0
    with pytest.raises(ValueError, match="SUBJECT_ORGANIZATION_CONFLICT"):
        subjects.resolve(c, external_subject_ref=subject, organization_id=18)
    assert c.execute("SELECT count(*) AS n FROM users").fetchone()["n"] == 1


def test_subject_mapping_cannot_be_rebound(db):
    c, _, _ = db
    subject = str(uuid4())
    subjects.resolve(c, external_subject_ref=subject, organization_id=17)
    c.commit()
    with pytest.raises(psycopg.Error, match="immutable"):
        c.execute(
            "UPDATE telegram_assessment_subjects SET organization_id=18 WHERE external_subject_ref=%s",
            (subject,),
        )
    c.rollback()
    assert subjects.load(c, subject, 17)["organization_id"] == 17


def test_channel_replay_returns_committed_result_without_reapplying(db, monkeypatch):
    c, url, schema = db

    @contextmanager
    def factory():
        with psycopg.connect(url, row_factory=dict_row) as conn:
            conn.execute(
                psycopg.sql.SQL("SET search_path TO {}").format(
                    psycopg.sql.Identifier(schema)
                )
            )
            yield conn

    subject = str(uuid4())
    subjects.resolve(c, external_subject_ref=subject, organization_id=17)
    owner = subjects.load(c, subject, 17)["runtime_owner_id"]
    c.execute(
        """INSERT INTO external_educational_contexts(source_system,assignment_ref,organization_id,
        recipient_user_id,external_subject_ref,runtime_assignment_ref,status,snapshot_json,snapshot_checksum)
        VALUES('4k_tg_bot','synthetic-ref',17,%s,%s,'canonical','awaiting_admission','{}','checksum')""",
        (owner, subject),
    )
    request, request_hash = channel._channel_request(
        assignment_ref="synthetic-ref",
        action_id="old",
        expected_revision=1,
        action_input={"kind": "confirm"},
    )
    operation = channel._reserve_channel_operation(
        c,
        assignment_ref="synthetic-ref",
        idempotency_key="key",
        request=request,
        request_checksum=request_hash,
        execution={},
    )
    saved = {
        "schema_version": 1,
        "assignment_ref": "synthetic-ref",
        "state": "waiting",
        "revision": 2,
    }
    channel._complete_channel_operation(c, operation_id=operation["id"], result=saved)
    channel._reserve_channel_operation(
        c, assignment_ref="synthetic-ref", idempotency_key="pending-old-profile",
        request=request, request_checksum=request_hash,
        execution={"action_type": "personalized_profile_resolve", "runtime_assignment_ref": "canonical",
                   "user_id": owner, "cycle_id": None},
    )
    c.commit()

    def forbidden(*args, **kwargs):
        raise AssertionError("Replay must not execute runtime/LLM again")

    monkeypatch.setattr(channel, "_require_current_action", forbidden)
    monkeypatch.setattr(channel, "refresh", forbidden)
    monkeypatch.setattr(channel.acquaintance, "resolve_confirmed_profile", forbidden)
    assert (
        channel.apply_channel_action(
            factory,
            assignment_ref="synthetic-ref",
            action_id="old",
            expected_revision=1,
            action_input={"kind": "confirm"},
            idempotency_key="key",
        )
        == saved
    )
    with pytest.raises(ValueError, match="IDEMPOTENCY_CONFLICT"):
        channel.apply_channel_action(
            factory,
            assignment_ref="synthetic-ref",
            action_id="old",
            expected_revision=1,
            action_input={"kind": "text", "text": "different"},
            idempotency_key="key",
        )
    with pytest.raises(ValueError, match="^ASSIGNMENT_EXECUTION_UNAVAILABLE$"):
        channel.apply_channel_action(
            factory, assignment_ref="synthetic-ref", action_id="old", expected_revision=1,
            action_input={"kind": "confirm"}, idempotency_key="pending-old-profile",
        )


def test_legacy_program_is_hidden_but_its_exact_connection_receipt_can_replay(db, monkeypatch):
    c, _, _ = db
    c.execute("""INSERT INTO assessment_program_definitions
        VALUES(1,'specialist_pilot','2.2','Historical','published',11,'specialist-pilot','program-checksum')""")
    c.execute("INSERT INTO assessment_program_allowed_roles VALUES(1,2)")
    row = {
        "archived_at": None,
        "organization_id": 17,
        "runtime_assignment_ref": "specialist-pilot",
        "snapshot_json": {
            "assessment_spec": {"assessment_configuration_ref": "agent4k:configuration:11"},
            "role": {"agent4k_role_profile_version_id": 2},
        },
    }

    def replay(connection, *, organization_id, program_definition_id, operation_id, actor_user_id):
        assert (connection, organization_id, program_definition_id, actor_user_id) == (c, 17, 1, 21)
        if operation_id != "historical-receipt":
            raise ValueError("PROGRAM_NOT_AVAILABLE")
        return {"program_code": "specialist_pilot", "program_version": "2.2"}

    monkeypatch.setattr(channel, "context", lambda *_args, **_kwargs: row)
    monkeypatch.setattr(channel, "service_actor", lambda *_args: 21)
    monkeypatch.setattr(channel.assessment_programs, "connect", replay)

    assert channel.program_options(c, row) == []
    assert channel.connect_program(
        c, assignment_ref="external-bot-ref", program_definition_id=1, operation_id="historical-receipt"
    ) == {"program_definition_id": 1, "program_code": "specialist_pilot", "program_version": "2.2",
          "status": "connected"}
    with pytest.raises(ValueError, match="^PROGRAM_NOT_AVAILABLE$"):
        channel.connect_program(
            c, assignment_ref="external-bot-ref", program_definition_id=1, operation_id="new-connection"
        )
    with pytest.raises(ValueError, match="^EDUCATIONAL_CONTEXT_PROGRAM_NOT_COMPATIBLE$"):
        channel.connect_program(
            c, assignment_ref="external-bot-ref", program_definition_id=99, operation_id="historical-receipt"
        )


_EXECUTION = {"assessment_execution": {
    "schema_version": 1,
    "route": [{"id": "CASE.SYN", "version": "1.0", "checksum": "a" * 64}],
    "timing": {"time_budget_seconds": 600, "calendar_window_seconds": 3600},
    "catalog_checksum": "b" * 64,
}}


def _context_fixture(c, monkeypatch, *, source_refs):
    subject = str(uuid4())
    subjects.resolve(c, external_subject_ref=subject, organization_id=17)
    c.execute(
        """INSERT INTO assessment_program_definitions
        VALUES(1,'synthetic','1','Synthetic','published',11,'canonical-ref','program-checksum',%s)""",
        (Jsonb(source_refs),),
    )
    c.execute("INSERT INTO assessment_program_allowed_roles VALUES(1,2)")
    monkeypatch.setattr(
        channel,
        "load_published_role_profile",
        lambda c, id: {"id": 2, "checksum": "role-checksum"},
    )
    monkeypatch.setattr(
        channel,
        "list_published_configurations",
        lambda c: [
            {
                "id": 11,
                "ref": "agent4k:configuration:11",
                "reference_checksum": "config-checksum",
            }
        ],
    )
    return {
        "schema_version": 1,
        "kind": "educational_project_assessment_context",
        "assignment_ref": "external-bot-ref",
        "participant": {"external_subject_ref": subject},
        "project": {"code": "SYNTH-TG", "local_ref": "project:17"},
        "role": {
            "agent4k_role_profile_version_id": 2,
            "agent4k_role_profile_checksum": "role-checksum",
        },
        "assessment_spec": {
            "assessment_configuration_ref": "agent4k:configuration:11",
            "assessment_configuration_checksum": "config-checksum",
        },
    }


def _ready_context_sources(monkeypatch):
    monkeypatch.setattr(
        channel.assessment_programs,
        "resolve",
        lambda *args, **kwargs: {"assessment_configuration_id": 11, "definition_checksum": "program-checksum"},
    )
    monkeypatch.setattr(
        channel.questionnaire_sources,
        "assignment_readiness",
        lambda *args, **kwargs: {"status": "ready", "questionnaire_revision_id": 21},
    )
    bound = []

    def bind(connection, *, assignment_id, **kwargs):
        bound.append(kwargs)
        connection.execute("""INSERT INTO assessments
            (assessment_id,assignment_id,owner_user_id,program_definition_id,program_checksum)
            SELECT %s,id,recipient_user_id,1,'program-checksum' FROM organization_assessment_assignments WHERE id=%s
            ON CONFLICT (assignment_id) DO NOTHING""",
            (uuid4(), assignment_id))

    monkeypatch.setattr(channel.assessment_assignment_sources, "bind", bind)

    def no_profile(c, **kwargs):
        raise ValueError("W02_MANDATORY_STEPS_REQUIRED")

    monkeypatch.setattr(channel.acquaintance, "preparation_scope", no_profile)
    return bound


def test_prepare_preserves_external_ref_and_waits_for_canonical_admission(db, monkeypatch):
    c, _, _ = db
    snapshot = _context_fixture(c, monkeypatch, source_refs=_EXECUTION)

    def no_program(*args, **kwargs):
        assert kwargs["assignment_ref"] == "canonical-ref"
        raise ValueError("PROGRAM_NOT_CONNECTED")

    monkeypatch.setattr(channel.assessment_programs, "resolve", no_program)
    monkeypatch.setattr(
        channel.questionnaire_sources,
        "assignment_readiness",
        lambda *args, **kwargs: {"status": "waiting"},
    )
    value = channel.prepare(
        c,
        snapshot=snapshot,
        snapshot_checksum=channel.checksum(snapshot),
        organization_id=17,
    )
    assert value["assignment_ref"] == "external-bot-ref"
    assert value["assignment_id"] is None
    assert value["reasons"] == ["PROGRAM_NOT_CONNECTED", "QUESTIONNAIRE_NOT_CONFIRMED"]
    assert (
        c.execute(
            "SELECT count(*) AS n FROM organization_assessment_assignments"
        ).fetchone()["n"]
        == 0
    )
    bound = _ready_context_sources(monkeypatch)
    value = channel.prepare(
        c,
        snapshot=snapshot,
        snapshot_checksum=channel.checksum(snapshot),
        organization_id=17,
    )
    assert value["assignment_id"] is not None and value["preparation_request"] is None
    assert value["reasons"] == ["W02_MANDATORY_STEPS_REQUIRED"]
    assert (
        bound[0]["questionnaire_revision_id"] == 21 and bound[0]["role_version_id"] == 2
    )
    assignment = c.execute(
        "SELECT * FROM organization_assessment_assignments"
    ).fetchone()
    assert assignment["assignment_ref"] == "canonical-ref"
    assessment = c.execute("SELECT assessment_id,assignment_id FROM assessments").fetchone()
    assert assessment["assignment_id"] == assignment["id"]
    assert bound[0]["new_assignment"] is True
    assert channel.context(c, "external-bot-ref")["snapshot_json"] == snapshot
    assert channel.program_options(c, channel.context(c, "external-bot-ref"))[0]["id"] == 1
    assert channel.prepare(c, snapshot=snapshot, snapshot_checksum=channel.checksum(snapshot), organization_id=17) == value
    assert bound[1]["new_assignment"] is False
    assert c.execute("SELECT assessment_id,assignment_id FROM assessments").fetchall() == [assessment]
    old_id = assignment["id"]
    next_snapshot = {**snapshot, "assignment_ref": "external-next-ref"}
    # Upgrade a schema that still has the old unconditional scope constraint.
    c.execute("""ALTER TABLE external_educational_contexts ADD UNIQUE
        (organization_id,recipient_user_id,runtime_assignment_ref)""")
    channel.ensure_schema(c)
    channel.ensure_schema(c)
    assert channel.context(c, "external-bot-ref")["archived_at"] is None
    with pytest.raises(ValueError, match="EDUCATIONAL_CONTEXT_ALREADY_ACTIVE"):
        channel.prepare(c, snapshot=next_snapshot,
                        snapshot_checksum=channel.checksum(next_snapshot), organization_id=17)
    assert channel.context(c, "external-bot-ref")["assessment_assignment_id"] == old_id
    changed = {**snapshot, "extra": "new"}
    with pytest.raises(ValueError, match="ASSIGNMENT_REF_CONFLICT"):
        channel.prepare(
            c,
            snapshot=changed,
            snapshot_checksum=channel.checksum(changed),
            organization_id=17,
        )


    c.execute("UPDATE organization_assessment_assignments SET status='revoked',revoked_at=NOW() WHERE id=%s",
              (old_id,))
    prepared = channel.prepare(c, snapshot=next_snapshot, snapshot_checksum=channel.checksum(next_snapshot),
                               organization_id=17)
    assert prepared["assignment_id"] != old_id
    assert channel.prepare(c, snapshot=next_snapshot, snapshot_checksum=channel.checksum(next_snapshot),
                           organization_id=17) == prepared
    old_context = channel.context(c, "external-bot-ref")
    assert old_context["archived_at"] is not None
    assert old_context["snapshot_json"] == snapshot
    assert old_context["snapshot_checksum"] == channel.checksum(snapshot)
    assert old_context["assessment_assignment_id"] == old_id
    assert channel.read_channel_state(c, assignment_ref="external-bot-ref")["state"] == "historical"
    with pytest.raises(ValueError, match="EDUCATIONAL_CONTEXT_ARCHIVED"):
        channel.prepare(c, snapshot=snapshot, snapshot_checksum=channel.checksum(snapshot), organization_id=17)
    assert c.execute("SELECT COUNT(*) AS n FROM organization_assessment_assignments").fetchone()["n"] == 2


def test_repeat_completed_historical_cycle_is_isolated(db, monkeypatch):
    from Api.assessment_assignment_cancellation import ensure_schema

    c, _, _ = db
    snapshot = _context_fixture(c, monkeypatch, source_refs=_EXECUTION)
    owner = subjects.load(c, snapshot["participant"]["external_subject_ref"], 17)["runtime_owner_id"]
    old_id = c.execute("""INSERT INTO organization_assessment_assignments
        (organization_id,recipient_user_id,assignment_ref,status,operation_id,request_fingerprint)
        VALUES(17,%s,'canonical-ref','active','historical','historical') RETURNING id""",
        (owner,)).fetchone()["id"]
    c.execute("""INSERT INTO external_educational_contexts(source_system,assignment_ref,organization_id,
        recipient_user_id,external_subject_ref,runtime_assignment_ref,status,snapshot_json,snapshot_checksum,
        assessment_assignment_id)
        VALUES('4k_tg_bot',%s,17,%s,%s,'canonical-ref','prepared',%s,%s,%s)""",
        (snapshot["assignment_ref"], owner, snapshot["participant"]["external_subject_ref"],
         Jsonb(snapshot), channel.checksum(snapshot), old_id))
    _ready_context_sources(monkeypatch)
    ensure_schema(c)
    c.execute("""CREATE TABLE m5_cycles(assignment_id BIGINT,owner_user_id BIGINT,organization_id BIGINT,
        status TEXT,started_at TIMESTAMPTZ)""")
    cycle = c.execute("INSERT INTO m5_cycles VALUES(%s,%s,17,'active',NOW()) RETURNING *", (old_id, owner)).fetchone()
    next_snapshot = {**snapshot, "assignment_ref": "external-next-ref"}

    def repeat():
        return channel.repeat_completed_assignment(c, organization_id=17, previous_ref=snapshot["assignment_ref"],
            snapshot=next_snapshot, snapshot_checksum=channel.checksum(next_snapshot))

    with pytest.raises(ValueError, match="^EDUCATIONAL_PREVIOUS_ASSIGNMENT_NOT_CALCULATED$"), c.transaction():
        repeat()
    assert channel.context(c, snapshot["assignment_ref"])["archived_at"] is None
    assert c.execute("SELECT * FROM m5_cycles").fetchall() == [cycle]
    c.execute("UPDATE m5_cycles SET status='calculated',organization_id=18")
    with pytest.raises(ValueError, match="^EDUCATIONAL_PREVIOUS_ASSIGNMENT_NOT_CALCULATED$"), c.transaction():
        repeat()
    completed = c.execute("UPDATE m5_cycles SET organization_id=17 RETURNING *").fetchone()
    first = repeat()
    assert first["assignment_id"] != old_id and repeat() == first
    assert c.execute("SELECT * FROM m5_cycles").fetchall() == [completed]
    assert c.execute("SELECT assignment_id FROM assessments").fetchall() == [{"assignment_id": first["assignment_id"]}]
    assert c.execute("""SELECT previous_status,new_status FROM organization_assessment_assignment_audit
        WHERE assignment_id=%s""", (old_id,)).fetchall() == [{"previous_status": "active", "new_status": "archived"}]
    old_context = channel.context(c, snapshot["assignment_ref"])
    assert old_context["archived_at"] is not None and old_context["assessment_assignment_id"] == old_id
    assert old_context["snapshot_json"] == snapshot and old_context["snapshot_checksum"] == channel.checksum(snapshot)
    assert channel.read_channel_state(c, assignment_ref=snapshot["assignment_ref"])["state"] == "historical"

def test_prepare_does_not_adopt_historical_assignment_with_same_ref(db, monkeypatch):
    c, _, _ = db
    snapshot = _context_fixture(c, monkeypatch, source_refs=_EXECUTION)
    owner = subjects.load(c, snapshot["participant"]["external_subject_ref"], 17)["runtime_owner_id"]
    row = c.execute("""INSERT INTO organization_assessment_assignments
        (organization_id,recipient_user_id,assignment_ref,status,operation_id,request_fingerprint)
        VALUES(17,%s,'canonical-ref','active','old','old') RETURNING *""", (owner,)).fetchone()
    c.commit()
    monkeypatch.setattr(channel.assessment_programs, "resolve",
                        lambda *args, **kwargs: {"assessment_configuration_id": 11})
    monkeypatch.setattr(channel.questionnaire_sources, "assignment_readiness",
                        lambda *args, **kwargs: {"status": "ready", "questionnaire_revision_id": 21})

    def forbidden(*args, **kwargs):
        raise AssertionError("Historical assignment must not be bound or given an acquaintance action")

    monkeypatch.setattr(channel.assessment_assignment_sources, "bind", forbidden)
    monkeypatch.setattr(channel.acquaintance, "read_state", forbidden)
    with pytest.raises(ValueError, match="^ASSIGNMENT_EXECUTION_UNAVAILABLE$"), c.transaction():
        channel.prepare(c, snapshot=snapshot, snapshot_checksum=channel.checksum(snapshot), organization_id=17)
    assert c.execute("SELECT * FROM organization_assessment_assignments").fetchall() == [row]
    assert c.execute("SELECT * FROM assessments").fetchall() == []
    assert c.execute("SELECT * FROM external_educational_contexts").fetchall() == []
    assert c.execute("SELECT count(*) AS n FROM users").fetchone()["n"] == 1

    c.execute("""INSERT INTO external_educational_contexts(source_system,assignment_ref,organization_id,
        recipient_user_id,external_subject_ref,runtime_assignment_ref,status,snapshot_json,snapshot_checksum,
        assessment_assignment_id)
        VALUES('4k_tg_bot',%s,17,%s,%s,'canonical-ref','awaiting_admission',%s,%s,%s)""",
        (snapshot["assignment_ref"], owner, snapshot["participant"]["external_subject_ref"],
         Jsonb(snapshot), channel.checksum(snapshot), row["id"]))
    state = channel.read_channel_state(c, assignment_ref=snapshot["assignment_ref"])
    assert state["state"] == "awaiting_admission" and state["next_action"] is None
    assert state["reasons"] == ["ASSIGNMENT_EXECUTION_UNAVAILABLE"]


def test_unsupported_program_cannot_be_chosen_connected_or_assigned_by_telegram_http(db, monkeypatch):
    c, url, schema = db
    snapshot = _context_fixture(c, monkeypatch, source_refs={})
    ref = snapshot["assignment_ref"]
    subject = snapshot["participant"]["external_subject_ref"]
    owner = subjects.load(c, subject, 17)["runtime_owner_id"]
    c.commit()

    @contextmanager
    def factory():
        with psycopg.connect(url, row_factory=dict_row) as connection:
            connection.execute(psycopg.sql.SQL("SET search_path TO {}").format(psycopg.sql.Identifier(schema)))
            yield connection

    token = "synthetic-service-token-at-least-32-characters"
    monkeypatch.setattr(routes, "get_connection", factory)
    monkeypatch.setattr(routes.settings, "tg_bot_integration_token", token)
    monkeypatch.setattr(routes.settings, "tg_student_channel_enabled", True)
    monkeypatch.setattr(routes.settings, "tg_student_organization_id", 17)
    monkeypatch.setattr(routes.settings, "tg_student_allowed_subjects", frozenset({subject}))
    monkeypatch.setattr(routes.settings, "tg_student_allowed_project_code", "SYNTH-TG")
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app, headers={"Authorization": "Bearer " + token}) as http:
        prepared = http.post("/integration/v1/educational-contexts/prepare", json={
            "snapshot": snapshot, "checksum": channel.checksum(snapshot),
        })
        assert prepared.status_code == 409
        assert prepared.json()["detail"] == "EDUCATIONAL_PROGRAM_SCOPE_SELECTION_REQUIRED"
        assert c.execute("SELECT 1 FROM external_educational_contexts").fetchall() == []

        # A context saved before the gate must obey the same admission rule.
        c.execute("""INSERT INTO external_educational_contexts(source_system,assignment_ref,organization_id,
            recipient_user_id,external_subject_ref,runtime_assignment_ref,status,snapshot_json,snapshot_checksum)
            VALUES('4k_tg_bot',%s,17,%s,%s,'canonical-ref','awaiting_admission',%s,%s)""",
            (ref, owner, subject, Jsonb(snapshot), channel.checksum(snapshot)))
        c.commit()
        options = http.post("/integration/v1/educational-contexts/program-options", json={"assignment_ref": ref})
        assert options.status_code == 200 and options.json() == []
        connected = http.post("/integration/v1/educational-contexts/connect-program", json={
            "assignment_ref": ref, "program_definition_id": 1, "operation_id": "connect-unsupported",
        })
        assert connected.status_code == 409
        assert connected.json()["detail"] == "PROGRAM_NOT_AVAILABLE"
    assert c.execute("SELECT * FROM organization_assessment_program_connections").fetchall() == []
    assert c.execute("SELECT * FROM organization_assessment_assignments").fetchall() == []
    assert c.execute("SELECT * FROM assessments").fetchall() == []
    assert c.execute("SELECT count(*) AS n FROM users").fetchone()["n"] == 1


@pytest.mark.parametrize('first_report_state', ['published', 'pending', 'failed'])
def test_telegram_repeat_creates_new_assessment_and_preserves_report_rights(
        release_db, guard_assessment_sql, monkeypatch, first_report_state):
    from contextlib import ExitStack
    from datetime import datetime, timezone
    from io import BytesIO

    from psycopg.types.json import Jsonb
    from pypdf import PdfReader

    from Api import auth_service, database, questionnaire_sources, routes as user_routes, web_session_service as sessions
    from Api.assessment import routes as assessment_routes, worker
    from Api.m5_case_runtime import checksum
    from Api.org_access import LOCAL_SUPERADMIN_EMAIL
    from scripts.student_pilot_test_bundle import load_test_release, publish_test_release
    from tests.assessment_assignment_fixtures import ROOT, confirm_profile, payload, seed_baseline
    from tests.assessment_report_fixture import (process_registered_report, publish_controlled_result,
        publish_registered_result, register_controlled_result)
    from tests.integration.test_assessment_assignment_db import _controlled_as
    from tests.integration.test_assessment_runtime_db import drain

    subject = str(uuid4())
    token = "synthetic-service-token-at-least-32-characters"
    monkeypatch.setattr(routes.settings, "superadmin_emails_raw", LOCAL_SUPERADMIN_EMAIL)
    worker.dispatcher.stop()
    monkeypatch.setattr(worker.dispatcher, "notify", lambda: None)
    with release_db() as c:
        publisher, participant, organization, _, _ = seed_baseline(c)
        c.execute("UPDATE users SET full_name='Синтетический участник' WHERE id=%s", (participant,))
        administrator = c.execute("INSERT INTO users(email) VALUES('telegram-admin@example.test') RETURNING id").fetchone()["id"]
        foreign_admin = c.execute("INSERT INTO users(email) VALUES('telegram-foreign@example.test') RETURNING id").fetchone()["id"]
        foreign_org = c.execute("INSERT INTO organizations(code,name) VALUES('tg-foreign','Вторая организация') RETURNING id").fetchone()["id"]
        c.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source,is_participant)
            VALUES(%s,%s,'admin','admin_add',FALSE),(%s,%s,'admin','admin_add',FALSE)""",
            (organization, administrator, foreign_org, foreign_admin))
        published = publish_test_release(c, load_test_release(), publisher=publisher, principal="tg-repeat-owned-test")
        program = c.execute("SELECT * FROM assessment_program_definitions WHERE id=%s",
                            (published["program_id"],)).fetchone()
        allowed_role = c.execute("SELECT role_profile_version_id FROM assessment_program_allowed_roles WHERE program_definition_id=%s",
                                 (program["id"],)).fetchone()["role_profile_version_id"]
        role = channel.load_published_role_profile(c, allowed_role)
        configuration = next(cfg for cfg in channel.list_published_configurations(c)
                             if cfg["id"] == program["assessment_configuration_id"])
        channel.ensure_schema(c)
        # Fixture links the existing synthetic web member to test both report consumers.
        c.execute("""INSERT INTO telegram_assessment_subjects(external_subject_ref,organization_id,runtime_owner_id)
            VALUES(%s,%s,%s)""", (subject, organization, participant))

    connect = guard_assessment_sql(release_db)
    for module in (routes, user_routes, sessions, auth_service, database):
        monkeypatch.setattr(module, "get_connection", connect)
    monkeypatch.setattr(routes.settings, "tg_bot_integration_token", token)
    monkeypatch.setattr(routes.settings, "tg_student_channel_enabled", True)
    monkeypatch.setattr(routes.settings, "tg_student_organization_id", organization)
    monkeypatch.setattr(routes.settings, "tg_student_allowed_subjects", frozenset({subject}))
    monkeypatch.setattr(routes.settings, "tg_student_allowed_project_code", "SYNTH-TG")
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()

    snapshot = {
        "schema_version": 1,
        "kind": "educational_project_assessment_context",
        "assignment_ref": "tg-repeat-current",
        "project": {"code": "SYNTH-TG", "local_ref": "project:17"},
        "participant": {"external_subject_ref": subject},
        "role": {
            "agent4k_role_profile_version_id": role["id"],
            "agent4k_role_profile_checksum": role["checksum"],
        },
        "assessment_spec": {
            "assessment_configuration_ref": configuration["ref"],
            "assessment_configuration_checksum": configuration["reference_checksum"],
        },
    }
    successor = {**snapshot, "assignment_ref": "tg-repeat-successor"}
    newer = {**snapshot, "assignment_ref": "tg-repeat-newer"}
    app = FastAPI()
    for router in (routes.router, user_routes.router, assessment_routes.router):
        app.include_router(router)

    def repeat_in(c, previous_ref, next_snapshot):
        return channel.repeat_completed_assignment(c, organization_id=organization, previous_ref=previous_ref,
            snapshot=next_snapshot, snapshot_checksum=channel.checksum(next_snapshot))

    def repeat(previous_ref, next_snapshot):
        with connect() as c:
            return repeat_in(c, previous_ref, next_snapshot)

    def read_footprint(c):
        return {
            "assignments": c.execute("""SELECT id,status,request_fingerprint FROM organization_assessment_assignments
                WHERE recipient_user_id=%s ORDER BY id""", (participant,)).fetchall(),
            "contexts": c.execute("""SELECT assignment_ref,archived_at,assessment_assignment_id,snapshot_json,snapshot_checksum
                FROM external_educational_contexts WHERE recipient_user_id=%s ORDER BY id""", (participant,)).fetchall(),
            "assessments": c.execute("""SELECT assessment_id,assignment_id,status,program_definition_id,program_checksum,
                profile_id,plan_checksum,collection_checksum FROM assessments WHERE owner_user_id=%s ORDER BY assignment_id""",
                (participant,)).fetchall(),
            "publications": c.execute("""SELECT a.assessment_id, x.id AS results_id, r.id AS results_revision_id,
                r.payload_checksum, p.id AS report_id, p.c67_checksum
                FROM assessments a JOIN m8_results x ON x.assessment_id=a.assessment_id
                JOIN m8_result_revisions r ON r.results_id=x.id LEFT JOIN m8_reports p ON p.result_revision_id=r.id
                WHERE a.owner_user_id=%s ORDER BY a.assignment_id,r.id,p.id""", (participant,)).fetchall(),
            "audit": c.execute("""SELECT assignment_id,actor_user_id,previous_status,new_status
                FROM organization_assessment_assignment_audit WHERE recipient_user_id=%s ORDER BY id""",
                (participant,)).fetchall(),
        }

    def footprint():
        with connect() as c:
            return read_footprint(c)

    with ExitStack() as stack:
        def signed_in(user_id):
            client = stack.enter_context(TestClient(app))
            client.cookies.set(user_routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(user_id))
            return client

        platform, admin, owner, foreign = map(signed_in, (publisher, administrator, participant, foreign_admin))
        telegram = stack.enter_context(TestClient(app, headers={"Authorization": "Bearer " + token}))
        base = f"/users/admin/organizations/{organization}"
        payload(platform.put(base + "/assessment-program", json={
            "program_definition_id": program["id"], "operation_id": "tg-repeat-connect",
        }))
        form = ROOT / "assessment_definitions/questionnaires/corporate/0.2/example.synthetic.csv"
        answers = questionnaire_sources.parse_csv(form.read_text(encoding="utf-8"))["answers"]
        answers["C01"].update(name="Учебная организация", organization_type="Университет",
                              activity_description="Учебные программы и совместные проекты")
        answers.pop("C02b", None)
        draft = payload(admin.post(base + "/questionnaire/preview", json={
            "channel": "product_form", "assignment_ref": "student-pilot", "idempotency_key": "tg-repeat-draft",
            "answers": answers,
        }), 201)
        payload(admin.post(base + f"/questionnaire/{draft['id']}/confirm", json={}))
        prepare_url = "/integration/v1/educational-contexts/prepare"
        old = payload(telegram.post(prepare_url, json={"snapshot": snapshot, "checksum": channel.checksum(snapshot)}))
        old_id = old["assignment_id"]

        def start(assignment_id):
            confirm_profile(owner, participant, {"answer_5": "Стажировка в библиотеке, сверял списки."})
            prepared = payload(owner.post(f"/users/assessment/assignments/{assignment_id}/prepare"))
            runtime = f"/users/assessment/{prepared['assessment_id']}/runtime"
            payload(owner.post(runtime + "/prepare"))
            drain(connect, provider=_controlled_as, at=datetime.now(timezone.utc))
            active = payload(owner.post(runtime + "/commands", json={
                "request_id": "tg-start", "kind": "start", "expected_position": 0,
            }))
            return runtime, active["current_situation"]

        def close(runtime, current):
            payload(owner.post(runtime + "/commands", json={
                "request_id": "tg-submit", "kind": "submit", "expected_position": 0,
                "situation_id": current["situation_id"], "expected_revision": current["revision"],
                "text": "Сопоставлю условия, запишу расхождения и уточню решение.",
                "recipients": ["participant"],
            }))
            drain(connect, provider=_controlled_as, at=datetime.now(timezone.utc))
            result = payload(owner.post(runtime + "/commands", json={
                "request_id": "tg-finish", "kind": "finish", "expected_position": 1,
            }))
            assert result["state"] == "collection_closed"
            return result["assessment_id"]

        def cannot_repeat(previous_ref, candidate, error="EDUCATIONAL_PREVIOUS_ASSIGNMENT_NOT_CALCULATED"):
            with connect() as c:
                before = read_footprint(c)
                with pytest.raises(ValueError, match=f"^{error}$"):
                    repeat_in(c, previous_ref, candidate)
                # Verify the savepoint leaves this transaction usable and unchanged.
                assert read_footprint(c) == before
            assert footprint() == before

        runtime, current = start(old_id)
        before_prepare = footprint()
        rejected_prepare = telegram.post(prepare_url, json={
            "snapshot": successor, "checksum": channel.checksum(successor),
        })
        assert rejected_prepare.status_code == 409
        assert rejected_prepare.json()["detail"] == "EDUCATIONAL_CONTEXT_ALREADY_ACTIVE"
        assert footprint() == before_prepare
        # A calculated Cycle with this assignment cannot authorize live Assessment repeat.
        with release_db() as c:
            profile = c.execute("SELECT profile_id FROM assessments WHERE assignment_id=%s", (old_id,)).fetchone()["profile_id"]
            decoy = c.execute("""INSERT INTO m5_cycles(cycle_id,owner_user_id,organization_id,assignment_id,personalized_profile_id,
                profile_ref_json,selected_role_ref_json,target_set_json,target_set_checksum,time_budget_seconds,calendar_window_seconds,
                parameter_sources_json,usage_scope,status,created_by,started_at,collection_closed_at)
                VALUES(%s,%s,%s,%s,%s,'{}','{}','[]','synthetic',7200,259200,'{}','assessment','calculated',%s,NOW(),NOW())
                RETURNING *""", (runtime.split('/')[3], participant, organization, old_id, profile, publisher)).fetchone()
        wrong_project = {**successor, "project": {**snapshot["project"], "local_ref": "project:18"}}
        cannot_repeat(snapshot["assignment_ref"], wrong_project, "EDUCATIONAL_REPEAT_SCOPE_MISMATCH")
        cannot_repeat(snapshot["assignment_ref"], successor)
        old_identity = close(runtime, current)
        cannot_repeat(snapshot["assignment_ref"], successor)
        saved = register_controlled_result(connect, old_identity, at=datetime.now(timezone.utc))
        if first_report_state == 'pending':
            previous = footprint()
            for field in ('composition_checksum', 'role_ref', 'payload_checksum'):
                with connect() as c, c.transaction(force_rollback=True):
                    # Damage only a synthetic row inside this rolled-back fixture transaction.
                    c.execute("SET LOCAL session_replication_role = replica")
                    corrupted = dict(saved['results'])
                    if field == 'composition_checksum':
                        corrupted['composition_checksum'] = 'f' * 64
                    if field == 'role_ref':
                        corrupted['role_ref'] = {**corrupted['role_ref'], 'checksum': 'f' * 64}
                    digest = '0' * 64 if field == 'payload_checksum' else checksum(corrupted)
                    c.execute("""UPDATE m8_result_revisions SET payload_json=%s, payload_checksum=%s,
                        composition_checksum=%s WHERE id=%s""",
                        (Jsonb(corrupted), digest, corrupted['composition_checksum'], saved['revision_id']))
                    c.execute("SET LOCAL session_replication_role = origin")
                    before_attempt = read_footprint(c)
                    with pytest.raises(ValueError, match='^EDUCATIONAL_PREVIOUS_ASSIGNMENT_NOT_CALCULATED$'):
                        repeat_in(c, snapshot['assignment_ref'], successor)
                    assert read_footprint(c) == before_attempt
            assert footprint() == previous
        report_id = None
        if first_report_state == 'published':
            report_id = publish_registered_result(connect, saved, at=datetime.now(timezone.utc))['id']
        if first_report_state == 'failed':
            class FailedReportGateway:
                enabled = True

                def chat(self, *_args, **_kwargs):
                    raise OSError('synthetic report provider unavailable')

            for _ in range(3):
                process_registered_report(connect, saved, at=datetime.now(timezone.utc), gateway=FailedReportGateway())
            with connect() as c:
                assert c.execute("SELECT state FROM assessment_work WHERE assessment_id=%s AND kind='report'",
                                 (old_identity,)).fetchone()['state'] == 'failed'

        results_url = f"/users/assessment/m8/cycles/{old_identity}/results"
        owned_results = payload(owner.get(results_url))
        assert owned_results["revision_id"] == saved["revision_id"]

        def check_saved_output_access():
            owned_report = f"/users/assessment/m8/reports/{report_id}"
            customer_report = f"/users/admin/m8-access/reports/{report_id}"
            assert payload(owner.get(results_url)) == owned_results
            for client in (admin, platform, foreign):
                assert client.get(results_url).status_code == 403
            assert telegram.get(results_url).status_code == 401
            for client, url in ((owner, owned_report), (admin, customer_report)):
                found = payload(client.get(url))
                assert (found["id"], found["assessment_id"], found["results_revision_id"]) == (
                    report_id, old_identity, saved["revision_id"],
                )
                pdf = client.get(url + "/pdf")
                assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
            for path in ("", "/pdf"):
                assert telegram.get(customer_report + path).status_code == 401
                assert telegram.get(owned_report + path).status_code == 401
                assert platform.get(customer_report + path).status_code == 403
                assert foreign.get(customer_report + path).status_code == 403
                assert foreign.get(owned_report + path).status_code == 403

        if report_id:
            check_saved_output_access()
        before = footprint()
        incompatible = {**successor, "role": {**snapshot["role"], "agent4k_role_profile_checksum": "incorrect"}}
        cannot_repeat(snapshot["assignment_ref"], incompatible, "EDUCATIONAL_CONTEXT_ROLE_CHECKSUM_MISMATCH")
        first = repeat(snapshot["assignment_ref"], successor)
        next_id = first["assignment_id"]
        assert next_id != old_id and repeat(snapshot["assignment_ref"], successor) == first
        after = footprint()
        assert after["assignments"] == [{**before["assignments"][0], "status": "archived"}, {
            "id": next_id, "status": "active", "request_fingerprint": channel.checksum(successor),
        }]
        old_context, new_context = after["contexts"]
        assert old_context["archived_at"] is not None
        assert {**old_context, "archived_at": None} == before["contexts"][0]
        assert new_context["archived_at"] is None and new_context["assessment_assignment_id"] == next_id
        assert new_context["snapshot_json"] == successor and new_context["snapshot_checksum"] == channel.checksum(successor)
        historical, new = after["assessments"]
        assert historical == before["assessments"][0]
        assert after["publications"] == before["publications"]
        assert new["assignment_id"] == next_id and new["assessment_id"] != historical["assessment_id"]
        assert new["status"] == "awaiting_profile" and new["plan_checksum"] is None and new["profile_id"] is None
        assert new["program_definition_id"] == historical["program_definition_id"]
        assert new["program_checksum"] == historical["program_checksum"]
        event, = after["audit"]
        assert (event["assignment_id"], event["previous_status"], event["new_status"]) == (old_id, "active", "archived")
        with connect() as c:
            assert c.execute("SELECT 1 FROM web_user_sessions WHERE user_id=%s", (event["actor_user_id"],)).fetchone() is None
        if report_id:
            check_saved_output_access()
        archived_channel = f"/integration/v1/educational-assignments/{snapshot['assignment_ref']}"
        state = payload(telegram.get(archived_channel + "/channel-state"))
        assert state["state"] == "historical" and state["next_action"] is None
        blocked = telegram.post(archived_channel + "/channel-actions", headers={"Idempotency-Key": "archived-action"},
                                json={"schema_version": 1, "action_id": "old-action", "expected_revision": 0,
                                      "input": {"command": "start"}})
        assert blocked.status_code == 409 and blocked.json()["detail"] == "EDUCATIONAL_CONTEXT_ARCHIVED"
        assert owner.get(runtime).status_code == 404
        assert owner.post(runtime + "/prepare").status_code == 404
        organization_view = next(item for item in payload(admin.get("/users/admin/organizations"))["items"]
                                 if item["id"] == organization)
        member = next(item for item in organization_view["members"] if item["user_id"] == participant)
        assert member["assessment_stages"]["student-pilot"]["assignment_id"] == next_id
        prior = next(item for item in member["assessment_history"] if item["assignment_id"] == old_id)
        assert prior["assignment_status"] == "archived" and prior["assessment_id"] == old_identity
        assert prior["report_id"] == report_id
        dashboard = payload(owner.get(f"/users/{participant}/session-bootstrap"))["dashboard"]
        assert [card["assignment_id"] for card in dashboard["current_assessments"]] == [next_id]
        assert [card["report_id"] for card in dashboard["completed_assessments"]] == [report_id]
        history = payload(owner.get("/users/assessment/m8/history?assessment_only=true"))["cycles"]
        registry = payload(admin.get("/users/admin/m8-access/reports", params={"organization_id": organization}))["items"]
        for listed in (history, registry):
            assert any(row["assessment_id"] == old_identity and row["report_id"] == report_id for row in listed)
        assert payload(owner.get(f"/users/assessment/m8/cycles/{old_identity}/status"))["report_id"] == report_id
        previous_latest = f"/users/admin/m8-access/assessments/{old_identity}/reports/latest"
        if report_id:
            assert payload(admin.get(previous_latest))["id"] == report_id
        else:
            assert admin.get(previous_latest).status_code == 403

        cannot_repeat(snapshot["assignment_ref"], newer, "EDUCATIONAL_CONTEXT_ARCHIVED")
        cannot_repeat(successor["assignment_ref"], newer)
        if first_report_state == 'failed':
            retry_path = f'/users/assessment/{old_identity}/report/retry'
            assert owner.post(retry_path).status_code == 403
            assert payload(platform.post(retry_path))['queued']
            assert platform.post(retry_path).status_code == 409
        if not report_id:
            report_id = publish_registered_result(connect, saved, at=datetime.now(timezone.utc))['id']
            assert payload(admin.get(previous_latest))['id'] == report_id
        [previous_publication] = footprint()['publications']
        assert str(previous_publication['results_revision_id']) == saved['revision_id']
        next_runtime, next_current = start(next_id)
        next_identity = close(next_runtime, next_current)
        next_saved, next_report = publish_controlled_result(connect, next_identity, at=datetime.now(timezone.utc))
        assert next_saved['id'] != saved['id'] and next_saved['revision_id'] != saved['revision_id']
        assert footprint()['publications'][0] == previous_publication
        assert report_id != next_report['id']
        check_saved_output_access()
        comparison_url = f"/users/assessment/m8/reports/{next_report['id']}/comparison"
        comparison = payload(owner.get(comparison_url, params={'previous_report_id': report_id}))
        assert comparison['previous']['report_id'] == report_id
        assert comparison['current']['report_id'] == next_report['id']
        assert comparison['previous']['assessment_id'] == old_identity
        assert comparison['current']['assessment_id'] == next_identity
        assert comparison['previous']['results_revision_id'] == saved['revision_id']
        assert comparison['current']['results_revision_id'] == next_saved['revision_id']
        assert comparison['skills'] and all(skill['difference'] is None for skill in comparison['skills'])
        comparison_pdf = owner.get(comparison_url + '.pdf', params={'previous_report_id': report_id})
        assert comparison_pdf.status_code == 200 and comparison_pdf.content.startswith(b'%PDF')
        pdf_text = '\n'.join(page.extract_text() for page in PdfReader(BytesIO(comparison_pdf.content)).pages)
        assert 'Сравнение' in pdf_text
        condensed_text = ''.join(pdf_text.split())
        for private_id in (report_id, next_report['id'], saved['revision_id'], next_saved['revision_id']):
            assert private_id not in condensed_text
        assert payload(owner.get(f'/users/assessment/m8/assessments/{next_identity}/results'))['revision_id'] == next_saved['revision_id']
        assert [row['report_id'] for row in payload(owner.get('/users/assessment/m8/history'))['assessments']] == [
            next_report['id'], report_id,
        ]
        before_replay = footprint()
        assert repeat(snapshot["assignment_ref"], successor)["assignment_id"] == next_id
        assert footprint() == before_replay
        third = repeat(successor["assignment_ref"], newer)
        assert third["assignment_id"] not in {old_id, next_id}
        assert repeat(successor["assignment_ref"], newer) == third
        assert [row["status"] for row in footprint()["assignments"]] == ["archived", "archived", "active"]
        check_saved_output_access()
        with release_db() as c:
            assert c.execute("SELECT * FROM m5_cycles").fetchall() == [decoy]
