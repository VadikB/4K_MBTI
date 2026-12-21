"""Addressed withdrawal of published programs with an auditable preview."""
from __future__ import annotations

import hashlib
import json
import re
from types import SimpleNamespace

from Api import assessment_programs as programs
from Api.assessment import retirement
from Api.org_access import has_superadmin_access
from Api.platform_access import require_platform_permission


_IDENTITY = ("id", "code", "version", "definition_checksum")
_BINDING = (*_IDENTITY, "assignment_ref", "assessment_configuration_id", "catalog_version_id",
            "catalog_checksum", "prompt_bundle_checksum", "methodology_version_id", "scenario_version_id")
_BINDING_IDS = ("id", "assessment_configuration_id", "catalog_version_id",
                "methodology_version_id", "scenario_version_id")
_BINDING_CHECKSUMS = ("definition_checksum", "catalog_checksum", "prompt_bundle_checksum")
_PLAN_VERSION = 3
_KEEP_ACTIONS = ("keep_specialist", "keep_specialist_edu", "keep_student")
_RETIRE_ACTIONS = ("retire_pre_24_specialist", "retire_early_specialist_24", "retire_older_student")
_ACTIVE_WITHOUT_ASSESSMENT = """SELECT t.id, t.assignment_ref FROM organization_assessment_assignments t
    WHERE t.status='active' AND t.revoked_at IS NULL
      AND NOT EXISTS (SELECT 1 FROM assessments a WHERE a.assignment_id=t.id)"""
_SELECT = "WITH unpinned AS (" + _ACTIVE_WITHOUT_ASSESSMENT + """)
    SELECT p.*, c.code AS configuration_code, c.status AS configuration_status,
        c.catalog_version_id AS configured_catalog, c.methodology_version_id, c.scenario_version_id,
        c.prompt_bundle_checksum, k.status AS catalog_status, k.usage_scope, k.organization_id AS catalog_org,
        k.catalog_id, k.catalog_version, k.manifest_checksum AS catalog_checksum,
        roles.items AS roles, links.current_orgs, links.total AS connections, links.fingerprint AS connection_fingerprint,
        stats.assessments, stats.closed, stats.open_active, stats.unfrozen_active, stats.mismatches,
        stats.work, stats.result_revisions, stats.reports, stats.fingerprint AS assessment_fingerprint,
        invitations.active AS invitations_for_current_orgs,
        receipts.total AS explicit_assignment_receipts,
        unresolved.total AS possible_active_without_assessment
    FROM assessment_program_definitions p
    JOIN assessment_configurations c ON c.id=p.assessment_configuration_id
    JOIN m5_catalogs k ON k.id=p.catalog_version_id
    CROSS JOIN LATERAL (
        SELECT COALESCE(jsonb_agg(jsonb_build_object('id', v.id, 'status', v.status,
            'code', r.code, 'scope', r.scope, 'version', v.version) ORDER BY ar.display_order,v.id), '[]'::jsonb) AS items
        FROM assessment_program_allowed_roles ar
        JOIN assessment_role_profile_versions v ON v.id=ar.role_profile_version_id
        JOIN assessment_role_profiles r ON r.id=v.role_profile_id
        WHERE ar.program_definition_id=p.id
    ) roles
    CROSS JOIN LATERAL (
        SELECT count(*) AS total, count(*) FILTER (WHERE link.is_current) AS current_orgs,
            encode(sha256(convert_to(COALESCE(jsonb_agg(
                jsonb_build_array(link.id,link.organization_id,link.is_current) ORDER BY link.id)::text,''),'UTF8')),
                'hex') AS fingerprint
        FROM organization_assessment_program_connections link WHERE link.program_definition_id=p.id
    ) links
    CROSS JOIN LATERAL (
        SELECT count(*) AS assessments, count(*) FILTER (WHERE a.status='collection_closed') AS closed,
            count(*) FILTER (WHERE a.status<>'collection_closed'
                AND t.status='active' AND t.revoked_at IS NULL) AS open_active,
            count(*) FILTER (WHERE a.plan_json IS NULL
                AND t.status='active' AND t.revoked_at IS NULL) AS unfrozen_active,
            count(*) FILTER (WHERE a.program_checksum<>p.definition_checksum
                 OR (a.plan_json IS NOT NULL AND a.plan_json#>>'{program,checksum}'
                     IS DISTINCT FROM p.definition_checksum)) AS mismatches,
            COALESCE(sum(jobs.total),0)::bigint AS work,
            COALESCE(sum(results.revisions),0)::bigint AS result_revisions,
            COALESCE(sum(results.reports),0)::bigint AS reports,
            encode(sha256(convert_to(COALESCE(jsonb_agg(jsonb_build_array(a.assessment_id,a.status,
                a.program_checksum,a.plan_checksum,t.status,t.revoked_at IS NOT NULL,jobs.fingerprint,
                results.fingerprint) ORDER BY a.assessment_id)::text,''),'UTF8')),'hex') AS fingerprint
        FROM assessments a JOIN organization_assessment_assignments t ON t.id=a.assignment_id
        CROSS JOIN LATERAL (
            SELECT count(*) AS total, jsonb_agg(jsonb_build_array(w.id,w.state,w.attempt) ORDER BY w.id) AS fingerprint
            FROM assessment_work w WHERE w.assessment_id=a.assessment_id
        ) jobs
        CROSS JOIN LATERAL (
            SELECT count(DISTINCT rr.id) AS revisions, count(report.id) AS reports,
                jsonb_agg(jsonb_build_array(rr.id,rr.payload_checksum,report.id,report.c67_checksum)
                    ORDER BY rr.id,report.id) AS fingerprint
            FROM m8_results result JOIN m8_result_revisions rr ON rr.results_id=result.id
            LEFT JOIN m8_reports report ON report.result_revision_id=rr.id
            WHERE result.assessment_id=a.assessment_id
        ) results
        WHERE a.program_definition_id=p.id
    ) stats
    CROSS JOIN LATERAL (
        SELECT count(*) AS active FROM organization_invitations i
        JOIN organization_assessment_program_connections link ON link.organization_id=i.organization_id
        WHERE link.program_definition_id=p.id AND link.is_current AND i.revoked_at IS NULL
          AND i.used_at IS NULL AND i.expires_at>transaction_timestamp()
    ) invitations
    CROSS JOIN LATERAL (
        SELECT count(*) AS total FROM organization_assessment_assignment_operation_results receipt
        WHERE receipt.request_json->>'program_definition_id'=p.id::text
    ) receipts
    CROSS JOIN LATERAL (
        SELECT count(*) AS total FROM unpinned t
        WHERE t.assignment_ref=p.assignment_ref AND (
            NOT EXISTS (SELECT 1 FROM organization_assessment_source_bindings b WHERE b.assignment_id=t.id)
            OR EXISTS (SELECT 1 FROM organization_assessment_source_bindings b WHERE b.assignment_id=t.id
                         AND b.assessment_configuration_id=p.assessment_configuration_id)
        )
    ) unresolved
    ORDER BY p.id"""


