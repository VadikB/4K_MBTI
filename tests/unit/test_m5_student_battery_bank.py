import json
from pathlib import Path
from shutil import copytree
from zipfile import ZipFile

import pytest

from scripts.build_m5_passport_bank import STUDENT_BATTERY, STUDENT_PACKAGE, STUDENT_RUNTIME, build_bank
from scripts.verify_m5_student_workbooks import verify_workbook


ARCHIVE = STUDENT_PACKAGE / "sources/M5_Student_Battery_v02.zip"


def _inventory(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def _read_pointer(source, reference):
    for key in reference["pointer"].split("/")[1:]:
        key = key.replace("~1", "/").replace("~0", "~")
        source = source[int(key)] if isinstance(source, list) else source[key]
    return source


def test_student_bank_reproduces_all_source_and_derived_bytes(tmp_path):
    bank, runtime = tmp_path / "bank", tmp_path / "rules"
    report = build_bank(ARCHIVE, bank, runtime, battery=True, battery_version=STUDENT_BATTERY)
    assert report["case_count"] == report["workbook_pairs_verified"] == 5
    assert (report["target_count"], report["distinct_indicators"], report["distinct_skills"]) == (39, 36, 14)
    assert report["planned_minutes"] == 50
    assert _inventory(bank) == _inventory(STUDENT_PACKAGE)
    assert _inventory(runtime) == _inventory(STUDENT_RUNTIME)
    assert build_bank(bank / "sources", bank, runtime, battery=True, battery_version=STUDENT_BATTERY) == report
    with ZipFile(ARCHIVE) as archive:
        assert all((bank / "sources" / name).read_bytes() == archive.read(name) for name in archive.namelist())


def test_student_projection_preserves_start_order_and_resolves_source_addresses():
    package = json.loads((STUDENT_PACKAGE / "case-package.json").read_bytes())
    cases = package["cases"]
    assert [case["case_id"] for case in cases] == [f"CASE.STUD.{index:02}" for index in range(1, 6)]
    for case in cases:
        assert (case["base_role"], case["version"], case["status"]) == ("student", "v0.2", "WORKING")
        raw = json.loads((STUDENT_PACKAGE / case["passport_source"]["file"]).read_bytes())
        assert case["passport"] == raw["Паспорт"]
        assert raw["Допуск"]["Обычная оценка"] is False
        scenario = raw["Паспорт"]["17 Сценарий Dialogue"]
        start = scenario["17.1 Старт"]
        assert _read_pointer(raw, case["passport_sources"]["17.1/Начальное предъявление"]) == start["Начальное предъявление"]
        visible = [item["material_id"] for item in case["materials"] if item["participant_visible_initially"]]
        assert visible == start["Последовательность предъявления"]
        assert all(item["material_id"] != "P00" for item in case["materials"])
        for item in case["materials"] + case["scenario"]:
            assert _read_pointer(raw, item["source"]) == item["content"]
        for target in case["indicator_targets"]:
            original_target = _read_pointer(raw, target["source"])
            assert target["scenario_locations"] == original_target["Место в сценарии"]
            assert target["observation_condition"] == original_target["Условие возникновения"]

    assert cases[1]["format"] == "Письменный"
    assert "M04" not in [item["material_id"] for item in cases[1]["materials"] if item["participant_visible_initially"]]
    assert {
        target["indicator_id"] for case in cases for target in case["indicator_targets"] if target["branch_condition"]
    } == {"K3.I10", "K3.I11"}


def test_changed_student_source_refused_before_outputs(tmp_path):
    source = tmp_path / "sources"
    copytree(STUDENT_PACKAGE / "sources", source)
    workbook = next((source / "Excel").glob("Case_STUD_05*.xlsx"))
    workbook.write_bytes(workbook.read_bytes() + b"changed")
    bank, runtime = tmp_path / "bank", tmp_path / "rules"
    with pytest.raises(ValueError, match="manifest/file_refs/xlsx/sha256"):
        build_bank(source, bank, runtime, battery=True, battery_version=STUDENT_BATTERY)
    assert not bank.exists() and not runtime.exists()


def test_cell_comparison_detects_content_change_independently_of_file_hash():
    with ZipFile(ARCHIVE) as archive:
        original = json.loads(archive.read("JSON/Case_STUD_02_v0.2_WORKING.json"))
        workbook = archive.read("Excel/Case_STUD_02_v0.2_WORKING.xlsx")
    original["Паспорт"]["17 Сценарий Dialogue"]["17.1 Старт"]["Начальное предъявление"] = "Другая вводная"
    with pytest.raises(ValueError, match="Excel/Сценарий/поле 17"):
        verify_workbook(workbook, original, ValueError)
