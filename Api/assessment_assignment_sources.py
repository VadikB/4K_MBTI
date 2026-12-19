"""Explicit tenant-authorized source refs; no global/default configuration selection."""
from __future__ import annotations

import json

from Api.assessment_role_profiles import load_published_role_profile

ASSIGNMENT_SCOPE_CHANGED = "PRODUCT_CYCLE_PREPARATION_ASSIGNMENT_SCOPE_CHANGED"
SPECIALIST_POLICY_REF = "specialist_preparation_policy_ref"


# An explicit assignment ID or the existing source/confirmation clock proves
# the scope. A frozen Assessment can also identify an older confirmation.
ASSESSMENT_CONFIRMATION_PROOF_SQL = """EXISTS (SELECT 1 FROM assessments confirmed_assessment
            WHERE confirmed_assessment.assignment_id=assignment.id
              AND confirmed_assessment.profile_id=confirmation.personalized_profile_id
              AND confirmed_assessment.owner_user_id=confirmation.user_id)"""
_CONFIRMATION_ASSIGNMENT_SCOPE_SQL = """(
    to_jsonb(confirmation)->'answers_json'->>'assignment_id'=assignment.id::text
    OR (to_jsonb(confirmation)->'answers_json'->>'assignment_id' IS NULL AND (
        (to_jsonb(confirmation)->>'confirmed_at')::timestamp >=
            (to_jsonb(binding)->>'created_at')::timestamp
        OR {assessment_proof}
    ))
)"""


def confirmation_assignment_scope_sql(connection) -> str:
    """Check the exact assignment before accepting an existing confirmation."""
    from Api.assessment.assignment import schema_available

    return _CONFIRMATION_ASSIGNMENT_SCOPE_SQL.format(
        assessment_proof=ASSESSMENT_CONFIRMATION_PROOF_SQL if schema_available(connection) else 'FALSE',
    )


def ensure_schema(connection) -> None:
    connection.execute('''CREATE TABLE IF NOT EXISTS organization_assessment_pilot_bindings (
        organization_id BIGINT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
        assignment_ref TEXT NOT NULL,
        binding_version TEXT NOT NULL,
        assessment_configuration_id BIGINT NOT NULL REFERENCES assessment_configurations(id) ON DELETE RESTRICT,
        role_profile_version_id BIGINT NOT NULL REFERENCES assessment_role_profile_versions(id) ON DELETE RESTRICT,
        configured_by_user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
        configured_at TIMESTAMP NOT NULL DEFAULT NOW(),
        PRIMARY KEY(organization_id,assignment_ref)
    )''')
    connection.execute('''CREATE TABLE IF NOT EXISTS organization_assessment_assignment_operations (
        organization_id BIGINT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
        actor_user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
        operation_id TEXT NOT NULL,
        request_fingerprint TEXT NOT NULL,
        created_at TIMESTAMP NOT NULL DEFAULT NOW(),
        PRIMARY KEY(organization_id,actor_user_id,operation_id)
    )''')
    connection.execute("""CREATE TABLE IF NOT EXISTS organization_assessment_source_bindings (
        id BIGSERIAL PRIMARY KEY,
        assignment_id BIGINT NOT NULL REFERENCES organization_assessment_assignments(id) ON DELETE RESTRICT,
        questionnaire_revision_id BIGINT NOT NULL REFERENCES questionnaire_response_revisions(id) ON DELETE RESTRICT,
        assessment_configuration_id BIGINT NOT NULL REFERENCES assessment_configurations(id) ON DELETE RESTRICT,
        role_profile_version_id BIGINT NOT NULL REFERENCES assessment_role_profile_versions(id) ON DELETE RESTRICT,
        assigned_by_user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
        operation_id TEXT NOT NULL,
        created_at TIMESTAMP NOT NULL DEFAULT NOW(),
        UNIQUE(assignment_id,operation_id)
    )""")
    connection.execute("""ALTER TABLE organization_assessment_source_bindings
        ADD COLUMN IF NOT EXISTS specialist_preparation_binding_json JSONB""")
    connection.execute("""CREATE OR REPLACE FUNCTION prevent_assignment_source_binding_change()
        RETURNS trigger AS $$ BEGIN
            RAISE EXCEPTION 'Assessment source binding revisions are immutable';
        END $$ LANGUAGE plpgsql""")
    connection.execute("DROP TRIGGER IF EXISTS pilot_binding_immutable ON organization_assessment_pilot_bindings")
    connection.execute("""CREATE TRIGGER pilot_binding_immutable
        BEFORE UPDATE OR DELETE ON organization_assessment_pilot_bindings
        FOR EACH ROW EXECUTE FUNCTION prevent_assignment_source_binding_change()""")
    connection.execute("DROP TRIGGER IF EXISTS assignment_source_binding_immutable ON organization_assessment_source_bindings")
    connection.execute("""CREATE TRIGGER assignment_source_binding_immutable
        BEFORE UPDATE OR DELETE ON organization_assessment_source_bindings
        FOR EACH ROW EXECUTE FUNCTION prevent_assignment_source_binding_change()""")
    connection.execute('DROP TRIGGER IF EXISTS assignment_operation_immutable ON organization_assessment_assignment_operations')
    connection.execute('''CREATE TRIGGER assignment_operation_immutable
        BEFORE UPDATE OR DELETE ON organization_assessment_assignment_operations
        FOR EACH ROW EXECUTE FUNCTION prevent_assignment_source_binding_change()''')
    from Api.assessment_assignment_operations import ensure_schema as ensure_operation_results
    ensure_operation_results(connection)


