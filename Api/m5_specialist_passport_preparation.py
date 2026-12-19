"""Assemble the PM-03 input from the passport frozen in an Assessment."""
from __future__ import annotations

from Api.m5_case_runtime import checksum
from Api.m5_passport import allowed_profile, missing

ACTION_LINK_FIELDS = ("ID", "Условие", "Кто", "Кому", "Передаваемые материалы", "Условия подготовки")


def build_specialist_passport_input(snapshot: dict, *, position: int, operation_id: str) -> dict:
    entry = snapshot["route"][position]
    source = entry["source"]
    if checksum(source) != entry["case"]["checksum"]:
        raise ValueError("ASSESSMENT_CASE_CHECKSUM_MISMATCH")
    passport = source["passport"]
    header = passport["Шапка"]
    case_id, case_version = header["CaseID"], header["Версия"]
    program, catalog, role, profile = (snapshot[key] for key in ("program", "catalog", "role", "profile"))
    if role["name"] not in header["Допустимые базовые роли"]:
        raise missing(case_id, case_version, "Шапка/Допустимые базовые роли")
    if checksum(profile["content"]) != profile["content_checksum"]:
        raise ValueError("ASSESSMENT_PROFILE_CHECKSUM_MISMATCH")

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
    profile_view = allowed_profile(profile["content"], include_confirmed_work=True)
    generator_input = {
        "spec": {
            "demand": {"items": [
                {"id": material["ID"], "name": material["Название"]} for material in materials
            ]},
            "body": {
                "format": header["Формат"],
                "role": role["name"],
                "intent": passport["Замысел"],
                "actors": start["Участники"],
                "scene": start["Условия сцены"],
                "assignment": start["Задание"],
                "opening": opening,
                "material_requirements": {material["ID"]: material for material in materials},
                **({"parameters": scenario["Параметры персонализации"]}
                   if "Параметры персонализации" in scenario else {}),
                "action_links": [
                    {field: event[field] for field in ACTION_LINK_FIELDS if field in event}
                    for event in events if "Передаваемые материалы" in event or "Условия подготовки" in event
                ],
                "possible_outcomes": completion["Допустимые рабочие исходы"],
                "opportunities": [{"Место": target["Место"], "Условие": target["Условие"], "Самостоятельное действие": target["Самостоятельное действие"]}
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
            "profile": {"sha256": profile["checksum"], "sources": profile["sources"]},
        },
        "case": {"CaseID": case_id, "Version": case_version, "Паспорт": passport},
        "generator_input": generator_input,
        "server": {
            "opening": opening,
            "events": events,
            "completion": completion,
            "m2_versions": goals["Версии M2"],
            "targets": targets,
        },
    }
