import hashlib
import json
from pathlib import Path
from shutil import copytree

import pytest

from Api import m5_specialist_passport_catalog as passport_catalog
from Api.m5_case_runtime import checksum
from Api.m5_specialist_passport_preparation import build_specialist_passport_input

DIRECTORY = Path(__file__).resolve().parents[2] / passport_catalog.CATALOG_PATH
PROFILE = {
    "base_role": "specialist_expert",
    "role_profile": {"code": "specialist_expert"},
    "organization_context": {"name": "Тестовая организация", "industry": "Логистика"},
    "user_context": {
        "full_name": "Тестовый участник",
        "regular_tasks": "Проверяет заявки",
        "constraints_and_interactions": "Согласует итог с руководителем",
    },
}
CASES = (
    ("CASE.SPEC.01", "v0.11", ["P00", "M01", "M03"], 4),
    ("CASE.SPEC.02", "v0.11", ["P00", "M01", "M02", "M03", "M04", "M05", "M06"], 9),
    ("CASE.SPEC.03", "v0.7", ["P00", "M01", "M02", "M03"], 9),
    ("CASE.SPEC.04", "v0.11", ["P00", "M01", "M02", "M03", "M04", "M05", "M06"], 7),
    ("CASE.SPEC.05", "v0.8", ["P00", "M01", "M02", "M03", "M04", "M05"], 6),
    ("CASE.SPEC.06", "v0.7", ["P00", "M01", "M02", "M03"], 5),
    ("CASE.SPEC.07", "v0.8", ["P00", "M01", "M02", "M03", "M04"], 6),
    ("CASE.SPEC.08", "v0.8", ["P00", "M01", "M02", "M03"], 4),
    ("CASE.SPEC.09", "v0.8", ["P00", "M01", "M02", "M03"], 5),
)


@pytest.mark.parametrize("case_id, version, order, target_count", CASES)
def test_specialist_preparation_reads_each_frozen_passport(case_id, version, order, target_count, monkeypatch):
    loaded = passport_catalog.load_passport(DIRECTORY, case_id, version)
    passport = loaded["passport"]
    source_name = case_id.removeprefix("CASE.") + f"_{version}_Case_v1.5.json"
    raw_source = (DIRECTORY / "passports" / source_name).read_bytes()
    assert passport == json.loads(raw_source)
    assert loaded["ref"]["checksum"] == hashlib.sha256(raw_source).hexdigest()
    scenario = passport["Сценарий"]
    start = scenario["Старт"]
    goals = passport["Цели"]
    frozen_plan = {
        "program": {"code": "specialist_pilot", "version": "2.3"},
        "catalog": {"id": "specialist-pilot", "version": "1.4.7"},
        "role": {"code": "specialist_expert", "name": passport["Шапка"]["Допустимые базовые роли"][0]},
        "profile": {"content": PROFILE, "content_checksum": checksum(PROFILE),
                    "checksum": "confirmed-profile", "sources": {}},
        "route": [{"source": loaded, "case": {"id": case_id, "version": version, "checksum": checksum(loaded)}}],
    }

    def forbid_file_reads(*args, **kwargs):
        pytest.fail("Подготовка использует сохранённый план.")

    monkeypatch.setattr(Path, "read_bytes", forbid_file_reads)
    snapshot = build_specialist_passport_input(frozen_plan, position=0, operation_id="passport-preparation-test")
    assert snapshot["case"] == {"CaseID": case_id, "Version": version, "Паспорт": passport}
    assert snapshot["refs"]["case"] == loaded["ref"]
    body = snapshot["generator_input"]["spec"]["body"]
    assert body["intent"] == passport["Замысел"]
    assert snapshot["generator_input"]["context"] == {
        "organization_context": {"industry": "Логистика"},
        "role_profile": {"code": "specialist_expert", "description": {}, "card": {}},
        "user_context": {
            "regular_tasks": "Проверяет заявки",
            "constraints_and_interactions": "Согласует итог с руководителем",
        },
    }
    assert body["opening"]["order"] == order == start["Последовательность предъявления"]
    assert body["opening"].get("first_line") == start.get("Первая реплика")
    assert body["material_requirements"] == {material["ID"]: material for material in scenario["Материалы"]}
    assert body["action_links"] == [
        {key: event[key] for key in ("ID", "Условие", "Кто", "Кому", "Передаваемые материалы")}
        for event in scenario["События"] if "Передаваемые материалы" in event
    ]
    assert body["opportunities"] == [
        {key: goal[key] for key in ("Место", "Условие", "Самостоятельное действие")} for goal in goals["Наблюдаемость"]
    ]
    server = snapshot["server"]
    assert server["opening"]["recipients"] == start["Получатели первоначальной выдачи"]
    assert server["events"] == scenario["События"]
    assert server["completion"] == scenario["Завершение"]
    assert server["m2_versions"] == goals["Версии M2"]
    assert server["targets"] == goals["Наблюдаемость"]
    assert len({target["IndicatorID"] for target in server["targets"]}) == target_count

    events = {row["ID"]: row for row in server["events"]}
    alternative = "Иное условие окончания основного сценария"
    if case_id == "CASE.SPEC.01":
        assert "M03" in order and "M02" not in order
        assert events["E01_DOCUMENT"]["Передаваемые материалы"] == ["M02"]
        assert "M02 ещё не предъявлен" in events["E01_DOCUMENT"]["Условие"]
        assert events["E01_DOCUMENT"]["Кому"] == "Оцениваемому в текущем текстовом чате"
    if case_id == "CASE.SPEC.03":
        assert "Только оцениваемый" in events["E01_UPDATE"]["Кому"]
        assert events["E02_TRANSFER"]["Передаваемые материалы"] == ["M04"]
        assert "Передаваемые материалы" not in events["E02_FORWARD"]
    if case_id == "CASE.SPEC.08":
        assert "явно сдаёт" in server["completion"]["Признак окончательной подачи"]
        assert "дальнейшее действие и состояние существенного разногласия" in server["completion"][alternative]
        assert "на ходе, в котором определился последний из двух признаков" in server["completion"][alternative]
    else:
        assert alternative not in server["completion"]


def test_specialist_catalog_has_required_target_coverage():
    cases = passport_catalog.load_catalog(DIRECTORY)["cases"]
    assert set(cases) == {(case_id, version) for case_id, version, _, _ in CASES}
    pairs = [
        (case_key, target["IndicatorID"])
        for case_key, case in cases.items()
        for target in case["passport"]["Цели"]["Наблюдаемость"]
    ]
    assert len(pairs) == len(set(pairs)) == 55
    assert len({indicator_id for _, indicator_id in pairs}) == 39


def test_missing_exact_version_is_rejected():
    with pytest.raises(passport_catalog.M5SpecialistPassportCatalogError, match=r"CASE\.SPEC\.03@v0\.6"):
        passport_catalog.load_passport(DIRECTORY, "CASE.SPEC.03", "v0.6")


def test_catalog_rejects_modified_passport(tmp_path):
    directory = copytree(DIRECTORY, tmp_path / "catalog")
    passport = next((directory / "passports").glob("*.json"))
    passport.write_bytes(passport.read_bytes() + b" ")
    with pytest.raises(passport_catalog.M5SpecialistPassportCatalogError, match="SHA-256"):
        passport_catalog.load_catalog(directory)