def record_operation(connection, *, organization_id: int, actor_user_id: int,
                     operation_id: str, fingerprint: str) -> None:
    """INSERT serializes concurrent same-key commands; rollback includes the batch."""
    connection.execute('''INSERT INTO organization_assessment_assignment_operations
        (organization_id,actor_user_id,operation_id,request_fingerprint) VALUES(%s,%s,%s,%s)
        ON CONFLICT(organization_id,actor_user_id,operation_id) DO NOTHING''',
        (organization_id, actor_user_id, operation_id, fingerprint))
    previous = connection.execute('''SELECT request_fingerprint FROM organization_assessment_assignment_operations
        WHERE organization_id=%s AND actor_user_id=%s AND operation_id=%s''',
        (organization_id, actor_user_id, operation_id)).fetchone()
    if previous['request_fingerprint'] != fingerprint:
        raise ValueError('ASSIGNMENT_OPERATION_IDEMPOTENCY_CONFLICT')


def schema_available(connection) -> bool:
    row = connection.execute("SELECT to_regclass(current_schema()||'.organization_assessment_source_bindings') AS relation").fetchone()
    return bool(row and row.get('relation'))


def has_managed_assignment(connection, *, user_id: int) -> bool:
    """Read existing managed scope independently of eligibility for a new assignment.

    Excluding participation retains the membership and its active assignment. The
    assignment's own cancellation/revocation guards still determine its lifetime.
    """
    if not schema_available(connection):
        return False
    return bool(connection.execute('''SELECT 1 FROM questionnaire_response_revisions q
        WHERE q.status='confirmed' AND EXISTS (
          SELECT 1 FROM organization_memberships m JOIN organizations o ON o.id=m.organization_id
          WHERE m.user_id=%s AND m.organization_id=q.organization_id AND o.is_active=TRUE)
        AND (EXISTS (SELECT 1 FROM organization_assessment_assignments a
                     WHERE a.recipient_user_id=%s AND a.organization_id=q.organization_id
                       AND a.assignment_ref=q.assignment_ref AND a.status='active' AND a.revoked_at IS NULL)
          OR EXISTS (SELECT 1 FROM organization_invitations i JOIN users u ON LOWER(u.email)=LOWER(i.recipient_email)
                     WHERE u.id=%s AND i.organization_id=q.organization_id AND i.assignment_ref=q.assignment_ref
                       AND i.purpose='personal_registration' AND i.revoked_at IS NULL
                       AND i.created_by_user_id IS DISTINCT FROM u.id)) LIMIT 1''',
        (user_id, user_id, user_id)).fetchone())


def options(connection, *, organization_id: int) -> dict:
    configurations = connection.execute("""SELECT c.id,c.name,c.catalog_version_id
        FROM assessment_configurations c
        JOIN assessment_methodology_versions m ON m.id=c.methodology_version_id
        JOIN m5_catalogs catalog ON catalog.id=c.catalog_version_id
        WHERE c.status='published' AND m.status='published'
          AND m.definition_json->>'methodology_version'='1.1'
          AND catalog.status='published' AND catalog.usage_scope='assessment'
          AND (catalog.organization_id IS NULL OR catalog.organization_id=%s)
        ORDER BY c.id""", (organization_id,)).fetchall()
    rows = connection.execute("""SELECT v.id FROM assessment_role_profile_versions v
        JOIN assessment_role_profiles r ON r.id=v.role_profile_id
        LEFT JOIN assessment_role_profile_versions base_v ON base_v.id=v.base_role_version_id
        LEFT JOIN assessment_role_profiles base_r ON base_r.id=base_v.role_profile_id
        WHERE v.status='published' AND v.methodology_version='1.1'
          AND (r.scope='base' OR (r.scope='organization' AND r.organization_id=%s))
          AND COALESCE(base_r.code,r.code)<>'student' ORDER BY r.code,v.version DESC""", (organization_id,)).fetchall()
    roles = [load_published_role_profile(connection, int(row['id'])) for row in rows]
    return {'configurations': [dict(row) for row in configurations],
            'roles': [{'version_id': row['id'], 'name': row['definition']['description']['name'],
                       'version': row['version']} for row in roles]}


