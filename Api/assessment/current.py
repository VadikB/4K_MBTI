"""Read-only cabinet projection for an ordinary, assignment-owned Assessment."""

from Api.assessment import assignment, clock, research, results, storage
from Api.assessment_assignment_cancellation import ASSIGNMENT_CANCELLATION_BLOCK_SQL


_ACTIVE_AFFILIATION_SQL = """organization.is_active AND EXISTS (
    SELECT 1 FROM organization_memberships m WHERE m.user_id=assignment.recipient_user_id
        AND m.organization_id=assignment.organization_id)"""


_FACTS_SQL = f"""
SELECT a.assessment_id, a.assignment_id, a.program_definition_id, a.status, a.position, a.profile_id,
       a.started_at, a.closed_at, a.close_reason, a.continue_requested, a.elapsed_seconds,
       a.elapsed_offset_seconds, a.plan_checksum, a.plan_json->'timing' AS timing,
       assignment.organization_id, assignment.recipient_user_id, assignment.assignment_ref,
       assignment.status AS assignment_status, assignment.revoked_at,
       assignment.created_at AS assignment_created_at, organization.name AS organization_name,
       program.name AS title, program.version AS program_version,
       ({_ACTIVE_AFFILIATION_SQL}) AS affiliation_valid,
       a.owner_user_id=assignment.recipient_user_id
          AND program.status IN ('published','retired')
          AND program.assignment_ref=assignment.assignment_ref
          AND program.catalog_version_id=a.catalog_version_id
          AND program.definition_checksum=a.program_checksum
          AND CASE WHEN a.plan_json IS NULL THEN EXISTS (
                  SELECT 1 FROM organization_assessment_source_bindings b
                  WHERE b.assignment_id=a.assignment_id
                    AND b.assessment_configuration_id=program.assessment_configuration_id
              ) ELSE a.plan_json->'program'->>'id'=program.id::text
                  AND a.plan_json->'program'->>'checksum'=a.program_checksum
                  AND a.plan_json->'program'->>'version'=program.version
                  AND a.plan_json->'program'->>'code'=program.code
                  AND a.plan_json->'catalog'->>'db_id'=a.catalog_version_id::text
                  AND a.plan_json->'profile'->>'id'=a.profile_id::text
                  AND a.plan_json->'profile'->>'checksum'=profile.checksum
                  AND profile.user_id=a.owner_user_id AND profile.organization_id=assignment.organization_id
                  AND profile.frozen_at IS NOT NULL END AS scope_valid,
       progress.planned, progress.presented, progress.closed, progress.completed, progress.last_completed,
       situation.situation_id, situation.state AS situation_state,
       COALESCE(answer.state='failed', FALSE) OR EXISTS (
           SELECT 1 FROM preparation_observations incident
           WHERE incident.source='alarm' AND incident.kind='assessment_case' AND incident.status='alarm'
             AND incident.scope_json->>'assessment_id'=a.assessment_id::text
             AND incident.scope_json->>'assignment_id'=assignment.id::text
             AND incident.scope_json->>'organization_id'=assignment.organization_id::text
             AND incident.scope_json->>'phase' IN ('profile','prepare','review','transition','dialogue','character','closure')
             AND incident.scope_json->>'outcome'='failed'
             AND (incident.scope_json->>'situation_id'=situation.situation_id::text
                  OR (incident.scope_json->>'situation_id' IS NULL
                      AND (incident.scope_json->>'position' IS NULL OR incident.scope_json->>'position'=a.position::text)))
       ) AS stage_failed,
       ({results.CLOSED_ASSESSMENT_SQL}) AS completed_collection,
       {results.CABINET_RESULT_FIELDS_SQL}
FROM assessments a
JOIN organization_assessment_assignments assignment ON assignment.id=a.assignment_id
JOIN organizations organization ON organization.id=assignment.organization_id
JOIN assessment_program_definitions program ON program.id=a.program_definition_id
LEFT JOIN assessment_personalized_profiles profile ON profile.id=a.profile_id
LEFT JOIN assessment_situations situation ON situation.assessment_id=a.assessment_id AND situation.position=a.position
LEFT JOIN LATERAL (
    SELECT action.state FROM assessment_actions action
    WHERE action.assessment_id=a.assessment_id AND action.situation_id=situation.situation_id
      AND action.state IN ('pending','failed') AND action.request_json->>'kind' IN ('turn','submit')
    ORDER BY action.created_at DESC,action.id DESC LIMIT 1
) answer ON situation.state='active'
LEFT JOIN LATERAL (
    SELECT CASE WHEN bool_and(item->'case'->>'id' <> '' AND item->'case'->>'version' <> '')
                       AND count(item->'case'->>'id')=count(*)
                       AND count(item->'case'->>'version')=count(*)
                THEN NULLIF(count(*),0)::int END AS planned,
           count(s.presented_at)::int AS presented, count(s.closed_at)::int AS closed,
           count(s.closed_at) FILTER (WHERE s.close_reason=ANY(%s))::int AS completed,
           max(route.ordinality) FILTER (WHERE s.closed_at IS NOT NULL AND s.close_reason=ANY(%s))::int
               AS last_completed
    FROM jsonb_array_elements(CASE WHEN jsonb_typeof(a.plan_json->'route')='array'
                                   THEN a.plan_json->'route' END) WITH ORDINALITY AS route(item,ordinality)
    LEFT JOIN assessment_situations s ON s.assessment_id=a.assessment_id AND s.position=route.ordinality-1
          AND s.case_id=route.item->'case'->>'id' AND s.case_version=route.item->'case'->>'version'
) progress ON TRUE
{results.CABINET_RESULT_JOINS_SQL}
WHERE assignment.assignment_ref<>%s
"""


