"""Addressed removal of historical assignment and connection rows during LEGACY-04."""

from dataclasses import dataclass
from hashlib import sha256

from psycopg import sql

from Api import assessment_programs
from Api.pilot_plan_admission import CONTRACT, validate_program


_ASSIGNMENTS = "organization_assessment_assignments"
_CONNECTIONS = "organization_assessment_program_connections"
_BINDINGS = "organization_assessment_source_bindings"
_CYCLES = "m5_cycles"

# Lock all the sources used to prove membership, including the JSON references
# without foreign keys. The coordinator also fences old workers and processes.
_EVIDENCE_TABLES = frozenset({
    _ASSIGNMENTS, _CONNECTIONS, _BINDINGS, _CYCLES,
    "assessments", "assessment_configurations", "assessment_personalized_profiles",
    "assessment_program_definitions", "assessment_program_allowed_roles", "assessment_problem_outbox",
    "internal_cycle_review_runs", "organization_assessment_assignment_audit",
    "organization_assessment_assignment_operations", "organization_assessment_assignment_operation_results",
    "organization_assessment_cancellation_operations", "organization_invitations", "users",
    "participant_acquaintance_confirmations", "participant_acquaintance_scope_states",
    "participant_acquaintance_states", "participant_data_issue_reports", "preparation_observations",
    "questionnaire_response_revisions",
})
_TELEGRAM = frozenset({"external_educational_contexts", "educational_channel_operations",
                       "telegram_assessment_subjects"})
_TARGET_FOREIGN_KEYS = {
    (_ASSIGNMENTS, _CYCLES, ("assignment_id",), ("id",)),
    (_ASSIGNMENTS, "assessments", ("assignment_id",), ("id",)),
    (_ASSIGNMENTS, _BINDINGS, ("assignment_id",), ("id",)),
    (_ASSIGNMENTS, "organization_assessment_assignment_audit", ("assignment_id",), ("id",)),
    (_ASSIGNMENTS, "organization_assessment_cancellation_operations", ("assignment_id",), ("id",)),
    (_ASSIGNMENTS, "internal_cycle_review_runs", ("assignment_id",), ("id",)),
    (_ASSIGNMENTS, "external_educational_contexts", ("assessment_assignment_id",), ("id",)),
}
_SOURCE_FIELDS = {"methodology_version_id", "scenario_version_id", "prompt_bundle_checksum"}
_BINDING_TRIGGER = "assignment_source_binding_immutable"


class CleanupBlocked(ValueError):
    pass


@dataclass(frozen=True)
class HistoricalAssignment:
    id: int
    organization_id: int
    recipient_user_id: int
    assignment_ref: str
    operation_id: str
    request_fingerprint: str
    binding_ids: tuple[int, ...]
    profile_ids: tuple[int, ...]


@dataclass(frozen=True)
class HistoricalConnection:
    id: int
    organization_id: int
    program_definition_id: int
    definition_checksum: str
    operation_id: str
    request_fingerprint: str


@dataclass(frozen=True)
class CleanupPlan:
    transaction_id: str
    assignments: tuple[HistoricalAssignment, ...]
    connections: tuple[HistoricalConnection, ...]


def _reference_exists(connection, query, params):
    return connection.execute(query, params).fetchone() is not None


def _check_foreign_keys(connection, *, expect_cycles):
    references = connection.execute("""
        SELECT parent.relname AS parent, child.relname AS child, ns.nspname AS child_schema,
               ARRAY(SELECT a.attname FROM unnest(fk.conkey) WITH ORDINALITY AS k(num, pos)
                     JOIN pg_attribute a ON a.attrelid=fk.conrelid AND a.attnum=k.num ORDER BY k.pos) AS columns,
               ARRAY(SELECT a.attname FROM unnest(fk.confkey) WITH ORDINALITY AS k(num, pos)
                     JOIN pg_attribute a ON a.attrelid=fk.confrelid AND a.attnum=k.num ORDER BY k.pos) AS targets,
               fk.convalidated
        FROM pg_constraint fk
        JOIN pg_class parent ON parent.oid=fk.confrelid
        JOIN pg_class child ON child.oid=fk.conrelid
        JOIN pg_namespace ns ON ns.oid=child.relnamespace
        WHERE fk.contype='f' AND fk.confrelid=ANY(%s::regclass[])
        """, ([f"public.{name}" for name in (_ASSIGNMENTS, _CONNECTIONS, _BINDINGS)],)).fetchall()
    known = _TARGET_FOREIGN_KEYS - (set() if expect_cycles else {(_ASSIGNMENTS, _CYCLES, ("assignment_id",), ("id",))})
    for row in references:
        signature = (row["parent"], row["child"], tuple(row["columns"]), tuple(row["targets"]))
        if row["child_schema"] != "public" or not row["convalidated"] or signature not in known:
            raise CleanupBlocked("LEGACY04_AC8_UNEXPECTED_FOREIGN_KEY")
    if expect_cycles and not any(row["child"] == _CYCLES for row in references):
        raise CleanupBlocked("LEGACY04_AC8_MISSING_CYCLE_PROVENANCE_FK")