def _identity(row):
    return {key: row[key] for key in _IDENTITY}


def _approved_identity(row):
    return {**{key: row[key] for key in _BINDING},
            "role_version_ids": sorted(role["id"] for role in row["roles"])}


def _positive_id(value):
    return type(value) is int and value > 0


def validate_approved(approved):
    """Validate independent, release-specific approval for the three exact bindings."""
    if not isinstance(approved, dict) or set(approved) != set(_KEEP_ACTIONS):
        raise ValueError("PROGRAM_RETIREMENT_APPROVED_ROSTER_REQUIRED")
    for item in approved.values():
        if not isinstance(item, dict) or set(item) != {*_BINDING, "role_version_ids"}:
            raise ValueError("PROGRAM_RETIREMENT_APPROVED_ROSTER_INVALID")
        role_ids = item["role_version_ids"]
        if (not all(_positive_id(item[key]) for key in _BINDING_IDS)
                or not all(isinstance(item[key], str) and item[key].strip() for key in ("code", "version", "assignment_ref"))
                or not all(isinstance(item[key], str) and re.fullmatch(r"[a-f0-9]{64}", item[key])
                           for key in _BINDING_CHECKSUMS)
                or not isinstance(role_ids, list) or not role_ids or not all(_positive_id(ident) for ident in role_ids)
                or role_ids != sorted(set(role_ids))):
            raise ValueError("PROGRAM_RETIREMENT_APPROVED_ROSTER_INVALID")
    if len({item["id"] for item in approved.values()}) != len(_KEEP_ACTIONS):
        raise ValueError("PROGRAM_RETIREMENT_APPROVED_ROSTER_INVALID")


