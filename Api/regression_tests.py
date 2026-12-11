from __future__ import annotations

import json

import secrets

import time

from datetime import datetime

from pathlib import Path

from threading import Lock

from Api.agent import interviewer_agent

from Api.assessment_configuration import canonical_json, load_default_execution_configuration

from Api.database import get_connection

from Api.schemas import AdminRegressionTestRunResponse, AdminRegressionTestStatusResponse, AdminRegressionTestStep, UserResponse

from Api.web_session_service import USER_SELECT_SQL

AUTOTEST_ORG_CODE = "__autotest__smoke"

AUTOTEST_ORG_NAME = "__autotest__ Smoke Regression"

AUTOTEST_DOMAIN = "autotest.local"

AUTOTEST_EMAIL_PREFIX = "__autotest__"

BASE_DIR = Path(__file__).resolve().parent.parent

_last_run: AdminRegressionTestRunResponse | None = None

_lock = Lock()

FULL_RUN_MAX_TURNS_PER_USER = 24

FULL_RUN_STEP_NAMES = [
    "cleanup",
    "organization",
    "assessment_linear_employee",
    "assessment_manager",
    "assessment_leader",
    "assertions",
    "summary",
]

OFFLINE_CASES_PER_USER = 2

OFFLINE_SKILLS_PER_USER = 3

OFFLINE_RUN_STEP_NAMES = [
    "cleanup",
    "organization",
    "fixtures",
    "sessions",
    "assertions",
    "summary",
]

TECHNICAL_TABLE_CHECKS = [
    "users",
    "user_identities",
    "web_user_sessions",
    "organizations",
    "organization_memberships",
    "roles",
    "skills",
    "assessment_level_weights",
    "user_role_profiles",
    "user_sessions",
    "session_cases",
    "session_case_messages",
    "session_case_results",
    "session_skill_assessments",
    "session_case_skill_analysis",
    "session_case_skills",
    "session_skills",
    "cases_registry",
    "case_texts",
    "case_type_passports",
]

def _cleanup_autotest_data(connection) -> dict[str, int]:
    user_rows = connection.execute(
        """
        SELECT id
        FROM users
        WHERE LOWER(email) LIKE %s ESCAPE %s
        """,
        (r"\_\_autotest\_\_%@autotest.local", "\\"),
    ).fetchall()
    user_ids = [int(row["id"]) for row in user_rows]
    counts = {"users": len(user_ids), "organizations": 0, "sessions": 0}
    if user_ids:
        session_rows = connection.execute("SELECT id FROM user_sessions WHERE user_id = ANY(%s)", (user_ids,)).fetchall()
        counts["sessions"] = len(session_rows)
        sessions_sql = "SELECT id FROM user_sessions WHERE user_id = ANY(%s)"
        cases_sql = "SELECT id FROM session_cases WHERE user_id = ANY(%s) OR session_id IN (" + sessions_sql + ")"
        connection.execute(
            "DELETE FROM session_case_messages WHERE session_case_id IN (" + cases_sql + ") OR session_id IN (" + sessions_sql + ")",
            (user_ids, user_ids, user_ids),
        )
        connection.execute(
            "DELETE FROM session_case_results WHERE user_id = ANY(%s) OR session_case_id IN (" + cases_sql + ") OR session_id IN (" + sessions_sql + ")",
            (user_ids, user_ids, user_ids, user_ids),
        )
        connection.execute(
            "DELETE FROM session_case_skill_analysis WHERE user_id = ANY(%s) OR session_case_id IN (" + cases_sql + ")",
            (user_ids, user_ids, user_ids),
        )
        connection.execute("DELETE FROM session_case_skills WHERE session_case_id IN (" + cases_sql + ")", (user_ids, user_ids))
        connection.execute(
            "DELETE FROM session_prompts WHERE session_case_id IN (" + cases_sql + ") OR session_id IN (" + sessions_sql + ")",
            (user_ids, user_ids, user_ids),
        )
        connection.execute("DELETE FROM session_skill_assessments WHERE user_id = ANY(%s) OR session_id IN (" + sessions_sql + ")", (user_ids, user_ids))
        connection.execute("DELETE FROM session_skills WHERE session_id IN (" + sessions_sql + ")", (user_ids,))
        connection.execute("DELETE FROM session_cases WHERE user_id = ANY(%s) OR session_id IN (" + sessions_sql + ")", (user_ids, user_ids))
        connection.execute("DELETE FROM agent_conversation_sessions WHERE user_id = ANY(%s)", (user_ids,))
        connection.execute("DELETE FROM user_skill_coverage WHERE user_id = ANY(%s)", (user_ids,))
        connection.execute("DELETE FROM user_case_assignments WHERE user_id = ANY(%s)", (user_ids,))
        connection.execute("DELETE FROM web_user_sessions WHERE user_id = ANY(%s)", (user_ids,))
        connection.execute("DELETE FROM organization_memberships WHERE user_id = ANY(%s)", (user_ids,))
        connection.execute("DELETE FROM user_identities WHERE user_id = ANY(%s)", (user_ids,))
        connection.execute(
            "DELETE FROM auth_magic_links WHERE LOWER(email) LIKE %s ESCAPE %s",
            (r"\_\_autotest\_\_%@autotest.local", "\\"),
        )
        connection.execute("DELETE FROM user_sessions WHERE user_id = ANY(%s)", (user_ids,))
        connection.execute("UPDATE users SET active_profile_id = NULL WHERE id = ANY(%s)", (user_ids,))
        connection.execute("DELETE FROM user_role_profiles WHERE user_id = ANY(%s)", (user_ids,))
        connection.execute("DELETE FROM users WHERE id = ANY(%s)", (user_ids,))

    org_row = connection.execute("SELECT id FROM organizations WHERE code = %s", (AUTOTEST_ORG_CODE,)).fetchone()
    if org_row is not None:
        counts["organizations"] = 1
        connection.execute("DELETE FROM organization_email_domains WHERE organization_id = %s", (int(org_row["id"]),))
        connection.execute("DELETE FROM organizations WHERE id = %s", (int(org_row["id"]),))
    return counts