def _lock_evidence(connection):
    connection.execute("SET LOCAL lock_timeout = '2s'")
    connection.execute("SET LOCAL statement_timeout = '20s'")
    connection.execute("SELECT pg_advisory_xact_lock(8044001)")
    available = {row["name"] for row in connection.execute("""
        SELECT name FROM unnest(%s::text[]) names(name)
        WHERE to_regclass('public.' || name) IS NOT NULL
        """, (sorted(_EVIDENCE_TABLES | _TELEGRAM),)).fetchall()}
    telegram = _TELEGRAM & available
    if not _EVIDENCE_TABLES <= available or telegram not in (frozenset(), _TELEGRAM):
        raise CleanupBlocked("LEGACY04_AC8_INCOMPLETE_SOURCE_SCHEMA")
    connection.execute(sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(sql.SQL(", ").join(
        sql.Identifier("public", name) for name in sorted(available)
    )))
    return bool(telegram)


def _assert_legacy_cycles(connection, assignment):
    cycles = connection.execute("""
        SELECT c.owner_user_id, c.organization_id, c.usage_scope, c.profile_ref_json,
               p.id AS profile_id, p.user_id AS profile_owner, p.organization_id AS profile_organization,
               p.checksum AS profile_checksum, p.assessment_configuration_id, p.role_profile_version_id
        FROM public.m5_cycles c
        LEFT JOIN public.assessment_personalized_profiles p ON p.id=c.personalized_profile_id
        WHERE c.assignment_id=%s ORDER BY c.id
        """, (assignment["id"],)).fetchall()
    owner_scope = (assignment["recipient_user_id"], assignment["organization_id"])
    for cycle in cycles:
        ref = cycle["profile_ref_json"]
        # Match the saved reference emitted by the old M5 Cycle writer.
        expected_profile = f'assessment_personalized_profiles:{cycle["profile_id"]}'
        if (cycle["usage_scope"] != "assessment"
                or (cycle["owner_user_id"], cycle["organization_id"]) != owner_scope
                or (cycle["profile_owner"], cycle["profile_organization"]) != owner_scope
                or not isinstance(ref, dict) or ref.get("id") != expected_profile or ref.get("version") != "1"
                or not cycle["profile_checksum"] or ref.get("checksum") != cycle["profile_checksum"]):
            raise CleanupBlocked("LEGACY04_AC8_LEGACY_CYCLE_SCOPE_MISMATCH")
    if not cycles:
        raise CleanupBlocked("LEGACY04_AC8_UNPROVEN_ASSIGNMENT")
    return cycles


