"""Проверенный файловый каталог паспортов Specialist v1.5."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from Api.m5_case_type_catalog import CaseTypeCatalog, load_case_type_catalog


CATALOG_PATH = "assessment_definitions/cases/competencies_4k/specialist-passports/1.0.0"
CATALOG_ID = "specialist-pilot"
CATALOG_VERSION = "1.4.7"
PROGRAM_CODE = "specialist_pilot"
PROGRAM_VERSION = "2.3"
PACKAGE_ID = "m5-specialist-passports"
PACKAGE_VERSION = "1.0.0"
PASSPORT_SCHEMA_VERSION = "1.5"


class M5SpecialistPassportCatalogError(ValueError):
    pass


def load_catalog(directory: Path) -> dict:
    """Загрузить manifest и паспорта по точным парам (CaseID, версия)."""
    label = f"{CATALOG_ID}@{CATALOG_VERSION}"
    try:
        raw = (directory / "manifest.json").read_bytes()
        manifest = json.loads(raw)
        catalog = {"id": CATALOG_ID, "version": CATALOG_VERSION}
        program = {"code": PROGRAM_CODE, "version": PROGRAM_VERSION}
        if (
            manifest["schema_version"] != 1
            or manifest["id"] != PACKAGE_ID
            or manifest["version"] != PACKAGE_VERSION
            or manifest["passport_schema_version"] != PASSPORT_SCHEMA_VERSION
            or manifest["catalog"] != catalog
            or manifest["program"] != program
        ):
            raise ValueError("неверная идентичность пакета, каталога или программы")
        entries = manifest["cases"]
        if not isinstance(entries, list) or not entries:
            raise ValueError("каталог не содержит версий кейсов")
        binding = manifest["case_type_binding"]
        if binding["status"] == "confirmed":
            case_types = load_case_type_catalog()
            if binding["definition_ref"] != case_types.ref.model_dump():
                raise ValueError("неверная ссылка на справочник CaseType")
        elif binding["status"] == "open":
            case_types = None
        else:
            raise ValueError("неверный статус привязки CaseType")
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise M5SpecialistPassportCatalogError(f"{label} / manifest.json: {exc}") from exc

    cases = {}
    for entry in entries:
        try:
            case = _load_entry(directory, entry)
            key = (case["ref"]["id"], case["ref"]["version"])
            if key in cases:
                raise ValueError(f"повтор версии {key[0]}@{key[1]}")
            if case_types is not None:
                case_binding = entry["case_type_binding"]
                _validate_case_type_binding(case_binding, case_types, case["passport"], key[0])
                case["case_type_binding"] = case_binding
            cases[key] = case
        except (OSError, KeyError, IndexError, TypeError, ValueError) as exc:
            name = entry.get("name") if isinstance(entry, dict) else None
            raise M5SpecialistPassportCatalogError(f"{label} / {name or 'cases'}: {exc}") from exc

    return {
        "ref": {**catalog, "checksum": hashlib.sha256(raw).hexdigest()},
        "manifest": manifest,
        "cases": cases,
    }


def load_passport(directory: Path, case_id: str, case_version: str) -> dict:
    catalog = load_catalog(directory)
    try:
        return catalog["cases"][case_id, case_version]
    except KeyError as exc:
        raise M5SpecialistPassportCatalogError(
            f"{CATALOG_ID}@{CATALOG_VERSION}: отсутствует версия {case_id}@{case_version}"
        ) from exc


def _load_entry(directory: Path, entry: dict) -> dict:
    case_id = entry["case_id"]
    case_version = entry["case_version"]
    if not re.fullmatch(r"CASE\.SPEC\.\d{2}", case_id) or not re.fullmatch(r"v\d+\.\d+", case_version):
        raise ValueError("неверный идентификатор или версия кейса")
    case_name = case_id.removeprefix("CASE.")
    filename = f"{case_name}_{case_version}_Case_v{PASSPORT_SCHEMA_VERSION}.json"
    source_entry = f"{case_name}/{filename}"
    if entry["name"] != f"passports/{filename}" or entry["source_entry"] != source_entry:
        raise ValueError(f"путь паспорта не соответствует {case_id}@{case_version}")

    raw = (directory / entry["name"]).read_bytes()
    checksum = hashlib.sha256(raw).hexdigest()
    if checksum != entry["sha256"]:
        raise ValueError("SHA-256 не совпадает с manifest")

    passport = json.loads(raw)
    header = passport["Шапка"]
    if (header["CaseID"], header["Версия"]) != (case_id, case_version):
        raise ValueError("шапка не соответствует идентификатору и версии из manifest")
    roles = header["Допустимые базовые роли"]
    if not isinstance(roles, list) or not roles or roles != entry["allowed_base_roles"]:
        raise ValueError("допустимые роли не соответствуют manifest")
    _validate_links(passport)
    return {
        "ref": {"id": case_id, "version": case_version, "checksum": checksum, "source_entry": source_entry},
        "passport": passport,
    }


def _validate_case_type_binding(binding: dict, catalog: CaseTypeCatalog, passport: dict, case_id: str) -> None:
    types = binding["types"]
    if not isinstance(types, list) or not all(isinstance(item, dict) for item in types):
        raise ValueError("неверный список функций CaseType")
    ids = [item["id"] for item in types]
    catalog.validate(ids, case_id=case_id, pointer="/case_type_binding/types")
    if len(ids) != len(set(ids)):
        raise ValueError("повтор CaseType в привязке")
    if len(ids) > 1 and not _has_text(binding.get("relationship")):
        raise ValueError("отсутствует связь между функциями CaseType")
    for item in types:
        for field in ("function", "participant_action", "preservation_check"):
            if not _has_text(item.get(field)):
                raise ValueError(f"{item['id']}: отсутствует {field}")
        refs = item["passport_refs"]
        if not isinstance(refs, list) or not refs:
            raise ValueError(f"{item['id']}: отсутствует основание в паспорте")
        for pointer in refs:
            try:
                _resolve_passport_pointer(passport, pointer)
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                raise ValueError(f"{item['id']}: неверная ссылка на паспорт {pointer!r}") from exc


def _has_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _resolve_passport_pointer(passport: dict, pointer: str) -> None:
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        raise ValueError("expected a JSON Pointer")
    value = passport
    for token in pointer[1:].split("/"):
        key = token.replace("~1", "/").replace("~0", "~")
        if isinstance(value, list):
            if not re.fullmatch(r"0|[1-9][0-9]*", key):
                raise ValueError("invalid array index")
            value = value[int(key)]
        else:
            value = value[key]


def _validate_links(passport: dict) -> None:
    scenario = passport["Сценарий"]
    start = scenario["Старт"]
    materials = scenario["Материалы"]
    events = scenario["События"]
    material_ids = {material["ID"] for material in materials}
    event_ids = {event["ID"] for event in events}
    if len(material_ids) != len(materials) or len(event_ids) != len(events):
        raise ValueError("повтор ID материала или события")
    order = start["Последовательность предъявления"]
    if not isinstance(order, list) or not order or len(order) != len(set(order)) or set(order) - material_ids:
        raise ValueError("неверная последовательность стартовых материалов")
    first_line = start.get("Первая реплика")
    if isinstance(first_line, dict) and first_line["Материал"] not in order:
        raise ValueError("первая реплика ссылается на материал вне стартового предъявления")
    for event in events:
        delivery = event.get("Передаваемые материалы", [])
        if not isinstance(delivery, list) or set(delivery) - material_ids:
            raise ValueError(f"{event['ID']}: неизвестный ID передаваемого материала")
    ending_count = sum(event["Тип реакции"] == "Окончание M5" for event in events)
    if ending_count != 1:
        raise ValueError("сценарий должен содержать одно событие окончания M5")

    goals = passport["Цели"]
    targets = goals["Наблюдаемость"]
    indicator_ids = {goal["IndicatorID"] for goal in targets}
    if not indicator_ids or len(indicator_ids) != len(targets):
        raise ValueError("пустой список или повтор целевого IndicatorID")
    known_locations = {"Старт", "Завершение"}
    known_locations.update(f"Материалы/{material_id}" for material_id in material_ids)
    known_locations.update(f"События/{event_id}" for event_id in event_ids)
    for goal in targets:
        indicator_id = goal["IndicatorID"]
        if not re.fullmatch(r"K[1-4]\.I\d{2}", indicator_id) or indicator_id[:2] not in goals["Версии M2"]:
            raise ValueError(f"{indicator_id}: неверный ID или отсутствует версия M2")
        locations = goal["Место"]
        if not isinstance(locations, list) or not locations or set(locations) - known_locations:
            raise ValueError(f"{indicator_id}: неизвестное место наблюдения")