def facts_parameters(*parameters):
    completed_reasons = list(storage.COMPLETED_AS_REASONS)
    return completed_reasons, completed_reasons, research.ASSIGNMENT_REF, *parameters


def completed_registry_source():
    return f"""SELECT * FROM ({_FACTS_SQL}
        AND assignment.organization_id=%s AND assignment.status='active' AND assignment.revoked_at IS NULL
        AND ({results.CLOSED_ASSESSMENT_SQL})) cabinet
        WHERE scope_valid AND affiliation_valid AND planned IS NOT NULL"""


def _facts(connection, condition, parameters):
    if not assignment.schema_available(connection):
        return []
    return connection.execute(
        _FACTS_SQL + condition + " ORDER BY assignment.id DESC", facts_parameters(*parameters),
    ).fetchall()


def _project(row, *, owner_history=False):
    status = row["status"]
    if row["assignment_status"] != "active" or row["revoked_at"] is not None:
        status = "cancelled"
    elif (not row["scope_valid"]
          or not (row["affiliation_valid"] or (owner_history and row["completed_collection"]))
          or (status != "awaiting_profile" and not row["planned"])
          or (status == "collection_closed" and not row["completed_collection"])):
        status = "unknown"
    progress = None if status in {"unknown", "cancelled"} or not row["planned"] else {
        key: row[key] for key in ("planned", "presented", "closed", "completed")
    }
    known = status not in {"unknown", "cancelled"}
    outcome = results.cabinet_outcome(row) if status == "collection_closed" and row["completed_collection"] else None
    if outcome and outcome["report_id"] and isinstance(row["partial_result"], dict):
        saved = row["partial_result"]
        saved_progress = saved.get("progress")
        if isinstance(saved_progress, dict) and saved.get("plan_revision_id") == row["plan_checksum"] and all(
            type(saved_progress.get(key)) is int for key in progress
        ) and (0 <= saved_progress["completed"] <= saved_progress["closed"]
               <= saved_progress["presented"] <= saved_progress["planned"] == progress["planned"]):
            progress = {key: saved_progress[key] for key in progress}
    return {
        "assignment_id": int(row["assignment_id"]),
        "assessment_id": str(row["assessment_id"]) if known else None,
        "runtime_kind": "assessment",
        "program_definition_id": row["program_definition_id"],
        "program_version": row["program_version"],
        "status": status,
        "progress": progress,
        "outcome": outcome,
        "start_accepted": known and bool(row["started_at"] or row["continue_requested"] or row["position"]),
        "situation_id": str(row["situation_id"]) if known and row["situation_id"] else None,
        "situation_state": row["situation_state"] if known else None,
        "awaiting_first_presentation": known and status == "waiting" and row["started_at"] is None,
        "needs_check": known and (row["situation_state"] == "failed" or row["stage_failed"]),
        "profile_id": int(row["profile_id"]) if known and row["profile_id"] else None,
    }