def _protected_assignment(connection, assignment, telegram, retired_review_runs, retired_observation_ids):
    pk = assignment["id"]
    if telegram and _reference_exists(connection, """
        SELECT 1 FROM public.external_educational_contexts
        WHERE assessment_assignment_id=%s OR
              (organization_id, recipient_user_id, runtime_assignment_ref)=(%s,%s,%s)
        LIMIT 1
        """, (pk, assignment["organization_id"], assignment["recipient_user_id"], assignment["assignment_ref"])):
        return True
    return _reference_exists(connection, """
        SELECT 1 FROM public.internal_cycle_review_runs WHERE assignment_id=%(id)s
            AND run_no<>ALL(%(retired_review_runs)s::text[])
        UNION ALL SELECT 1 FROM public.organization_assessment_assignment_audit WHERE assignment_id=%(id)s
        UNION ALL SELECT 1 FROM public.organization_assessment_cancellation_operations WHERE assignment_id=%(id)s
        UNION ALL SELECT 1 FROM public.participant_data_issue_reports WHERE assignment_id=%(id)s
        UNION ALL SELECT 1 FROM public.participant_acquaintance_confirmations WHERE answers_json->>'assignment_id'=%(id)s::text
        UNION ALL SELECT 1 FROM public.assessment_problem_outbox WHERE payload->>'assignment_id'=%(id)s::text
        UNION ALL SELECT 1 FROM public.preparation_observations WHERE scope_json->>'assignment_id'=%(id)s::text
            AND id<>ALL(%(retired_observation_ids)s::bigint[])
        UNION ALL SELECT 1 FROM public.organization_assessment_assignment_operation_results
            WHERE result_json->'items' @> jsonb_build_array(jsonb_build_object('assignment_id', %(id)s::bigint))
        UNION ALL SELECT 1 FROM public.organization_assessment_assignment_operations
            WHERE (organization_id, actor_user_id, operation_id)=(%(organization_id)s,%(created_by_user_id)s,%(operation_id)s)
        UNION ALL SELECT 1 FROM public.participant_acquaintance_states
            WHERE (user_id, organization_id, assignment_ref)=(%(recipient_user_id)s,%(organization_id)s,%(assignment_ref)s)
        UNION ALL SELECT 1 FROM public.participant_acquaintance_scope_states
            WHERE (user_id, organization_id, assignment_ref)=(%(recipient_user_id)s,%(organization_id)s,%(assignment_ref)s)
        UNION ALL SELECT 1 FROM public.organization_invitations i JOIN public.users u ON u.id=%(recipient_user_id)s
            WHERE i.organization_id=%(organization_id)s AND i.assignment_ref=%(assignment_ref)s
              AND lower(i.recipient_email)=lower(u.email) AND i.revoked_at IS NULL AND i.used_at IS NULL
        LIMIT 1
        """, {**assignment, "retired_review_runs": retired_review_runs,
              "retired_observation_ids": retired_observation_ids})


def _assignment_plan(connection, telegram, retired_review_runs, retired_observation_ids):
    rows = connection.execute("""
        SELECT a.id, a.organization_id, a.recipient_user_id, a.assignment_ref, a.operation_id,
               a.request_fingerprint, a.created_by_user_id, a.questionnaire_revision_id,
               q.organization_id AS questionnaire_org, q.assignment_ref AS questionnaire_ref
        FROM public.organization_assessment_assignments a
        LEFT JOIN public.questionnaire_response_revisions q ON q.id=a.questionnaire_revision_id
        WHERE a.status='active' AND a.revoked_at IS NULL
          AND NOT EXISTS (SELECT 1 FROM public.assessments x WHERE x.assignment_id=a.id)
        ORDER BY a.id
        """).fetchall()
    for row in rows:
        if _protected_assignment(connection, row, telegram, retired_review_runs, retired_observation_ids):
            raise CleanupBlocked("LEGACY04_AC8_ASSIGNMENT_HAS_PROTECTED_DEPENDENCY")
        source_scope = (row["organization_id"], row["assignment_ref"])
        if (row["questionnaire_revision_id"] is not None
                and (row["questionnaire_org"], row["questionnaire_ref"]) != source_scope):
            raise CleanupBlocked("LEGACY04_AC8_ASSIGNMENT_SOURCE_SCOPE_MISMATCH")
        cycles = _assert_legacy_cycles(connection, row)
        old_profile_sources = {(cycle["assessment_configuration_id"], cycle["role_profile_version_id"])
                               for cycle in cycles}
        bindings = connection.execute("""
            SELECT b.id, b.assessment_configuration_id, b.role_profile_version_id,
                   q.organization_id, q.assignment_ref, b.specialist_preparation_binding_json
            FROM public.organization_assessment_source_bindings b
            JOIN public.questionnaire_response_revisions q ON q.id=b.questionnaire_revision_id
            WHERE b.assignment_id=%s ORDER BY b.id
            """, (row["id"],)).fetchall()
        for binding in bindings:
            if ((binding["organization_id"], binding["assignment_ref"]) != source_scope
                    or (binding["assessment_configuration_id"], binding["role_profile_version_id"])
                    not in old_profile_sources or binding["specialist_preparation_binding_json"] is not None):
                raise CleanupBlocked("LEGACY04_AC8_UNPROVEN_BINDING_LINEAGE")
        yield HistoricalAssignment(
            row["id"], row["organization_id"], row["recipient_user_id"], row["assignment_ref"],
            row["operation_id"], row["request_fingerprint"], tuple(binding["id"] for binding in bindings),
            tuple(sorted({cycle["profile_id"] for cycle in cycles})),
        )


