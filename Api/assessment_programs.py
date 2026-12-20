"""Versioned product programs connecting organizations to admitted assessment sources."""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path

from Api.assessment import retirement
from scripts.build_m3_base_roles import validate_package


_BASE_ROLES_DIR = Path(__file__).resolve().parents[1] / 'assessment_definitions' / 'role_profiles' / 'competencies_4k' / '1.1'


@lru_cache(maxsize=1)
def _normative_base_roles() -> tuple[dict, ...]:
    """Load the versioned M3 directory without treating its draft profiles as admitted runtime roles."""
    package_path = _BASE_ROLES_DIR / 'base_roles.json'
    manifest_path = _BASE_ROLES_DIR / 'manifest.json'
    package_bytes = package_path.read_bytes()
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    artifact = manifest.get('artifact') or {}
    if artifact.get('name') != package_path.name or artifact.get('sha256') != hashlib.sha256(package_bytes).hexdigest():
        raise ValueError('M3 BaseRoles manifest does not match the capability directory.')
    package = json.loads(package_bytes)
    validate_package(package)
    return tuple(package['base_roles'])


def _base_role_capabilities(connection, *, available_version_ids: set[int]) -> list[dict]:
    """Project all normative BaseRoles without admitting unavailable roles to runtime."""
    published_rows = connection.execute("""SELECT
            version.id AS version_id,profile.code,version.version,
            version.definition_json->'description'->>'name' AS name
        FROM assessment_role_profiles profile
        JOIN assessment_role_profile_versions version ON version.role_profile_id=profile.id
        WHERE profile.scope='base' AND version.status='published'
        ORDER BY profile.code,version.published_at DESC NULLS LAST,version.id DESC""").fetchall()
    by_code: dict[str, list] = {}
    for row in published_rows:
        by_code.setdefault(str(row['code']), []).append(row)
    capabilities = []
    for role in _normative_base_roles():
        code = str(role['code'])
        admitted = next((row for row in by_code.get(code, ())
                         if int(row['version_id']) in available_version_ids), None)
        capabilities.append({
            'version_id': int(admitted['version_id']) if admitted else None,
            'code': code,
            'version': admitted['version'] if admitted else None,
            'name': role['description']['name'],
            'is_available': admitted is not None,
            'unavailable_reason': None if admitted else 'Недоступно в пилоте',
        })
    return capabilities