def resolve_pilot_binding(connection, *, organization_id: int, assignment_ref: str) -> dict:
    """Resolve the explicit operator-owned pilot binding; never infer a default."""
    row = connection.execute("""SELECT binding.organization_id,binding.assignment_ref,
            binding.binding_version,binding.assessment_configuration_id,binding.role_profile_version_id,
            configuration.code AS configuration_code,configuration.status AS configuration_status,
            catalog.status AS catalog_status,catalog.usage_scope AS catalog_usage_scope,
            catalog.organization_id AS catalog_organization_id,
            role.code AS role_code,version.status AS role_status,version.methodology_version
        FROM organization_assessment_pilot_bindings binding
        JOIN assessment_configurations configuration ON configuration.id=binding.assessment_configuration_id
        JOIN m5_catalogs catalog ON catalog.id=configuration.catalog_version_id
        JOIN assessment_role_profile_versions version ON version.id=binding.role_profile_version_id
        JOIN assessment_role_profiles role ON role.id=version.role_profile_id
        WHERE binding.organization_id=%s AND binding.assignment_ref=%s""",
        (organization_id, assignment_ref)).fetchone()
    if not row:
        raise ValueError('PILOT_BINDING_NOT_CONFIGURED')
    result = dict(row)
    if result['role_code'] != 'specialist_expert':
        raise ValueError('PILOT_ROLE_NOT_ALLOWED')
    if result['configuration_status'] != 'published' or result['role_status'] != 'published':
        raise ValueError('PILOT_BINDING_NOT_PUBLISHED')
    if result['catalog_status'] != 'published' or result['catalog_usage_scope'] != 'assessment':
        raise ValueError('PILOT_CATALOG_NOT_ADMITTED')
    if result['catalog_organization_id'] is not None and int(result['catalog_organization_id']) != organization_id:
        raise ValueError('PILOT_CATALOG_SCOPE_MISMATCH')
    if str(result['methodology_version']) != '1.1':
        raise ValueError('PILOT_METHODOLOGY_NOT_ALLOWED')
    return result


def participant_binding(connection, *, user_id: int, organization_id: int,
                        assignment_ref: str) -> dict | None:
    """Latest source revision of the active assignment, independently of org latest."""
    if not schema_available(connection):
        return None
    row = connection.execute("""SELECT b.* FROM organization_assessment_source_bindings b
        JOIN organization_assessment_assignments a ON a.id=b.assignment_id
        WHERE a.recipient_user_id=%s AND a.organization_id=%s AND a.assignment_ref=%s
          AND a.status='active' AND a.revoked_at IS NULL
        ORDER BY b.id DESC LIMIT 1""", (user_id, organization_id, assignment_ref)).fetchone()
    return dict(row) if row else None


def current_binding(connection, *, user_id: int, organization_id: int,
                    assignment_ref: str, questionnaire_revision_id: int | None) -> dict | None:
    if questionnaire_revision_id is None:
        return None
    binding = participant_binding(connection, user_id=user_id, organization_id=organization_id,
                                  assignment_ref=assignment_ref)
    if binding and binding['questionnaire_revision_id'] == questionnaire_revision_id:
        return binding
    return None


