from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock

from Api.database import get_connection
from Api.schemas import AdminRegressionTestRunResponse, AdminRegressionTestStatusResponse, AdminRegressionTestStep


BASE_DIR = Path(__file__).resolve().parent.parent
_last_run: AdminRegressionTestRunResponse | None = None
_lock = Lock()

TECHNICAL_TABLE_CHECKS = [
    "users",
    "user_identities",
    "web_user_sessions",
    "organizations",
    "organization_memberships",
    "roles",
    "skills",
    "user_role_profiles",
    "assessments",
    "assessment_situations",
    "assessment_work",
    "assessment_actions",
    "assessment_history",
    "assessment_clock_intervals",
    "assessment_program_definitions",
    "assessment_personalized_profiles",
    "cases_registry",
    "case_texts",
    "case_type_passports",
]


def _step(name: str, status: str, message: str) -> AdminRegressionTestStep:
    return AdminRegressionTestStep(name=name, status=status, message=message)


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
        started_at = datetime.now(timezone.utc)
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
                            "data_case_registry",
                            "SELECT COUNT(*)::int AS count FROM cases_registry",
                            "Кейсы в registry найдены",
                            "В cases_registry нет кейсов.",
                        ),
                    ]
                )
        except Exception as exc:
            steps.append(_step("technical_failure", "failed", str(exc)))

        failed_steps = [step for step in steps if str(step.status).lower() != "passed"]
        status = "failed" if failed_steps else "passed"
        finished_at = datetime.now(timezone.utc)
        run = AdminRegressionTestRunResponse(
            status=status,
            title="Техническая проверка",
            summary=(
                "Техническая проверка прошла успешно."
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
        cleanup_hint="",
    )