def ensure_schema(connection) -> None:
    connection.execute("""CREATE TABLE IF NOT EXISTS assessment_program_definitions (
        id BIGSERIAL PRIMARY KEY,
        code TEXT NOT NULL,
        version TEXT NOT NULL,
        name TEXT NOT NULL,
        assignment_ref TEXT NOT NULL,
        mode TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('draft','published','retired')),
        assessment_configuration_id BIGINT NOT NULL REFERENCES assessment_configurations(id) ON DELETE RESTRICT,
        catalog_version_id BIGINT REFERENCES m5_catalogs(id) ON DELETE RESTRICT,
        source_refs_json JSONB NOT NULL DEFAULT '{}'::jsonb,
        definition_checksum TEXT NOT NULL,
        published_by_user_id BIGINT REFERENCES users(id) ON DELETE RESTRICT,
        published_at TIMESTAMP,
        created_at TIMESTAMP NOT NULL DEFAULT NOW(),
        UNIQUE(code,version)
    )""")
    connection.execute("ALTER TABLE assessment_program_definitions ADD COLUMN IF NOT EXISTS catalog_version_id BIGINT")
    connection.execute("ALTER TABLE assessment_program_definitions ADD COLUMN IF NOT EXISTS source_refs_json JSONB NOT NULL DEFAULT '{}'::jsonb")
    connection.execute("""UPDATE assessment_program_definitions p SET catalog_version_id=c.catalog_version_id
        FROM assessment_configurations c WHERE p.assessment_configuration_id=c.id AND p.catalog_version_id IS NULL""")
    connection.execute("""UPDATE assessment_program_definitions p SET source_refs_json=jsonb_build_object(
            'methodology_version_id',c.methodology_version_id,
            'scenario_version_id',c.scenario_version_id,
            'prompt_bundle_checksum',c.prompt_bundle_checksum)
        FROM assessment_configurations c WHERE p.assessment_configuration_id=c.id
          AND p.source_refs_json='{}'::jsonb""")
    connection.execute("ALTER TABLE assessment_program_definitions ALTER COLUMN catalog_version_id SET NOT NULL")
    connection.execute("""DO $$ BEGIN
        IF NOT EXISTS(SELECT 1 FROM pg_constraint WHERE conname='assessment_program_catalog_version_fk') THEN
            ALTER TABLE assessment_program_definitions ADD CONSTRAINT assessment_program_catalog_version_fk
              FOREIGN KEY(catalog_version_id) REFERENCES m5_catalogs(id) ON DELETE RESTRICT;
        END IF;
    END $$""")
    connection.execute("""CREATE TABLE IF NOT EXISTS assessment_program_allowed_roles (
        program_definition_id BIGINT NOT NULL REFERENCES assessment_program_definitions(id) ON DELETE RESTRICT,
        role_profile_version_id BIGINT NOT NULL REFERENCES assessment_role_profile_versions(id) ON DELETE RESTRICT,
        display_order INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(program_definition_id,role_profile_version_id)
    )""")
    connection.execute("""CREATE TABLE IF NOT EXISTS organization_assessment_program_connections (
        id BIGSERIAL PRIMARY KEY,
        organization_id BIGINT NOT NULL REFERENCES organizations(id) ON DELETE RESTRICT,
        program_definition_id BIGINT NOT NULL REFERENCES assessment_program_definitions(id) ON DELETE RESTRICT,
        connected_by_user_id BIGINT REFERENCES users(id) ON DELETE SET NULL,
        operation_id TEXT NOT NULL,
        request_fingerprint TEXT NOT NULL,
        is_current BOOLEAN NOT NULL DEFAULT TRUE,
        connected_at TIMESTAMP NOT NULL DEFAULT NOW(),
        superseded_at TIMESTAMP,
        UNIQUE(organization_id,operation_id)
    )""")
    connection.execute("""DO $$ DECLARE actor_constraint TEXT; delete_action "char"; BEGIN
        SELECT constraint_row.conname,constraint_row.confdeltype
          INTO actor_constraint,delete_action
        FROM pg_constraint constraint_row
        JOIN pg_attribute attribute
          ON attribute.attrelid=constraint_row.conrelid
         AND attribute.attnum=ANY(constraint_row.conkey)
        WHERE constraint_row.conrelid='organization_assessment_program_connections'::regclass
          AND constraint_row.confrelid='users'::regclass
          AND attribute.attname='connected_by_user_id' LIMIT 1;
        IF EXISTS (
            SELECT 1 FROM pg_attribute attribute
            WHERE attribute.attrelid='organization_assessment_program_connections'::regclass
              AND attribute.attname='connected_by_user_id' AND attribute.attnotnull
        ) OR actor_constraint IS NULL OR delete_action <> 'n' THEN
            ALTER TABLE organization_assessment_program_connections ALTER COLUMN connected_by_user_id DROP NOT NULL;
            IF actor_constraint IS NOT NULL THEN
                EXECUTE format('ALTER TABLE organization_assessment_program_connections DROP CONSTRAINT %I', actor_constraint);
            END IF;
            ALTER TABLE organization_assessment_program_connections ADD CONSTRAINT org_assessment_program_connected_by_fk
              FOREIGN KEY(connected_by_user_id) REFERENCES users(id) ON DELETE SET NULL;
        END IF;
    END $$""")
    connection.execute("""CREATE UNIQUE INDEX IF NOT EXISTS uq_org_assessment_program_current
        ON organization_assessment_program_connections(organization_id) WHERE is_current""")
    connection.execute("""CREATE OR REPLACE FUNCTION protect_published_assessment_program()
        RETURNS trigger AS $$ BEGIN
            IF TG_OP='DELETE' AND OLD.status IN ('published','retired') THEN
                RAISE EXCEPTION 'Published assessment program definitions are immutable';
            END IF;
            IF TG_OP='UPDATE' AND OLD.status IN ('published','retired') THEN
                IF NOT (OLD.status='published' AND NEW.status='retired'
                    AND ROW(NEW.code,NEW.version,NEW.name,NEW.assignment_ref,NEW.mode,
                            NEW.assessment_configuration_id,NEW.catalog_version_id,NEW.source_refs_json,NEW.definition_checksum,
                            NEW.published_by_user_id,NEW.published_at,NEW.created_at)
                      IS NOT DISTINCT FROM
                        ROW(OLD.code,OLD.version,OLD.name,OLD.assignment_ref,OLD.mode,
                            OLD.assessment_configuration_id,OLD.catalog_version_id,OLD.source_refs_json,OLD.definition_checksum,
                            OLD.published_by_user_id,OLD.published_at,OLD.created_at)) THEN
                    RAISE EXCEPTION 'Published assessment program definitions are immutable';
                END IF;
            END IF;
            RETURN COALESCE(NEW,OLD);
        END $$ LANGUAGE plpgsql""")
    connection.execute("DROP TRIGGER IF EXISTS trg_assessment_program_immutable ON assessment_program_definitions")
    connection.execute("""CREATE TRIGGER trg_assessment_program_immutable
        BEFORE UPDATE OR DELETE ON assessment_program_definitions
        FOR EACH ROW EXECUTE FUNCTION protect_published_assessment_program()""")
    connection.execute("""CREATE OR REPLACE FUNCTION protect_published_assessment_program_role()
        RETURNS trigger AS $$ DECLARE program_status TEXT; BEGIN
            SELECT status INTO program_status FROM assessment_program_definitions
              WHERE id=COALESCE(NEW.program_definition_id,OLD.program_definition_id);
            IF program_status IN ('published','retired') THEN
                RAISE EXCEPTION 'Published assessment program roles are immutable';
            END IF;
            RETURN COALESCE(NEW,OLD);
        END $$ LANGUAGE plpgsql""")
    connection.execute("DROP TRIGGER IF EXISTS trg_assessment_program_role_immutable ON assessment_program_allowed_roles")
    connection.execute("""CREATE TRIGGER trg_assessment_program_role_immutable
        BEFORE INSERT OR UPDATE OR DELETE ON assessment_program_allowed_roles
        FOR EACH ROW EXECUTE FUNCTION protect_published_assessment_program_role()""")


