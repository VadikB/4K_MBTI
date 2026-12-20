"""Проверить квитанции одного сквозного теста и вывести безопасную сводку CI."""

import json
import math
from pathlib import Path
import re
import sys
from xml.etree import ElementTree


TEST_MODULE = "tests.integration.test_one_reply_ui_presentation_w02_db"
TEST_NAME = "test_corporate_w02_and_presentation_share_one_saved_assessment"


def is_release_plan(receipt):
    checksum = receipt.get("saved_plan")
    return (receipt.get("program_version") == "2.4.1" and isinstance(checksum, str)
            and re.fullmatch(r"[a-f0-9]{64}", checksum) is not None)


def _read_receipt(path):
    receipt = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(receipt, dict):
        raise ValueError("Bad receipt")
    return receipt


def verify(junit_path, pytest_dir):
    try:
        report = ElementTree.parse(junit_path)
    except (OSError, ElementTree.ParseError):
        raise SystemExit("UI-03/04: отсутствует или повреждён XML pytest.") from None

    cases = list(report.iter("testcase"))
    if len(cases) != 1 or (cases[0].get("classname"), cases[0].get("name")) != (TEST_MODULE, TEST_NAME):
        raise SystemExit("UI-03/04: требуется ровно один результат указанного теста.")
    if report.find(".//skipped") is not None:
        raise SystemExit("UI-03/04: pytest вернул SKIPPED.")
    if report.find(".//failure") is not None or report.find(".//error") is not None:
        raise SystemExit("UI-03/04: тест или фикстура завершились ошибкой.")
    try:
        duration = float(cases[0].get("time", ""))
    except ValueError:
        duration = -1
    if not math.isfinite(duration) or duration < 0:
        raise SystemExit("UI-03/04: отсутствует корректная длительность теста.")

    # pytest также создаёт symlink <testname>current на тот же каталог.
    receipts = [path for path in pytest_dir.glob("*/live-written-browser.json") if not path.parent.is_symlink()]
    if len(receipts) != 1:
        raise SystemExit("UI-03/04: требуется одна квитанция Chromium из этого прогона.")
    try:
        browser = _read_receipt(receipts[0])
    except (OSError, ValueError):
        raise SystemExit("UI-03/04: квитанция Chromium повреждена.") from None

    required_flags = ("chromium", "same_assessment", "same_assignment", "cabinet_entry", "response_after_reload_matches")
    if (not is_release_plan(browser) or any(browser.get(flag) is not True for flag in required_flags)
            or browser.get("presentation") != "1.2.0" or browser.get("m8_descriptive_wire") != "1.1.0"
            or browser.get("w02_in_runtime_or_timeline") is not False
            or any(type(browser.get(field)) is not int or browser[field] != expected for field, expected in (
                ("editor_count", 1), ("assignment_count", 1), ("assessment_writes", 0),
            ))):
        raise SystemExit("UI-03/04: результат Chromium не подтверждает сквозной сценарий.")

    run_dir = receipts[0].parent
    try:
        cleanup = _read_receipt(run_dir / "cleanup.json")
    except (OSError, ValueError):
        raise SystemExit("UI-03/04: отсутствует корректная квитанция очистки.") from None
    if (any(cleanup.get(flag) is not True for flag in ("owner_verified", "database_absent", "state_absent"))
            or cleanup.get("force") is not False or (run_dir / "stand.json").exists()):
        raise SystemExit("UI-03/04: очистка временной БД не подтверждена.")

    return duration


if __name__ == "__main__":
    duration = verify(Path(sys.argv[1]), Path(sys.argv[2]))
    print("\n### UI-03 + UI-04 · сквозная проверка\n")
    print("- Одно синтетическое назначение и один Assessment подтверждены по сохранённому плану 2.4.1.")
    print("- Разметка 1.2.0, вход М8 1.1.0, контрольная фраза W02 сохранена во входе М8.")
    print("- Chromium PASS: вход из кабинета, одно задание, один редактор, сырые W02 скрыты.")
    print(f"- Pytest PASS за {duration:.2f} с. Удаление временной БД и файла состояния подтверждено.")
