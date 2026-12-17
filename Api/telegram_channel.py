"""Telegram transport for Assessment admission, acquaintance and execution."""

from __future__ import annotations

import hashlib
import json
from uuid import NAMESPACE_URL, uuid5

from fastapi.encoders import jsonable_encoder

from Api import (
    acquaintance,
    assessment_assignment_sources,
    assessment_programs,
    questionnaire_sources,
)
from Api.assessment_role_profiles import load_published_role_profile
from Api.integration_assessment_configurations import list_published_configurations
from Api import telegram_subjects


def checksum(value: dict) -> str:
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


def ensure_schema(c) -> None:
    telegram_subjects.ensure_schema(c)
    c.execute("""CREATE TABLE IF NOT EXISTS external_educational_contexts (
        id BIGSERIAL PRIMARY KEY, source_system TEXT NOT NULL,
        assignment_ref TEXT NOT NULL UNIQUE, organization_id BIGINT NOT NULL REFERENCES organizations(id),
        recipient_user_id BIGINT NOT NULL REFERENCES users(id),
        external_subject_ref UUID NOT NULL REFERENCES telegram_assessment_subjects(external_subject_ref),
        runtime_assignment_ref TEXT NOT NULL,
        archived_at TIMESTAMPTZ,
        assessment_assignment_id BIGINT REFERENCES organization_assessment_assignments(id),
        status TEXT NOT NULL CHECK(status IN ('awaiting_admission','preparing','prepared')),
        snapshot_json JSONB NOT NULL,snapshot_checksum TEXT NOT NULL,
        admission_reasons_json JSONB NOT NULL DEFAULT '[]'::jsonb,external_cycle_id TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
    c.execute("ALTER TABLE external_educational_contexts ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ")
    c.execute("""CREATE UNIQUE INDEX IF NOT EXISTS telegram_current_context_scope
        ON external_educational_contexts(organization_id,recipient_user_id,runtime_assignment_ref)
        WHERE archived_at IS NULL""")
    c.execute("""ALTER TABLE external_educational_contexts DROP CONSTRAINT IF EXISTS
        external_educational_contexts_organization_id_recipient_use_key""")
    c.execute("""CREATE OR REPLACE FUNCTION protect_telegram_context() RETURNS trigger AS $$ BEGIN
        IF TG_OP='DELETE' OR NEW.source_system IS DISTINCT FROM OLD.source_system
          OR NEW.assignment_ref IS DISTINCT FROM OLD.assignment_ref
          OR NEW.external_subject_ref IS DISTINCT FROM OLD.external_subject_ref
          OR NEW.organization_id IS DISTINCT FROM OLD.organization_id
          OR NEW.recipient_user_id IS DISTINCT FROM OLD.recipient_user_id
          OR NEW.runtime_assignment_ref IS DISTINCT FROM OLD.runtime_assignment_ref
          OR NEW.snapshot_json IS DISTINCT FROM OLD.snapshot_json
          OR NEW.snapshot_checksum IS DISTINCT FROM OLD.snapshot_checksum
          OR (OLD.archived_at IS NOT NULL AND NEW IS DISTINCT FROM OLD) THEN
          RAISE EXCEPTION 'External assessment snapshots are immutable'; END IF; RETURN NEW;
        END $$ LANGUAGE plpgsql""")
    c.execute(
        "DROP TRIGGER IF EXISTS telegram_context_immutable ON external_educational_contexts"
    )
    c.execute("""CREATE TRIGGER telegram_context_immutable BEFORE UPDATE OR DELETE
        ON external_educational_contexts FOR EACH ROW EXECUTE FUNCTION protect_telegram_context()""")
    ensure_channel_operation_schema(c)


def ensure_channel_operation_schema(c) -> None:
    c.execute("""CREATE TABLE IF NOT EXISTS educational_channel_operations (
        id BIGSERIAL PRIMARY KEY,assignment_ref TEXT NOT NULL,idempotency_key TEXT NOT NULL,
        request_checksum TEXT NOT NULL,request_json JSONB NOT NULL,execution_json JSONB NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('processing','completed')),result_json JSONB,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),completed_at TIMESTAMPTZ,
        UNIQUE(assignment_ref,idempotency_key))""")
    ensure_channel_operation_link(c)


def ensure_channel_operation_link(c) -> None:
    # Upgrade installed tables even when the channel has been switched off.
    # Existing unlinked records are left in place for addressable reconciliation.
    c.execute("""DO $migration$
        BEGIN
            IF to_regclass('educational_channel_operations') IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM pg_constraint
                WHERE conrelid=to_regclass('educational_channel_operations')
                  AND conname='educational_channel_operations_context_fk') THEN
                ALTER TABLE educational_channel_operations
                    ADD CONSTRAINT educational_channel_operations_context_fk
                    FOREIGN KEY(assignment_ref) REFERENCES external_educational_contexts(assignment_ref) NOT VALID;
            END IF;
        END $migration$""")


def reject_contacts(value) -> None:
    if isinstance(value, dict):
        for key, nested in value.items():
            if key.lower() in {
                "email",
                "full_name",
                "display_name",
                "username",
                "telegram_id",
                "telegram_user_id",
                "agent4k_user_id",
                "phone",
                "phone_number",
                "contacts",
            }:
                raise ValueError("EDUCATIONAL_CONTEXT_CONTACT_IDENTITY_FORBIDDEN")
            reject_contacts(nested)
    elif isinstance(value, list):
        for nested in value:
            reject_contacts(nested)


def service_actor(c, organization_id: int) -> int:
    subject = str(uuid5(NAMESPACE_URL, f"4k:telegram-service:{organization_id}"))
    telegram_subjects.resolve(
        c, external_subject_ref=subject, organization_id=organization_id
    )
    owner = telegram_subjects.load(c, subject, organization_id)["runtime_owner_id"]
    c.execute(
        "UPDATE organization_memberships SET role='admin',is_participant=FALSE WHERE organization_id=%s AND user_id=%s",
        (organization_id, owner),
    )
    return int(owner)


def context(c, assignment_ref: str, *, expected_id: int | None = None) -> dict:
    row = c.execute(
        "SELECT * FROM external_educational_contexts WHERE source_system='4k_tg_bot' AND assignment_ref=%s",
        (assignment_ref,),
    ).fetchone()
    if not row or (expected_id is not None and row["id"] != expected_id):
        raise ValueError("EDUCATIONAL_ASSIGNMENT_NOT_FOUND")
    return dict(row)


def _active_context(c, assignment_ref: str, *, expected_id: int | None = None) -> dict:
    row = context(c, assignment_ref, expected_id=expected_id)
    if row["archived_at"] is not None:
        raise ValueError("EDUCATIONAL_CONTEXT_ARCHIVED")
    return row


def _action_context(c, assignment_ref: str, expected_id: int | None) -> dict:
    # Each write phase revalidates the same context under the lock shared with
    # other account writers. Purge can proceed between phases.
    c.execute("SELECT pg_advisory_xact_lock_shared(%s)", (8_044_001,))
    row = _active_context(c, assignment_ref, expected_id=expected_id)
    # Share the recipient lock with preparation and the canonical cancellation.
    c.execute("SELECT pg_advisory_xact_lock(%s)", (row["recipient_user_id"],))
    return _active_context(c, assignment_ref, expected_id=expected_id)


def project_role_for_cycle(c, *, assignment_id: int, profile: dict) -> dict | None:
    """Read only the published role from the snapshot of this exact assignment."""
    if not c.execute(
        "SELECT to_regclass(current_schema()||'.external_educational_contexts') AS relation"
    ).fetchone()["relation"]:
        return None
    row = c.execute(
        """SELECT snapshot_json,snapshot_checksum FROM external_educational_contexts
           WHERE assessment_assignment_id=%s AND source_system='4k_tg_bot'
             AND organization_id=%s AND recipient_user_id=%s""",
        (assignment_id, profile["organization_id"], profile["user_id"]),
    ).fetchone()
    if row is None:
        return None
    snapshot = row["snapshot_json"]
    if checksum(snapshot) != row["snapshot_checksum"]:
        raise ValueError("EDUCATIONAL_CONTEXT_CHECKSUM_MISMATCH")
    role = snapshot["role"]
    if str(role["agent4k_role_profile_version_id"]) != str(profile["role_profile_version_id"]):
        raise ValueError("EDUCATIONAL_CONTEXT_ROLE_PROFILE_MISMATCH")
    definition = role.get("definition", {})
    interactions = definition.get("interactions", [])
    if not isinstance(interactions, list) or any(
        not isinstance(item, str) or not item.strip() for item in interactions
    ):
        raise ValueError("EDUCATIONAL_ROLE_INTERACTIONS_INVALID")
    if not interactions:
        return None
    if checksum(definition) != role["project_role_checksum"]:
        raise ValueError("EDUCATIONAL_ROLE_DEFINITION_CHECKSUM_MISMATCH")
    return {
        "code": role["code"],
        "version": role["project_role_version"],
        "checksum": role["project_role_checksum"],
        "snapshot_checksum": row["snapshot_checksum"],
        "interactions": interactions,
    }


def _compatible_programs(c, row: dict) -> list[dict]:
    snapshot = row["snapshot_json"]
    configuration_id = int(
        str(snapshot["assessment_spec"]["assessment_configuration_ref"]).split(":")[-1]
    )
    role_id = int(snapshot["role"]["agent4k_role_profile_version_id"])
    return c.execute(
        """SELECT p.id,p.code,p.version,p.name,p.assignment_ref,p.definition_checksum,p.source_refs_json
        FROM assessment_program_definitions p JOIN assessment_program_allowed_roles r ON r.program_definition_id=p.id
        WHERE p.status='published' AND p.assessment_configuration_id=%s AND r.role_profile_version_id=%s
        AND p.assignment_ref=%s ORDER BY p.id""",
        (configuration_id, role_id, row["runtime_assignment_ref"]),
    ).fetchall()


def program_options(c, row: dict) -> list[dict]:
    return [
        {key: value for key, value in r.items() if key != "source_refs_json"}
        for r in _compatible_programs(c, row)
        if assessment_programs.allows_new_assignment(r)
    ]


def _read_assignment_assessment(c, assignment_id: int | None, owner_user_id: int) -> dict | None:
    from Api.assessment.assignment import read_assignment

    if assignment_id is None:
        return None
    return read_assignment(c, assignment_id=assignment_id, owner_user_id=owner_user_id)


def prepare(c, *, snapshot: dict, snapshot_checksum: str, organization_id: int) -> dict:
    reject_contacts(snapshot)
    if (
        snapshot.get("schema_version") != 1
        or snapshot.get("kind") != "educational_project_assessment_context"
    ):
        raise ValueError("EDUCATIONAL_CONTEXT_SCHEMA_UNSUPPORTED")
    if checksum(snapshot) != snapshot_checksum:
        raise ValueError("EDUCATIONAL_CONTEXT_CHECKSUM_MISMATCH")
    if set(snapshot.get("participant") or {}) - {"local_ref", "external_subject_ref"}:
        raise ValueError("EDUCATIONAL_CONTEXT_CONTACT_IDENTITY_FORBIDDEN")
    subject = telegram_subjects.load(
        c, snapshot["participant"]["external_subject_ref"], organization_id
    )
    role = load_published_role_profile(
        c, int(snapshot["role"]["agent4k_role_profile_version_id"])
    )
    if role["checksum"] != snapshot["role"]["agent4k_role_profile_checksum"]:
        raise ValueError("EDUCATIONAL_CONTEXT_ROLE_CHECKSUM_MISMATCH")
    spec = snapshot["assessment_spec"]
    selected = next(
        (
            x
            for x in list_published_configurations(c)
            if x["ref"] == spec["assessment_configuration_ref"]
        ),
        None,
    )
    if (
        not selected
        or selected["reference_checksum"] != spec["assessment_configuration_checksum"]
    ):
        raise ValueError("EDUCATIONAL_CONTEXT_CONFIGURATION_UNAVAILABLE")
    ref = snapshot["assignment_ref"]
    c.execute("SELECT pg_advisory_xact_lock(%s)", (subject["runtime_owner_id"],))
    c.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("tg-context:" + ref,)
    )
    previous = c.execute(
        "SELECT * FROM external_educational_contexts WHERE assignment_ref=%s FOR UPDATE",
        (ref,),
    ).fetchone()
    if previous:
        if (previous["snapshot_checksum"] != snapshot_checksum or previous["organization_id"] != organization_id
                or previous["recipient_user_id"] != subject["runtime_owner_id"]):
            raise ValueError("EDUCATIONAL_CONTEXT_ASSIGNMENT_REF_CONFLICT")
        if previous["archived_at"] is not None:
            raise ValueError("EDUCATIONAL_CONTEXT_ARCHIVED")
        if previous["assessment_assignment_id"] is not None and c.execute(
            """SELECT 1 FROM organization_assessment_assignments
               WHERE id=%s AND status='revoked' AND revoked_at IS NOT NULL""",
            (previous["assessment_assignment_id"],),
        ).fetchone():
            raise ValueError("EDUCATIONAL_CONTEXT_ARCHIVED")
    else:
        # A pre-FK orphan must never become the replay record of a new context.
        if c.execute("SELECT 1 FROM educational_channel_operations WHERE assignment_ref=%s LIMIT 1", (ref,)).fetchone():
            raise ValueError("EDUCATIONAL_CONTEXT_ASSIGNMENT_REF_CONFLICT")
        refs = c.execute(
            """SELECT DISTINCT p.assignment_ref,p.source_refs_json FROM assessment_program_definitions p
            JOIN assessment_program_allowed_roles r ON r.program_definition_id=p.id
            WHERE p.status='published' AND p.assessment_configuration_id=%s AND r.role_profile_version_id=%s""",
            (selected["id"], role["id"]),
        ).fetchall()
        refs = {item["assignment_ref"] for item in refs if assessment_programs.allows_new_assignment(item)}
        if len(refs) != 1:
            raise ValueError("EDUCATIONAL_PROGRAM_SCOPE_SELECTION_REQUIRED")
        runtime_ref = next(iter(refs))
        prior = c.execute(
            """SELECT x.id, a.status, a.revoked_at
               FROM external_educational_contexts x
               LEFT JOIN organization_assessment_assignments a ON a.id=x.assessment_assignment_id
               WHERE x.organization_id=%s AND x.recipient_user_id=%s AND x.runtime_assignment_ref=%s
                 AND x.archived_at IS NULL FOR UPDATE OF x""",
            (organization_id, subject["runtime_owner_id"], runtime_ref),
        ).fetchone()
        if prior:
            if prior["status"] != "revoked" or prior["revoked_at"] is None:
                raise ValueError("EDUCATIONAL_CONTEXT_ALREADY_ACTIVE")
            c.execute("UPDATE external_educational_contexts SET archived_at=NOW() WHERE id=%s",
                      (prior["id"],))
        c.execute(
            """INSERT INTO external_educational_contexts(source_system,assignment_ref,organization_id,
            recipient_user_id,external_subject_ref,runtime_assignment_ref,status,snapshot_json,snapshot_checksum)
            VALUES('4k_tg_bot',%s,%s,%s,%s,%s,'awaiting_admission',%s::jsonb,%s)""",
            (
                ref,
                organization_id,
                subject["runtime_owner_id"],
                subject["external_subject_ref"],
                runtime_ref,
                json.dumps(snapshot, ensure_ascii=False),
                snapshot_checksum,
            ),
        )
    row = context(c, ref)
    assignment_id = row["assessment_assignment_id"]
    owner_user_id = row["recipient_user_id"]
    if (assignment_id is not None or row["external_cycle_id"]) and not _read_assignment_assessment(
        c, assignment_id, owner_user_id
    ):
        raise ValueError("ASSIGNMENT_EXECUTION_UNAVAILABLE")
    reasons = []
    binding = None
    c.execute("SELECT id FROM organizations WHERE id=%s FOR SHARE", (organization_id,))
    try:
        binding = assessment_programs.resolve(
            c,
            organization_id=organization_id,
            assignment_ref=row["runtime_assignment_ref"],
            role_profile_version_id=role["id"],
        )
        if int(binding["assessment_configuration_id"]) != selected["id"]:
            raise ValueError("PROGRAM_SOURCE_SELECTION_STALE")
    except ValueError as exc:
        if str(exc) == "PROGRAM_NOT_AVAILABLE_FOR_NEW_ASSIGNMENTS":
            raise
        reasons.append(str(exc))
    readiness = questionnaire_sources.assignment_readiness(
        c, organization_id=organization_id, assignment_ref=row["runtime_assignment_ref"]
    )
    if readiness["status"] != "ready":
        reasons.append("QUESTIONNAIRE_NOT_CONFIRMED")
    if not reasons:
        actor = service_actor(c, organization_id)
        assignment = c.execute(
            """INSERT INTO organization_assessment_assignments(organization_id,recipient_user_id,assignment_ref,
            created_by_user_id,questionnaire_revision_id,status,operation_id,request_fingerprint)
            VALUES(%s,%s,%s,%s,%s,'active',%s,%s)
            ON CONFLICT(organization_id,recipient_user_id,assignment_ref) WHERE status='active' AND revoked_at IS NULL
            DO NOTHING RETURNING id""",
            (
                organization_id,
                owner_user_id,
                row["runtime_assignment_ref"],
                actor,
                readiness["questionnaire_revision_id"],
                "tg:" + snapshot_checksum,
                snapshot_checksum,
            ),
        ).fetchone()
        new_assignment = assignment is not None
        if not new_assignment:
            assignment = c.execute(
                """SELECT id FROM organization_assessment_assignments WHERE organization_id=%s
                AND recipient_user_id=%s AND assignment_ref=%s AND status='active' AND revoked_at IS NULL
                FOR UPDATE""",
                (organization_id, owner_user_id, row["runtime_assignment_ref"]),
            ).fetchone()
            assessment = _read_assignment_assessment(c, assignment["id"], owner_user_id) if assignment else None
            if not assessment:
                raise ValueError("ASSIGNMENT_EXECUTION_UNAVAILABLE")
            if assessment["program"]["checksum"] != binding["definition_checksum"]:
                raise ValueError("ASSESSMENT_ASSIGNMENT_PROGRAM_FROZEN")
        assignment_id = assignment["id"]
        assessment_assignment_sources.bind(
            c,
            assignment_id=assignment_id,
            organization_id=organization_id,
            configuration_id=selected["id"],
            role_version_id=role["id"],
            questionnaire_revision_id=readiness["questionnaire_revision_id"],
            actor_user_id=actor,
            operation_id="tg:" + snapshot_checksum,
            program_binding=binding,
            new_assignment=new_assignment,
        )
        if new_assignment and not _read_assignment_assessment(c, assignment_id, owner_user_id):
            raise ValueError("ASSIGNMENT_EXECUTION_UNAVAILABLE")
        c.execute(
            "UPDATE external_educational_contexts SET assessment_assignment_id=%s WHERE id=%s",
            (assignment_id, row["id"]),
        )
    scope = None
    if not reasons:
        try:
            scope = acquaintance.preparation_scope(c, user_id=owner_user_id)
            if scope is not None and scope.get("assignment_id") != assignment_id:
                raise ValueError("ASSESSMENT_PROFILE_SCOPE_MISMATCH")
        except ValueError as exc:
            scope = None
            reasons.append(str(exc))
    return {
        "operation_id": "telegram-context:" + str(row["id"]),
        "context_id": row["id"],
        "status": "preparing" if scope else "awaiting_admission",
        "organization_id": organization_id,
        "assignment_id": assignment_id,
        "assignment_ref": ref,
        "reasons": reasons,
        "cycle_id": row["external_cycle_id"],
        "preparation_request": scope,
        "recipient_user_id": owner_user_id,
    }


def _require_completed_repeat_source(c, previous: dict) -> None:
    from Api.assessment import assignment, results

    assignment_id = previous["assessment_assignment_id"]
    assessment = None
    if assignment.schema_available(c):
        assessment = c.execute(
            "SELECT assessment_id,owner_user_id FROM assessments WHERE assignment_id=%s FOR UPDATE",
            (assignment_id,),
        ).fetchone()
    if assessment is not None:
        if assessment["owner_user_id"] != previous["recipient_user_id"]:
            raise ValueError("EDUCATIONAL_REPEAT_SCOPE_MISMATCH")
        if not results.has_saved_completion(c, assessment["assessment_id"]):
            raise ValueError("EDUCATIONAL_PREVIOUS_ASSIGNMENT_NOT_CALCULATED")
        return

    # Compatibility for the operator's historical generation change only.
    cycles = c.execute(
        """SELECT owner_user_id,organization_id,status,started_at
           FROM m5_cycles WHERE assignment_id=%s FOR UPDATE""",
        (assignment_id,),
    ).fetchall()
    if not cycles or any(
        row["status"] != "calculated" or row["started_at"] is None
        or row["owner_user_id"] != previous["recipient_user_id"]
        or row["organization_id"] != previous["organization_id"]
        for row in cycles
    ):
        raise ValueError("EDUCATIONAL_PREVIOUS_ASSIGNMENT_NOT_CALCULATED")


def repeat_completed_assignment(
    c,
    *,
    organization_id: int,
    previous_ref: str,
    snapshot: dict,
    snapshot_checksum: str,
) -> dict:
    """Archive the previous Telegram generation and issue its replacement atomically."""
    with c.transaction():
        c.execute("SELECT pg_advisory_xact_lock_shared(%s)", (8_044_001,))
        previous = context(c, previous_ref)
        c.execute("SELECT pg_advisory_xact_lock(%s)", (previous["recipient_user_id"],))
        previous = context(c, previous_ref)
        project = previous["snapshot_json"].get("project") or {}
        next_project = snapshot.get("project") or {}
        subject_ref = (snapshot.get("participant") or {}).get("external_subject_ref")
        next_ref = snapshot.get("assignment_ref")
        if (
            previous["organization_id"] != organization_id
            or str(previous["external_subject_ref"]) != subject_ref
            or not project.get("code")
            or project.get("code") != next_project.get("code")
            or not project.get("local_ref")
            or project.get("local_ref") != next_project.get("local_ref")
            or not next_ref
            or next_ref == previous_ref
            or not previous["assessment_assignment_id"]
        ):
            raise ValueError("EDUCATIONAL_REPEAT_SCOPE_MISMATCH")

        assignment_id = previous["assessment_assignment_id"]
        actor_id = service_actor(c, organization_id)
        operation_id = "tg-repeat:" + checksum({
            "previous": previous_ref, "next": next_ref, "checksum": snapshot_checksum,
        })
        if previous["archived_at"] is None:
            # Match the runtime's lock order: assignment before Assessment.
            active = c.execute(
                """SELECT 1 FROM organization_assessment_assignments
                   WHERE id=%s AND organization_id=%s AND recipient_user_id=%s
                     AND assignment_ref=%s AND status='active' AND revoked_at IS NULL FOR UPDATE""",
                (assignment_id, organization_id, previous["recipient_user_id"], previous["runtime_assignment_ref"]),
            ).fetchone()
            if active is None:
                raise ValueError("EDUCATIONAL_PREVIOUS_ASSIGNMENT_NOT_ACTIVE")
            _require_completed_repeat_source(c, previous)
            c.execute("UPDATE organization_assessment_assignments SET status='archived' WHERE id=%s",
                      (assignment_id,))
            c.execute(
                """INSERT INTO organization_assessment_assignment_audit
                   (organization_id,assignment_id,recipient_user_id,actor_user_id,
                    operation_id,previous_status,new_status)
                   VALUES(%s,%s,%s,%s,%s,'active','archived')""",
                (organization_id, assignment_id, previous["recipient_user_id"], actor_id, operation_id),
            )
            c.execute("UPDATE external_educational_contexts SET archived_at=NOW() WHERE id=%s",
                      (previous["id"],))
        elif not c.execute(
            """SELECT 1 FROM organization_assessment_assignment_audit
               WHERE organization_id=%s AND actor_user_id=%s AND operation_id=%s
                 AND assignment_id=%s AND new_status='archived'""",
            (organization_id, actor_id, operation_id, assignment_id),
        ).fetchone():
            raise ValueError("EDUCATIONAL_CONTEXT_ARCHIVED")

        result = prepare(c, snapshot=snapshot, snapshot_checksum=snapshot_checksum,
                         organization_id=organization_id)
        current = context(c, next_ref)
        new_assignment = c.execute(
            """SELECT request_fingerprint FROM organization_assessment_assignments
               WHERE id=%s AND status='active' AND revoked_at IS NULL""",
            (result["assignment_id"],),
        ).fetchone()
        if (
            not new_assignment
            or new_assignment["request_fingerprint"] != snapshot_checksum
            or result["assignment_id"] == assignment_id
            or current["runtime_assignment_ref"] != previous["runtime_assignment_ref"]
        ):
            raise ValueError("EDUCATIONAL_NEXT_ASSIGNMENT_NOT_READY")
        return result


def preview_project_context(c, *, assignment_ref: str, terms: dict) -> dict:
    """Adapt the frozen project to existing Questionnaire, never a company fixture.

    Purpose/usage/case rules are supplied and approved by the project owner;
    there is no embedded substantive default in this adapter.
    """
    row = _active_context(c, assignment_ref)
    snapshot = row["snapshot_json"]
    project, course = snapshot["project"], snapshot["course"]
    activity = {
        key: project[key]
        for key in (
            "code",
            "business_problem",
            "expected_result",
            "description",
            "stages",
        )
    }
    activity["course"] = course
    answers = {
        "C01": {
            "name": project["name"],
            "organization_type": terms["context_type"],
            "industry": course["name"],
            "activity_description": json.dumps(activity, ensure_ascii=False),
        },
        "C02a": {"participant_text": terms["purpose"]},
        "C03": {"participant_text": terms["results_usage"]},
        "C17": {
            "case_reality_level": terms["case_reality_level"],
            "organization_name_usage_rules": terms["name_usage_rules"],
        },
        "C21": {"organizer": project["name"]},
    }
    preview = questionnaire_sources.save_preview(
        c,
        organization_id=row["organization_id"],
        assignment_ref=row["runtime_assignment_ref"],
        channel="external_form",
        template_variant="corporate",
        template_version="0.2",
        answers=answers,
        raw_text=None,
        uploaded_by=service_actor(c, row["organization_id"]),
        source_author="project-snapshot:" + row["snapshot_checksum"],
        idempotency_key="tg-project:"
        + checksum({"snapshot": row["snapshot_checksum"], "terms": terms}),
    )
    return {
        "revision_id": preview["id"],
        "preview_checksum": checksum(dict(preview["answers_json"])),
        "project_snapshot_checksum": row["snapshot_checksum"],
        "preview": questionnaire_sources.public_revision(preview),
    }


def confirm_project_context(
    c, *, assignment_ref: str, revision_id: int, preview_checksum: str
) -> dict:
    row = _active_context(c, assignment_ref)
    preview = c.execute(
        """SELECT * FROM questionnaire_response_revisions
        WHERE id=%s AND organization_id=%s AND assignment_ref=%s
        AND source_author=%s FOR UPDATE""",
        (
            revision_id,
            row["organization_id"],
            row["runtime_assignment_ref"],
            "project-snapshot:" + row["snapshot_checksum"],
        ),
    ).fetchone()
    if not preview or checksum(dict(preview["answers_json"])) != preview_checksum:
        raise ValueError("PROJECT_CONTEXT_PREVIEW_MISMATCH")
    confirmed = questionnaire_sources.confirm(
        c,
        revision_id=revision_id,
        organization_id=row["organization_id"],
        confirmed_by=service_actor(c, row["organization_id"]),
    )
    return {
        "revision_id": confirmed["id"],
        "status": confirmed["status"],
        "project_snapshot_checksum": row["snapshot_checksum"],
    }


def connect_program(
    c, *, assignment_ref: str, program_definition_id: int, operation_id: str
) -> dict:
    row = _active_context(c, assignment_ref)
    if program_definition_id not in {x["id"] for x in _compatible_programs(c, row)}:
        raise ValueError("EDUCATIONAL_CONTEXT_PROGRAM_NOT_COMPATIBLE")
    value = assessment_programs.connect(
        c,
        organization_id=row["organization_id"],
        program_definition_id=program_definition_id,
        actor_user_id=service_actor(c, row["organization_id"]),
        operation_id=operation_id,
    )
    return {
        "program_definition_id": program_definition_id,
        "program_code": value["program_code"],
        "program_version": value["program_version"],
        "status": "connected",
    }


def _channel_action_id(*values: object) -> str:
    material = ":".join(str(value or "") for value in values)
    return "channel-action:" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]


def _channel_request(
    *, assignment_ref: str, action_id: str, expected_revision: int, action_input: dict
) -> tuple[dict, str]:
    request = {
        "assignment_ref": assignment_ref,
        "action_id": action_id,
        "expected_revision": int(expected_revision),
        "input": action_input,
    }
    return request, checksum(request)


def _reserve_channel_operation(
    connection,
    *,
    assignment_ref: str,
    idempotency_key: str,
    request: dict,
    request_checksum: str,
    execution: dict,
) -> dict:
    inserted = connection.execute(
        """INSERT INTO educational_channel_operations(
             assignment_ref,idempotency_key,request_checksum,request_json,execution_json,status)
           VALUES(%s,%s,%s,%s::jsonb,%s::jsonb,'processing')
           ON CONFLICT(assignment_ref,idempotency_key) DO NOTHING RETURNING *""",
        (
            assignment_ref,
            idempotency_key,
            request_checksum,
            json.dumps(request, ensure_ascii=False),
            json.dumps(execution, ensure_ascii=False),
        ),
    ).fetchone()
    row = (
        inserted
        or connection.execute(
            """SELECT * FROM educational_channel_operations
           WHERE assignment_ref=%s AND idempotency_key=%s FOR UPDATE""",
            (assignment_ref, idempotency_key),
        ).fetchone()
    )
    if row is None or str(row["request_checksum"]) != request_checksum:
        raise ValueError("IDEMPOTENCY_CONFLICT")
    return dict(row)


def _complete_channel_operation(connection, *, operation_id: int, result: dict) -> None:
    connection.execute(
        """UPDATE educational_channel_operations
           SET status='completed',result_json=%s::jsonb,completed_at=COALESCE(completed_at,NOW())
           WHERE id=%s""",
        (json.dumps(result, ensure_ascii=False), operation_id),
    )


def read_channel_state(connection, *, assignment_ref: str) -> dict:
    """Return a participant-safe, read-only projection for the Telegram channel."""
    context = connection.execute(
        """SELECT *
           FROM external_educational_contexts
           WHERE source_system='4k_tg_bot' AND assignment_ref=%s""",
        (assignment_ref,),
    ).fetchone()
    if context is None:
        raise ValueError("EDUCATIONAL_ASSIGNMENT_NOT_FOUND")

    base = {
        "schema_version": 1,
        "assignment_ref": str(context["assignment_ref"]),
        "cycle_id": str(context["external_cycle_id"])
        if context["external_cycle_id"]
        else None,
        "revision": 0,
        "next_action": None,
        "progress": None,
    }
    if context["archived_at"] is not None:
        return {**base, "state": "historical"}
    assignment_id = context["assessment_assignment_id"]
    assessment = _read_assignment_assessment(connection, assignment_id, int(context["recipient_user_id"]))
    if assessment and assessment['status']!='awaiting_profile':
        from Api.assessment import runtime as execution
        view=execution.read(connection,assessment['assessment_id'],int(context['recipient_user_id']))
        situation=view['current_situation']
        revision=int(checksum({'state':view['state'],'position':view['position'],
            'situation_id':situation['situation_id'] if situation else None,
            'revision':situation['revision'] if situation else 0,
            'history_count':len(situation['history']) if situation else 0,
            'pending':view['pending_action']})[:7],16)
        commands=[]
        if view['state']=='planned':commands=['prepare']
        elif view['state'] in {'ready','preparing','waiting','between'}:commands=['start' if view['position']==0 else 'next']
        elif view['state']=='active' and not view['pending_action']:commands=['turn','submit']
        if view['pending_action'] and view['pending_action']['state']=='failed' or situation and situation['state']=='failed':commands=['retry']
        if view['state']!='collection_closed':commands.append('finish')
        action={'action_id':_channel_action_id(assignment_ref,revision,'assessment_command',checksum(commands)),
            'type':'assessment_command','presentation':{'participant_payload':view,'trace':None,
                'input':{'kind':'assessment_command','required':True,'commands':commands}}} if commands else None
        return {**base,'cycle_id':None,'assessment':assessment,'runtime':view,'revision':revision,
            'state':'action_required' if action else 'waiting_for_result','next_action':action,
            'progress':{'status':view['state'],'completed':view['position'],'required':view['planned_total'],
                        'remaining':max(0,view['planned_total']-view['position']),'next_available_at':None}}
    if base["cycle_id"]:
        return {**base, "state": "historical"}
    if not assessment:
        return {**base, "state": "awaiting_admission",
                **({"reasons": ["ASSIGNMENT_EXECUTION_UNAVAILABLE"]} if assignment_id is not None else {})}
    return _read_acquaintance_channel_state(connection, assignment_ref=assignment_ref,
        runtime_ref=str(context["runtime_assignment_ref"]), assignment_id=assignment_id,
        user_id=int(context["recipient_user_id"]), base=base)


def _require_current_action(
    connection, *, assignment_ref: str, action_id: str, expected_revision: int
) -> dict:
    state = read_channel_state(connection, assignment_ref=assignment_ref)
    if int(state["revision"]) != int(expected_revision):
        raise ValueError("STALE_CHANNEL_REVISION")
    action = state.get("next_action")
    if not action or str(action["action_id"]) != action_id:
        raise ValueError("ACTION_NOT_CURRENT")
    return state


def _apply_channel_action(
    connection_factory,
    *,
    assignment_ref: str,
    action_id: str,
    expected_revision: int,
    action_input: dict,
    idempotency_key: str,
    expected_context_id: int | None = None,
) -> dict:
    """Apply a channel command with durable replay before checking mutable state."""
    request, request_checksum = _channel_request(
        assignment_ref=assignment_ref,
        action_id=action_id,
        expected_revision=expected_revision,
        action_input=action_input,
    )
    with connection_factory() as connection:
        owner_context = _action_context(connection, assignment_ref, expected_context_id)
        context_id = owner_context["id"]
        prior = connection.execute(
            """SELECT * FROM educational_channel_operations
               WHERE assignment_ref=%s AND idempotency_key=%s FOR UPDATE""",
            (assignment_ref, idempotency_key),
        ).fetchone()
        if prior is not None:
            if str(prior["request_checksum"]) != request_checksum:
                raise ValueError("IDEMPOTENCY_CONFLICT")
            if prior["status"] == "completed":
                return dict(prior["result_json"])
            execution = dict(prior["execution_json"])
        else:
            state = _require_current_action(
                connection,
                assignment_ref=assignment_ref,
                action_id=action_id,
                expected_revision=expected_revision,
            )
            action = state["next_action"]
            cycle_id = str(state["cycle_id"]) if state["cycle_id"] else None
            action_type = str(action["type"])
            execution = {
                "action_type": action_type,
                "user_id": int(owner_context["recipient_user_id"]),
                "runtime_assignment_ref": str(owner_context["runtime_assignment_ref"]),
                "cycle_id": cycle_id,
                "input": action_input,
            }
            if action_type=='assessment_command':
                allowed=action['presentation']['input']['commands']
                if action_input.get('command') not in allowed:raise ValueError('ACTION_INPUT_INVALID')
                execution['assessment_id']=state['assessment']['assessment_id']
                execution['assessment_revision']=(state['runtime']['current_situation'] or {}).get('revision')
                execution['assessment_position']=state['runtime']['position']
                execution['situation_id']=(state['runtime']['current_situation'] or {}).get('situation_id')
            elif not cycle_id:
                payload = action["presentation"]["participant_payload"] or {}
                if action_type == "acquaintance_consent":
                    if action_input.get("kind") != "confirm":
                        raise ValueError("ACTION_INPUT_INVALID")
                    execution["consent_version"] = int(payload["consent_version"])
                elif action_type == "acquaintance_answer":
                    if (
                        action_input.get("kind") != "text"
                        or not str(action_input.get("text") or "").strip()
                    ):
                        raise ValueError("ACTION_INPUT_INVALID")
                    execution["question_index"] = int(payload["question_index"])
                    execution["content"] = str(action_input["text"]).strip()
                elif action_type in {
                    "personalized_profile_resolve",
                    "acquaintance_confirm",
                }:
                    if action_input.get("kind") != "confirm":
                        raise ValueError("ACTION_INPUT_INVALID")
                else:
                    raise ValueError("ACTION_NOT_CURRENT")
            else:
                raise ValueError("ACTION_NOT_CURRENT")
            operation = _reserve_channel_operation(
                connection,
                assignment_ref=assignment_ref,
                idempotency_key=idempotency_key,
                request=request,
                request_checksum=request_checksum,
                execution=execution,
            )
            execution = dict(operation["execution_json"])
            connection.commit()

    action_type = str(execution["action_type"])
    user_id = int(execution["user_id"])
    runtime_ref = str(execution["runtime_assignment_ref"])
    cycle_id = execution.get("cycle_id")
    if action_type=='assessment_command':
        from Api.assessment import runtime as runner
        with connection_factory() as connection:
            _action_context(connection, assignment_ref, context_id)
            value=execution['input'];identity=execution['assessment_id']
            if value['command']=='prepare':runner.prepare(connection,identity,user_id)
            else:runner.command(connection,identity,user_id,'telegram:'+idempotency_key,{
                'kind':value['command'],'expected_position':execution['assessment_position'],'situation_id':execution['situation_id'],'expected_revision':execution['assessment_revision'],
                'text':value.get('text',''),**({'recipients':value['recipients']} if 'recipients' in value else {})})
        from Api.assessment.worker import dispatcher
        dispatcher.notify()
    elif not cycle_id:
        with connection_factory() as connection:
            owner_context = _action_context(connection, assignment_ref, context_id)
            assignment_id = owner_context["assessment_assignment_id"]
            if not _read_assignment_assessment(connection, assignment_id, user_id):
                raise ValueError("ASSIGNMENT_EXECUTION_UNAVAILABLE")
            readiness = acquaintance.early_readiness(connection, user_id=user_id)
            if readiness.get("assignment_id") != assignment_id or readiness.get("assignment_ref") != runtime_ref:
                raise ValueError("ACTION_NOT_CURRENT")
            if action_type == "acquaintance_consent":
                acquaintance.accept_consent(
                    connection,
                    user_id=user_id,
                    version=int(execution["consent_version"]),
                )
            elif action_type == "acquaintance_answer":
                question_index = int(execution["question_index"])
                acquaintance.save_answers(
                    connection,
                    user_id=user_id,
                    answers={f"answer_{question_index}": str(execution["content"])},
                    confirm=False,
                )
            elif action_type == "acquaintance_confirm":
                saved = acquaintance.read_state(connection, user_id=user_id)["state"]
                acquaintance.save_answers(
                    connection,
                    user_id=user_id,
                    answers=dict(saved["answers_json"]),
                    confirm=True,
                )
            elif action_type == "personalized_profile_resolve":
                acquaintance.resolve_confirmed_profile(connection, user_id=user_id)
            connection.commit()
    else:
        raise ValueError("ACTION_NOT_CURRENT")

    if not cycle_id and action_type!='assessment_command':
        refresh(connection_factory, assignment_ref, expected_context_id=context_id)
    with connection_factory() as connection:
        _action_context(connection, assignment_ref, context_id)
        result = read_channel_state(connection, assignment_ref=assignment_ref)
        operation = connection.execute(
            """SELECT id,request_checksum,status,result_json FROM educational_channel_operations
               WHERE assignment_ref=%s AND idempotency_key=%s FOR UPDATE""",
            (assignment_ref, idempotency_key),
        ).fetchone()
        if operation is None or str(operation["request_checksum"]) != request_checksum:
            raise ValueError("IDEMPOTENCY_CONFLICT")
        if operation["status"] == "completed":
            return dict(operation["result_json"])
        result = jsonable_encoder(result)
        _complete_channel_operation(
            connection, operation_id=int(operation["id"]), result=result
        )
        connection.commit()
        return result


def preparation_key(row: dict) -> str:
    return (
        "telegram-prepare:" + str(row["id"]) + ":" + str(row["snapshot_checksum"])[:16]
    )


def _read_acquaintance_channel_state(
    connection, *, assignment_ref: str, runtime_ref: str, assignment_id: int, user_id: int, base: dict
) -> dict:
    value = acquaintance.read_state(connection, user_id=user_id)
    readiness = value["readiness"]
    if (readiness["status"] != "ready" or readiness.get("assignment_id") != assignment_id
            or readiness.get("assignment_ref") != runtime_ref):
        return {**base, "state": "awaiting_admission"}
    saved = value["state"]
    briefing = readiness["briefing"]
    answers = dict(saved.get("answers_json") or {})
    revision = int(saved.get("current_step") or 0) + len(answers)
    if not saved.get("consent_accepted_at"):
        kind = "acquaintance_consent"
        payload = {
            key: briefing[key]
            for key in (
                "purpose",
                "organizer",
                "results_usage",
                "consent_text",
                "consent_version",
            )
            if key in briefing
        }
        if "result_recipients" in briefing:
            payload["result_recipients"] = briefing["result_recipients"]
        input_kind = "confirm"
    else:
        missing = next(
            (i for i in (1, 2, 3) if not str(answers.get(f"answer_{i}") or "").strip()),
            None,
        )
        if missing:
            kind = "acquaintance_answer"
            input_kind = "text"
            payload = {
                "question_index": missing,
                "question": briefing["questions"][missing - 1],
            }
        elif not saved.get("answers_confirmed_at"):
            kind = "acquaintance_confirm"
            input_kind = "confirm"
            payload = {"answers": answers}
        elif value["late_readiness"]["status"] != "ready_to_prepare":
            kind = "personalized_profile_resolve"
            input_kind = "confirm"
            payload = {"answers_confirmed": True}
        else:
            # A distinct explicit action requests canonical preparation after the
            # participant has confirmed their profile; it may invoke the provider.
            kind = "personalized_profile_resolve"
            input_kind = "confirm"
            payload = {"profile_confirmed": True}
    return {
        **base,
        "state": "action_required",
        "revision": revision,
        "next_action": {
            "action_id": _channel_action_id(
                assignment_ref, revision, kind, checksum(answers)
            ),
            "type": kind,
            "presentation": {
                "participant_payload": payload,
                "trace": None,
                "input": {"kind": input_kind, "required": True},
            },
        },
    }


def refresh(factory, assignment_ref: str, *, expected_context_id: int | None = None) -> dict:
    from Api.assessment.assignment import prepare_assignment

    with factory() as c:
        row = _action_context(c, assignment_ref, expected_context_id)
        value = prepare(c, snapshot=dict(row["snapshot_json"]),
            snapshot_checksum=row["snapshot_checksum"], organization_id=row["organization_id"])
        scope = value.pop("preparation_request", None)
        owner = value.pop("recipient_user_id")
        value.pop("context_id")
        if scope:
            assessment = prepare_assignment(c, assignment_id=value["assignment_id"], owner_user_id=int(owner))
            value.update(assessment=assessment, cycle_id=None, status=assessment["status"], reasons=[])
        c.commit()
    return value


def apply_channel_action(connection_factory, *, assignment_ref: str, **kwargs) -> dict:
    # Serialize different keys for the same assignment too. The durable replay
    # still lives in educational_channel_operations and survives process restart.
    with connection_factory() as lock:
        lock.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            ("tg-channel-action:" + assignment_ref,),
        )
        return _apply_channel_action(
            connection_factory, assignment_ref=assignment_ref, **kwargs
        )
