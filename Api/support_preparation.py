"""Служебное чтение сбоев подготовки и сообщений о дефиците данных."""
from Api import preparation_alarms
from Api import preparation_observation as observation
from Api.assessment.preparation_history import PUBLIC_FAILURE, PUBLIC_FAILURES_BY_PREFIX
from Api.public_origin import build_public_link


_PAGE_SIZE = 50
_REFERENCE_SQL = "('P4K-' || upper(substr(encode(sha256(convert_to('cycle:' || op.operation_id, 'UTF8')), 'hex'), 1, 24)))"
# Alarms and observed attempts share the observation sequence. Reserve a third
# cursor value for historical operations without an observation.
_CURSOR_SQL = "(CASE WHEN initial.id IS NULL THEN 3 * op.id + 2 ELSE 3 * initial.id + 1 END)"

# Область берётся из исходного Cycle. Текущее назначение пользователя и текущая
# редакция плана не участвуют в поиске. Номер операции вычисляется так же, как у
# участника, администратора и в закрытой инженерной диагностике.
_SELECT = f"""
    SELECT {_CURSOR_SQL} AS cursor, {_REFERENCE_SQL} AS reference, op.status,
           CASE WHEN op.request_json->>'kind' = 'next' THEN 'next' ELSE 'assessment' END AS kind,
           op.created_at AT TIME ZONE current_setting('TimeZone') AS created_at,
           op.updated_at AT TIME ZONE current_setting('TimeZone') AS updated_at,
           op.completed_at AT TIME ZONE current_setting('TimeZone') AS completed_at,
           CASE WHEN split_part(op.error_message, ':', 1) = ANY(%(failure_prefixes)s)
                THEN split_part(op.error_message, ':', 1) END AS failure_prefix,
           op.result_json->>'stage' AS failure_stage,
           a.id AS assignment_id, a.organization_id,
           CASE WHEN jsonb_typeof(op.request_json #> '{{next_preparation_scope,after_position_no}}') = 'number'
                THEN op.request_json #> '{{next_preparation_scope,after_position_no}}' END AS previous_position,
           seen.stage, seen.started_at,
           seen.stage_started_at, seen.heartbeat_at, seen.scope_json->'context_case_reviews' AS context_reviews,
           (op.attempt_token::text IS NOT DISTINCT FROM seen.attempt_token) AS same_attempt,
           ready.created_at AS result_at
    FROM product_cycle_preparation_operations op
    LEFT JOIN m7_plan_request_keys first_request ON op.request_json->>'kind' IS DISTINCT FROM 'next'
        AND first_request.created_by = op.user_id AND first_request.key = 'product-prepare:' ||
            COALESCE(op.request_json->>'preparation_key', op.request_json->>'idempotency_key')
    LEFT JOIN m7_cycle_plans p ON p.id = first_request.plan_id
    LEFT JOIN m5_cycles c ON c.owner_user_id = op.user_id AND c.usage_scope = 'assessment'
        AND (c.cycle_id::text = op.request_json->>'cycle_id' OR c.id = p.cycle_db_id)
    JOIN organization_assessment_assignments a ON a.recipient_user_id = op.user_id AND (
        (a.id = c.assignment_id AND a.organization_id = c.organization_id)
        OR (c.id IS NULL AND a.id::text = op.request_json->>'assignment_id'
            AND a.organization_id::text = op.request_json->>'organization_id')
    )
    LEFT JOIN LATERAL (
        SELECT id FROM preparation_observations
        WHERE source = 'cycle' AND operation_id = op.operation_id ORDER BY id LIMIT 1
    ) initial ON TRUE
    LEFT JOIN LATERAL (
        SELECT stage, started_at, stage_started_at, heartbeat_at, attempt_token, scope_json
        FROM preparation_observations
        WHERE source = 'cycle' AND operation_id = op.operation_id
        ORDER BY id DESC LIMIT 1
    ) seen ON TRUE
    LEFT JOIN LATERAL (
        SELECT attached.created_at
        FROM m7_next_as_requests next_access
        JOIN m7_route_decisions decision ON decision.id = next_access.decision_id
            AND decision.cycle_db_id = c.id AND decision.status = 'SELECTED'
        JOIN m7_route_assignments attached ON attached.decision_id = decision.id
        JOIN m5_assessment_situations situation ON situation.id = attached.assessment_situation_db_id
            AND situation.cycle_db_id = c.id
        WHERE next_access.cycle_db_id = c.id
          AND next_access.key = (CASE WHEN op.request_json->>'kind' = 'next'
                                     THEN 'product-next:' ELSE 'product-prepared:' END) ||
              COALESCE(op.request_json->>'preparation_key', op.request_json->>'idempotency_key')
          AND situation.snapshot_json #> '{{admission,admitted}}' = 'true'::jsonb
          AND attached.created_at >= (op.created_at AT TIME ZONE current_setting('TimeZone'))
        ORDER BY attached.created_at DESC LIMIT 1
    ) ready ON TRUE
    WHERE ((op.request_json->>'kind' = 'next' AND c.id IS NOT NULL)
           OR NULLIF(op.request_json->'specialist_preparation_policy_ref', 'null'::jsonb) IS NOT NULL
           OR seen.scope_json ? 'context_case_reviews')
"""