def _assert_legacy_program(connection, row):
    refs = row["source_refs_json"]
    if (not isinstance(refs, dict) or set(refs) - {"pilot_plan_admission"} != _SOURCE_FIELDS
            or any(refs[field] != row[f"configuration_{field}"] or refs[field] is None for field in _SOURCE_FIELDS)
            or row["catalog_version_id"] != row["configuration_catalog_version_id"]
            or row["status"] not in {"published", "retired"} or row["published_at"] is None
            or row["connected_at"] < row["published_at"] or row["superseded_at"] is not None):
        raise CleanupBlocked("LEGACY04_AC8_UNPROVEN_PROGRAM_LINEAGE")
    roles = [role["role_profile_version_id"] for role in connection.execute("""
        SELECT role_profile_version_id FROM public.assessment_program_allowed_roles WHERE program_definition_id=%s
        """, (row["program_definition_id"],)).fetchall()]
    actual = assessment_programs.definition_checksum(
        code=row["code"], version=row["version"], name=row["name"], assignment_ref=row["assignment_ref"], mode=row["mode"],
        configuration_id=row["assessment_configuration_id"], role_version_ids=roles,
        catalog_version_id=row["catalog_version_id"], source_refs=refs,
    )
    expected_receipt = sha256(f'{row["organization_id"]}:{row["program_definition_id"]}'.encode()).hexdigest()
    if not roles or actual != row["definition_checksum"] or expected_receipt != row["request_fingerprint"]:
        raise CleanupBlocked("LEGACY04_AC8_PROGRAM_OR_CONNECTION_CHECKSUM_MISMATCH")
    if "pilot_plan_admission" in refs:
        snapshot = refs["pilot_plan_admission"]
        if not isinstance(snapshot, dict) or snapshot.get("contract") != CONTRACT:
            raise CleanupBlocked("LEGACY04_AC8_UNPROVEN_PROGRAM_LINEAGE")
        try:
            validate_program(row, roles, snapshot)
        except (KeyError, TypeError, ValueError) as error:
            raise CleanupBlocked("LEGACY04_AC8_UNPROVEN_PROGRAM_LINEAGE") from error


def _protected_connection(connection, program, telegram, cleanup_keys):
    scope = {**program, **cleanup_keys}
    if telegram and _reference_exists(connection, """
        SELECT 1 FROM public.external_educational_contexts
        WHERE organization_id=%(organization_id)s AND runtime_assignment_ref=%(assignment_ref)s LIMIT 1
        """, scope):
        return True
    return _reference_exists(connection, """
        WITH profiles AS (
            SELECT id FROM public.assessment_personalized_profiles
            WHERE organization_id=%(organization_id)s AND assessment_configuration_id=%(assessment_configuration_id)s
        )
        SELECT 1 FROM public.assessments x JOIN public.organization_assessment_assignments a ON a.id=x.assignment_id
            WHERE a.organization_id=%(organization_id)s AND x.program_definition_id=%(program_definition_id)s
        UNION ALL SELECT 1 FROM public.assessments x JOIN profiles p ON x.profile_id=p.id
            OR x.plan_json#>>'{profile,id}'=p.id::text
        UNION ALL SELECT 1 FROM public.organization_assessment_source_bindings b
            JOIN public.organization_assessment_assignments a ON a.id=b.assignment_id
            WHERE b.id<>ALL(%(removing_bindings)s::bigint[]) AND (
                b.specialist_preparation_binding_json #>> '{program_ref,connection_id}'=%(connection_id)s::text
                OR (a.organization_id=%(organization_id)s AND (b.assessment_configuration_id=%(assessment_configuration_id)s
                    OR b.specialist_preparation_binding_json #>> '{program_ref,id}'=%(program_definition_id)s::text)))
        UNION ALL SELECT 1 FROM public.organization_assessment_assignments
            WHERE id<>ALL(%(removing_assignments)s::bigint[]) AND organization_id=%(organization_id)s
              AND assignment_ref=%(assignment_ref)s AND status='active' AND revoked_at IS NULL
        UNION ALL SELECT 1 FROM public.organization_assessment_assignment_operation_results
            WHERE organization_id=%(organization_id)s AND request_json->>'program_definition_id'=%(program_definition_id)s::text
        UNION ALL SELECT 1 FROM profiles p WHERE p.id<>ALL(%(legacy_profiles)s::bigint[])
        UNION ALL SELECT 1 FROM profiles p JOIN public.participant_acquaintance_confirmations confirmation
            ON confirmation.personalized_profile_id=p.id
            JOIN public.organization_assessment_assignments a ON (a.organization_id,a.recipient_user_id,a.assignment_ref)
               =(confirmation.organization_id,confirmation.user_id,confirmation.assignment_ref)
            WHERE a.id<>ALL(%(removing_assignments)s::bigint[]) AND a.status='active' AND a.revoked_at IS NULL
        UNION ALL SELECT 1 FROM profiles p JOIN public.preparation_observations o
            ON p.id::text IN (o.scope_json->>'personalized_profile_id',o.scope_json->>'profile_id',
                             o.scope_json#>>'{profile_ref,id}')
               OR 'assessment_personalized_profiles:' || p.id::text = o.scope_json#>>'{profile_ref,id}'
            WHERE o.id<>ALL(%(retired_observations)s::bigint[])
        UNION ALL SELECT 1 FROM profiles p JOIN public.assessment_problem_outbox o
            ON p.id::text IN (o.payload->>'personalized_profile_id',o.payload->>'profile_id',o.payload#>>'{profile_ref,id}')
               OR 'assessment_personalized_profiles:' || p.id::text = o.payload#>>'{profile_ref,id}'
        UNION ALL SELECT 1 FROM public.organization_invitations
            WHERE organization_id=%(organization_id)s AND assignment_ref=%(assignment_ref)s
              AND revoked_at IS NULL AND used_at IS NULL
        UNION ALL SELECT 1 FROM profiles p JOIN public.participant_acquaintance_confirmations confirmation
            ON confirmation.personalized_profile_id=p.id
            JOIN public.users u ON u.id=confirmation.user_id
            JOIN public.organization_invitations i ON i.organization_id=confirmation.organization_id
               AND i.assignment_ref=confirmation.assignment_ref AND lower(i.recipient_email)=lower(u.email)
            WHERE i.revoked_at IS NULL AND i.used_at IS NULL AND i.expires_at>(CURRENT_TIMESTAMP AT TIME ZONE 'UTC')
        LIMIT 1
        """, scope)


