from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from dotenv import load_dotenv
from Api.public_origin import read_deployment_origin, validate_public_origin


BASE_DIR = Path(__file__).resolve().parent.parent
if os.getenv("AGENT4K_BROWSER_TEST_GATEWAY") == "1" and os.getenv("AGENT4K_ISOLATED_STAND") != "1":
    raise ValueError("TEST_GATEWAY_REQUIRES_OWNED_ISOLATED_STAND")
if os.getenv("AGENT4K_ISOLATED_STAND") == "1":
    if (os.getenv("DB_HOST") not in ("127.0.0.1", "localhost")
            or not os.getenv("DB_NAME", "").startswith("product4k_pytest_")
            or not os.getenv("AGENT4K_STAND_MARKER", "").startswith("stand-10.2:")
            or not os.getenv("DB_USER")):
        raise ValueError("ISOLATED_STAND_CONFIGURATION_REQUIRED")
else:
    load_dotenv(BASE_DIR / ".env")


DEPLOYMENT_PUBLIC_ORIGIN = (None if os.getenv("AGENT4K_ISOLATED_STAND") == "1"
                            else read_deployment_origin(BASE_DIR))


def _parse_additional_telegram_subject_projects(raw_value: str) -> dict[str, str]:
    try:
        pairs = json.loads(raw_value, object_pairs_hook=list)
        if not raw_value.lstrip().startswith("{") or not isinstance(pairs, list):
            raise ValueError
        projects = {}
        for subject, project in pairs:
            if (str(UUID(subject)) != subject or subject in projects
                    or not isinstance(project, str) or not project
                    or project != project.strip()):
                raise ValueError
            projects[subject] = project
        return projects
    except (TypeError, ValueError):
        raise ValueError("INVALID_TG_STUDENT_ADDITIONAL_SUBJECT_PROJECTS") from None


@dataclass(frozen=True)
class TelegramIsolatedAssignment:
    assignment_ref: str
    subject_ref: str
    organization_id: int


def _parse_telegram_isolated_assignment(raw_value: str) -> TelegramIsolatedAssignment | None:
    if not raw_value:
        return None
    try:
        pairs = json.loads(raw_value, object_pairs_hook=list)
        if not raw_value.lstrip().startswith("{") or len(pairs) != 3:
            raise ValueError
        values = dict(pairs)
        assignment_ref = values["assignment_ref"]
        subject_ref = values["subject_ref"]
        organization_id = values["organization_id"]
        if (
            not isinstance(assignment_ref, str)
            or not assignment_ref
            or assignment_ref != assignment_ref.strip()
            or len(assignment_ref) > 200
            or str(UUID(subject_ref)) != subject_ref
            or type(organization_id) is not int
            or organization_id <= 0
        ):
            raise ValueError
        return TelegramIsolatedAssignment(assignment_ref, subject_ref, organization_id)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("INVALID_TG_STUDENT_ISOLATED_ASSIGNMENT") from None


