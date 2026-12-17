"""Read-only participant projection; no preparation, presentation or time commands."""


def assignment_contact(connection, *, user_id: int, organization_id: int | None) -> dict | None:
    if organization_id is None:
        return None
    row = connection.execute("""SELECT organization.name AS organization_name,
            NULLIF(BTRIM(contact.full_name), '') AS name, contact.email
        FROM organization_memberships admin
        JOIN organizations organization ON organization.id=admin.organization_id AND organization.is_active
        JOIN users contact ON contact.id=admin.user_id
        WHERE admin.organization_id=%s AND admin.role='admin'
          AND EXISTS (SELECT 1 FROM organization_memberships participant
            WHERE participant.organization_id=organization.id AND participant.user_id=%s)
        ORDER BY COALESCE(admin.admitted_at,admin.created_at),admin.id
        LIMIT 1""", (organization_id, user_id)).fetchone()
    return dict(row) if row else None


def assessment_rules(source: dict) -> dict | None:
    rules = {key: source[key] for key in ('time_budget_seconds', 'calendar_window_seconds')
             if type(source.get(key)) is int and source[key] > 0}
    notice = source.get('participant_notice')
    if isinstance(notice, str) and notice.strip():
        rules['participant_notice'] = notice
    return rules or None


def preparation_state(model: dict, *, has_assessment: bool = True) -> tuple[str, str, str, str | None, str | None]:
    """Use the same saved acquaintance/readiness projection as the ready screen."""
    early = model["readiness"]
    if early["status"] == "waiting_for_assignment" or (early["status"] == "ready" and not has_assessment):
        return ("unassigned", "Оценка пока не назначена",
                "Когда вам назначат оценку, она появится здесь.", None, None)
    if early.get("reason") == "assessment_execution_unavailable":
        return ("organization_preparing", early["title"], early["message"], None, None)
    if str(early.get("reason", "")).startswith("participant_fields:"):
        return ("participant_details_required", "Нужно уточнить сведения участника",
                "Организация дополняет необходимые сведения для вашей оценки.", None, None)
    if early["status"] != "ready":
        return ("organization_preparing", "Нужны сведения организации",
                "Организация завершает подготовку вашей оценки.", None, None)
    if not model.get("mandatory_complete"):
        return ("acquaintance", "Знакомство с оценкой",
                "Перед началом познакомьтесь с форматом оценки.", "acquaintance", "Продолжить знакомство")
    if model.get("late_readiness", {}).get("status") != "ready_to_prepare":
        return ("organization_preparing", "Нужны сведения организации",
                "Организация завершает настройку вашей оценки.", "open_readiness", "Проверить готовность")
    operation = model.get("preparation_operation") or {}
    if operation.get("status") == "failed":
        return ("preparation_failed", "Не удалось подготовить оценку",
                "Ваши ответы сохранены. Откройте готовность, чтобы проверить состояние.",
                "open_readiness", "Проверить состояние")
    return ("preparing", "Подготовка оценки",
            "Готовим план и первую ситуацию. Ваши ответы знакомства сохранены. Время оценки ещё не идёт.",
            "open_readiness", "Посмотреть состояние")
