import pytest

from Api.product_cycle_preparation_queue import latest_scope_operation, needs_functional_generation, public_operation, retry_allowed


def test_latest_scope_operation_keeps_safe_terminal_reason_after_reload() -> None:
    class Result:
        def __init__(self, row):
            self.row = row

        def fetchone(self):
            return self.row

    class Connection:
        def execute(self, query, params=None):
            if "to_regclass" in query:
                return Result({"relation": "product_cycle_preparation_operations"})
            row = {"operation_id": "operation-specialist", "status": "failed", "error_code": "ValueError"}
            if "error_message" in query.split("FROM product_cycle_preparation_operations")[0]:
                row["error_message"] = "M7_NO_ADMISSIBLE_CASE: private diagnostic"
            return Result(row)

    operation = latest_scope_operation(
        Connection(), user_id=7, profile_id=12, assignment_ref="synthetic-assignment",
        questionnaire_revision_id=1,
    )
    assert operation["error"]["code"] == "ASSESSMENT_CATALOG_NO_ADMISSIBLE_SPECIALIST_CASE"
    assert operation["retry_allowed"] is False
    assert "private diagnostic" not in str(operation)


def test_public_operation_whitelists_each_status() -> None:
    common = {
        "operation_id": "operation-01",
        "attempts": 2,
        "user_id": 7,
        "result_json": {"generated": {"candidate_as": "closed"}},
        "error_code": "ValueError",
        "error_message": "provider secret",
    }

    assert public_operation({**common, "status": "queued"}) == {
        "operation_id": "operation-01",
        "status": "queued",
    }
    assert public_operation({**common, "status": "running"}) == {
        "operation_id": "operation-01",
        "status": "running",
    }
    assert public_operation({**common, "status": "failed"}) == {
        "operation_id": "operation-01",
        "status": "failed",
        "retry_allowed": False,
        "error": {
            "code": "ASSESSMENT_CYCLE_PREPARATION_FAILED",
            "message": "Подготовка завершилась с ошибкой. Обратитесь к ответственному за оценку.",
        },
    }


@pytest.mark.parametrize("error_code", ["TimeoutError", "ConnectionError", "LlmGatewayError"])
def test_only_explicit_technical_failure_allows_retry(error_code: str) -> None:
    operation = {"operation_id": "technical", "status": "failed", "error_code": error_code,
                 "error_message": "private provider diagnostic"}
    assert retry_allowed(operation) is True
    public = public_operation(operation)
    assert public["retry_allowed"] is True
    assert public["error"]["code"] == "ASSESSMENT_CYCLE_PREPARATION_TECHNICAL_FAILURE"
    assert "private provider diagnostic" not in str(public)


@pytest.mark.parametrize("error_code,error_message,public_code", [
    ("ValueError", "M5_FUNCTIONAL_AS_NOT_ADMITTED:INCOMPLETE", "ASSESSMENT_AS_NOT_ADMITTED"),
    ("ValueError", "M7_NO_ADMISSIBLE_CASE: private diagnostic", "ASSESSMENT_CATALOG_NO_ADMISSIBLE_SPECIALIST_CASE"),
    ("LlmGatewayError", "M5_FUNCTIONAL_AS_NOT_ADMITTED:INCOMPLETE", "ASSESSMENT_AS_NOT_ADMITTED"),
    ("RuntimeError", "unclassified private diagnostic", "ASSESSMENT_CYCLE_PREPARATION_FAILED"),
])
def test_admission_and_unknown_failure_do_not_allow_retry(error_code: str, error_message: str, public_code: str) -> None:
    public = public_operation({"operation_id": "blocked", "status": "failed",
                               "error_code": error_code, "error_message": error_message})
    assert public["retry_allowed"] is False
    assert public["error"]["code"] == public_code
    assert "private diagnostic" not in str(public)


def test_public_operation_keeps_only_committed_participant_result() -> None:
    result = {"plan": {"cycle_id": "cycle-01"}, "runtime": {"status": "prepared"}}
    assert public_operation({
        "operation_id": "operation-02",
        "status": "completed",
        "result_json": result,
        "error_message": "must not be exposed",
    }) == {
        "operation_id": "operation-02",
        "status": "completed",
        "result": result,
    }


def test_public_operation_explains_missing_admitted_specialist_case_without_internal_details() -> None:
    value = public_operation({
        "operation_id": "operation-specialist",
        "status": "failed",
        "error_message": "M7_NO_ADMISSIBLE_CASE: internal diagnostic",
    })
    assert value["error"]["code"] == "ASSESSMENT_CATALOG_NO_ADMISSIBLE_SPECIALIST_CASE"
    assert "Специалист" in value["error"]["message"]
    assert "internal diagnostic" not in value["error"]["message"]


def test_new_assignment_without_a_route_shows_stopped_reason_on_reopen() -> None:
    value = public_operation({
        "operation_id": "operation-no-route", "status": "failed", "error_code": "ValueError",
        "error_message": "SPECIALIST_NO_AVAILABLE_SITUATIONS",
        "preparation": {"reference": "P4K-00112233445566778899AABB"},
    })
    assert value["retry_allowed"] is False
    assert value["error"] == {"code": "ASSESSMENT_NO_AVAILABLE_SITUATIONS", "message": "Нет доступных ситуаций."}
    assert value["preparation"] == {"reference": "P4K-00112233445566778899AABB", "allowed_actions": []}


@pytest.mark.parametrize(
    "status",
    ["WAITING_CURRENT_AS", "OUT_OF_TIME", "COLLECTION_CLOSED", "NO_ADMISSIBLE_CASE"],
)
def test_functional_generation_is_skipped_for_normal_nonselected_decisions(status: str) -> None:
    assert needs_functional_generation(
        functional=True,
        decision={"status": status, "explanation": {"code": f"M7_{status}"}},
    ) is False


def test_functional_generation_runs_only_for_unassigned_selected_decision() -> None:
    selected = {"status": "SELECTED", "assigned_as_db_id": None}
    assert needs_functional_generation(functional=True, decision=selected) is True
    assert needs_functional_generation(
        functional=True,
        decision={**selected, "assigned_as_db_id": 42},
    ) is False
    assert needs_functional_generation(functional=False, decision=selected) is False


@pytest.mark.parametrize('error_code', ['ValueError', 'LlmGatewayError'])
def test_admission01_verification_failure_is_distinct_and_does_not_offer_new_generation(error_code):
    result = public_operation({'operation_id': 'verification-failure', 'status': 'failed',
        'error_code': error_code, 'error_message': 'M5_FUNCTIONAL_VERIFICATION_INCOMPLETE:private finding',
        'result_json': {'generated': {'candidate_as': 'private candidate'}}})
    assert result['error']['code'] == 'ASSESSMENT_VERIFICATION_INCOMPLETE'
    assert result['retry_allowed'] is False
    assert 'private' not in str(result)