class Settings:
    tg_student_channel_enabled: bool = os.getenv("TG_STUDENT_CHANNEL_ENABLED", "false").lower() == "true"
    tg_student_allowed_project_code: str = os.getenv("TG_STUDENT_ALLOWED_PROJECT_CODE", "").strip()
    tg_student_organization_id: int = int(os.getenv("TG_STUDENT_ORGANIZATION_ID", "0"))
    tg_student_allowed_subjects: frozenset[str] = frozenset(
        x.strip() for x in os.getenv("TG_STUDENT_ALLOWED_SUBJECTS", "").split(",") if x.strip())
    tg_student_additional_subject_projects: dict[str, str] = (
        _parse_additional_telegram_subject_projects(
            os.getenv("TG_STUDENT_ADDITIONAL_SUBJECT_PROJECTS", "{}")
        )
    )
    tg_student_isolated_assignment = _parse_telegram_isolated_assignment(
        os.getenv("TG_STUDENT_ISOLATED_ASSIGNMENT", "").strip()
    )
    tg_bot_integration_token: str = os.getenv("TG_BOT_INTEGRATION_TOKEN", "").strip()
    # UX threshold only; no later than five minutes, independent of worker leases.
    preparation_delay_notice_seconds: int = int(os.getenv("PREPARATION_DELAY_NOTICE_SECONDS", "300"))
    db_host: str = os.getenv("DB_HOST", "localhost")
    db_port: int = int(os.getenv("DB_PORT", "5432"))
    db_name: str = os.getenv("DB_NAME", "app_db")
    db_user: str = os.getenv("DB_USER", "app_user")
    db_password: str = os.getenv("DB_PASSWORD", "")
    db_pool_min_size: int = int(os.getenv("DB_POOL_MIN_SIZE", "1"))
    db_pool_max_size: int = int(os.getenv("DB_POOL_MAX_SIZE", "15"))
    db_pool_timeout_seconds: float = float(os.getenv("DB_POOL_TIMEOUT_SECONDS", "10"))
    log_level: str = (os.getenv("LOG_LEVEL", "INFO").strip() or "INFO").upper()
    log_to_stdout: bool = os.getenv("LOG_TO_STDOUT", "true").strip().lower() in {"1", "true", "yes", "on"}
    log_to_file: bool = os.getenv("LOG_TO_FILE", "false").strip().lower() in {"1", "true", "yes", "on"}
    log_dir: str = os.getenv("LOG_DIR", str(BASE_DIR / "logs"))
    log_filename: str = os.getenv("LOG_FILENAME", "agent4k.log")
    log_error_filename: str = os.getenv("LOG_ERROR_FILENAME", "agent4k-error.log")
    log_rotation_when: str = os.getenv("LOG_ROTATION_WHEN", "midnight").strip().lower() or "midnight"
    log_backup_count: int = int(os.getenv("LOG_BACKUP_COUNT", "14"))
    deletion_ledger_path: str = os.getenv("DELETION_LEDGER_PATH", "").strip()
    audit_logs_to_db: bool = os.getenv("AUDIT_LOGS_TO_DB", "true").strip().lower() in {"1", "true", "yes", "on"}
    runtime_logs_to_db: bool = os.getenv("RUNTIME_LOGS_TO_DB", "false").strip().lower() in {"1", "true", "yes", "on"}
    app_base_url: str = DEPLOYMENT_PUBLIC_ORIGIN or os.getenv("APP_BASE_URL", "http://127.0.0.1:8010").strip() or "http://127.0.0.1:8010"
    app_origin_mode: str = "public" if DEPLOYMENT_PUBLIC_ORIGIN else os.getenv("APP_ORIGIN_MODE", "local").strip().lower()
    auth_magic_link_ttl_minutes: int = int(os.getenv("AUTH_MAGIC_LINK_TTL_MINUTES", "15"))
    auth_magic_link_dev_mode: bool = os.getenv("AUTH_MAGIC_LINK_DEV_MODE", "true").strip().lower() in {"1", "true", "yes", "on"}
    auth_magic_link_resend_cooldown_seconds: int = int(os.getenv("AUTH_MAGIC_LINK_RESEND_COOLDOWN_SECONDS", "60"))
    auth_personal_invitation_ttl_hours: int = int(os.getenv("AUTH_PERSONAL_INVITATION_TTL_HOURS", "72"))
    auth_magic_link_email_hourly_limit: int = int(os.getenv("AUTH_MAGIC_LINK_EMAIL_HOURLY_LIMIT", "5"))
    auth_magic_link_ip_hourly_limit: int = int(os.getenv("AUTH_MAGIC_LINK_IP_HOURLY_LIMIT", "20"))
    auth_magic_link_from_email: str = os.getenv("AUTH_MAGIC_LINK_FROM_EMAIL", "no-reply@agent4k.local").strip() or "no-reply@agent4k.local"
    auth_magic_link_subject: str = os.getenv("AUTH_MAGIC_LINK_SUBJECT", "Вход в 4K Ассистент").strip() or "Вход в 4K Ассистент"
    auth_email_verification_required: bool = os.getenv("AUTH_EMAIL_VERIFICATION_REQUIRED", "true").strip().lower() in {"1", "true", "yes", "on"}
    auth_password_reset_enabled: bool = os.getenv("AUTH_PASSWORD_RESET_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}
    auth_action_token_ttl_minutes: int = int(os.getenv("AUTH_ACTION_TOKEN_TTL_MINUTES", "30"))
    auth_session_secure_cookie: bool = os.getenv("AUTH_SESSION_SECURE_COOKIE", "false").strip().lower() in {"1", "true", "yes", "on"}
    auth_invitation_token_secret: str = os.getenv("AUTH_INVITATION_TOKEN_SECRET", "").strip()
    superadmin_emails_raw: str = os.getenv("SUPERADMIN_EMAILS", "")
    org_admin_emails_raw: str = os.getenv("ORG_ADMIN_EMAILS", "")
    org_member_domains_raw: str = os.getenv("ORG_MEMBER_DOMAINS", "")
    org_names_raw: str = os.getenv("ORG_NAMES", "")
    email_provider: str = os.getenv("EMAIL_PROVIDER", "").strip().lower()
    postmark_server_token: str = os.getenv("POSTMARK_SERVER_TOKEN", "").strip()
    postmark_message_stream: str = os.getenv("POSTMARK_MESSAGE_STREAM", "outbound").strip() or "outbound"
    unisender_go_api_key: str = os.getenv("UNISENDER_GO_API_KEY", "").strip()
    unisender_go_api_base_url: str = os.getenv(
        "UNISENDER_GO_API_BASE_URL",
        "https://goapi.unisender.ru/ru/transactional/api/v1",
    ).strip().rstrip("/")
    auth_email_from_name: str = os.getenv("AUTH_EMAIL_FROM_NAME", "4K Ассистент").strip() or "4K Ассистент"
    deepseek_api_key: str = os.getenv("DEEPSEEK_API_KEY", "")
    deepseek_api_key_2: str = os.getenv("DEEPSEEK_API_KEY_2", "")
    deepseek_api_key_3: str = os.getenv("DEEPSEEK_API_KEY_3", "")
    deepseek_api_keys_raw: str = os.getenv("DEEPSEEK_API_KEYS", "")
    deepseek_base_url: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    @property
    def deepseek_model(self) -> str:
        """Compatibility view, not an env setting; operations freeze their model.

        Import lazily: Api.llm exposes the gateway, which itself imports settings.
        No env fallback is allowed if the required provider contract is unavailable.
        """
        from Api.llm.provider_contract import load_provider_contract
        return str(load_provider_contract()["model"])

    deepseek_max_concurrency: int = int(os.getenv("DEEPSEEK_MAX_CONCURRENCY", "10"))
    deepseek_queue_timeout_seconds: float = float(os.getenv("DEEPSEEK_QUEUE_TIMEOUT_SECONDS", "30"))
    assessment_preparation_max_concurrency: int = int(os.getenv("ASSESSMENT_PREPARATION_MAX_CONCURRENCY", "2"))
    assessment_preparation_queue_timeout_seconds: float = float(
        os.getenv("ASSESSMENT_PREPARATION_QUEUE_TIMEOUT_SECONDS", "10")
    )
    assessment_queue_worker_threads: int = int(os.getenv("ASSESSMENT_QUEUE_WORKER_THREADS", "1"))
    assessment_queue_poll_interval_seconds: float = float(
        os.getenv("ASSESSMENT_QUEUE_POLL_INTERVAL_SECONDS", "1")
    )
    assessment_queue_lease_timeout_seconds: int = int(
        os.getenv("ASSESSMENT_QUEUE_LEASE_TIMEOUT_SECONDS", "900")
    )
    assessment_queue_max_attempts: int = int(os.getenv("ASSESSMENT_QUEUE_MAX_ATTEMPTS", "3"))
    assessment_equivalent_generation_lease_seconds: int = int(
        os.getenv("ASSESSMENT_EQUIVALENT_GENERATION_LEASE_SECONDS", "120")
    )
    assessment_equivalent_generation_max_attempts: int = int(
        os.getenv("ASSESSMENT_EQUIVALENT_GENERATION_MAX_ATTEMPTS", "3")
    )
    assessment_queue_retention_hours: int = int(os.getenv("ASSESSMENT_QUEUE_RETENTION_HOURS", "168"))
    assessment_analysis_worker_threads: int = int(os.getenv("ASSESSMENT_ANALYSIS_WORKER_THREADS", "1"))
    assessment_universal_llm_enabled: bool = (
        os.getenv("ASSESSMENT_UNIVERSAL_LLM_ENABLED", "false").strip().lower()
        in {"1", "true", "yes", "on"}
    )
    assessment_universal_llm_shadow_enabled: bool = (
        os.getenv("ASSESSMENT_UNIVERSAL_LLM_SHADOW_ENABLED", "false").strip().lower()
        in {"1", "true", "yes", "on"}
    )
    assessment_indicator_shadow_enabled: bool = (
        os.getenv("ASSESSMENT_INDICATOR_SHADOW_ENABLED", "false").strip().lower()
        in {"1", "true", "yes", "on"}
    )
    assessment_external_answer_transfer_enabled: bool = (
        os.getenv("ASSESSMENT_EXTERNAL_ANSWER_TRANSFER_ENABLED", "false").strip().lower()
        in {"1", "true", "yes", "on"}
    )
    case_set_reuse_mode: str = os.getenv("CASE_SET_REUSE_MODE", "off").strip().lower() or "off"
    case_set_reuse_min_score: float = float(os.getenv("CASE_SET_REUSE_MIN_SCORE", "0.88"))
    case_set_reuse_max_age_days: int = int(os.getenv("CASE_SET_REUSE_MAX_AGE_DAYS", "90"))
    case_set_reuse_candidate_limit: int = int(os.getenv("CASE_SET_REUSE_CANDIDATE_LIMIT", "100"))
    esco_api_enabled: bool = os.getenv("ESCO_API_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
    esco_api_base_url: str = os.getenv("ESCO_API_BASE_URL", "https://ec.europa.eu/esco/api")
    esco_api_version: str = os.getenv("ESCO_API_VERSION", "v1.2.0")
    esco_api_language: str = os.getenv("ESCO_API_LANGUAGE", "en")

    @property
    def public_app_origin(self) -> str:
        return validate_public_origin(self.app_base_url, mode=self.app_origin_mode)

    @property
    def deepseek_api_keys(self) -> list[str]:
        values: list[str] = []
        for key in (self.deepseek_api_key, self.deepseek_api_key_2, self.deepseek_api_key_3):
            cleaned = str(key or "").strip()
            if cleaned and cleaned not in values:
                values.append(cleaned)
        raw_pool = str(self.deepseek_api_keys_raw or "").strip()
        if raw_pool:
            for item in raw_pool.split(","):
                cleaned = item.strip()
                if cleaned and cleaned not in values:
                    values.append(cleaned)
        return values

settings = Settings()