def _connection_plan(connection, telegram, assignments, retired_observation_ids):
    rows = connection.execute("""
        SELECT p.*, c.id AS connection_id, c.organization_id, c.operation_id, c.request_fingerprint,
               c.program_definition_id, c.connected_at, c.superseded_at,
               config.methodology_version_id AS configuration_methodology_version_id,
               config.scenario_version_id AS configuration_scenario_version_id,
               config.prompt_bundle_checksum AS configuration_prompt_bundle_checksum,
               config.catalog_version_id AS configuration_catalog_version_id
        FROM public.organization_assessment_program_connections c
        JOIN public.assessment_program_definitions p ON p.id=c.program_definition_id
        JOIN public.assessment_configurations config ON config.id=p.assessment_configuration_id
        WHERE c.is_current ORDER BY c.id
        """).fetchall()
    for row in rows:
        if assessment_programs.allows_new_assignment(row):
            continue
        _assert_legacy_program(connection, row)
        # A profile used only by the proven historical Cycle may remain in
        # storage without pinning a connection. Current/unknown uses still stop.
        cleanup_keys = {
            "removing_bindings": [pk for item in assignments for pk in item.binding_ids],
            "removing_assignments": [item.id for item in assignments],
            "legacy_profiles": sorted({pk for item in assignments if item.organization_id == row["organization_id"]
                                       for pk in item.profile_ids}),
            "retired_observations": list(retired_observation_ids),
        }
        if _protected_connection(connection, row, telegram, cleanup_keys):
            raise CleanupBlocked("LEGACY04_AC8_CONNECTION_HAS_PROTECTED_DEPENDENCY")
        yield HistoricalConnection(
            row["connection_id"], row["organization_id"], row["program_definition_id"],
            row["definition_checksum"], row["operation_id"], row["request_fingerprint"],
        )


def _transaction_id(connection):
    return connection.execute("SELECT pg_current_xact_id()::text AS id").fetchone()["id"]


def plan(connection, *, retired_review_runs=(), retired_observation_ids=()):
    """Prove and lock exact AC8 ownership before the coordinator removes its legacy parents."""
    telegram = _lock_evidence(connection)
    _check_foreign_keys(connection, expect_cycles=True)
    # The coordinator proved these historical dependencies under its locks.
    # apply() requires them gone before the assignment itself is deleted.
    retired_observations = list(retired_observation_ids)
    assignments = tuple(_assignment_plan(connection, telegram, list(retired_review_runs), retired_observations))
    return CleanupPlan(_transaction_id(connection), assignments,
                       tuple(_connection_plan(connection, telegram, assignments, retired_observations)))