def bind(connection, *, assignment_id: int, organization_id: int, configuration_id: int,
         role_version_id: int, questionnaire_revision_id: int, actor_user_id: int,
         operation_id: str, program_binding: dict | None = None, new_assignment: bool = False) -> dict:
    """Caller enforces tenant-admin permission; lock serializes changes and M4 binding."""
    assignment = connection.execute("""SELECT * FROM organization_assessment_assignments
        WHERE id=%s AND organization_id=%s AND status='active' AND revoked_at IS NULL
        FOR UPDATE""", (assignment_id, organization_id)).fetchone()
    if not assignment:
        raise ValueError('ASSIGNMENT_NOT_AVAILABLE')
    from Api.assessment import research
    from Api.assessment.assignment import record_assignment, schema_available as assessment_schema
    from Api.assessment_programs import assignable

    prior = connection.execute("""SELECT * FROM organization_assessment_source_bindings
        WHERE assignment_id=%s AND operation_id=%s""", (assignment_id, operation_id)).fetchone()
    expected_sources = (configuration_id, role_version_id, questionnaire_revision_id)
    if prior:
        if (prior['assessment_configuration_id'], prior['role_profile_version_id'],
                prior['questionnaire_revision_id']) != expected_sources:
            raise ValueError('ASSIGNMENT_SOURCE_IDEMPOTENCY_CONFLICT')
        return dict(prior)
    if assignment['assignment_ref'] == research.ASSIGNMENT_REF:
        raise ValueError('ASSESSMENT_RESEARCH_ASSIGNMENT_DISABLED')
    if not new_assignment:
        pinned = (connection.execute("""SELECT program_definition_id FROM assessments
            WHERE assignment_id=%s AND owner_user_id=%s""",
            (assignment_id, assignment['recipient_user_id'])).fetchone() if assessment_schema(connection) else None)
        if pinned is None:
            raise ValueError('ASSIGNMENT_EXECUTION_UNAVAILABLE')
        if not program_binding or pinned['program_definition_id'] != program_binding.get('program_definition_id'):
            raise ValueError('ASSESSMENT_ASSIGNMENT_PROGRAM_FROZEN')
    if not program_binding or not assignable(program_binding):
        raise ValueError('PROGRAM_NOT_AVAILABLE_FOR_NEW_ASSIGNMENTS')
    if (program_binding.get('organization_id'), program_binding.get('assignment_ref'),
            program_binding.get('assessment_configuration_id'), program_binding.get('role_profile_version_id')) != (
            organization_id, assignment['assignment_ref'], configuration_id, role_version_id):
        raise ValueError('PROGRAM_SOURCE_SELECTION_STALE')
    # A new command must validate admission even when it reuses historical refs.
    available = options(connection, organization_id=organization_id)
    if configuration_id not in {row['id'] for row in available['configurations']}:
        raise ValueError('ASSIGNMENT_CONFIGURATION_NOT_AVAILABLE')
    revision_fields = 'id'
    if role_version_id not in {row['version_id'] for row in available['roles']}:
        from Api import questionnaire_sources
        ref_key = questionnaire_sources.STUDENT_QUESTIONNAIRE_REF
        ref = questionnaire_sources.student_participant_context_ref()
        if (not program_binding or program_binding.get('organization_id') != organization_id
                or program_binding.get('assignment_ref') != assignment['assignment_ref']
                or program_binding.get('assessment_configuration_id') != configuration_id
                or program_binding.get('role_profile_version_id') != role_version_id
                or program_binding.get('role_code') != 'student'
                or (program_binding.get('source_refs_json') or {}).get(ref_key) != ref):
            raise ValueError('ASSIGNMENT_ROLE_NOT_AVAILABLE')
        role = load_published_role_profile(connection, role_version_id)
        if role['scope'] != 'base' or role['definition']['methodology_version'] != '1.1':
            raise ValueError('ASSIGNMENT_ROLE_NOT_AVAILABLE')
        revision_fields = 'id,briefing_json'
    revision = connection.execute(f"""SELECT {revision_fields} FROM questionnaire_response_revisions
        WHERE id=%s AND organization_id=%s AND assignment_ref=%s AND status='confirmed'""",
        (questionnaire_revision_id, organization_id, assignment['assignment_ref'])).fetchone()
    if not revision or (revision_fields != 'id' and (revision.get('briefing_json') or {}).get(ref_key) != ref):
        raise ValueError('ASSIGNMENT_QUESTIONNAIRE_SCOPE_MISMATCH')
    latest = connection.execute("""SELECT * FROM organization_assessment_source_bindings
        WHERE assignment_id=%s ORDER BY id DESC LIMIT 1""", (assignment_id,)).fetchone()
    if latest and (latest['assessment_configuration_id'], latest['role_profile_version_id'],
                   latest['questionnaire_revision_id']) == (configuration_id, role_version_id, questionnaire_revision_id):
        return dict(latest)
    if latest and connection.execute("""SELECT 1 FROM participant_acquaintance_confirmations confirmation
        JOIN organization_assessment_source_bindings binding
          ON binding.assignment_id=%s
         AND binding.questionnaire_revision_id=confirmation.questionnaire_revision_id
        JOIN organization_assessment_assignments assignment ON assignment.id=binding.assignment_id
        JOIN assessment_personalized_profiles profile ON profile.id=confirmation.personalized_profile_id
          AND profile.user_id=confirmation.user_id AND profile.organization_id=confirmation.organization_id
          AND profile.assessment_configuration_id=binding.assessment_configuration_id
          AND profile.role_profile_version_id=binding.role_profile_version_id
        WHERE confirmation.user_id=%s AND confirmation.organization_id=%s AND confirmation.assignment_ref=%s
        AND """ + confirmation_assignment_scope_sql(connection) + " LIMIT 1",
        (assignment_id, assignment['recipient_user_id'], organization_id, assignment['assignment_ref'])).fetchone():
        raise ValueError('ASSIGNMENT_SOURCES_FROZEN: Создайте новое назначение; подтверждённый профиль неизменяем.')
    specialist = latest.get("specialist_preparation_binding_json") if latest else (
        _new_specialist_preparation_binding(connection, program_binding, configuration_id)
    )
    if latest and specialist and latest["assessment_configuration_id"] != configuration_id:
        raise ValueError("M5_SPECIALIST_PREPARATION_ASSIGNMENT_CONFIGURATION_CHANGED")
    if new_assignment:
        record_assignment(connection, assignment, program_binding)
    values = (assignment_id, questionnaire_revision_id, configuration_id, role_version_id, actor_user_id, operation_id)
    if specialist is None:
        return dict(connection.execute("""INSERT INTO organization_assessment_source_bindings
            (assignment_id,questionnaire_revision_id,assessment_configuration_id,role_profile_version_id,
             assigned_by_user_id,operation_id) VALUES(%s,%s,%s,%s,%s,%s) RETURNING *""", values).fetchone())
    return dict(connection.execute("""INSERT INTO organization_assessment_source_bindings
        (assignment_id,questionnaire_revision_id,assessment_configuration_id,role_profile_version_id,
         assigned_by_user_id,operation_id,specialist_preparation_binding_json)
        VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb) RETURNING *""",
        (*values, json.dumps(specialist))).fetchone())