def cleanup_autotest_data() -> dict[str, int]:
    with get_connection() as connection:
        counts = _cleanup_autotest_data(connection)
        connection.commit()
        return counts

def _technical_file_step(name: str, relative_path: str) -> AdminRegressionTestStep:
    path = BASE_DIR / relative_path
    if path.is_file() and path.stat().st_size > 0:
        return _step(name, "passed", f"{relative_path}: найден, размер {path.stat().st_size} байт.")
    return _step(name, "failed", f"{relative_path}: файл не найден или пустой.")

def _technical_table_step(connection, table_name: str) -> AdminRegressionTestStep:
    exists_row = connection.execute("SELECT to_regclass(%s) AS reg", (table_name,)).fetchone()
    if not exists_row or not exists_row["reg"]:
        return _step(f"table_{table_name}", "failed", f"Таблица {table_name} не найдена.")
    count_row = connection.execute(f"SELECT COUNT(*)::int AS count FROM {table_name}").fetchone()
    return _step(f"table_{table_name}", "passed", f"Таблица {table_name}: строк {int(count_row['count'] or 0)}.")

def _technical_data_step(connection, name: str, sql: str, success_message: str, failure_message: str) -> AdminRegressionTestStep:
    row = connection.execute(sql).fetchone()
    value = int(row["count"] or 0) if row and "count" in row else 0
    if value > 0:
        return _step(name, "passed", f"{success_message}: {value}.")
    return _step(name, "failed", failure_message)

def run_technical_regression() -> AdminRegressionTestRunResponse:
    global _last_run

    with _lock:
        started_at = datetime.utcnow()
        start_time = time.monotonic()
        steps: list[AdminRegressionTestStep] = [
            _technical_file_step("file_index_html", "web/index.html"),
            _technical_file_step("file_dist_main_js", "web/dist/main.js"),
            _technical_file_step("file_chat_css", "web/styles/screens/chat.css"),
            _technical_file_step("file_admin_css", "web/styles/screens/admin.css"),
            _technical_file_step("file_personal_data_consent_pdf", "web/assets/docs/personal-data-consent.pdf"),
        ]
        try:
            with get_connection() as connection:
                steps.extend(_technical_table_step(connection, table_name) for table_name in TECHNICAL_TABLE_CHECKS)
                steps.extend(
                    [
                        _technical_data_step(
                            connection,
                            "data_roles",
                            "SELECT COUNT(*)::int AS count FROM roles WHERE code IN ('linear_employee', 'manager', 'leader')",
                            "Базовые роли assessment найдены",
                            "Не найдены все базовые роли assessment.",
                        ),
                        _technical_data_step(
                            connection,
                            "data_skills",
                            "SELECT COUNT(*)::int AS count FROM skills WHERE COALESCE(skill_code, '') <> ''",
                            "Skills с кодами найдены",
                            "Не найдены skills с кодами.",
                        ),
                        _technical_data_step(
                            connection,
                            "data_level_weights",
                            "SELECT COUNT(*)::int AS count FROM assessment_level_weights WHERE level_code IN ('L1', 'L2', 'L3')",
                            "Веса уровней оценки найдены",
                            "Не найдены веса уровней L1/L2/L3.",
                        ),
                        _technical_data_step(
                            connection,
                            "data_case_registry",
                            "SELECT COUNT(*)::int AS count FROM cases_registry",
                            "Кейсы в registry найдены",
                            "В cases_registry нет кейсов.",
                        ),
                        _technical_data_step(
                            connection,
                            "data_prompt_profiles",
                            "SELECT COUNT(*)::int AS count FROM assessment_agent_prompt_profiles WHERE is_active IS TRUE",
                            "Активные prompt profiles найдены",
                            "Не найдены активные prompt profiles.",
                        ),
                    ]
                )
        except Exception as exc:
            steps.append(_step("technical_failure", "failed", str(exc)))

        failed_steps = [step for step in steps if str(step.status).lower() != "passed"]
        status = "failed" if failed_steps else "passed"
        finished_at = datetime.utcnow()
        run = AdminRegressionTestRunResponse(
            status=status,
            title="Technical regression 30",
            summary=(
                "Техническая проверка 30 контуров прошла успешно."
                if status == "passed"
                else f"Техническая проверка нашла проблем: {len(failed_steps)}."
            ),
            started_at=started_at,
            finished_at=finished_at,
            duration_seconds=round(time.monotonic() - start_time, 2),
            steps=steps,
        )
        _last_run = run
        return run

def get_regression_status() -> AdminRegressionTestStatusResponse:
    return AdminRegressionTestStatusResponse(
        title="Регрессионные тесты",
        subtitle="Технические проверки продукта. Проверки прохождения выполняются по контракту Assessment на выделенном синтетическом стенде.",
        last_run=_last_run,
        cleanup_hint="Удаляются только данные с префиксом __autotest__.",
    )