def require_operator(connection, actor_user_id):
    row = connection.execute("SELECT id,email FROM users WHERE id=%s", (actor_user_id,)).fetchone()
    user = SimpleNamespace(**row) if row else None
    require_platform_permission(connection, user, "configuration.publish", global_only=True)
    if not has_superadmin_access(connection, user):
        raise PermissionError("PROGRAM_RETIREMENT_SUPERADMIN_REQUIRED")


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _row_checksum(row):
    return programs.definition_checksum(
        code=row["code"], version=row["version"], name=row["name"], assignment_ref=row["assignment_ref"],
        mode=row["mode"], configuration_id=row["assessment_configuration_id"],
        role_version_ids=[role["id"] for role in row["roles"]], catalog_version_id=row["catalog_version_id"],
        source_refs=row["source_refs_json"],
    )


def _project(row):
    refs = row["source_refs_json"] if isinstance(row["source_refs_json"], dict) else {}
    execution = refs.get("assessment_execution")
    execution = execution if isinstance(execution, dict) else {}
    package = execution.get("package")
    return {
        **_approved_identity(row), **{key: row[key] for key in (
            "status", "name", "configuration_code", "configuration_status", "configured_catalog", "catalog_status",
            "usage_scope", "catalog_org", "catalog_id", "catalog_version",
            "roles", "current_orgs", "connections", "connection_fingerprint",
            "assessments", "closed", "open_active", "unfrozen_active", "mismatches", "work",
            "result_revisions", "reports", "assessment_fingerprint", "invitations_for_current_orgs",
            "explicit_assignment_receipts", "possible_active_without_assessment",
        )},
        "admission": execution.get("admission"), "case_package": package.get("version") if isinstance(package, dict) else None,
        "assignable": programs.assignable(row),
    }


def _inventory(connection):
    rows = {row["id"]: row for row in connection.execute(_SELECT).fetchall()}
    # Before the Assessment is recorded, assignment_ref cannot identify the exact version.
    unpinned = connection.execute(
        f"SELECT count(*) AS total FROM ({_ACTIVE_WITHOUT_ASSESSMENT}) unpinned"
    ).fetchone()["total"]
    foreign_keys = connection.execute("""SELECT ref.conrelid::regclass::text AS relation, ref.conname AS name
        FROM pg_constraint ref WHERE ref.contype='f' AND ref.confrelid='assessment_program_definitions'::regclass
        ORDER BY relation,name""").fetchall()
    return rows, {"active_without_assessment": unpinned, "direct_foreign_keys": foreign_keys}


def inventory(connection):
    rows, dependencies = _inventory(connection)
    return {"programs": [_project(row) for row in rows.values()], **dependencies}


def _checked_member(rows, item):
    if not isinstance(item, dict) or set(item) != {*_IDENTITY, "action", "basis"}:
        raise ValueError("PROGRAM_RETIREMENT_SCOPE_INVALID")
    if (type(item["id"]) is not int or item["id"] <= 0 or not isinstance(item["action"], str)
            or not isinstance(item["basis"], str) or not item["basis"].strip()):
        raise ValueError("PROGRAM_RETIREMENT_SCOPE_INVALID")
    row = rows.get(item["id"])
    if row is None or any(row[key] != item[key] for key in _IDENTITY):
        raise ValueError("PROGRAM_RETIREMENT_IDENTITY_MISMATCH")
    return row


def _protect(row, action):
    from Api import m5_one_reply_catalog as bank

    role = "specialist_expert"
    if action == "keep_specialist":
        expected = (bank.PROGRAM_CODE, bank.RELEASE_PROGRAM_VERSION, bank.RELEASE_PACKAGE_VERSION)
        if ((row["code"], row["version"], _project(row)["case_package"]) != expected
                or row["catalog_version"] != bank.RELEASE_CATALOG_VERSION):
            return False
    elif action == "keep_specialist_edu":
        if (row["code"], row["version"], row["assignment_ref"]) != (
            "specialist_pilot", "2.3-edu", "specialist-pilot"
        ):
            return False
    elif action == "keep_student":
        if row["code"] != "student_pilot" or row["assignment_ref"] != "student-pilot":
            return False
        role = "student"
    else:
        return False
    if not programs.assignable(row):
        return False
    from Api.assessment.assignment import _execution

    return (_row_checksum(row) == row["definition_checksum"]
            and _execution(row)["catalog_checksum"] == row["catalog_checksum"]
            and row["configuration_status"] == row["catalog_status"] == "published"
            and row["configured_catalog"] == row["catalog_version_id"] and row["usage_scope"] == "assessment"
            and row["catalog_org"] is None
            and all(r["status"] == "published" for r in row["roles"])
            and any(r["code"] == role and r["scope"] == "base" for r in row["roles"]))


