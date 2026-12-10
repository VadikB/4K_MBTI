import hashlib
import json
from contextlib import nullcontext
from pathlib import Path
from shutil import copytree
from types import SimpleNamespace

import pytest

from Api import cycle_execution_manifest as manifest
from Api import m10_product_flow, m7_cycle_planner
from Api import m5_battery_contract
from Api import m5_specialist_passport_catalog as passport_catalog
from Api import product_cycle_preparation_queue as queue
from Api.llm import deepseek_gateway
from Api.m5_passport_generation import load_bank_case, read_as_package


PASSPORT_DEPENDENCY = "m5_specialist_passport_catalog"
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
CASE_TYPES = {
    "CASE.SPEC.01": ("CT02", "CT16"),
    "CASE.SPEC.02": ("CT08", "CT15", "CT10", "CT17"),
    "CASE.SPEC.03": ("CT04", "CT05", "CT03", "CT17"),
    "CASE.SPEC.04": ("CT01", "CT12", "CT14"),
    "CASE.SPEC.05": ("CT13", "CT12"),
    "CASE.SPEC.06": ("CT03", "CT05"),
    "CASE.SPEC.07": ("CT06", "CT09", "CT12"),
    "CASE.SPEC.08": ("CT04", "CT03", "CT17"),
    "CASE.SPEC.09": ("CT03", "CT15", "CT10"),
}


def _cycle(program, catalog, *, role="specialist_expert"):
    execution, checksum = manifest.build_manifest(
        profile_ref={"id": "profile:test", "checksum": manifest.checksum(PROFILE)},
        selected_role_ref={"code": role},
        target_set_checksum="targets:test",
        parameter_sources={},
        catalog_ref=catalog,
        program_ref=program,
    )
    return {"execution_manifest_json": execution, "execution_manifest_checksum": checksum,
            "catalog_ref_json": catalog}


@pytest.fixture
def passport_cycle(monkeypatch):
    read_bytes = Path.read_bytes

    def forbid_legacy_sources(path):
        assert "functional-personalization-runtime" not in path.parts, path
        assert "m5_spec02_materials" not in path.parts, path
        assert path.name != "scenario-rules.json", path
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", forbid_legacy_sources)
    return _cycle(
        {"code": "specialist_pilot", "version": "2.3"},
        {"id": "specialist-pilot", "version": "1.4.7", "package_version": "1.0.0"},
    )


@pytest.mark.parametrize("case_id, version, order, target_count", CASES)
def test_specialist_preparation_reads_each_selected_passport(passport_cycle, case_id, version, order, target_count):
    dependencies = passport_cycle["execution_manifest_json"]["dependencies"]
    assert {"m5_battery_scenario", manifest.M5_SPEC02_MATERIAL_RULES_DEPENDENCY}.isdisjoint(dependencies)
    directory = manifest.resolve_cycle_dependency(passport_cycle, PASSPORT_DEPENDENCY)
    loaded = passport_catalog.load_passport(directory, case_id, version)
    passport = loaded["passport"]
    source_name = case_id.removeprefix("CASE.") + f"_{version}_Case_v1.5.json"
    raw_source = (directory / "passports" / source_name).read_bytes()
    assert passport == json.loads(raw_source)
    assert loaded["ref"]["checksum"] == hashlib.sha256(raw_source).hexdigest()
    assert (passport["Шапка"]["CaseID"], passport["Шапка"]["Версия"]) == (case_id, version)
    scenario = passport["Сценарий"]
    start = scenario["Старт"]
    goals = passport["Цели"]

    snapshot = queue.build_specialist_passport_input(
        passport_cycle, case_id=case_id, case_version=version,
        profile=PROFILE, operation_id="passport-preparation-test",
    )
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
        {key: goal[key] for key in ("Место", "Условие")} for goal in goals["Наблюдаемость"]
    ]
    server = snapshot["server"]
    binding = loaded["case_type_binding"]
    assert tuple(item["id"] for item in binding["types"]) == CASE_TYPES[case_id]
    assert binding["relationship"]
    assert server["case_type_binding"] == binding
    assert "case_type_binding" not in body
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


def test_specialist_catalog_has_required_target_coverage(passport_cycle):
    directory = manifest.resolve_cycle_dependency(passport_cycle, PASSPORT_DEPENDENCY)
    cases = passport_catalog.load_catalog(directory)["cases"]
    assert set(cases) == {(case_id, version) for case_id, version, _, _ in CASES}
    pairs = [
        (case_key, target["IndicatorID"])
        for case_key, case in cases.items()
        for target in case["passport"]["Цели"]["Наблюдаемость"]
    ]
    assert len(pairs) == len(set(pairs)) == 55
    assert len({indicator_id for _, indicator_id in pairs}) == 39