def _project(row):
    stage = row["stage"] if row["stage"] in observation.STAGES else None
    heartbeat = row["heartbeat_at"] if row["status"] != "running" or row["same_attempt"] else None
    fact = observation.project(
        {**row, "operation_id": row["reference"]},
        {"stage": stage, "started_at": row["started_at"], "stage_started_at": row["stage_started_at"],
         "heartbeat_at": heartbeat},
        kind=row["kind"],
    )
    result_at = row["result_at"].isoformat() if row["result_at"] else None
    failure = PUBLIC_FAILURES_BY_PREFIX.get(row["failure_prefix"], PUBLIC_FAILURE)["code"] if row["status"] == "failed" else None
    if result_at:
        state = "result_confirmed"
    elif failure == "ASSESSMENT_AS_NOT_ADMITTED":
        state = "admission_denied"
    elif row["status"] == "failed":
        state = "failed"
    elif row["status"] in {"queued", "running"} and fact["freshness"] == "confirmed":
        state = "waiting"
    else:
        state = "unconfirmed"

    last_confirmed_at = result_at or fact["finished_at"] or (
        heartbeat.isoformat() if heartbeat else None) or fact["last_progress_at"] or fact["started_at"]
    if row["status"] == "queued":
        stage = "queued"
    failure_stage = row["failure_stage"] if row["status"] == "failed" else None
    stage_label = preparation_alarms.FAILURE_STAGES.get(failure_stage) or (observation.STAGES[stage][0] if stage else None)
    return {
        "reference": row["reference"],
        "preparation_kind": row["kind"],
        "organization_id": row["organization_id"],
        "assignment_id": row["assignment_id"],
        "previous_position": row["previous_position"],
        "state": state,
        "operation_status": row["status"],
        "source": "product_cycle_preparation_operations",
        "stage_source": "preparation_observations" if stage and row["status"] != "queued" else None,
        "stage": stage,
        "stage_label": stage_label,
        "started_at": fact["started_at"],
        "stage_at": fact["stage_started_at"] if stage else None,
        "last_confirmed_at": last_confirmed_at,
        "read_at": fact["read_at"],
        "failure_class": failure,
        "result_confirmed_at": result_at,
        "result_source": "m7_route_assignments" if result_at else None,
        **({"context_review_errors": [
            {"stage": event["receipt"]["stage"], "step": event["receipt"]["error_step"],
             "category": event["receipt"]["error_category"]}
            for event in row["context_reviews"] if event.get("receipt", {}).get("status") == "technical_error"
        ]} if row.get("context_reviews") else {}),
    }


def list_failures(connection, *, before=None, organization_id=None, history=False):
    preparation_alarms.reconcile(connection)
    failed = [] if history else connection.execute(
        _SELECT + f"""
            AND op.status = 'failed' AND ready.created_at IS NULL
            AND split_part(COALESCE(op.error_message, ''), ':', 1) <> 'SPECIALIST_NO_AVAILABLE_SITUATIONS'
            AND (%(before)s::bigint IS NULL OR {_CURSOR_SQL} < %(before)s)
            AND (%(organization_id)s::bigint IS NULL OR a.organization_id = %(organization_id)s)
            ORDER BY cursor DESC LIMIT %(limit)s
        """,
        {"failure_prefixes": list(PUBLIC_FAILURES_BY_PREFIX), "before": before,
         "organization_id": organization_id, "limit": _PAGE_SIZE + 1},
    ).fetchall()
    alarms = preparation_alarms.list_rows(connection, before=before, organization_id=organization_id,
                                         limit=_PAGE_SIZE + 1, history=history)
    rows = sorted([*failed, *alarms], key=lambda row: row["cursor"], reverse=True)
    return {
        "items": [preparation_alarms.project(row, connection=connection)
                  if row["kind"] in {"route", "deficit", "context_case", "assessment_case"} else _project(row)
                  for row in rows[:_PAGE_SIZE]],
        "next_before": rows[_PAGE_SIZE - 1]["cursor"] if len(rows) > _PAGE_SIZE else None,
    }


def read(connection, reference):
    preparation_alarms.reconcile(connection)
    alarm = preparation_alarms.read(connection, reference)
    if alarm:
        return preparation_alarms.project(alarm, connection=connection, detail=True)
    row = connection.execute(
        _SELECT + f" AND {_REFERENCE_SQL} = %(reference)s",
        {"failure_prefixes": list(PUBLIC_FAILURES_BY_PREFIX), "reference": reference},
    ).fetchone()
    return _project(row) if row else None