def definition_checksum(*, code: str, version: str, name: str, assignment_ref: str,
                        mode: str, configuration_id: int, role_version_ids: list[int],
                        catalog_version_id: int | None = None,
                        source_refs: dict | None = None) -> str:
    payload = {'code': code, 'version': version, 'name': name,
        'assignment_ref': assignment_ref, 'mode': mode,
        'assessment_configuration_id': configuration_id,
        'catalog_version_id': catalog_version_id,
        'source_refs': source_refs or {},
        'role_profile_version_ids': sorted(role_version_ids)}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def publish_definition(connection, *, program: dict, role_ids: list[int], publisher_user_id: int) -> dict:
    """Publish the definition and its allowed roles in the caller's transaction."""
    from Api import m5_one_reply_catalog
    from Api.assessment import one_reply
    retirement.require_available(program)
    execution = program["source_refs_json"].get("assessment_execution") or {}
    package_version = one_reply.package_version(program)
    if (program["code"] == m5_one_reply_catalog.PROGRAM_CODE and package_version is None
            and one_reply.admission() == "shared_test"):
        raise ValueError("ONE_REPLY_SUPERSEDED_PUBLICATION")
    if package_version or (isinstance(execution, dict) and "execution" in execution):
        one_reply.require_publication_version(connection, package_version)
        one_reply.validate(program, execution)
    definition = definition_checksum(
        code=program['code'], version=program['version'], name=program['name'],
        assignment_ref=program['assignment_ref'], mode=program['mode'],
        configuration_id=program['assessment_configuration_id'], role_version_ids=role_ids,
        catalog_version_id=program['catalog_version_id'], source_refs=program['source_refs_json'],
    )
    existing = connection.execute("""SELECT * FROM assessment_program_definitions
        WHERE code=%s AND version=%s FOR UPDATE""", (program['code'], program['version'])).fetchone()
    if existing is not None:
        if existing['status'] != 'published' or existing['definition_checksum'] != definition:
            raise ValueError('PROGRAM_VERSION_CONFLICT')
        return dict(existing)
    row = connection.execute("""INSERT INTO assessment_program_definitions
        (code,version,name,assignment_ref,mode,status,assessment_configuration_id,
         catalog_version_id,source_refs_json,definition_checksum,published_by_user_id)
        VALUES(%s,%s,%s,%s,%s,'draft',%s,%s,%s::jsonb,%s,%s) RETURNING id""",
        (program['code'], program['version'], program['name'], program['assignment_ref'], program['mode'],
         program['assessment_configuration_id'], program['catalog_version_id'],
         json.dumps(program['source_refs_json']), definition, publisher_user_id)).fetchone()
    for order, role_id in enumerate(role_ids):
        connection.execute("""INSERT INTO assessment_program_allowed_roles
            (program_definition_id,role_profile_version_id,display_order) VALUES(%s,%s,%s)""",
            (row['id'], role_id, order))
    return dict(connection.execute("""UPDATE assessment_program_definitions
        SET status='published',published_at=NOW() WHERE id=%s RETURNING *""", (row['id'],)).fetchone())


