"""Подтверждение обязательных сценариев UI-05/06 по квитанциям CI."""

import argparse
import json
from pathlib import Path
from xml.etree import ElementTree

from tests.ui03_04_ci import is_release_plan


# Обязательный состав зафиксирован в docs/evc/tasks/p4k-asui-06/STATE.md.
POSTGRES_CASES = {
    "test_ui06_participant_opening_db": (
        "test_ready_only_open_and_recover_second_situation",
        "test_working_budget_closes_active_case_without_accepting_draft",
        "test_historical_pending_start_still_opens_after_review",
        "test_withdrawal_resolves_uncertain_opening_and_retry",
    ),
    "test_one_reply_ui_presentation_w02_db": (
        "test_corporate_w02_and_presentation_share_one_saved_assessment",
    ),
    "test_one_reply_repair_db": ("test_repair_one_value_in_fresh_worker_without_regenerating_materials",),
    "test_one_reply_journey_db": (
        "test_full_education",
        "test_switch_with_old_draft_pending_assignment_and_student",
    ),
    "test_p4k_s24_02_db": (
        "test_submission_requires_confirmation_and_explicit_text",
        "test_two_text_answers_then_early_finish[unopened-not_presented]",
        "test_two_text_answers_then_early_finish[open-interrupted]",
        "test_two_text_answers_then_early_finish[empty-no_answer_text]",
        "test_zero_text_results_publish_without_m6_or_model[0]",
        "test_zero_text_results_publish_without_m6_or_model[8]",
        "test_skip_has_no_level_and_logout_does_not_close_current_case",
        "test_missing_m6_result_blocks_total_and_replays_only_that_pair",
    ),
    "test_p4k_s24_02_concurrent_db": (
        "test_other_tab_draft_wins_before_deadline_and_is_never_submitted",
        "test_withdrawal_serializes_with_original_submit[False]",
        "test_withdrawal_serializes_with_original_submit[True]",
    ),
    "test_one_reply_reassignment_db": (
        "test_new_assignment_requires_fresh_mandate_even_with_same_answers",
        "test_pause_new_m4_profiles_preserves_started_assessment",
    ),
}
BROWSER_CASE = ("test_ui05_06_m6_joint", "test_same_written_assessment_while_m6_is_running")


def verify_cases(report, required):
    results = {}
    for case in report.iter("testcase"):
        key = (case.get("classname"), case.get("name"))
        results.setdefault(key, []).append(case)

    failed = []
    for module, name in required:
        cases = results.get((f"tests.integration.{module}", name), [])
        node = f"tests/integration/{module}.py::{name}"
        if len(cases) != 1:
            failed.append(f"{node}: результатов {len(cases)}, ожидался один")
        else:
            statuses = sorted({child.tag.upper() for child in cases[0]
                               if child.tag in {"skipped", "failure", "error"}})
            if statuses:
                failed.append(f"{node}: {', '.join(statuses)}")
    if failed:
        raise ValueError("\n".join(failed))


def verify_browser(report, pytest_dir):
    verify_cases(report, [BROWSER_CASE])
    if sum(1 for _ in report.iter("testcase")) != 1:
        raise ValueError("Ожидался один результат отдельного прогона Chromium.")

    # pytest также создаёт symlink <testname>current на тот же каталог.
    receipts = [path for path in pytest_dir.glob("*/ui05-06-m6-joint.json") if not path.parent.is_symlink()]
    if len(receipts) != 1:
        raise ValueError("Ожидалась одна квитанция Chromium из этого прогона.")
    receipt = json.loads(receipts[0].read_text(encoding="utf-8"))
    required_flags = (
        "same_assessment", "same_assignment", "accepted_receipt", "pause_reload_matches",
        "future_materials_hidden", "chrome_editor_checked_while_m6_running",
        "chrome_pause_reload_checked_while_m6_running", "chrome_explicit_open_checked",
        "browser_previous_materials_and_reply", "browser_no_editor_before_open", "real_draft_saved_while_m6_running",
    )
    required_counts = {"assignment_count": 1, "working_seconds_during_pause": 0,
                       "opened_intervals": 2, "early_accepted_pairs": 3}
    if (not isinstance(receipt, dict) or not is_release_plan(receipt)
            or any(receipt.get(flag) is not True for flag in required_flags)
            or any(type(receipt.get(key)) is not int or receipt[key] != count
                   for key, count in required_counts.items())):
        raise ValueError("Квитанция не подтверждает обязательные результаты UI-05/06 и М6.")

    run_dir = receipts[0].parent
    cleanup = json.loads((run_dir / "cleanup.json").read_text(encoding="utf-8"))
    if (not isinstance(cleanup, dict)
            or any(cleanup.get(flag) is not True for flag in ("owner_verified", "database_absent", "state_absent"))
            or cleanup.get("force") is not False or (run_dir / "stand.json").exists()):
        raise ValueError("Очистка принадлежащей прогону временной БД не подтверждена.")

    print("\n### UI-05/06 + №03 · PostgreSQL и Chromium\n")
    print("- PASS. Подтверждены одно назначение с планом 2.4.1, одна Assessment и квитанция первой сдачи.")
    print("- Chromium восстановил перерыв. Между ситуациями израсходовано 0 секунд рабочего времени.")
    print("- При удерживаемом М6 Chromium явно открыл следующую ситуацию и сохранил черновик в доступном редакторе.")
    print("- Подтверждено штатное удаление временной PostgreSQL БД и файла состояния.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("junit", type=Path)
    parser.add_argument("--browser-proof", type=Path)
    args = parser.parse_args()
    try:
        report = ElementTree.parse(args.junit)
        if args.browser_proof is None:
            required = [(module, name) for module, names in POSTGRES_CASES.items() for name in names]
            verify_cases(report, required)
            print(f"\n### UI-05/06 · PostgreSQL, {len(required)}/{len(required)} PASS\n")
            for module, name in required:
                print(f"- `tests/integration/{module}.py::{name}` PASS")
        else:
            verify_browser(report, args.browser_proof)
    except (OSError, ValueError, ElementTree.ParseError) as error:
        parser.exit(1, f"UI-05/06: результат проверки не подтверждён.\n{error}\n")


if __name__ == "__main__":
    main()
