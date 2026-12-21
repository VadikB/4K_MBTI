"""Подтвердить локально отложенные проверки W02 + AS по результатам Full verification."""

import argparse
import json
from pathlib import Path
from xml.etree import ElementTree

from tests.ui05_06_ci import verify_cases


POSTGRES_CASES = {
    "test_one_reply_reassignment_db": (
        "test_new_assignment_requires_fresh_mandate_even_with_same_answers",
        "test_pause_new_m4_profiles_preserves_started_assessment",
    ),
    "test_one_reply_ui_presentation_w02_db": (
        "test_corporate_w02_and_presentation_share_one_saved_assessment",
        "test_background_m6_and_presentation_share_one_saved_assessment",
    ),
    "test_one_reply_pr388_review_db": (
        "test_old_tab_cannot_overwrite_saved_w02",
        "test_w02_contact_stays_in_m8_input_and_out_of_api_and_pdf[email-short]",
        "test_w02_contact_stays_in_m8_input_and_out_of_api_and_pdf[email-after-1000]",
        "test_w02_contact_stays_in_m8_input_and_out_of_api_and_pdf[phone-after-1000]",
        "test_w02_contact_stays_in_m8_input_and_out_of_api_and_pdf[phone-compact-in-report]",
    ),
    "test_w02_acquaintance_db": (
        "test_w02_readiness_answers_consent_and_tenant_issue_are_independent_from_m4",
        "test_late_readiness_does_not_fall_back_past_latest_unbound_confirmation",
    ),
    "test_one_reply_program_db": ("test_missing_mandate_then_confirm_before_freeze",),
    "test_one_reply_review_json_db": (
        "test_permanent_400_manual_series_and_restart_of_saved_review",
        "test_temporary_transport_failure_has_one_delayed_retry[429]",
        "test_temporary_transport_failure_has_one_delayed_retry[503]",
        "test_invalid_completion_has_one_json_correction[empty]",
        "test_invalid_completion_has_one_json_correction[truncated]",
        "test_invalid_completion_has_one_json_correction[invalid-json]",
        "test_grounded_conflict_rechecks_and_repairs_only_named_value",
        "test_w02_role_reaches_review_and_safe_diagnostics",
    ),
}
REVIEW_REGRESSIONS = (
    ("test_one_reply_ui_presentation_w02_db", "test_w02_organization_name_follows_pinned_context"),
    ("test_one_reply_review_json_db", "test_corrective_review_400_requires_changed_request"),
)
BROWSER_CASE = ("w02_live_browser", "test_w02_chromium_postgresql_worker")
BROWSER_STEPS = [
    "consent_and_three_saved_answers",
    "delayed_edit_receipt_and_reentry",
    "explicit_confirmation_after_rollback",
    "readiness_read_after_http_400",
    "unchanged_review_blocked_until_fix",
    "explicit_retry_and_open",
    "first_submission_and_second_ready",
]


def verify_browser(report, pytest_dir):
    verify_cases(report, [BROWSER_CASE])
    if sum(1 for _ in report.iter("testcase")) != 1:
        raise ValueError("Ожидался один результат Chromium.")
    proofs = [path for path in pytest_dir.glob("*/w02-live.json") if not path.parent.is_symlink()]
    if len(proofs) != 1 or proofs[0].with_name("stand.json").exists():
        raise ValueError("Ожидалась одна квитанция Chromium и удаление временного стенда.")
    cleanup = json.loads(proofs[0].with_name("cleanup.json").read_text(encoding="utf-8"))
    if (not isinstance(cleanup, dict) or cleanup.get("force") is not False
            or any(cleanup.get(key) is not True for key in ("owner_verified", "database_absent", "state_absent"))):
        raise ValueError("Штатное удаление принадлежащей прогону БД не подтверждено.")
    receipt = json.loads(proofs[0].read_text(encoding="utf-8"))
    required = {
        "browser": "chromium",
        "steps": BROWSER_STEPS,
        "postgresql_major": 16,
        "assignments": 1,
        "assessments": 1,
        "profiles": 1,
        "planned_situations": 8,
        "first_prepares": 1,
        "first_reviews": 2,
        "first_recoveries": 1,
        "review_http_status": 400,
        "accepted_answers": 1,
        "elapsed_before_open": 0,
        "external_calls": 0,
    }
    flags = ("same_assessment", "same_candidate", "same_frozen_plan", "rollback_verified")
    if (not isinstance(receipt, dict)
            or any(type(receipt.get(key)) is not type(value) or receipt[key] != value for key, value in required.items())
            or any(receipt.get(flag) is not True for flag in flags)):
        raise ValueError("Квитанция не подтверждает обязательные результаты W4/W6.")
    print("\n### W4/W6 · Chromium, HTTP API, PostgreSQL 16 и обработчик\n")
    print("- PASS. Один профиль, одно назначение, одна Assessment и восемь ситуаций в плане.")
    print("- Подтверждены откат, HTTP 400 и блокировка неизменённого запроса. После исправления тот же кандидат прошёл рецензию.")
    print("- Участник явно открыл и сдал .01. Следующая ситуация готова. Временная БД удалена.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("junit", type=Path)
    parser.add_argument("--browser-proof", type=Path)
    args = parser.parse_args()
    try:
        report = ElementTree.parse(args.junit)
        if args.browser_proof is not None:
            verify_browser(report, args.browser_proof)
        else:
            required = [(module, name) for module, names in POSTGRES_CASES.items() for name in names]
            required.extend(REVIEW_REGRESSIONS)
            verify_cases(report, required)
            print("\n### W02 + AS · PostgreSQL 16, дополнительные 12/12, J3–J6 8/8 и W02-R2/AS-R1 2/2 PASS\n")
            for module, name in required:
                print(f"- `tests/integration/{module}.py::{name}` PASS")
    except (OSError, ValueError, ElementTree.ParseError) as error:
        parser.exit(1, f"W02 + AS: результат проверки не подтверждён.\n{error}\n")


if __name__ == "__main__":
    main()