def publish_catalog_configuration(connection, *, code: str, baseline: dict, catalog_id: int,
                                  publisher: int, reason: str) -> dict:
    """Reuse the ordinary configuration lifecycle for a program's pinned catalog."""
    from Api.assessment_authoring_service import assessment_authoring_service
    from Api.assessment_configuration import definition_checksum as config_checksum

    config = connection.execute("SELECT * FROM assessment_configurations WHERE code=%s", (code,)).fetchone()
    source_keys = ("methodology_version_id", "scenario_version_id")
    if config is None:
        config = assessment_authoring_service.create_configuration(
            connection, code=code, name=baseline["name"], methodology_version_id=baseline["methodology_version_id"],
            scenario_version_id=baseline["scenario_version_id"], catalog_version_id=catalog_id,
            actor_user_id=publisher, comment=reason,
        )
    if (config["status"] not in {"draft", "published"} or config["catalog_version_id"] != catalog_id
            or config["is_default"] or any(config[key] != baseline[key] for key in source_keys)):
        raise ValueError("PILOT_PLAN_CONFIGURATION_SCOPE_MISMATCH")
    if config["status"] == "draft":
        config = assessment_authoring_service.publish_configuration(
            connection, configuration_id=config["id"], make_default=False, actor_user_id=publisher, comment=reason,
        )
    if not isinstance(config["prompt_bundle_json"], dict) or (
        config_checksum(config["prompt_bundle_json"]) != config["prompt_bundle_checksum"]
    ):
        raise ValueError("PILOT_PLAN_CONFIGURATION_SCOPE_MISMATCH")
    return dict(config)


def list_published(connection) -> list[dict]:
    rows = connection.execute("""SELECT p.id,p.code,p.version,p.name,p.assignment_ref,p.mode,
            p.assessment_configuration_id,p.catalog_version_id,p.source_refs_json,p.definition_checksum,p.published_at,
            COALESCE(jsonb_agg(jsonb_build_object(
              'version_id',rv.id,'code',r.code,'version',rv.version,
              'name',rv.definition_json->'description'->>'name') ORDER BY ar.display_order,rv.id)
              FILTER (WHERE rv.id IS NOT NULL),'[]'::jsonb) AS roles
        FROM assessment_program_definitions p
        LEFT JOIN assessment_program_allowed_roles ar ON ar.program_definition_id=p.id
        LEFT JOIN assessment_role_profile_versions rv ON rv.id=ar.role_profile_version_id
        LEFT JOIN assessment_role_profiles r ON r.id=rv.role_profile_id
        WHERE p.status='published'
        GROUP BY p.id ORDER BY p.code,p.version""").fetchall()
    from Api.assessment import one_reply
    result = []
    for row in rows:
        if retirement.retired(row) or (one_reply.selected(row) and not assignable(row)):
            continue
        item = dict(row)
        available_ids = {int(role['version_id']) for role in item.get('roles') or []}
        item['role_capabilities'] = _base_role_capabilities(
            connection, available_version_ids=available_ids,
        )
        result.append(item)
    return result


def allows_new_assignment(program: dict) -> bool:
    """Historical format check retained for AC8 ownership classification."""
    from Api.assessment.assignment import supports_program

    return supports_program(program)