def _retirable(row, action):
    if action == "retire_older_student":
        return row["code"] == "student_pilot" and row["assignment_ref"] == "student-pilot"
    if row["code"] != "specialist_pilot" or row["assignment_ref"] != "specialist-pilot":
        return False
    if action == "retire_early_specialist_24":
        return row["version"] == "2.4" and _project(row)["case_package"] == "1.1.0"
    match = re.fullmatch(r"(\d+)\.(\d+)(?:\.\d+)?", row["version"])
    return action == "retire_pre_24_specialist" and match is not None and tuple(map(int, match.groups())) < (2, 4)


def preview(connection, *, scope, approved):
    validate_approved(approved)
    if not isinstance(scope, list):
        raise ValueError("PROGRAM_RETIREMENT_SCOPE_INVALID")
    rows, dependencies = _inventory(connection)
    approved_actions = {item["id"]: action for action, item in approved.items()}
    actions = {}
    blockers = []
    deferred = []
    for action, item in approved.items():
        row = rows.get(item["id"])
        if row is None or _approved_identity(row) != item:
            blockers.append({"id": item["id"], "reason": "APPROVED_PROGRAM_IDENTITY_MISMATCH"})
        elif not _protect(row, action):
            blockers.append({"id": item["id"], "reason": "PROTECTED_PROGRAM_UNASSIGNABLE"})
    for item in scope:
        row = _checked_member(rows, item)
        ident, action = row["id"], item["action"]
        if ident in actions:
            raise ValueError("PROGRAM_RETIREMENT_SCOPE_INVALID")
        actions[ident] = action
        if ident in approved_actions and action != approved_actions[ident]:
            blockers.append({"id": ident, "reason": "APPROVED_PROGRAM_ACTION_MISMATCH"})
        elif action in _KEEP_ACTIONS:
            if ident != approved[action]["id"]:
                blockers.append({"id": ident, "reason": "APPROVED_KEEP_TARGET_MISMATCH"})
        elif not _retirable(row, action) or row["status"] not in ("published", "retired"):
            blockers.append({"id": ident, "reason": "PROGRAM_OUTSIDE_RETIREMENT_SCOPE"})
        elif (_row_checksum(row) != row["definition_checksum"] or row["mismatches"]
              or (row["open_active"] and not retirement.retired(row)
                and not programs.allows_new_assignment(row))):
            blockers.append({"id": ident, "reason": "HISTORICAL_EXECUTION_NOT_VERIFIED"})
        elif row["status"] == "published" and row["possible_active_without_assessment"]:
            deferred.append({"id": ident, "reason": "ACTIVE_ASSIGNMENT_PROGRAM_UNRESOLVED",
                             "count": row["possible_active_without_assessment"]})
    for action in _KEEP_ACTIONS:
        if list(actions.values()).count(action) != 1:
            raise ValueError("PROGRAM_RETIREMENT_PROTECT_EXACTLY_THREE")
    inventory = {ident: _project(row) for ident, row in rows.items()}
    for ident, program in inventory.items():
        if ident not in actions and program["assignable"]:
            blockers.append({"id": ident, "reason": "UNCLASSIFIED_ASSIGNABLE_PROGRAM"})
        elif (ident not in actions and program["status"] == "published"
              and any(_retirable(rows[ident], action) for action in _RETIRE_ACTIONS)):
            # An old published edition can remain visible in platform checks
            # even when it is unavailable in the assignment selector.
            blockers.append({"id": ident, "reason": "UNCLASSIFIED_LEGACY_PUBLICATION"})
        if ident in actions:
            program["action"] = actions[ident]
            if actions[ident] in _RETIRE_ACTIONS and program["status"] == "published":
                program["current_orgs_requiring_review"] = program["current_orgs"]
    return {"policy_version": _PLAN_VERSION, "approved": approved, "scope": scope,
            "programs": list(inventory.values()), "blockers": blockers, "deferred": deferred, **dependencies}