def _new_specialist_preparation_binding(connection, program: dict | None, configuration_id: int) -> dict | None:
    if not program or program.get("program_code") != "specialist_pilot" or program.get("program_version") != "2.2":
        return None
    from Api import m5_specialist_policy, pilot_plan_binding
    from Api.m5_catalog_integrity import resolve_configuration_catalog

    assigned = connection.execute("SELECT * FROM assessment_program_definitions WHERE id=%s",
                                  (program["program_definition_id"],)).fetchone()
    if (not assigned or assigned["assessment_configuration_id"] != configuration_id
            or assigned["catalog_version_id"] != program["catalog_version_id"]):
        raise ValueError("M5_SPECIALIST_PREPARATION_PROGRAM_UNAVAILABLE")
    pilot_plan_binding.validate_published_program(connection, assigned)
    program_ref = {
        "id": assigned["id"], "code": assigned["code"], "version": assigned["version"],
        "connection_id": program["connection_id"], "checksum": assigned["definition_checksum"],
    }
    catalog_ref = resolve_configuration_catalog(connection, configuration_id=configuration_id, usage_scope="assessment")
    return {SPECIALIST_POLICY_REF: m5_specialist_policy.binding_ref(program_ref, catalog_ref),
            "program_ref": program_ref}


def specialist_preparation_binding(connection, *, assignment_id: int | None,
                                   questionnaire_revision_id: int | None) -> dict | None:
    if assignment_id is None or questionnaire_revision_id is None:
        return None
    row = connection.execute("""SELECT to_jsonb(b)->'specialist_preparation_binding_json' AS value
        FROM organization_assessment_source_bindings b
        WHERE b.assignment_id=%s AND b.questionnaire_revision_id=%s
        ORDER BY b.id DESC LIMIT 1""", (assignment_id, questionnaire_revision_id)).fetchone()
    return row["value"] if row else None


def profile_has_binding(connection, profile: dict) -> bool:
    if not schema_available(connection):
        return False
    return bool(connection.execute("""SELECT 1 FROM participant_acquaintance_confirmations c
        JOIN organization_assessment_assignments a ON a.recipient_user_id=c.user_id
          AND a.organization_id=c.organization_id AND a.assignment_ref=c.assignment_ref
        JOIN organization_assessment_source_bindings b ON b.assignment_id=a.id
          AND b.questionnaire_revision_id=c.questionnaire_revision_id
        WHERE c.personalized_profile_id=%s AND c.user_id=%s AND c.organization_id=%s
          AND b.assessment_configuration_id=%s AND b.role_profile_version_id=%s LIMIT 1""",
        (profile['id'], profile['user_id'], profile['organization_id'],
         profile['assessment_configuration_id'], profile['role_profile_version_id'])).fetchone())
