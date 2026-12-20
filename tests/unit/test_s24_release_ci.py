from xml.etree import ElementTree

import pytest

from tests.s24_release_ci import SCENARIOS, main


_REQUIRED = {
    "test_s3_students": (
        "test_stale_student_form_after_switch[True-student]",
        "test_stale_student_form_after_switch[False-student]",
    ),
    "test_s24_published_scope": (
        "test_nonassignable_published_specialist_requires_an_explicit_decision[educational]",
    ),
    "test_s24_early_written_history_db": (
        "test_24_draft_and_report_across_retirement",
    ),
}


def _report():
    suite = ElementTree.Element("testsuite")
    for module, names in SCENARIOS.items():
        for name in names:
            ElementTree.SubElement(suite, "testcase", classname=f"tests.integration.{module}", name=name)
    return suite


def test_s24_ci_requires_sixteen_named_scenarios(tmp_path, capsys):
    for module, names in _REQUIRED.items():
        assert SCENARIOS[module] == names
    report = tmp_path / "integration.xml"
    ElementTree.ElementTree(_report()).write(report)
    main(report)
    assert "16/16 PASS" in capsys.readouterr().out


@pytest.mark.parametrize("outcome", ("missing", "skipped"))
def test_s24_ci_rejects_an_incomplete_student_pair(tmp_path, outcome):
    module = "test_s3_students"
    name = _REQUIRED[module][0]
    suite = _report()
    case = next(case for case in suite if case.attrib == {"classname": f"tests.integration.{module}", "name": name})
    if outcome == "missing":
        suite.remove(case)
    else:
        ElementTree.SubElement(case, "skipped")
    report = tmp_path / "integration.xml"
    ElementTree.ElementTree(suite).write(report)
    with pytest.raises(ValueError) as error:
        main(report)
    assert f"tests/integration/{module}.py::{name}:" in str(error.value)
