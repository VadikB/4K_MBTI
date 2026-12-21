"""Закреплённая файловая поставка Specialist 2.4. Только чтение, без публикации."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re

from Api.assessment.validation import decode_json, nonempty
from Api.assessment_methodology_publication import PACKAGE_DIR, load_verified_m2_package
from Api.m5_passport import load_m2
from Api.m5_specialist_passport_catalog import M5SpecialistPassportCatalogError, _validate_links


ROOT = Path(__file__).resolve().parents[1]
CATALOG_ID = "specialist-pilot"
CATALOG_VERSION = "1.5.0"
PROGRAM_CODE = "specialist_pilot"
PROGRAM_VERSION = "2.4"
PACKAGE_ID = "m5-specialist-passports"
PACKAGE_VERSION = "1.1.0"
PASSPORT_SCHEMA_VERSION = "1.6"
CATALOG_PATH = "assessment_definitions/cases/competencies_4k/specialist-passports/" + PACKAGE_VERSION
MANIFEST_SHA256 = "09680dc95d121b1cff67d9f7bc8433575508a11ee87badf8cee2bb7808253e41"
BACKGROUND_PROGRAM_VERSION = "2.4-s24-03-draft"
BACKGROUND_PACKAGE_VERSION = "1.2.0"
BACKGROUND_CATALOG_VERSION = "1.6.0"
BACKGROUND_MANIFEST_SHA256 = "1b70d808a82b1be24a39c1a0e0a3a524e65e38b7cf63305b5dab567988f48bd7"
OPPORTUNITY_PROGRAM_VERSION = "2.4-s24-03a-draft"
OPPORTUNITY_PACKAGE_VERSION = "1.3.0"
OPPORTUNITY_CATALOG_VERSION = "1.7.0"
OPPORTUNITY_MANIFEST_SHA256 = "bf6962dd8bed69b2ad6c5a87420735bf65816bd380fb150abb4694d2ff4b8166"
COMPLETENESS_PROGRAM_VERSION = "2.4-s24-03b-draft"
COMPLETENESS_PACKAGE_VERSION = "1.4.0"
COMPLETENESS_CATALOG_VERSION = "1.8.0"
COMPLETENESS_MANIFEST_SHA256 = "424a50f447a03a3672da5166fe0d9259c69de228e844628613e92a7f17bad64f"
RELEASE_PROGRAM_VERSION = "2.4.1"
RELEASE_PACKAGE_VERSION = "1.5.0"
RELEASE_CATALOG_VERSION = "1.9.0"
RELEASE_MANIFEST_SHA256 = "5c395a955381f54d4babb6045ed9daf09da1089796ca715e0e5224328927c7c5"
PROGRAM_PACKAGES = {
    PROGRAM_VERSION: PACKAGE_VERSION,
    BACKGROUND_PROGRAM_VERSION: BACKGROUND_PACKAGE_VERSION,
    OPPORTUNITY_PROGRAM_VERSION: OPPORTUNITY_PACKAGE_VERSION,
    COMPLETENESS_PROGRAM_VERSION: COMPLETENESS_PACKAGE_VERSION,
    RELEASE_PROGRAM_VERSION: RELEASE_PACKAGE_VERSION,
}
PACKAGE_VERSIONS = tuple(PROGRAM_PACKAGES.values())
CATALOG_VERSIONS = {
    PACKAGE_VERSION: CATALOG_VERSION,
    BACKGROUND_PACKAGE_VERSION: BACKGROUND_CATALOG_VERSION,
    OPPORTUNITY_PACKAGE_VERSION: OPPORTUNITY_CATALOG_VERSION,
    COMPLETENESS_PACKAGE_VERSION: COMPLETENESS_CATALOG_VERSION,
    RELEASE_PACKAGE_VERSION: RELEASE_CATALOG_VERSION,
}
SOURCES = ROOT / "docs/methodology/source-sets/2026-10-01/manifest.json"

SLOT_ID = r"[а-яёa-z][а-яёa-z0-9_]*"
SLOT = re.compile(r"\[(" + SLOT_ID + r")\]")
M4 = "М4"
MIXED = "М4 или учебный контекст"
TRAINING = "Учебный контекст"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _describe(value):
    """Методические поля могут содержать произвольный текст. Не печатаем содержимое."""
    if isinstance(value, (int, bool)) or value is None:
        return str(value)
    if isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value):
        return value
    return type(value).__name__ + "#" + digest(repr(value).encode("utf-8", "backslashreplace"))[:12]


def _check(condition, path, expected, actual):
    if not condition:
        raise ValueError(f"{path}: ожидалось {expected}, получено {_describe(actual)}")


def _match(expected, actual, path):
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in expected:
            _match(expected[key], actual.get(key), f"{path}/{key}")
        _check(expected.keys() == actual.keys(), path, "точные поля", list(actual))
    elif isinstance(expected, list) and isinstance(actual, list):
        _check(len(actual) == len(expected), path, len(expected), len(actual))
        for index, (left, right) in enumerate(zip(expected, actual)):
            _match(left, right, f"{path}/{index}")
    else:
        _check(type(actual) is type(expected) and actual == expected, path, _describe(expected), actual)


def validate_templates(scenario):
    params = scenario.get("Параметры персонализации")
    field = "Сценарий/Параметры персонализации"
    _check(isinstance(params, list), field, "массив", params)
    definitions = {}
    for index, item in enumerate(params):
        path = f"{field}/{index}"
        _check(isinstance(item, dict) and set(item) == {"ID", "Назначение", "Источник", "Ограничение"}
               and all(map(nonempty, item.values())), path, "4 непустых строки", item)
        key = item["ID"]
        _check(re.fullmatch(SLOT_ID, key) and key not in definitions, path + "/ID", "уникальный ID", key)
        _check(item["Источник"] in (M4, MIXED, TRAINING), path + "/Источник", "источник 1.6", item["Источник"])
        definitions[key] = item
    used = set()
    for i, material in enumerate(scenario["Материалы"]):
        text = material.get("Содержание")
        _check(nonempty(text) and not re.search(r"[\[\]]", SLOT.sub("", text)),
               f"Сценарий/Материалы/{i}/Содержание", "текст с целыми вставками", text)
        used.update(SLOT.findall(text))
    _check(used == definitions.keys(), field, "точное совпадение ID", sorted(used ^ definitions.keys()))
    return definitions


def _validate_profile(passport, entry, m2):
    header = passport["Шапка"]
    for field, expected in (("CaseID", entry["case_id"]), ("Версия", entry["case_version"]),
                            ("Допустимые базовые роли", entry["allowed_base_roles"]), ("Формат", "Письменный")):
        _match(expected, header.get(field), "Шапка/" + field)
    scenario = passport["Сценарий"]
    start = scenario["Старт"]
    order = start["Последовательность предъявления"]
    materials = [material["ID"] for material in scenario["Материалы"]]
    _check(isinstance(order, list) and order and order[0] == "P00"
           and len(order) == len(set(order)) == len(materials) and set(order) == set(materials),
           "Старт/Последовательность предъявления", "все материалы ровно один раз, P00 первым", order)
    reply = entry["reply"]
    _match(reply["material_id"], order[-1], "Старт/последний материал")
    _match({"Материал": order[-1], "Автор": reply["author"], "Получатель": "Оцениваемый"},
           start["Первая реплика"], "Старт/Первая реплика")
    fields = validate_templates(scenario)
    label = reply["label"]
    _check(label == {"text": reply["author"]} or (set(label) == {"slot"} and label["slot"] in fields),
           "reply/label", "подпись автора", label)
    events = scenario["События"]
    expected = {"ID": "E_END", "Тип реакции": "Окончание M5", "Условие": "Завершение", "Кто": "Ведущий"}
    _check(len(events) == 1 and set(events[0]) == {*expected, "Что происходит"},
           "Сценарий/События", "одно окончание без передачи", events)
    _match(expected, {key: events[0][key] for key in expected}, "Сценарий/События/0")
    _check("Иное условие окончания основного сценария" not in scenario["Завершение"],
           "Сценарий/Завершение", "единственное условие", scenario["Завершение"])
    goals = passport["Цели"]
    for index, goal in enumerate(goals["Наблюдаемость"]):
        path = f"Цели/Наблюдаемость/{index}"
        indicator = goal["IndicatorID"]
        _check(indicator in m2, path + "/IndicatorID", "из установленной М2", indicator)
        _match(m2[indicator]["m2_version"], goals["Версии M2"].get(indicator[:2]),
               f"Цели/Версии M2/{indicator[:2]}")
        locations = goal["Место"]
        _check("Завершение" in locations and len(set(locations)) == len(locations),
               path + "/Место", "уникальные места с завершением", locations)
        for key in ("Условие", "Самостоятельное действие"):
            _check(nonempty(goal[key]), path + "/" + key, "непустая строка", goal[key])
    _validate_links(passport)


def verified_m2():
    package = load_verified_m2_package()
    index, ref = load_m2(PACKAGE_DIR / "methodology.json", SOURCES)
    _match(package["manifest"]["artifact"]["sha256"], ref["checksum"], "M2/checksum")
    return index


def package_path(package_version):
    if package_version not in PACKAGE_VERSIONS:
        raise ValueError("SPECIALIST_PACKAGE_VERSION_UNSUPPORTED")
    return Path(CATALOG_PATH).with_name(package_version)


def _manifest_checksum(package_version):
    return {
        PACKAGE_VERSION: MANIFEST_SHA256,
        BACKGROUND_PACKAGE_VERSION: BACKGROUND_MANIFEST_SHA256,
        OPPORTUNITY_PACKAGE_VERSION: OPPORTUNITY_MANIFEST_SHA256,
        COMPLETENESS_PACKAGE_VERSION: COMPLETENESS_MANIFEST_SHA256,
        RELEASE_PACKAGE_VERSION: RELEASE_MANIFEST_SHA256,
    }[package_version]


def trusted_manifest(package_version=PACKAGE_VERSION):
    raw = (ROOT / package_path(package_version) / "manifest.json").read_bytes()
    _match(_manifest_checksum(package_version), digest(raw), "manifest.json/sha256")
    return decode_json(raw)


def load_catalog(directory: Path, *, package_version=PACKAGE_VERSION) -> dict:
    label = CATALOG_ID
    path = "manifest.json"
    try:
        # Доверенный manifest фиксирует и порядок, и соответствие автора публичной подписи.
        expected = trusted_manifest(package_version)
        label = f"{CATALOG_ID}@{expected['catalog']['version']}"
        raw = (directory / path).read_bytes()
        manifest = decode_json(raw)
        _match({k: v for k, v in expected.items() if k != "cases"},
               {k: v for k, v in manifest.items() if k != "cases"}, path)
        entries = manifest["cases"]
        _check(isinstance(entries, list) and len(entries) == len(expected["cases"]),
               "manifest.json/cases", len(expected["cases"]), entries)
        for i, (record, current) in enumerate(zip(expected["cases"], entries)):
            label = f"{record['case_id']}@{record['case_version']}"
            _match(record, current, f"manifest.json/cases/{i}")
        label = f"{CATALOG_ID}@{expected['catalog']['version']}"
        _match(_manifest_checksum(package_version), digest(raw), "manifest.json/sha256")
        # A successor may pin the same files without creating another copy of the passports.
        passport_directory = directory
        if "passport_source" in manifest:
            ref = manifest["passport_source"]
            original = trusted_manifest(ref["version"])
            _match(_manifest_checksum(ref["version"]), ref["sha256"], "passport_source/sha256")
            for key in ("cases", "passport_schema_version", "program_timing", "execution"):
                _match(original[key], manifest[key], "passport_source/" + key)
            passport_directory = ROOT / package_path(ref["version"])
            _check(passport_directory.resolve() == passport_directory,
                   "passport_source", "обычный каталог", "ссылка")
        path = "passports"
        folder = passport_directory / path
        _check(not folder.is_symlink() and folder.resolve() == passport_directory.resolve() / path,
               path, "вложенная папка", "ссылка")
        _match(sorted(item["name"] for item in entries),
               sorted(file.relative_to(passport_directory).as_posix() for file in folder.iterdir()), path)
        m2 = verified_m2()
        cases = {}
        for entry in entries:
            cid, ver = entry["case_id"], entry["case_version"]
            label = f"{cid}@{ver}"
            path = entry["name"]
            file = passport_directory / path
            _check(file.is_file() and not file.is_symlink() and file.resolve().parent == folder.resolve(),
                   path, "обычный файл внутри каталога", "недоступен")
            data = file.read_bytes()
            passport = decode_json(data)
            _validate_profile(passport, entry, m2)
            _match(entry["sha256"], digest(data), path + "/sha256")
            ref = {"id": cid, "version": ver, "checksum": entry["sha256"], "source_entry": entry["source_entry"]}
            cases[cid, ver] = {"ref": ref, "passport": passport}
    except (OSError, KeyError, TypeError, IndexError, AttributeError, ValueError) as exc:
        details = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        raise M5SpecialistPassportCatalogError(f"{label} / {path}: {details}") from exc
    return {"ref": {**manifest["catalog"], "checksum": digest(raw)}, "manifest": manifest, "cases": cases}


def load_passport(directory: Path, case_id: str, case_version: str) -> dict:
    try:
        return load_catalog(directory)["cases"][case_id, case_version]
    except KeyError as exc:
        raise M5SpecialistPassportCatalogError(f"Отсутствует версия {case_id}@{case_version}") from exc
