"""Служебные сообщения о дефиците данных и расхождениях M7."""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone

from Api import preparation_observation as observation


logger = logging.getLogger(__name__)


OUTCOMES = {
    "pending": "Ожидается результат подготовки",
    "completed": "Подготовка завершена",
    "excluded": "Ситуация исключена",
    "failed": "Подготовка завершилась с ошибкой",
    "no_route": "Нет доступных ситуаций",
    "corrected": "Выбранная версия устранила расхождение",
    "replaced": "Ситуация заменена",
    "started": "Оценка началась",
}

FAILURE_STAGES = {
    "18/profile_fit": "18/profile_fit · Проверка применимости ситуации",
    "18/work_task": "18/work_task · Выбор рабочей задачи",
    "functional_materials": "Генерация материалов ситуации",
    "functional_handoff": "Проверка и сохранение материала",
    "functional_tester_admission": "Проверка допуска материалов ситуации",
}

REFERENCE_SQL = "('P4K-' || upper(substr(encode(sha256(convert_to('alarm:' || alarm.operation_id, 'UTF8')), 'hex'), 1, 24)))"

_SELECT = f"""
    SELECT alarm.id * 3 AS cursor, {REFERENCE_SQL} AS reference, alarm.kind, alarm.scope_json, alarm.status AS alarm_status,
           a.id AS assignment_id, a.organization_id, c.cycle_id, c.started_at AS cycle_started_at,
           op.status AS operation_status, op.result_json->>'stage' AS failure_stage,
           op.completed_at AT TIME ZONE current_setting('TimeZone') AS operation_finished_at,
           alarm.stage_started_at AS updated_at, seen.stage,
           situation.assessment_situation_id, situation.created_at AS result_at,
           COALESCE(pos.position_no, CASE WHEN decision.id IS NOT NULL THEN
               CASE WHEN op.request_json->>'kind' IS DISTINCT FROM 'next' THEN 1
                    WHEN jsonb_typeof(op.request_json #> '{{next_preparation_scope,after_position_no}}') = 'number'
                    THEN (op.request_json #>> '{{next_preparation_scope,after_position_no}}')::integer + 1 END
           END) AS position_no,
           route_alarm.operation_id AS route_alarm_key, current_as.assessment_situation_id AS current_situation_id
    FROM preparation_observations alarm
    JOIN m5_cycles c ON c.cycle_id::text = alarm.scope_json->>'cycle_id' AND c.usage_scope = 'assessment'
    JOIN organization_assessment_assignments a ON a.id = c.assignment_id
        AND a.organization_id = c.organization_id AND a.recipient_user_id = c.owner_user_id
    LEFT JOIN product_cycle_preparation_operations op ON op.operation_id = alarm.scope_json->>'operation_id'
        AND op.user_id = c.owner_user_id
    LEFT JOIN LATERAL (
        SELECT stage FROM preparation_observations
        WHERE source = 'cycle' AND operation_id = op.operation_id ORDER BY id DESC LIMIT 1
    ) seen ON TRUE
    LEFT JOIN m7_route_decisions decision ON decision.id::text = alarm.scope_json->>'decision_id'
        AND decision.cycle_db_id = c.id AND decision.status = 'SELECTED'
    LEFT JOIN m7_route_assignments attached ON attached.decision_id = decision.id
    LEFT JOIN m5_assessment_situations situation ON situation.id = attached.assessment_situation_db_id
        AND situation.cycle_db_id = c.id AND situation.snapshot_json #> '{{admission,admitted}}' = 'true'::jsonb
    LEFT JOIN m7_route_position_as_history history ON history.assessment_situation_db_id = situation.id
    LEFT JOIN m7_route_positions pos ON pos.id = history.position_id AND pos.cycle_db_id = c.id
    LEFT JOIN m5_assessment_situations current_as ON current_as.id = pos.current_as_db_id
        AND current_as.cycle_db_id = c.id
    LEFT JOIN preparation_observations route_alarm ON route_alarm.source = 'alarm'
        AND route_alarm.operation_id = alarm.scope_json->>'route_alarm_key' AND route_alarm.attempt_token = 'alarm'
    WHERE alarm.source = 'alarm' AND alarm.attempt_token = 'alarm' AND (alarm.status = 'alarm' OR (alarm.kind = 'context_case' AND alarm.status = 'resolved'))
"""