def owned(connection, user_id):
    rows = _facts(connection, f""" AND assignment.recipient_user_id=%s AND assignment.status='active'
        AND assignment.revoked_at IS NULL
        AND (({_ACTIVE_AFFILIATION_SQL}) OR ({results.CLOSED_ASSESSMENT_SQL}))""", (user_id,))
    at = storage.now(connection) if rows else None
    items = []
    for row in rows:
        item = _project(row, owner_history=True)
        timing = row["timing"]
        if item["progress"] and isinstance(timing, dict) and all(
            type(timing.get(key)) is int and timing[key] > 0
            for key in ("time_budget_seconds", "calendar_window_seconds")
        ):
            intervals = connection.execute("""SELECT kind,started_at,ended_at FROM assessment_clock_intervals
                WHERE assessment_id=%s ORDER BY started_at,id""", (row["assessment_id"],)).fetchall()
            item.update(clock.inspect({**row, "plan_json": {"timing": timing}}, intervals, at))
            item["timing"] = timing
        items.append({
            **item, "title": f'{row["title"]} · {row["program_version"]}',
            "organization_id": row["organization_id"], "organization_name": row["organization_name"],
            "assignment_created_at": row["assignment_created_at"],
            "position": row["position"], "last_completed": row["last_completed"],
            "plan_checksum": row["plan_checksum"], "started_at": row["started_at"],
            "closed_at": row["closed_at"], "close_reason": row["close_reason"],
        })
    return items


def completed_assignment_refs(connection, *, organization_id, user_id):
    rows = _facts(connection, f""" AND assignment.organization_id=%s AND assignment.recipient_user_id=%s
        AND assignment.status='active' AND assignment.revoked_at IS NULL
        AND ({results.CLOSED_ASSESSMENT_SQL})""", (organization_id, user_id))
    return {row["assignment_ref"] for row in rows if row["scope_valid"] and row["affiliation_valid"] and row["planned"]}


def admin_rows(connection, organization_ids):
    rows = _facts(connection, " AND assignment.organization_id=ANY(%s)", (organization_ids,))
    if not rows:
        return []
    permissions = connection.execute(f"""
        SELECT assignment.id, ({ASSIGNMENT_CANCELLATION_BLOCK_SQL}) IS NULL AS can_cancel
        FROM organization_assessment_assignments assignment
        WHERE assignment.id=ANY(%s) AND assignment.status='active' AND assignment.revoked_at IS NULL
    """, ([row["assignment_id"] for row in rows],)).fetchall()
    can_cancel = {row["id"]: row["can_cancel"] for row in permissions}
    items = []
    for row in rows:
        projection = _project(row)
        items.append({
            "organization_id": row["organization_id"], "recipient_user_id": row["recipient_user_id"],
            "assignment_ref": row["assignment_ref"], "assignment_status": row["assignment_status"],
            "assignment_created_at": row["assignment_created_at"], "revoked_at": row["revoked_at"],
            **projection, "can_cancel": projection["status"] != "unknown" and can_cancel.get(row["assignment_id"], False),
        })
    return items


def for_assignment(connection, *, organization_id, user_id, assignment_id):
    rows = _facts(connection, """ AND assignment.id=%s AND assignment.organization_id=%s
        AND assignment.recipient_user_id=%s""", (assignment_id, organization_id, user_id))
    return _project(rows[0]) if rows else None