def _lock_protected_dependencies(connection, ids):
    params = (ids,)
    connection.execute("""SELECT c.id FROM assessment_configurations c
        WHERE c.id IN (SELECT p.assessment_configuration_id FROM assessment_program_definitions p
                       WHERE p.id=ANY(%s))
        ORDER BY c.id FOR SHARE""", params).fetchall()
    connection.execute("""SELECT k.id FROM m5_catalogs k
        WHERE k.id IN (SELECT p.catalog_version_id FROM assessment_program_definitions p
                       WHERE p.id=ANY(%s))
        ORDER BY k.id FOR SHARE""", params).fetchall()
    connection.execute("""SELECT v.id FROM assessment_role_profile_versions v
        JOIN assessment_role_profiles r ON r.id=v.role_profile_id
        WHERE v.id IN (SELECT ar.role_profile_version_id FROM assessment_program_allowed_roles ar
                       WHERE ar.program_definition_id=ANY(%s))
        ORDER BY v.id FOR SHARE OF v,r""", params).fetchall()


def apply(connection, *, reviewed, approved, actor_user_id):
    """Revalidate a reviewed plan and journal the exact transition in the caller's transaction."""
    require_operator(connection, actor_user_id)
    validate_approved(approved)
    if (reviewed.get("policy_version") != _PLAN_VERSION or not isinstance(reviewed.get("scope"), list)
            or reviewed.get("approved") != approved):
        raise ValueError("PROGRAM_RETIREMENT_REVIEWED_PREVIEW_REQUIRED")
    approved_ids = sorted(item["id"] for item in approved.values())
    connection.execute("LOCK TABLE assessment_program_definitions IN SHARE ROW EXCLUSIVE MODE")
    connection.execute("SELECT id FROM assessment_program_definitions ORDER BY id FOR UPDATE").fetchall()
    _lock_protected_dependencies(connection, approved_ids)
    current = preview(connection, scope=reviewed["scope"], approved=approved)
    if reviewed["blockers"] or current["blockers"]:
        raise ValueError("PROGRAM_RETIREMENT_BLOCKED")
    deferred_ids = {row["id"] for row in reviewed["deferred"]}
    targets = [row for row in reviewed["programs"]
               if row.get("action") in _RETIRE_ACTIONS and row["status"] == "published"
               and row["id"] not in deferred_ids]
    receipt = _digest(reviewed)
    if targets:
        prior = connection.execute("""SELECT entity_id FROM assessment_definition_audit_log
            WHERE entity_type='assessment_program' AND action='retire'
              AND after_json->>'plan_checksum'=%s""", (receipt,)).fetchall()
        retired_ids = {row["id"] for row in current["programs"] if row["status"] == "retired"}
        if {row["entity_id"] for row in prior} == {row["id"] for row in targets} <= retired_ids:
            return {"changed": [], "plan_checksum": receipt, "inventory": current}
    if current != reviewed:
        raise ValueError("PROGRAM_RETIREMENT_PLAN_STALE")
    changed = []
    for row in targets:
        ident = row["id"]
        updated = connection.execute("""UPDATE assessment_program_definitions SET status='retired'
            WHERE id=%s AND NOT (id=ANY(%s)) AND status='published' AND definition_checksum=%s RETURNING id""",
            (ident, approved_ids, row["definition_checksum"])).fetchone()
        if updated is None:
            raise ValueError("PROGRAM_RETIREMENT_PLAN_STALE")
        connection.execute("""INSERT INTO assessment_definition_audit_log
            (entity_type,entity_id,action,actor_user_id,before_json,after_json,comment)
            VALUES('assessment_program',%s,'retire',%s,%s::jsonb,%s::jsonb,%s)""",
            (ident, actor_user_id, json.dumps({**_identity(row), "status": "published"}),
             json.dumps({**_identity(row), "status": "retired", "plan_checksum": receipt}), row["action"]))
        changed.append(ident)
    readback = preview(connection, scope=reviewed["scope"], approved=approved)
    if readback["blockers"]:
        raise ValueError("PROGRAM_RETIREMENT_READBACK_MISMATCH")
    return {"changed": changed, "plan_checksum": receipt, "inventory": readback}