def _key(cycle_id, revision_id, kind, *parts):
    identity = [str(cycle_id), str(revision_id), kind, *parts]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()


def _fields(value, *names):
    return {name: value[name] for name in names if value.get(name) is not None}


def _versions(versions):
    return {
        name: _fields(value, "id", "code", "version", "checksum", "path") if isinstance(value, dict) else str(value)
        for name, value in (versions or {}).items() if name in {"program", "battery", "rules", "model", "catalog"}
    }


def _gap(gap):
    fact = _fields(gap, "key", "label", "reason", "material_id", "applied")
    if gap.get("supplement"):
        fact["supplement"] = gap["supplement"][:1500]
    if gap.get("source"):
        fact["source"] = _fields(gap["source"], "kind", "ref", "label")
    if gap.get("basis"):
        basis = _fields(gap["basis"], "stage", "rule", "model", "receipt", "field", "path", "outcome")
        for field in ("rule", "model"):
            if isinstance(basis.get(field), dict):
                basis[field] = _fields(basis[field], "id", "version", "checksum", "path", "model")
        fact["basis"] = basis
    return fact


def _route_coverage(coverage):
    result = _fields(coverage, "available_target_count", "minimum_target_count", "minimum_target_count_met",
                     "required_target_count", "required_target_ids", "available_required_target_count",
                     "missing_required_target_ids", "required_target_ids_met", "missing_target_ids",
                     "selected_case_ids", "battery_case_ids")
    for field in ("battery_cases", "selected_cases"):
        result[field] = [_fields(case, "case_id", "case_version", "target_ids") for case in coverage.get(field, [])]
    result["excluded_cases"] = [
        {**_fields(case, "case_id", "case_version", "reason_code", "status", "stage", "affected_target_ids",
                   "reasons", "message"),
         "criteria": [_fields(item, "criterion", "component", "status", "label") for item in case.get("criteria", [])]}
        for case in coverage.get("excluded_cases", [])
    ]
    result["case_discrepancies"] = [
        _fields(case, "case_id", "case_version", "reason_code", "requirement_kind", "expected_target_count",
                "planned_target_count", "required_target_ids", "missing_target_ids", "unexpected_target_ids")
        for case in coverage.get("case_discrepancies", [])
    ]
    result["target_gaps"] = [
        _fields(target, "indicator_id", "reason_code", "case_ids") for target in coverage.get("target_gaps", [])
    ]
    return result


def _record(connection, *, key, kind, cycle_id, operation_id, questionnaire_revision_id, outcome, payload):
    scope = {
        "cycle_id": str(cycle_id), "questionnaire_revision_id": str(questionnaire_revision_id),
        "origin_operation_id": str(operation_id), "operation_id": str(operation_id), "outcome": outcome,
        **payload,
    }
    connection.execute("""
        INSERT INTO preparation_observations (source, operation_id, attempt_token, kind, stage, scope_json, status)
        VALUES ('alarm', %s, 'alarm', %s, 'alarm', %s::jsonb, 'alarm')
        ON CONFLICT (source, operation_id, attempt_token) DO UPDATE
        SET scope_json = EXCLUDED.scope_json || jsonb_build_object('origin_operation_id',
                          preparation_observations.scope_json->'origin_operation_id'),
            stage_started_at = clock_timestamp()
        WHERE preparation_observations.status = 'alarm'
          AND (EXCLUDED.scope_json->>'outcome' <> 'pending'
               OR preparation_observations.scope_json->>'outcome' IN ('pending', 'failed'))
          AND preparation_observations.scope_json IS DISTINCT FROM
               (EXCLUDED.scope_json || jsonb_build_object('origin_operation_id',
                preparation_observations.scope_json->'origin_operation_id'))
    """, (key, kind, json.dumps(scope, ensure_ascii=False)))
    return observation.reference("alarm", key)


def record_route(connection, *, cycle_id, operation_id, questionnaire_revision_id,
                 coverage, versions, outcome="pending"):
    if not coverage.get("alarm_required"):
        return None
    key = _key(cycle_id, questionnaire_revision_id, "route")
    return _record(connection, key=key, kind="route", cycle_id=cycle_id, operation_id=operation_id,
                   questionnaire_revision_id=questionnaire_revision_id, outcome=outcome,
                   payload={"coverage": _route_coverage(coverage), "versions": _versions(versions)})