@pytest.mark.parametrize(("field", "invalid", "message"), [
    ("id", "CT99", "M5_CASE_TYPE_UNKNOWN"),
    ("participant_action", " ", "отсутствует participant_action"),
    ("preservation_check", "", "отсутствует preservation_check"),
    ("passport_refs", ["/Сценарий/События/999"], "неверная ссылка на паспорт"),
])
def test_invalid_case_type_binding_fails_catalog_loading(tmp_path, field, invalid, message):
    directory = copytree(manifest.ROOT / passport_catalog.CATALOG_PATH, tmp_path / "catalog")
    manifest_path = directory / "manifest.json"
    value = json.loads(manifest_path.read_bytes())
    value["cases"][0]["case_type_binding"]["types"][0][field] = invalid
    manifest_path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(passport_catalog.M5SpecialistPassportCatalogError, match=message):
        passport_catalog.load_catalog(directory)


def test_case_type_binding_requires_the_exact_case_version():
    directory = manifest.ROOT / passport_catalog.CATALOG_PATH
    with pytest.raises(passport_catalog.M5SpecialistPassportCatalogError, match=r"CASE\.SPEC\.03@v0\.6"):
        passport_catalog.load_passport(directory, "CASE.SPEC.03", "v0.6")


def test_archived_open_catalog_loads_without_case_type_binding(tmp_path):
    directory = copytree(manifest.ROOT / passport_catalog.CATALOG_PATH, tmp_path / "catalog")
    manifest_path = directory / "manifest.json"
    value = json.loads(manifest_path.read_bytes())
    value["case_type_binding"]["status"] = "open"
    value["case_type_binding"].pop("definition_ref")
    for entry in value["cases"]:
        entry.pop("case_type_binding")
    manifest_path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    loaded = passport_catalog.load_passport(directory, "CASE.SPEC.03", "v0.7")
    assert "case_type_binding" not in loaded


def test_next_preparation_worker_uses_the_passport_input_before_legacy_io(passport_cycle, monkeypatch):
    case_id, version = "CASE.SPEC.08", "v0.8"
    cycle = {**passport_cycle, "cycle_id": "cycle", "owner_user_id": 7, "personalized_profile_id": 13,
             "profile_ref_json": {"checksum": manifest.checksum(PROFILE)}}
    profile_sources = {"organization_context": 1, "role_profile": 2, "user_context": 3}
    profile = {"content_json": PROFILE, "checksum": manifest.checksum(PROFILE),
               **{f"{key}_version_id": value for key, value in profile_sources.items()}}
    plan = {"cycle_id": "cycle", "plan": {"route": [{"case_id": case_id, "case_version": version}]}}
    scope = {"position": "next"}
    request = {"kind": "next", "cycle_id": "cycle", "idempotency_key": "worker-test",
               "next_preparation_scope": scope}
    job = {"id": 4, "operation_id": "worker-test", "attempt_token": "current", "user_id": 7,
           "request_json": request, "request_checksum": manifest.checksum(request)}

    def execute(sql, params):
        if "FROM product_cycle_preparation_operations" in sql:
            assert params == (job["id"],)
            row = {"status": "running", "attempt_token": job["attempt_token"]}
        elif "FROM assessment_personalized_profiles" in sql:
            assert params == (13, 7)
            row = profile
        elif "FROM m7_next_as_requests" in sql:
            assert params == (7, "product-next:worker-test")
            row = None
        elif "FROM m5_cycles" in sql and "JOIN" not in sql:
            assert params in (("cycle",), ("cycle", 7))
            row = cycle
        else:
            pytest.fail(f"Unexpected SQL before passport input: {sql}")
        return SimpleNamespace(fetchone=lambda: row)

    def select_next(_connection, *, plan, user_id, key, defer_as):
        assert plan["cycle_id"] == "cycle" and user_id == 7
        assert key == "product-next:worker-test" and defer_as
        return {"plan": plan, "decision": {"status": "SELECTED", "selected_case_id": case_id,
                                           "selected_case_version": version}}

    def forbid_provider(*args, **kwargs):
        pytest.fail("The passport input check does not call an LLM")

    connection = SimpleNamespace(execute=execute)
    monkeypatch.setattr(queue, "get_connection", lambda: nullcontext(connection))
    monkeypatch.setattr(m10_product_flow, "next_preparation_scope", lambda *args, **kwargs: scope)
    monkeypatch.setattr(m7_cycle_planner, "read_plan", lambda *args, **kwargs: plan)
    monkeypatch.setattr(m10_product_flow, "_prepare_next", select_next)
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", forbid_provider)

    build = queue.build_specialist_passport_input
    snapshots = []

    def capture(*args, **kwargs):
        snapshot = build(*args, **kwargs)
        snapshots.append(snapshot)
        return snapshot

    monkeypatch.setattr(queue, "build_specialist_passport_input", capture)
    with pytest.raises(ValueError, match="^M5_SPECIALIST_PASSPORT_AS_CONSUMER_UNAVAILABLE$") as failure:
        queue.ProductCyclePreparationQueue()._process_current_attempt(job)

    expected = build(cycle, case_id=case_id, case_version=version, profile=PROFILE,
                     operation_id=job["operation_id"], profile_sources=profile_sources)
    assert snapshots == [expected]
    assert failure.value.failure_result["stage"] == "functional_input_ready"
    assert failure.value.failure_result["passport"] == expected["refs"]["case"]


