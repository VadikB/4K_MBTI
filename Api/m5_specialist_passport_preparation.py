"""Assemble the PM-03 input from the selected M5 v1.5 passport."""
from __future__ import annotations

from pathlib import Path

from Api.cycle_execution_manifest import ROOT, checksum, resolve_cycle_dependency
from Api.m5_passport import allowed_profile, missing
from Api.m5_specialist_passport_catalog import (
    CATALOG_ID, CATALOG_PATH, CATALOG_VERSION, PACKAGE_VERSION, PROGRAM_CODE, PROGRAM_VERSION, load_passport,
)


DEPENDENCY = "m5_specialist_passport_catalog"
ROLE_CODE = "specialist_expert"
ROLE_LABEL = "Специалист / эксперт"
ACTION_LINK_FIELDS = ("ID", "Условие", "Кто", "Кому", "Передаваемые материалы", "Условия подготовки")


def build_specialist_passport_input(
    cycle: dict, *, case_id: str, case_version: str, profile: dict, operation_id: str,
    profile_checksum: str | None = None, profile_sources: dict | None = None, root: Path = ROOT,
) -> dict:
    directory = resolve_cycle_dependency(cycle, DEPENDENCY, root=root)
    manifest = cycle["execution_manifest_json"]
    refs = manifest["runtime_refs"]
    program = refs.get("program_ref") or {}
    catalog = refs.get("catalog_ref") or {}
    role = refs.get("selected_role_ref") or {}
    if (directory != root / CATALOG_PATH
            or (program.get("code"), program.get("version")) != (PROGRAM_CODE, PROGRAM_VERSION)
            or (catalog.get("id"), catalog.get("version"), catalog.get("package_version"))
            != (CATALOG_ID, CATALOG_VERSION, PACKAGE_VERSION)
            or (cycle.get("catalog_ref_json") is not None and cycle["catalog_ref_json"] != catalog)):
        raise ValueError("M5_SPECIALIST_PASSPORT_BINDING_INVALID")
    source = load_passport(directory, case_id, case_version)
    if refs["profile_ref"]["checksum"] != (profile_checksum or checksum(profile)):
        raise ValueError("PRODUCT_CYCLE_PREPARATION_PROFILE_SCOPE_CHANGED")
    return assemble_specialist_passport_input(source, program=program, catalog=catalog, role=role,
        profile=profile, operation_id=operation_id, profile_checksum=profile_checksum,
        profile_sources=profile_sources)


def assemble_specialist_passport_input(source: dict, *, program: dict, catalog: dict, role: dict,
        profile: dict, operation_id: str, profile_checksum: str | None = None,
        profile_sources: dict | None = None) -> dict:
    """Use a persisted source as well as a verified filesystem passport."""
    passport = source["passport"]
    case_id, case_version = source["ref"]["id"], source["ref"]["version"]
    header = passport["Шапка"]
    if role.get("code") != ROLE_CODE or ROLE_LABEL not in header["Допустимые базовые роли"]:
        raise missing(case_id, case_version, "Шапка/Допустимые базовые роли")
    actual_profile_checksum = profile_checksum or checksum(profile)

    scenario = passport["Сценарий"]
    start = scenario["Старт"]
    materials = scenario["Материалы"]
    events = scenario["События"]
    completion = scenario["Завершение"]
    goals = passport["Цели"]
    targets = goals["Наблюдаемость"]

    opening = {
        "instructions": start["Начальное предъявление"],
        "order": start["Последовательность предъявления"],
        "recipients": start["Получатели первоначальной выдачи"],
        **({"first_line": start["Первая реплика"]} if "Первая реплика" in start else {}),
        **({"conditions": start["Особые условия старта"]} if "Особые условия старта" in start else {}),
    }
    profile_view = allowed_profile(profile, include_confirmed_work=True)
    generator_input = {
        "spec": {
            "demand": {"items": [
                {"id": material["ID"], "name": material["Название"]} for material in materials
            ]},
            "body": {
                "format": header["Формат"],
                "role": ROLE_LABEL,
                "intent": passport["Замысел"],
                "actors": start["Участники"],
                "scene": start["Условия сцены"],
                "assignment": start["Задание"],
                "opening": opening,
                "material_requirements": {material["ID"]: material for material in materials},
                "action_links": [
                    {field: event[field] for field in ACTION_LINK_FIELDS if field in event}
                    for event in events if "Передаваемые материалы" in event or "Условия подготовки" in event
                ],
                "possible_outcomes": completion["Допустимые рабочие исходы"],
                "opportunities": [{"Место": target["Место"], "Условие": target["Условие"]}
                                  for target in targets],
            },
        },
        "context": profile_view,
    }
    return {
        "schema_version": 1,
        "operation_id": operation_id,
        "refs": {
            "program": program, "catalog": catalog, "case": source["ref"], "selected_role": role,
            "profile": {"sha256": actual_profile_checksum, "sources": profile_sources or {}},
        },
        "case": {"CaseID": case_id, "Version": case_version, "Паспорт": passport},
        "generator_input": generator_input,
        "server": {
            **({"case_type_binding": source["case_type_binding"]} if "case_type_binding" in source else {}),
            "opening": opening,
            "events": events,
            "completion": completion,
            "m2_versions": goals["Версии M2"],
            "targets": targets,
        },
    }