def assignable(program: dict) -> bool:
    """Check current admission without reclassifying historical connections as legacy data."""
    status = program.get('program_status', program.get('status', 'published'))
    return status == 'published' and not retirement.retired(program) and allows_new_assignment(program)


def list_assignable(connection) -> list[dict]:
    return [program for program in list_published(connection) if assignable(program)]


def current_connection(connection, *, organization_id: int, lock_program: bool = False) -> dict | None:
    lock_clause = " FOR SHARE OF p" if lock_program else ""
    row = connection.execute("""SELECT c.id AS connection_id,c.organization_id,c.connected_at,
            p.id AS program_definition_id,p.code AS program_code,p.version AS program_version,
            p.name AS program_name,p.assignment_ref,p.mode,p.status AS program_status,
            p.assessment_configuration_id,p.catalog_version_id,p.source_refs_json,p.definition_checksum
        FROM organization_assessment_program_connections c
        JOIN assessment_program_definitions p ON p.id=c.program_definition_id
        WHERE c.organization_id=%s AND c.is_current=TRUE""" + lock_clause, (organization_id,)).fetchone()
    if not row:
        return None
    result = dict(row)
    result['roles'] = [dict(role) for role in connection.execute(
        """SELECT rv.id AS version_id,r.code,rv.version,
                  rv.definition_json->'description'->>'name' AS name
           FROM assessment_program_allowed_roles ar
           JOIN assessment_role_profile_versions rv ON rv.id=ar.role_profile_version_id
           JOIN assessment_role_profiles r ON r.id=rv.role_profile_id
           WHERE ar.program_definition_id=%s AND rv.status='published'
             AND (r.scope='base' OR (r.scope='organization' AND r.organization_id=%s))
           ORDER BY ar.display_order,rv.id""",
        (result['program_definition_id'],organization_id),
    ).fetchall()]
    result['role_capabilities'] = _base_role_capabilities(
        connection,
        available_version_ids={int(role['version_id']) for role in result['roles']},
    )
    return result


def assignment_options(connection, *, organization_id: int) -> dict:
    program = current_connection(connection, organization_id=organization_id)
    if not program or program['program_status'] != 'published' or not assignable(program):
        return {'configurations': [], 'roles': []}
    configuration = connection.execute("""SELECT c.id,c.name,c.catalog_version_id
        FROM assessment_configurations c JOIN m5_catalogs catalog ON catalog.id=c.catalog_version_id
        WHERE c.id=%s AND c.status='published' AND catalog.id=%s
          AND catalog.status='published' AND catalog.usage_scope='assessment'
          AND (catalog.organization_id IS NULL OR catalog.organization_id=%s)""",
        (program['assessment_configuration_id'],program['catalog_version_id'],organization_id)).fetchone()
    if configuration is None:
        return {'configurations': [], 'roles': []}
    return {'configurations': [dict(configuration)],
            'roles': [{key: role[key] for key in ('version_id', 'name', 'version')} for role in program['roles']]}


def validate_questionnaire_assignment(connection, *, organization_id: int,
                                      assignment_ref: str) -> dict | None:
    """Bind new questionnaire work to the exact current program when one exists.

    Organizations without a ProgramDefinition keep the historical questionnaire
    path.  The organization row lock serializes this check with program changes.
    """
    connection.execute("SELECT id FROM organizations WHERE id=%s FOR SHARE", (organization_id,))
    program = current_connection(connection, organization_id=organization_id, lock_program=True)
    if not program:
        return None
    if program['program_status'] != 'published' or retirement.retired(program):
        raise ValueError('PROGRAM_NOT_AVAILABLE_FOR_NEW_ASSIGNMENTS')
    if str(program['assignment_ref']) != str(assignment_ref or '').strip():
        raise ValueError('PROGRAM_ASSIGNMENT_REF_MISMATCH')
    return program


