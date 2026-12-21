import json

import pytest

from tests.ui03_04_ci import TEST_MODULE, TEST_NAME, verify


@pytest.fixture
def evidence(tmp_path):
    junit = tmp_path / "pytest.xml"
    pytest_dir = tmp_path / "pytest"
    case_dir = pytest_dir / "case0"
    case_dir.mkdir(parents=True)
    (pytest_dir / "casecurrent").symlink_to(case_dir, target_is_directory=True)
    junit.write_text(f'<testsuite><testcase classname="{TEST_MODULE}" name="{TEST_NAME}" time="1.25"/></testsuite>')
    (case_dir / "live-written-browser.json").write_text(json.dumps({
        "chromium": True, "same_assessment": True, "same_assignment": True, "cabinet_entry": True,
        "response_after_reload_matches": True, "presentation": "1.2.0", "m8_descriptive_wire": "1.1.0",
        "w02_in_runtime_or_timeline": False, "editor_count": 1, "assignment_count": 1, "assessment_writes": 0,
        "program_version": "2.4.1", "saved_plan": "a" * 64,
    }))
    (case_dir / "cleanup.json").write_text(json.dumps({
        "owner_verified": True, "database_absent": True, "state_absent": True, "force": False,
    }))
    return junit, pytest_dir, case_dir


def test_accepts_single_pass_with_chromium_and_cleanup(evidence):
    junit, pytest_dir, _ = evidence
    assert verify(junit, pytest_dir) == 1.25


@pytest.mark.parametrize("outcome", ["skipped", "failure", "error"])
def test_rejects_unsuccessful_pytest_result(evidence, outcome):
    junit, pytest_dir, _ = evidence
    junit.write_text(junit.read_text().replace('/>', f'><{outcome}/></testcase>'))
    with pytest.raises(SystemExit, match="SKIPPED" if outcome == "skipped" else "ошибкой"):
        verify(junit, pytest_dir)


@pytest.mark.parametrize("report", ["<testsuite/>", "<broken", None])
def test_rejects_missing_case_or_bad_xml(evidence, report):
    junit, pytest_dir, _ = evidence
    junit.unlink()
    if report is not None:
        junit.write_text(report)
    with pytest.raises(SystemExit, match="XML|результат"):
        verify(junit, pytest_dir)


@pytest.mark.parametrize("receipt, field, message", [
    ("live-written-browser.json", None, "требуется одна квитанция Chromium"),
    ("live-written-browser.json", "same_assessment", "не подтверждает сквозной сценарий"),
    ("live-written-browser.json", "chromium", "не подтверждает сквозной сценарий"),
    ("live-written-browser.json", "program_version", "не подтверждает сквозной сценарий"),
    ("live-written-browser.json", "saved_plan", "не подтверждает сквозной сценарий"),
    ("cleanup.json", None, "квитанция очистки"),
    ("cleanup.json", "database_absent", "очистка временной БД не подтверждена"),
])
def test_rejects_missing_or_unsuccessful_receipt(evidence, receipt, field, message):
    junit, pytest_dir, case_dir = evidence
    receipt = case_dir / receipt
    if field is None:
        receipt.unlink()
    else:
        contents = json.loads(receipt.read_text())
        contents[field] = False
        receipt.write_text(json.dumps(contents))
    with pytest.raises(SystemExit, match=message):
        verify(junit, pytest_dir)