def record_deficit(connection, *, cycle_id, operation_id, questionnaire_revision_id, case_id,
                   case_version, gaps, decision_id=None, position=None, situation_id=None,
                   selection=None, versions=None, outcome="pending"):
    key = _key(cycle_id, questionnaire_revision_id, "deficit", case_id, case_version,
               str(decision_id) if decision_id else None)
    if not gaps:
        if outcome == "completed" and decision_id:
            _resolve_deficit(connection, key=key, operation_id=operation_id, situation_id=situation_id)
        return None
    payload = {
        "case_id": case_id, "case_version": case_version, "position": position,
        "decision_id": str(decision_id) if decision_id else None,
        "situation_id": str(situation_id) if situation_id else None,
        "gaps": [_gap(gap) for gap in gaps], "versions": _versions(versions),
        "selection": _fields(selection or {}, "status", "reason_code", "stage", "replacement_case_id",
                             "replacement_case_version", "decision_id"),
        "route_alarm_key": _key(cycle_id, questionnaire_revision_id, "route"),
    }
    return _record(connection, key=key, kind="deficit", cycle_id=cycle_id, operation_id=operation_id,
                   questionnaire_revision_id=questionnaire_revision_id, outcome=outcome, payload=payload)


def _resolve_deficit(connection, *, key, operation_id, situation_id):
    # The hidden marker prevents an older preparation attempt from reactivating a resolved gap.
    resolution = {"outcome": "resolved", "operation_id": str(operation_id)}
    if situation_id:
        resolution["situation_id"] = str(situation_id)
    connection.execute("""
        INSERT INTO preparation_observations (source, operation_id, attempt_token, kind, stage, scope_json, status)
        VALUES ('alarm', %s, 'alarm', 'deficit', 'alarm', %s::jsonb, 'resolved')
        ON CONFLICT (source, operation_id, attempt_token) DO UPDATE
        SET status = 'resolved', stage_started_at = clock_timestamp(),
            scope_json = preparation_observations.scope_json || EXCLUDED.scope_json
        WHERE preparation_observations.status = 'alarm'
    """, (key, json.dumps(resolution)))


def record_context(connection, *, cycle_id, operation_id, questionnaire_revision_id, case_id, case_version,
                   decision_id, versions, order, at, receipt=None, selected=None, situation_id=None):
    """Project a committed receipt into one card per cause and keep older observations."""
    subject = _key(cycle_id, questionnaire_revision_id, "context_case", case_id, case_version, decision_id)
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (int.from_bytes(bytes.fromhex(subject[:16]), signed=True),))
    if selected is not None:
        final = {"order": order, "operation_id": operation_id, "at": at,
                 "selected": selected, "situation_id": situation_id}
        connection.execute("""
            INSERT INTO preparation_observations (source, operation_id, attempt_token, kind, stage, scope_json, status)
            VALUES ('context_case_selection', %s, 'final', 'context_case', 'alarm', %s::jsonb, 'completed')
            ON CONFLICT (source, operation_id, attempt_token) DO UPDATE SET scope_json=EXCLUDED.scope_json
            WHERE preparation_observations.scope_json->'order' < EXCLUDED.scope_json->'order'
        """, (subject, json.dumps(final, ensure_ascii=False)))
    else:
        latest = connection.execute("""
            SELECT scope_json FROM preparation_observations
            WHERE source='context_case_selection' AND operation_id=%s AND attempt_token='final'
        """, (subject,)).fetchone()
        final = latest["scope_json"] if latest else None
    rows = connection.execute("""
        SELECT operation_id, scope_json FROM preparation_observations
        WHERE source='alarm' AND kind='context_case' AND scope_json->>'subject'=%s
    """, (subject,)).fetchall()
    existing = {row["operation_id"]: row["scope_json"] for row in rows}
    keys = {_key(subject, "", "cause", item["key"]): item for item in (receipt or {}).get("findings", [])}
    for key in existing.keys() | keys.keys():
        scope = existing.get(key)
        finding = keys.get(key)
        if finding is None and selected is None:
            continue
        event = {"order": order, "operation_id": operation_id, "at": at,
                 **({"receipt": {k: v for k, v in receipt.items() if k != "findings"}, "finding": finding}
                    if finding else {"selected": selected, "situation_id": situation_id})}
        if scope is None:
            scope = {
                "subject": subject, "cycle_id": cycle_id, "questionnaire_revision_id": questionnaire_revision_id,
                "origin_operation_id": operation_id, "case_id": case_id, "case_version": case_version,
                "decision_id": decision_id, "versions": _versions(versions), "history": [],
                "route_alarm_key": _key(cycle_id, questionnaire_revision_id, "route"),
            }
        if any(entry["order"] == order for entry in scope["history"]):
            continue
        scope["history"].append(event)
        if final and not any(entry["order"] == final["order"] for entry in scope["history"]):
            scope["history"].append(final)
        scope["history"].sort(key=lambda entry: entry["order"])
        scope["origin_operation_id"] = scope["history"][0]["operation_id"]
        # A delivery retry can arrive after selection. Derive the projection from the
        # sorted history instead of allowing an older event to reset the outcome.
        last = scope["history"][-1]
        detection = next(entry for entry in reversed(scope["history"]) if "finding" in entry)
        resolved = ("selected" in last and last["selected"]["verified"]
                    and detection["finding"]["key"] not in last["selected"]["cause_keys"])
        scope.update(operation_id=last["operation_id"], finding=detection["finding"],
                     receipt=detection["receipt"], situation_id=last.get("situation_id"),
                     selected=last.get("selected"), outcome="corrected" if resolved else
                     "completed" if last.get("situation_id") else "pending")
        connection.execute("""
            INSERT INTO preparation_observations (source, operation_id, attempt_token, kind, stage, scope_json, status)
            VALUES ('alarm', %s, 'alarm', 'context_case', 'alarm', %s::jsonb, %s)
            ON CONFLICT (source, operation_id, attempt_token) DO UPDATE
            SET scope_json=EXCLUDED.scope_json, status=EXCLUDED.status, stage_started_at=clock_timestamp()
        """, (key, json.dumps(scope, ensure_ascii=False), "resolved" if resolved else "alarm"))