def connect(connection, *, organization_id: int, program_definition_id: int,
            actor_user_id: int, operation_id: str) -> dict:
    from Api import retired_assessment_operations

    connection.execute("SELECT id FROM organizations WHERE id=%s FOR UPDATE", (organization_id,))
    fingerprint = hashlib.sha256(f'{organization_id}:{program_definition_id}'.encode()).hexdigest()
    retired = retired_assessment_operations.read(connection, kind='connection',
        organization_id=organization_id, actor_scope=0, operation_id=operation_id)
    if retired:
        if retired['request_fingerprint'] != fingerprint:
            raise ValueError('PROGRAM_CONNECTION_IDEMPOTENCY_CONFLICT')
        raise ValueError('PROGRAM_CONNECTION_OPERATION_RETIRED')
    prior = connection.execute("""SELECT request_fingerprint FROM organization_assessment_program_connections
        WHERE organization_id=%s AND operation_id=%s""", (organization_id, operation_id)).fetchone()
    if prior:
        if prior['request_fingerprint'] != fingerprint:
            raise ValueError('PROGRAM_CONNECTION_IDEMPOTENCY_CONFLICT')
        row = connection.execute("""SELECT c.id AS connection_id,c.organization_id,c.connected_at,
                p.id AS program_definition_id,p.code AS program_code,p.version AS program_version,
                p.name AS program_name,p.assignment_ref,p.mode,p.status AS program_status,
                p.assessment_configuration_id,p.catalog_version_id,p.source_refs_json,p.definition_checksum
            FROM organization_assessment_program_connections c
            JOIN assessment_program_definitions p ON p.id=c.program_definition_id
            WHERE c.organization_id=%s AND c.operation_id=%s""",
            (organization_id,operation_id)).fetchone()
        return dict(row)
    program = connection.execute("""SELECT * FROM assessment_program_definitions
        WHERE id=%s FOR SHARE""", (program_definition_id,)).fetchone()
    if not program or program['status'] != 'published':
        raise ValueError('PROGRAM_NOT_AVAILABLE')
    if not assignable(program):
        raise ValueError('PROGRAM_NOT_AVAILABLE')
    from Api.assessment import one_reply
    if one_reply.selected(program):
        one_reply.require_environment(connection)
    current = current_connection(connection, organization_id=organization_id)
    if current and int(current['program_definition_id']) == program_definition_id:
        return current
    if (program.get('source_refs_json') or {}).get('pilot_plan_admission') is not None:
        from Api.pilot_plan_binding import validate_published_program

        validate_published_program(connection, dict(program))
    connection.execute("""UPDATE organization_assessment_program_connections
        SET is_current=FALSE,superseded_at=NOW()
        WHERE organization_id=%s AND is_current=TRUE""", (organization_id,))
    connection.execute("""INSERT INTO organization_assessment_program_connections
        (organization_id,program_definition_id,connected_by_user_id,operation_id,request_fingerprint)
        VALUES(%s,%s,%s,%s,%s)""",
        (organization_id, program_definition_id, actor_user_id, operation_id, fingerprint))
    return current_connection(connection, organization_id=organization_id)


def public_program(value: dict | None) -> dict | None:
    """Program choice/connection APIs expose a ref, not hidden plan conditions."""
    if value is None:
        return None
    available = assignable(value)
    value = {**value, 'available_for_new_assignments': available}
    if available:
        value = {**value, 'runtime_kind': 'assessment'}
    sources = dict(value.get('source_refs_json') or {})
    if retirement.retired(value):
        sources.pop('assessment_execution', None)
        value = {**value, 'source_refs_json': sources}
    execution = sources.get("assessment_execution")
    if isinstance(execution, dict) and isinstance(execution.get("route"), list):
        value = {**value, "planned_total": len(execution["route"])}
        if execution.get("admission") in ("synthetic_only", "shared_test"):
            sources.pop("assessment_execution")
            return {**value, "source_refs_json": sources, "execution_contract": execution["execution"]["contract"]}
    snapshot = sources.get('pilot_plan_admission')
    if not isinstance(snapshot, dict):
        return dict(value)
    sources.pop('pilot_plan_admission')
    return {**value, 'source_refs_json': sources,
            'source_refs_projection': 'PUBLIC_REFS_NOT_EXECUTION_DEFINITION',
            'pilot_plan_ref': {key: snapshot.get(key) for key in
                ('contract', 'artifact_id', 'artifact_version', 'snapshot_checksum')}}


