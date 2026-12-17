"""Служебное чтение сбоев действующего Assessment."""
from Api.assessment import problems
from Api.public_origin import build_public_link


_PAGE_SIZE = 50


def list_failures(connection, *, before=None, organization_id=None, history=False):
    rows = problems.list_rows(connection, before=before, organization_id=organization_id,
                              limit=_PAGE_SIZE + 1, history=history)
    return {
        "items": [problems.project(row, connection=connection) for row in rows[:_PAGE_SIZE]],
        "next_before": rows[_PAGE_SIZE - 1]["cursor"] if len(rows) > _PAGE_SIZE else None,
    }


def read(connection, reference):
    row = problems.read(connection, reference)
    return problems.project(row, connection=connection, detail=True) if row else None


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
    """Собрать пакет из разрешённых полей для оператора."""
    organization_url = build_public_link(origin, {"screen": "admin-organizations",
                                                  "org": str(problem["organization_id"])}, mode=mode)
    return _assessment_handoff(problem, mode, origin, version, organization_url)