def save_context_review(connection, *, attempt_token, scope, order, receipt=None, selected=None, situation_id=None):
    event = {"order": order, "at": datetime.now(timezone.utc).isoformat(), **({"receipt": receipt} if receipt is not None else
                               {"selected": selected, "situation_id": situation_id})}
    events = [{**scope, **event}] if selected is not None or (receipt or {}).get("findings") else []
    connection.execute("""
        UPDATE preparation_observations
        SET scope_json=scope_json || jsonb_build_object('context_case_scope', %s::jsonb, 'context_case_reviews',
            COALESCE(scope_json->'context_case_reviews', '[]'::jsonb) || %s::jsonb)
            || CASE WHEN %s::jsonb = '[]'::jsonb THEN '{}'::jsonb ELSE jsonb_build_object('context_case_events',
                 COALESCE(scope_json->'context_case_events', '[]'::jsonb) || %s::jsonb) END
        WHERE source='cycle' AND operation_id=%s AND attempt_token=%s
    """, (json.dumps(scope, ensure_ascii=False), json.dumps([event], ensure_ascii=False),
          json.dumps(events, ensure_ascii=False), json.dumps(events, ensure_ascii=False),
          scope["operation_id"], str(attempt_token)))


def context_binding_for_position(connection, *, cycle_id, position_id):
    return connection.execute("""
        SELECT observed.id, observed.scope_json->'context_case_scope' AS scope, op.id AS order_id, op.attempts
        FROM m7_route_position_as_history h
        JOIN m7_route_assignments assigned ON assigned.assessment_situation_db_id=h.assessment_situation_db_id
        JOIN preparation_observations observed ON observed.source='cycle'
             AND observed.scope_json->'context_case_scope'->>'decision_id'=assigned.decision_id::text
             AND observed.scope_json->'context_case_scope'->>'cycle_id'=%s
        JOIN product_cycle_preparation_operations op ON op.operation_id=observed.operation_id
        WHERE h.position_id=%s AND h.ordinal=1
        ORDER BY observed.id DESC LIMIT 1
    """, (str(cycle_id), position_id)).fetchone()