def resolve(connection, *, organization_id: int, assignment_ref: str,
            role_profile_version_id: int | None = None, program_definition_id: int | None = None,
            require_unambiguous_program: bool = False) -> dict:
    program = current_connection(connection, organization_id=organization_id, lock_program=True)
    if not program:
        raise ValueError('PROGRAM_NOT_CONNECTED')
    if program['program_status'] != 'published' or not assignable(program):
        raise ValueError('PROGRAM_NOT_AVAILABLE_FOR_NEW_ASSIGNMENTS')
    if program['assignment_ref'] != assignment_ref:
        raise ValueError('PROGRAM_ASSIGNMENT_REF_MISMATCH')
    from Api import m5_one_reply_catalog
    from Api.assessment import one_reply
    if one_reply.selected(program):
        one_reply.require_environment(connection)
        if program_definition_id is None:
            raise ValueError('PROGRAM_SOURCE_SELECTION_STALE')
    elif require_unambiguous_program and program_definition_id is None:
        # ID-less web submissions may belong to a superseded organization
        # connection with the same assignment ref. Keep the written-edition
        # safeguard even when historical connection rows are unavailable.
        alternate = connection.execute("""SELECT 1 FROM assessment_program_definitions p
            WHERE p.assignment_ref=%s AND p.status IN ('published','retired') AND (
                (p.code=%s AND p.version IN (%s,%s))
                OR (p.id<>%s AND EXISTS (
                    SELECT 1 FROM organization_assessment_program_connections link
                    WHERE link.organization_id=%s AND link.program_definition_id=p.id
                ))
            ) LIMIT 1""",
            (assignment_ref, m5_one_reply_catalog.PROGRAM_CODE,
             m5_one_reply_catalog.PROGRAM_VERSION, m5_one_reply_catalog.RELEASE_PROGRAM_VERSION,
             program['program_definition_id'], organization_id)).fetchone()
        if alternate is not None:
            raise ValueError('PROGRAM_SOURCE_SELECTION_STALE')
    if program_definition_id is not None and program['program_definition_id'] != program_definition_id:
        raise ValueError('PROGRAM_SOURCE_SELECTION_STALE')
    roles = connection.execute("""SELECT ar.role_profile_version_id,r.code AS role_code,
            rv.status AS role_status,rv.methodology_version
        FROM assessment_program_allowed_roles ar
        JOIN assessment_role_profile_versions rv ON rv.id=ar.role_profile_version_id
        JOIN assessment_role_profiles r ON r.id=rv.role_profile_id
        WHERE ar.program_definition_id=%s AND rv.status='published'
          AND (r.scope='base' OR (r.scope='organization' AND r.organization_id=%s))
        ORDER BY ar.display_order,ar.role_profile_version_id""",
        (program['program_definition_id'],organization_id)).fetchall()
    selected = [row for row in roles if role_profile_version_id is None
        or int(row['role_profile_version_id']) == role_profile_version_id]
    if role_profile_version_id is None and len(roles) != 1:
        raise ValueError('PROGRAM_ROLE_SELECTION_REQUIRED')
    if len(selected) != 1 or selected[0]['role_status'] != 'published':
        raise ValueError('PROGRAM_ROLE_NOT_AVAILABLE')
    configuration = connection.execute("""SELECT c.code,c.status,c.catalog_version_id,
            catalog.status AS catalog_status,catalog.usage_scope AS catalog_usage_scope,
            catalog.organization_id AS catalog_organization_id
        FROM assessment_configurations c JOIN m5_catalogs catalog ON catalog.id=c.catalog_version_id
        WHERE c.id=%s""", (program['assessment_configuration_id'],)).fetchone()
    if not configuration or configuration['status'] != 'published':
        raise ValueError('PROGRAM_CONFIGURATION_NOT_AVAILABLE')
    if configuration['catalog_status'] != 'published' or configuration['catalog_usage_scope'] != 'assessment':
        raise ValueError('PROGRAM_CATALOG_NOT_AVAILABLE')
    if int(configuration['catalog_version_id']) != int(program['catalog_version_id']):
        raise ValueError('PROGRAM_CATALOG_VERSION_MISMATCH')
    catalog_org = configuration['catalog_organization_id']
    if catalog_org is not None and int(catalog_org) != organization_id:
        raise ValueError('PROGRAM_CATALOG_SCOPE_MISMATCH')
    return {**program, **dict(configuration), **dict(selected[0]),
        'role_profile_version_id': int(selected[0]['role_profile_version_id'])}
