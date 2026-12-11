import json
from pathlib import Path
from types import SimpleNamespace

from scripts.build_arch_a06_acceptance_manifest import build_manifest
from scripts.run_functional_personalization_matrix import deterministic_checks, load_inputs


ROOT = Path(__file__).resolve().parents[2]
MATRIX = ROOT / "tests/fixtures/arch_a06/acceptance-matrix-v1.json"


def test_a06_matrix_is_exact_case_function_cartesian_product():
    matrix = json.loads(MATRIX.read_text(encoding="utf-8"))
    rows = matrix["rows"]
    cases = {f"CASE.SPEC.{number:02d}" for number in range(1, 10)}
    functions = {"sales", "hr", "it_ops"}

    assert matrix["synthetic_test_data"] is True
    assert matrix["default_status"] == "NOT_RUN"
    assert len(rows) == 27
    assert len({row["id"] for row in rows}) == 27
    assert {(row["case_id"], row["function"]) for row in rows} == {
        (case_id, function) for case_id in cases for function in functions
    }
    assert set(matrix["functions"]) == functions


def test_a06_matrix_does_not_promote_historical_or_controlled_evidence():
    matrix = json.loads(MATRIX.read_text(encoding="utf-8"))

    assert matrix["required_evidence"] == [
        "generation", "tester", "admission", "http_runtime", "m6", "m8",
    ]
    assert {"historical_27_profile_matrix", "controlled_adapter", "document_qa"} <= set(
        matrix["not_proved_by"]
    )


def test_a06_manifest_keeps_new_cartesian_rows_not_run():
    manifest = build_manifest(commit="a" * 40, application_version="2.0.23")

    assert manifest["counts"] == {"total": 27, "PASS": 0, "NOT_RUN": 27}
    assert all(row["status"] == "NOT_RUN" for row in manifest["rows"])
    assert all(all(value is None for value in row["evidence"].values()) for row in manifest["rows"])
    assert all(row["historical_comparison"] for row in manifest["rows"])
    assert {item["scope"] for row in manifest["rows"]
            for item in row["historical_comparison"]} == {"historical_profile_matrix_only"}
    assert {row["contract_checks"]["http_preparation_safe_projection"]["status"]
            for row in manifest["rows"]} == {"PASS"}
    assert all(row["evidence"]["http_runtime"] is None for row in manifest["rows"])


def test_a06_all_case_function_profiles_build_valid_author_snapshots():
    matrix = json.loads(MATRIX.read_text(encoding="utf-8"))

    for row in matrix["rows"]:
        function = matrix["functions"][row["function"]]
        source_row = {
            "TestID": row["id"],
            "CaseID": row["case_id"],
            "BaseRole": "specialist_expert",
            "Профессиональный контекст": function["label"],
            "Подтверждённая для учебного теста деятельность": function["activity"],
            "Возможное отображение": function["authority"],
            "Данные": "SYNTHETIC_TEST_PROFILE; ARCH-A06; не реальный пользователь",
        }
        inputs = load_inputs(source_row)
        validation = deterministic_checks(inputs, inputs["author_as_example"])

        assert validation["status"] == "PASS", (row["id"], validation)
        assert inputs["profile"]["synthetic_test_data"] is True
        assert inputs["profile"]["source"]["test_id"] == row["id"]
        assert inputs["profile"]["role_profile"]["position_or_status"] == function["label"]
        assert inputs["author_as_example"]["CaseID"] == row["case_id"]