@pytest.mark.parametrize(
    "program, catalog, bank, bank_path, scenario_path, reviewer, role, case_id, version",
    [
        pytest.param(
            ("specialist_pilot", "2.1"), ("specialist-pilot", "1.4.5"), "0.9-pilot.1",
            manifest.BATTERY_V06_CASE_PACKAGE, manifest.BATTERY_V06_SCENARIO_PACKAGE,
            manifest.M5_BATTERY_PILOT_REVIEW_PACKAGES["7.0.0"],
            "specialist_expert", "CASE.SPEC.02", "v0.9-pilot.1", id="Specialist-2.1",
        ),
        pytest.param(
            ("specialist_pilot", "2.2"), ("specialist-pilot", "1.4.6"), "0.10-pilot.1",
            manifest.BATTERY_V07_CASE_PACKAGE, manifest.BATTERY_V07_SCENARIO_PACKAGE,
            manifest.BATTERY_V07_REVIEW_PACKAGE,
            "specialist_expert", "CASE.SPEC.02", "v0.10-pilot.1", id="Specialist-2.2",
        ),
        pytest.param(
            ("student_pilot", "1.0"), ("student-pilot", "1.0"), "0.2-student-pilot.1",
            manifest.STUDENT_BATTERY_CASE_PACKAGE, manifest.STUDENT_BATTERY_SCENARIO_PACKAGE,
            manifest.STUDENT_BATTERY_REVIEW_PACKAGE,
            "student", "CASE.STUD.01", "v0.2-pilot.1", id="STUD-1.0",
        ),
    ],
)
def test_historical_preparation_resolves_its_pinned_source(
    program, catalog, bank, bank_path, scenario_path, reviewer, role, case_id, version,
):
    review_ref = read_as_package(manifest.ROOT / reviewer)[2]["protocol_package"]
    cycle = _cycle(
        dict(zip(("code", "version"), program)),
        {"id": catalog[0], "version": catalog[1], "package_version": bank, "battery_pilot": True,
         "review_package": review_ref, "scenario_ref": manifest.battery_scenario_ref(scenario_path)},
        role=role,
    )
    assert PASSPORT_DEPENDENCY not in cycle["execution_manifest_json"]["dependencies"]
    bank_source = manifest.resolve_cycle_dependency(cycle, "m5_functional_package")
    scenario_source = manifest.resolve_cycle_dependency(cycle, "m5_battery_scenario")
    assert bank_source == manifest.ROOT / bank_path
    assert scenario_source == manifest.ROOT / scenario_path
    spec02_rules = manifest.resolve_spec02_material_rules(cycle)
    assert spec02_rules == (manifest.ROOT / manifest.M5_SPEC02_FACT_RULES if program[1] == "2.1" else None)
    case, _ = load_bank_case(case_id, bank_source)
    case = {**case, "version": case["version"] + m5_battery_contract.PILOT_CASE_SUFFIX}
    assert case["version"] == version
    design = m5_battery_contract.load_scenario(case, scenario_source, pilot=True)
    assert design["start_ids"] == case["passport"]["17 Сценарий Dialogue"]["17.1 Старт"]["Последовательность предъявления"]