def schedule_context_replacement(connection, *, cycle_id, position_id, ordinal, situation_id, review):
    binding = context_binding_for_position(connection, cycle_id=cycle_id, position_id=position_id)
    if not binding or not review or binding["scope"]["versions"]["rules"] != review["rule"]:
        return
    scope = binding["scope"]
    order = [binding["order_id"], binding["attempts"], 2 * ordinal + 4]
    at = datetime.now(timezone.utc).isoformat()
    events = []
    if review.get("findings"):
        events.append({**scope, "order": order, "at": at, "receipt": review})
    selected = {"checksum": review["candidate_checksum"], "verified": review["status"] != "technical_error",
                "cause_keys": [finding["key"] for finding in review.get("findings", [])], "replacement": True}
    events.append({**scope, "order": [*order[:-1], order[-1] + 1],
                   "at": at, "selected": selected, "situation_id": situation_id})
    connection.execute("""
        UPDATE preparation_observations
        SET scope_json=scope_json || jsonb_build_object('context_case_events',
            COALESCE(scope_json->'context_case_events', '[]'::jsonb) || %s::jsonb)
        WHERE id=%s
    """, (json.dumps(events, ensure_ascii=False), binding["id"]))


def schedule(connection, *, operation_id, events):
    """Keep alarm effects with the committed preparation, ahead of the optional support write."""
    if events:
        connection.execute("""
            UPDATE product_cycle_preparation_operations
            SET specialist_alarm_events_json = COALESCE(specialist_alarm_events_json, '[]'::jsonb) || %s::jsonb
            WHERE operation_id = %s
        """, (json.dumps(events, ensure_ascii=False), str(operation_id)))


def reconcile(connection, *, operation_id=None):
    """Retry committed effects in their recorded order. A failed batch stays available for retry."""
    # Support reads also work on historical schemas and explicitly read-only connections.
    row = connection.execute("""
        SELECT current_setting('transaction_read_only') = 'off' AS writable, EXISTS (
            SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema()
              AND table_name = 'product_cycle_preparation_operations' AND column_name = 'specialist_alarm_events_json'
        ) AS specialist_events
    """).fetchone()
    if not row or not row["writable"]:
        return
    from Api.assessment.problems import reconcile as reconcile_assessment
    reconcile_assessment(connection)
    operations = connection.execute("""
        SELECT id, operation_id, specialist_alarm_events_json
        FROM product_cycle_preparation_operations
        WHERE specialist_alarm_events_json IS NOT NULL AND (%s::text IS NULL OR operation_id = %s)
        ORDER BY id LIMIT 50
    """, (operation_id, operation_id)).fetchall() if row["specialist_events"] else []
    handlers = {"route": record_route, "deficit": record_deficit}
    for operation in operations:
        events = operation["specialist_alarm_events_json"]
        try:
            with connection.transaction():
                for event in events:
                    handlers[event["kind"]](connection, **event["facts"])
                # Keep any events appended concurrently without locking preparation during delivery.
                connection.execute("""
                    UPDATE product_cycle_preparation_operations
                    SET specialist_alarm_events_json = NULL
                    WHERE id = %s AND specialist_alarm_events_json = %s::jsonb
                """, (operation["id"], json.dumps(events, ensure_ascii=False)))
        except Exception as exc:
            logger.warning("Preparation alarm delivery deferred operation_id=%s error=%s",
                           operation["operation_id"], type(exc).__name__)


    observations = connection.execute("""
        SELECT id, operation_id, scope_json->'context_case_events' AS events
        FROM preparation_observations
        WHERE source='cycle' AND scope_json ? 'context_case_events'
          AND (%s::text IS NULL OR operation_id=%s)
        ORDER BY id LIMIT 50
    """, (operation_id, operation_id)).fetchall()
    for row in observations:
        try:
            with connection.transaction():
                for event in row["events"]:
                    record_context(connection, **event)
                connection.execute("""
                    UPDATE preparation_observations SET scope_json=scope_json - 'context_case_events'
                    WHERE id=%s AND scope_json->'context_case_events'=%s::jsonb
                """, (row["id"], json.dumps(row["events"], ensure_ascii=False)))
        except Exception as exc:
            logger.warning("Context alarm delivery deferred operation_id=%s error=%s",
                           row["operation_id"], type(exc).__name__)