def _delete_source_bindings(connection, cleanup):
    keys = [pk for item in cleanup.assignments for pk in item.binding_ids]
    if not keys:
        return 0
    trigger = connection.execute("""
        SELECT t.tgenabled, p.proname FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
        WHERE t.tgrelid='public.organization_assessment_source_bindings'::regclass
          AND t.tgname=%s AND NOT t.tgisinternal
        """, (_BINDING_TRIGGER,)).fetchone()
    if trigger != {"tgenabled": "O", "proname": "prevent_assignment_source_binding_change"}:
        raise CleanupBlocked("LEGACY04_AC8_UNEXPECTED_BINDING_TRIGGER")
    binding_ids = sql.Identifier("public", _BINDINGS)
    trigger_name = sql.Identifier(_BINDING_TRIGGER)
    connection.execute(sql.SQL("ALTER TABLE {} DISABLE TRIGGER {}").format(binding_ids, trigger_name))
    removed = connection.execute("""
        DELETE FROM public.organization_assessment_source_bindings
        WHERE id=ANY(%s) AND assignment_id=ANY(%s)
        """, (keys, [item.id for item in cleanup.assignments])).rowcount
    connection.execute(sql.SQL("ALTER TABLE {} ENABLE TRIGGER {}").format(binding_ids, trigger_name))
    if removed != len(keys):
        raise CleanupBlocked("LEGACY04_AC8_STALE_BINDING_PLAN")
    return removed


def apply(connection, cleanup):
    """Remove only rows proven by plan() in this transaction, after their legacy links are gone."""
    if _transaction_id(connection) != cleanup.transaction_id:
        raise CleanupBlocked("LEGACY04_AC8_TRANSACTION_CHANGED")
    _check_foreign_keys(connection, expect_cycles=False)
    assignments = [item.id for item in cleanup.assignments]
    if (assignments
            and connection.execute("SELECT to_regclass('public.m5_cycles') AS relation").fetchone()["relation"]
            and _reference_exists(connection, "SELECT 1 FROM public.m5_cycles WHERE assignment_id=ANY(%s) LIMIT 1",
                                  (assignments,))):
        raise CleanupBlocked("LEGACY04_AC8_LEGACY_CYCLES_STILL_PRESENT")
    if assignments and _reference_exists(connection, """
        SELECT 1 FROM public.internal_cycle_review_runs WHERE assignment_id=ANY(%s::bigint[])
        UNION ALL SELECT 1 FROM public.preparation_observations
            WHERE scope_json->>'assignment_id'=ANY(%s::text[])
        LIMIT 1
        """, (assignments, [str(pk) for pk in assignments])):
        raise CleanupBlocked("LEGACY04_AC8_LEGACY_REVIEW_OR_OBSERVATION_STILL_PRESENT")
    bindings = _delete_source_bindings(connection, cleanup)
    for item in cleanup.assignments:
        deleted = connection.execute("""
            DELETE FROM public.organization_assessment_assignments
            WHERE (id, organization_id, recipient_user_id, assignment_ref, operation_id, request_fingerprint)
                = (%s,%s,%s,%s,%s,%s) AND status='active' AND revoked_at IS NULL
              AND NOT EXISTS (SELECT 1 FROM public.assessments WHERE assignment_id=%s)
            """, (item.id, item.organization_id, item.recipient_user_id, item.assignment_ref,
                  item.operation_id, item.request_fingerprint, item.id)).rowcount
        if deleted != 1:
            raise CleanupBlocked("LEGACY04_AC8_STALE_ASSIGNMENT_PLAN")
    for item in cleanup.connections:
        deleted = connection.execute("""
            DELETE FROM public.organization_assessment_program_connections c USING public.assessment_program_definitions p
            WHERE c.program_definition_id=p.id AND p.definition_checksum=%s
              AND (c.id, c.organization_id, c.program_definition_id, c.operation_id, c.request_fingerprint)
                = (%s,%s,%s,%s,%s) AND c.is_current AND c.superseded_at IS NULL
            """, (item.definition_checksum, item.id, item.organization_id, item.program_definition_id,
                  item.operation_id, item.request_fingerprint)).rowcount
        if deleted != 1:
            raise CleanupBlocked("LEGACY04_AC8_STALE_CONNECTION_PLAN")
    return {"assignments": len(cleanup.assignments), "connections": len(cleanup.connections), "bindings": bindings}
