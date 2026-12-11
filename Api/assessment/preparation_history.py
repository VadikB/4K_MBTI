"""Read saved preparation operations without scheduling or retries."""
from __future__ import annotations

import hashlib
import json
from fastapi.encoders import jsonable_encoder
from Api.database import get_connection
from Api.m5_profile_references import preparation_scope, ProfileReferenceError
from Api import preparation_observation as observation

SPECIALIST_FIT_SNAPSHOT = "specialist_profile_fit"
NO_AVAILABLE_SITUATIONS = "SPECIALIST_NO_AVAILABLE_SITUATIONS"

def _canonical(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _profile_fit_origin(connection, *, user_id, preparation_key, assignment_id, profile_id,
                        profile_checksum, policy_ref, through_id=None):
    # Earlier technical attempts can have no review. Later requests may copy a review
    # verbatim, so the first persisted snapshot in this chain identifies its producer.
    row = connection.execute("""SELECT operation_id,request_json,request_checksum
        FROM product_cycle_preparation_operations
        WHERE user_id=%s AND request_json->>'kind' IS DISTINCT FROM 'next'
          AND request_json->>'preparation_key'=%s AND request_json->>'assignment_id'=%s
          AND request_json->>'personalized_profile_id'=%s AND request_json->>'profile_checksum'=%s
          AND request_json->'specialist_preparation_policy_ref'=%s::jsonb
          AND jsonb_typeof(request_json->'specialist_profile_fit')='object'
          AND request_json->'specialist_profile_fit'<>'{}'::jsonb
          AND (%s::bigint IS NULL OR id<=%s)
        ORDER BY id LIMIT 1""", (user_id, preparation_key, str(assignment_id), str(profile_id),
        profile_checksum, _canonical(policy_ref), through_id, through_id)).fetchone()
    if not row or hashlib.sha256(_canonical(row["request_json"]).encode()).hexdigest() != row["request_checksum"]:
        raise ProfileReferenceError()
    return row


def profile_evidence_scope_for_cycle(connection, cycle, *, policy_ref, case_id, fit):
    plan_key = connection.execute("""SELECT k.key FROM m7_plan_request_keys k
        JOIN m7_cycle_plans p ON p.id=k.plan_id
        WHERE p.cycle_db_id=%s AND k.created_by=%s AND starts_with(k.key,'product-prepare:')""",
        (cycle["id"], cycle["owner_user_id"])).fetchone()
    if not plan_key:
        raise ProfileReferenceError()
    profile_ref = cycle["profile_ref_json"]
    origin = _profile_fit_origin(connection, user_id=cycle["owner_user_id"],
        preparation_key=plan_key["key"].removeprefix("product-prepare:"), assignment_id=cycle["assignment_id"],
        profile_id=cycle["personalized_profile_id"], profile_checksum=profile_ref["checksum"], policy_ref=policy_ref)
    if origin["request_json"][SPECIALIST_FIT_SNAPSHOT].get(case_id) != fit:
        raise ProfileReferenceError()
    return preparation_scope(cycle["assignment_id"], origin["operation_id"], profile_ref)


def latest_scope_operation(connection, *, user_id: int, profile_id: int, assignment_ref: str,
                           questionnaire_revision_id: int | None,
                           assignment_id: int | None = None) -> dict | None:
    table = connection.execute("SELECT to_regclass(current_schema()||'.product_cycle_preparation_operations') AS relation").fetchone()
    if not table or not table.get('relation'):
        return None
    row = connection.execute('''SELECT operation_id,status,attempt_token,error_code,error_message,request_json,created_at,updated_at,completed_at FROM product_cycle_preparation_operations
        WHERE user_id=%s AND request_json->>'personalized_profile_id'=%s
          AND request_json->>'assignment_ref'=%s
          AND request_json->>'questionnaire_revision_id' IS NOT DISTINCT FROM %s
          AND request_json->>'assignment_id' IS NOT DISTINCT FROM %s
        ORDER BY created_at DESC,id DESC LIMIT 1''',
        (user_id, str(profile_id), assignment_ref,
         str(questionnaire_revision_id) if questionnaire_revision_id is not None else None,
         str(assignment_id) if assignment_id is not None else None)).fetchone()
    if not row:
        return None
    operation = dict(row)
    return public_operation(observation.attach(connection, operation))


def latest_next_operation(connection, *, cycle_id: str, user_id: int) -> dict | None:
    table = connection.execute("SELECT to_regclass(current_schema()||'.product_cycle_preparation_operations') AS relation").fetchone()
    if not table or not table.get("relation"):
        return None
    row = connection.execute("""SELECT operation_id,status,error_code,error_message,result_json,request_json,
        created_at,updated_at,completed_at,attempt_token FROM product_cycle_preparation_operations
        WHERE user_id=%s AND request_json->>'cycle_id'=%s AND request_json->>'kind'='next'
        ORDER BY created_at DESC,id DESC LIMIT 1""", (user_id, cycle_id)).fetchone()
    return public_operation(observation.attach(connection, dict(row))) if row else None


def read_operation(operation_id: str, user_id: int) -> dict | None:
    with get_connection() as connection:
        row = connection.execute("""SELECT * FROM product_cycle_preparation_operations
            WHERE operation_id=%s AND user_id=%s""", (operation_id, user_id)).fetchone()
        return observation.attach(connection, dict(row)) if row else None


PUBLIC_FAILURE = {
    "code": "ASSESSMENT_CYCLE_PREPARATION_FAILED",
    "message": "Подготовка завершилась с ошибкой. Обратитесь к ответственному за оценку.",
}
PUBLIC_TECHNICAL_FAILURE = {
    "code": "ASSESSMENT_CYCLE_PREPARATION_TECHNICAL_FAILURE",
    "message": "Не удалось завершить подготовку. Можно повторить её.",
}
PROGRAM_COVERAGE_UNAVAILABLE = "PILOT_PLAN_PROGRAM_COVERAGE_UNAVAILABLE"
PUBLIC_FAILURES_BY_PREFIX = {
    NO_AVAILABLE_SITUATIONS: {
        "code": "ASSESSMENT_NO_AVAILABLE_SITUATIONS",
        "message": "Нет доступных ситуаций.",
    },
    PROGRAM_COVERAGE_UNAVAILABLE: {
        "code": "ASSESSMENT_PROGRAM_COVERAGE_UNAVAILABLE",
        "message": "Подтверждённый профиль не позволяет составить маршрут с охватом назначенной программы.",
    },
    "M5_FUNCTIONAL_VERIFICATION_INCOMPLETE": {
        "code": "ASSESSMENT_VERIFICATION_INCOMPLETE",
        "message": "Не удалось завершить обязательную проверку материалов. Обратитесь к организатору оценки.",
    },
    "M7_NO_ADMISSIBLE_CASE": {
        "code": "ASSESSMENT_CATALOG_NO_ADMISSIBLE_SPECIALIST_CASE",
        "message": "Для роли «Специалист» в назначенной конфигурации пока нет допущенной ситуации. Обратитесь к ответственному за настройку оценки.",
    },
    "M5_FUNCTIONAL_AS_NOT_ADMITTED": {
        "code": "ASSESSMENT_AS_NOT_ADMITTED",
        "message": "Материалы ситуации не прошли обязательную проверку. Обратитесь к организатору оценки.",
    },
}
RETRYABLE_TECHNICAL_ERRORS = frozenset({"TimeoutError", "ConnectionError", "LlmGatewayError", "LlmCapacityError"})


def retry_allowed(operation: dict) -> bool:
    """Historical preparation is available for readback only."""
    return False


def public_operation(operation: dict) -> dict:
    """Return the participant-safe projection of an orchestration operation."""
    payload = {
        "operation_id": str(operation["operation_id"]),
        "status": str(operation["status"]),
    }
    if operation["status"] == "completed" and operation.get("result_json") is not None:
        payload["result"] = operation["result_json"]
    elif operation["status"] == "failed":
        internal_message = str(operation.get("error_message") or "")
        payload["retry_allowed"] = retry_allowed(operation)
        payload["error"] = dict(next((value for prefix, value in PUBLIC_FAILURES_BY_PREFIX.items()
                                      if internal_message.startswith(prefix)),
                                     PUBLIC_TECHNICAL_FAILURE if payload["retry_allowed"] else PUBLIC_FAILURE))
        if internal_message.startswith(PROGRAM_COVERAGE_UNAVAILABLE + ":"):
            try:
                covered = json.loads(internal_message.split(":", 1)[1])
                available, minimum = covered["available_target_count"], covered["minimum_target_count"]
                payload["error"]["message"] += f" Доступно целей: {available}. Требуется не менее {minimum}."
                if question := covered.get("clarification_question"):
                    payload["error"]["message"] += (
                        f" Вопрос для уточнения профиля. {question}"
                        " В этом назначении подтверждённые ответы доступны только для просмотра."
                        " Чтобы учесть уточнение, организатору нужно выдать новое назначение."
                        " В новом назначении выберите «Изменить мои ответы» до подтверждения знакомства."
                    )
                elif reasons := [reason["message"] for reason in covered.get("excluded_cases", [])
                                 if reason.get("status") == "incompatible"]:
                    payload["error"]["message"] += " " + " ".join(reasons)
            except (ValueError, KeyError, TypeError, AttributeError):
                pass
    if operation.get("decision_status"):
        payload["decision_status"] = operation["decision_status"]
    if operation.get('preparation'):
        payload['preparation'] = {**operation['preparation'], 'allowed_actions':
            ['check'] if operation['status'] in {'queued','running'} else ['retry'] if payload.get('retry_allowed') else []}
    return payload