def list_rows(connection, *, before, organization_id, limit, history=False):
    from Api.assessment.problems import list_rows as assessment_rows
    legacy = connection.execute(_SELECT + """
        AND alarm.status = CASE WHEN %(history)s THEN 'resolved' ELSE 'alarm' END
        AND (%(before)s::bigint IS NULL OR alarm.id * 3 < %(before)s)
        AND (%(organization_id)s::bigint IS NULL OR a.organization_id = %(organization_id)s)
        ORDER BY alarm.id DESC LIMIT %(limit)s
    """, {"before": before, "organization_id": organization_id, "limit": limit, "history": history}).fetchall()
    return sorted([*legacy,*assessment_rows(connection,before=before,organization_id=organization_id,limit=limit,history=history)],key=lambda x:x["cursor"],reverse=True)[:limit]


def read(connection, reference):
    from Api.assessment.problems import read as read_assessment
    return read_assessment(connection,reference) or connection.execute(_SELECT + f" AND {REFERENCE_SQL} = %s", (reference,)).fetchone()


def _outcome(row, scope):
    if row["kind"] == "route" and row["cycle_started_at"]:
        return "started"
    if row["kind"] == "context_case":
        if (scope.get("selected") or {}).get("replacement"):
            return "replaced"
        if row["assessment_situation_id"] and row["current_situation_id"] \
                and row["assessment_situation_id"] != row["current_situation_id"]:
            return "replaced"
    if scope["outcome"] != "pending":
        return scope["outcome"]
    if row["result_at"] or row["operation_status"] == "completed":
        return "completed"
    if row["operation_status"] == "failed":
        return "failed"
    return "pending"


def project(row, *, detail=False):
    if row["kind"]=="assessment_case":
        from Api.assessment.problems import project as project_assessment
        return project_assessment(row,detail=detail)
    scope = row["scope_json"]
    outcome = _outcome(row, scope)
    stage = row["stage"] if row["stage"] in observation.STAGES else None
    failure_stage = row["failure_stage"] if row["operation_status"] == "failed" else None
    stage_label = FAILURE_STAGES.get(failure_stage) or (observation.STAGES[stage][0] if stage else None)
    last_seen = max(value for value in (row["updated_at"], row["operation_finished_at"], row["result_at"],
                     row["cycle_started_at"] if row["kind"] == "route" else None) if value is not None)
    problem = {
        "kind": row["kind"], "status": "alarm", "state": "alarm", "reference": row["reference"],
        "preparation_reference": observation.reference("cycle", scope["origin_operation_id"]),
        "organization_id": row["organization_id"], "assignment_id": row["assignment_id"],
        "cycle_id": str(row["cycle_id"]), "outcome": outcome, "outcome_label": OUTCOMES[outcome],
        "operation_status": row["operation_status"], "stage_label": stage_label,
        "last_confirmed_at": last_seen.isoformat(),
    }
    if row["kind"] == "route":
        coverage = scope["coverage"]
        problem["coverage"] = coverage if detail else {
            **_fields(coverage, "minimum_target_count", "available_target_count", "required_target_count",
                      "available_required_target_count"),
            "excluded_cases": [_fields(case, "case_id", "status") for case in coverage["excluded_cases"]],
        }
    elif row["kind"] == "context_case":
        finding = scope["finding"]
        problem.update(_fields(scope, "case_id", "case_version"),
                       summary=finding["premise"], active=row["alarm_status"] == "alarm")
        if detail:
            situation_id = scope["situation_id"] or row["assessment_situation_id"]
            problem.update(position=row["position_no"], situation_id=str(situation_id) if situation_id else None,
                           current_situation_id=str(row["current_situation_id"]) if row["current_situation_id"] else None,
                           finding=finding, receipt=scope["receipt"], history=scope["history"],
                           selected=scope["selected"], decision_id=scope["decision_id"],
                           route_alarm_reference=(observation.reference("alarm", row["route_alarm_key"])
                                                  if row["route_alarm_key"] else None))
    else:
        problem.update(_fields(scope, "case_id", "case_version"))
        problem["summary"] = ", ".join(gap["label"] for gap in scope["gaps"][:2])
        if detail:
            situation_id = row["assessment_situation_id"] or scope["situation_id"]
            problem.update(position=row["position_no"] or scope["position"],
                           situation_id=str(situation_id) if situation_id else None,
                           gaps=scope["gaps"], selection=scope["selection"], decision_id=scope["decision_id"],
                           route_alarm_reference=(observation.reference("alarm", row["route_alarm_key"])
                                                  if row["route_alarm_key"] else None))
    if detail:
        problem.update(versions=scope["versions"], questionnaire_revision_id=scope["questionnaire_revision_id"])
    return problem
