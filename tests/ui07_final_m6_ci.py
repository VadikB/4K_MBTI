"""Проверка сценариев UI-07 по JUnit и отдельной квитанции UI-07 + М6."""

import argparse
import json
from pathlib import Path
from xml.etree import ElementTree

from tests.ui03_04_ci import is_release_plan
from tests.ui05_06_ci import verify_cases


DB_MODULE = "test_ui07_final_situation_db"
DB_SCENARIOS = (
    "test_last_route_situation_has_only_its_own_accepted_text[explicit_submission]",
    "test_last_route_situation_has_only_its_own_accepted_text[empty_submission]",
    "test_last_route_situation_has_only_its_own_accepted_text[participant_skipped]",
    "test_between_closure_never_exposes_ready_next_situation[finish]",
    "test_between_closure_never_exposes_ready_next_situation[calendar]",
    "test_interrupted_open_situation_hides_saved_draft[participant_finished]",
    "test_interrupted_open_situation_hides_saved_draft[calendar_deadline]",
    "test_interrupted_open_situation_hides_saved_draft[time_budget]",
    "test_closure_without_any_presented_situation",
    "test_missing_text_and_failed_optional_projection_keep_collection_closed",
    "test_historical_closed_runtime_keeps_previous_contract",
    "test_finish_between_after_empty_submission_has_no_reply",
    "test_final_submit_at_deadline[work_before]",
    "test_final_submit_at_deadline[work_at]",
    "test_final_submit_at_deadline[calendar_before]",
    "test_final_submit_at_deadline[calendar_at]",
)

TEST_MODULE = "tests.integration.test_ui07_final_situation_m6_joint"
TEST_NAME = "test_final_situation_and_published_report_share_assessment_while_m6_is_held"
RECEIPT_NAME = "ui07-final-m6-chromium.json"
BROWSER_FLAGS = ("chromium", "same_assessment", "same_assignment", "same_owner", "fresh_entry", "reload",
                 "exact_final_materials", "exact_accepted_reply", "future_and_draft_hidden")


def confirm_postgresql(junit_path):
    report = ElementTree.parse(junit_path)
    verify_cases(report, [(DB_MODULE, name) for name in DB_SCENARIOS])
    print(f"UI-07 PostgreSQL: {len(DB_SCENARIOS)} PASS")
    for name in DB_SCENARIOS:
        print(f"- `tests/integration/{DB_MODULE}.py::{name}` PASS")


def _read_receipt(path):
    if path.is_symlink():
        raise ValueError(f"Unexpected symlink for {path.name}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid {path.name}")
    return data


def _check_browser(receipt, *, published):
    if (not isinstance(receipt, dict) or any(receipt.get(flag) is not True for flag in BROWSER_FLAGS)
            or receipt.get("premature_report_hidden") is not (not published)
            or receipt.get("published_report_opened") is not published
            or receipt.get("published_while_newer_pending") is not published
            or type(receipt.get("browser_writes")) is not int or receipt["browser_writes"] != 0):
        raise ValueError("Chromium did not confirm the expected UI-07 phase")


def _check_counts(receipt, field, expected):
    counters = receipt.get(field)
    if (not isinstance(counters, dict) or counters.keys() != expected.keys()
            or any(type(counters[key]) is not int or counters[key] != value for key, value in expected.items())):
        raise ValueError(f"Assessment, M6 or report counters differ in {field}")


def verify(junit_path, pytest_dir):
    report = ElementTree.parse(junit_path)
    cases = list(report.iter("testcase"))
    if (len(cases) != 1 or (cases[0].get("classname"), cases[0].get("name")) != (TEST_MODULE, TEST_NAME)
            or any(report.find(f".//{kind}") is not None for kind in ("skipped", "failure", "error"))):
        raise ValueError("Exactly one completed UI-07 + M6 test is required")

    receipts = [path for path in pytest_dir.glob(f"*/{RECEIPT_NAME}") if not path.parent.is_symlink()]
    if len(receipts) != 1:
        raise ValueError("Exactly one UI-07 + M6 Chromium receipt is required")
    receipt = _read_receipt(receipts[0])
    if (not is_release_plan(receipt) or receipt.get("pause_reloaded_and_opened") is not True
            or type(receipt.get("pause_spent_seconds")) is not int or receipt["pause_spent_seconds"] != 0):
        raise ValueError("Chromium did not confirm the saved 2.4.1 plan and the pause while M6 was held")
    _check_browser(receipt.get("before_release"), published=False)
    _check_browser(receipt.get("after_publication"), published=True)
    pairs = receipt.get("expected_pairs")
    if (receipt.get("m6_held_through_chromium") is not True or receipt.get("dispatcher_published") is not True
            or type(pairs) is not int or pairs < 2):
        raise ValueError("The Assessment dispatcher did not confirm the M6 barrier and published revision")

    held = {"commands": 5, "submissions": 2, "m6_started": 1, "m6_attempts": 0,
            "calculation_revisions": 0, "report_revisions": 0}
    published = {**held, "m6_started": pairs, "m6_attempts": pairs, "calculation_revisions": 1, "report_revisions": 1}
    newer = {**published, "calculation_revisions": 2}
    for phase, counts in (("held", held), ("published", published), ("newer", newer)):
        for checkpoint in ("before_reads", "after_reads"):
            _check_counts(receipt, f"{phase}_{checkpoint}", counts)

    run_dir = receipts[0].parent
    cleanup = _read_receipt(run_dir / "cleanup.json")
    if (any(cleanup.get(flag) is not True for flag in ("owner_verified", "database_absent", "state_absent"))
            or cleanup.get("force") is not False or (run_dir / "stand.json").exists()):
        raise ValueError("Owned PostgreSQL cleanup was not confirmed")
    return pairs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", action="store_true", help="Проверить обязательные сценарии в общем JUnit.")
    parser.add_argument("junit", type=Path)
    parser.add_argument("pytest_dir", type=Path, nargs="?")
    args = parser.parse_args()
    if args.db and args.pytest_dir is not None:
        parser.error("Режим --db принимает только JUnit.")
    if not args.db and args.pytest_dir is None:
        parser.error("Для квитанции UI-07 + М6 укажите pytest_dir.")

    try:
        if args.db:
            confirm_postgresql(args.junit)
            return
        paired = verify(args.junit, args.pytest_dir)
    except (OSError, ValueError, ElementTree.ParseError) as error:
        label = "UI-07 PostgreSQL" if args.db else "UI-07 + М6"
        raise SystemExit(f"{label}: {error}") from None
    print(f"UI-07 + М6 PASS. Chromium подтвердил паузу и опубликованный отчёт 2.4.1 "
          f"при обработке более новой ревизии. Пар М6: {paired}. Чтение не изменило команды или ревизии. "
          "Временная база удалена.")


if __name__ == "__main__":
    main()