def _position_label(position, route_length):
    if position is None:
        return "Не установлена"
    return f"{position} из {route_length}" if route_length else str(position)


def _diagnosis_lines(fact):
    package = fact.get("package") or {}
    attempts = fact.get("attempts") or {}
    work_scope = {"current": "Текущая", "background": "Фоновая"}.get(fact.get("work_scope"))
    fields = [
        ("Причина", fact.get("reason")),
        ("Внутренний код", fact.get("error_code")),
        ("Время сбоя", fact.get("occurred_at")),
        ("Работа", fact.get("work_id")),
        ("Работа на момент сбоя", work_scope),
        ("Пакет", " · ".join(value for value in (package.get("id"), package.get("version")) if value)),
        ("Попытка серии", f"{attempts['number']} из {attempts['limit']}" if attempts else None),
        ("HTTP", fact.get("http_status")),
        ("Что сохранилось", fact.get("saved")),
        ("Последствие на момент сбоя", fact.get("consequence")),
    ]
    return [f"{label}: {value}" for label, value in fields if value]


def _assessment_handoff(problem, mode, origin, version, organization_url):
    diagnosis = problem["diagnosis"]
    route_length = problem["route_length"]
    lines = [
        "Проблема Assessment",
        f"Номер: {problem['reference']}",
        f"Контур: {mode} · {origin}",
        f"Версия продукта при чтении: {version}",
        f"Организация: #{problem['organization_id']} · {organization_url}",
        f"Назначение: #{problem['assignment_id']}",
    ]
    if problem["assessment_id"]:
        lines.append(f"Оценка: {problem['assessment_id']}")
    if problem["situation_id"]:
        lines.append(f"AS: {problem['situation_id']}")
    if problem["case_id"]:
        case = " · ".join(filter(None, [problem["case_id"], problem["case_version"]]))
        lines.append(f"Кейс: {case}")
    lines.extend([
        f"Этап: {problem['stage_label']}",
        f"Исход: {problem['outcome_label']}",
        f"Ситуация сбоя: {_position_label(problem['position_number'], route_length)}",
        f"Текущая ситуация: {_position_label(problem['current_position_number'], route_length)}",
        *_diagnosis_lines(diagnosis),
    ])
    for work in diagnosis.get("work", []):
        labels = (work["work_id"], work["case_id"], work["indicator_id"], work["error_code"])
        lines.append("Работа М6: " + " · ".join(filter(None, labels)))
    if problem.get("history"):
        lines.extend(["", "История"])
        for event in problem["history"]:
            header = [event["occurred_at"], event["outcome_label"]]
            if event["position_number"] is not None:
                header.append("Ситуация " + _position_label(event["position_number"], route_length))
            lines.append(" · ".join(filter(None, header)))
            if event.get("diagnosis"):
                lines.extend(_diagnosis_lines(event["diagnosis"]))
    return "\n".join(lines)


def handoff(problem, *, origin, mode, version):
    """Собрать пакет из разрешённых полей. Передача выполняется оператором."""
    organization_url = build_public_link(origin, {"screen": "admin-organizations",
                                                  "org": str(problem["organization_id"])}, mode=mode)
    if problem.get("kind") == "assessment_case":
        return _assessment_handoff(problem, mode, origin, version, organization_url)
    if problem.get("status") == "alarm":
        return "\n".join([
            {"route": "Расхождение маршрута оценки", "deficit": "Дефицит данных ситуации",
             "context_case": "Расхождение контекста и ситуации"}[problem["kind"]],
            f"Контур: {mode} · {origin}",
            f"Версия продукта при чтении: {version}",
            f"Организация: #{problem['organization_id']} · {organization_url}",
            f"Назначение: #{problem['assignment_id']}",
            f"Cycle: {problem['cycle_id']}",
            f"Номер проблемы: {problem['reference']}",
            f"Номер подготовки: {problem['preparation_reference']}",
            f"Исход: {problem['outcome_label']}",
        ])
    lines = [
        "Подготовка первой ситуации" if problem.get("preparation_kind") == "assessment"
        else "Подготовка следующей ситуации",
        f"Контур: {mode} · {origin}",
        f"Версия продукта при чтении: {version}",
        f"Организация: #{problem['organization_id']} · {organization_url}",
        f"Поколение назначения: #{problem['assignment_id']}",
        f"Номер подготовки: {problem['reference']}",
        f"Последний этап: {problem['stage_label'] or 'нет подтверждённых сведений'}",
        f"Время подтверждённого факта: {problem['last_confirmed_at'] or 'нет подтверждённых сведений'}",
    ]
    if problem["failure_class"]:
        lines.append(f"Класс отказа: {problem['failure_class']}")
    return "\n".join(lines)
