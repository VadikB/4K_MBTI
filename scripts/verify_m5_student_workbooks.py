"""Compare the cell values of pinned passport workbooks with their JSON."""
from __future__ import annotations

from io import BytesIO
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from Api.m5_passport_v12 import SCENARIO_FIELDS


MAIN_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
DOC_REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
SHEET_NAMES = ("Паспорт", "Сценарий", "Материалы", "Индикаторы M2")


def _sheets(data: bytes) -> dict[str, list[list]]:
    # The supplied books contain static values. Read OOXML without a workbook runtime.
    with ZipFile(BytesIO(data)) as archive:
        book = ET.fromstring(archive.read("xl/workbook.xml"))
        relationships = {
            item.attrib["Id"]: item.attrib["Target"]
            for item in ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        }
        strings = [
            "".join(item.itertext())
            for item in ET.fromstring(archive.read("xl/sharedStrings.xml"))
        ]
        sheets = {}
        for sheet in book.findall(f"{MAIN_NS}sheets/{MAIN_NS}sheet"):
            relationship = relationships[sheet.attrib[DOC_REL_NS + "id"]]
            path = relationship.lstrip("/") if relationship.startswith("/") else str(PurePosixPath("xl", relationship))
            tree = ET.fromstring(archive.read(path))
            rows = []
            for row in tree.findall(f"{MAIN_NS}sheetData/{MAIN_NS}row"):
                if int(row.attrib["r"]) < 4:
                    continue
                cells = {}
                for cell in row:
                    if cell.findtext(MAIN_NS + "f") is not None:
                        raise ValueError("The passport workbooks must contain static values")
                    column = cell.attrib["r"].rstrip("0123456789")
                    value = cell.findtext(MAIN_NS + "v")
                    kind = cell.get("t")
                    if value is not None and kind == "s":
                        value = strings[int(value)]
                    elif kind == "b":
                        value = {"0": False, "1": True}[value]
                    elif value is not None and kind in (None, "n"):
                        value = int(value)
                    cells[column] = value
                if any(value is not None for value in cells.values()):
                    rows.append([cells.get(chr(index)) for index in range(ord("A"), ord(max(cells)) + 1)])
            sheets[sheet.attrib["name"]] = rows
        return sheets


def _display(value):
    # An ordered JSON list of strings is displayed as separate lines in one cell.
    return "\n".join(value) if isinstance(value, list) else value


def _table(rows: list[dict]) -> list[list]:
    headers = list(rows[0])
    return [headers, *[[_display(row[key]) for key in headers] for row in rows]]


def _details(value, path: tuple[str, ...] = ()):
    if isinstance(value, dict):
        for key, child in value.items():
            yield from _details(child, (*path, key))
    elif isinstance(value, list) and value and not all(isinstance(item, str) for item in value):
        for index, child in enumerate(value, 1):
            yield from _details(child, (*path, f"[{index}]"))
    else:
        yield " / ".join(path) or None, _display(value)


def verify_workbook(data: bytes, original: dict, invalid) -> None:
    sheets = _sheets(data)
    if tuple(sheets) != SHEET_NAMES:
        raise invalid("Excel/листы")
    passport = original["Паспорт"]
    main, scenario, materials, indicators = (sheets[name] for name in SHEET_NAMES)

    expected_main = [["№", "Поле паспорта", "Деталь", "Содержание"]]
    for key, value in passport.items():
        number, label = key.split(" ", 1)
        value = {
            "17": "17.1, 17.3, 17.4 — лист «Сценарий». 17.2 — лист «Материалы».",
            "22": "Точный перечень, версии M2 и проектные условия — лист «Индикаторы M2».",
        }.get(number, value)
        first = len(expected_main)
        expected_main.extend([None, None, key, content] for key, content in _details(value))
        expected_main[first][:2] = [int(number), label]
    if main[:len(expected_main)] != expected_main:
        raise invalid("Excel/Паспорт/поля 1–22")
    admission = next(index for index, row in enumerate(main) if row[1] == "Допуск")
    expected_admission = [
        [None, "Допуск" if index == 0 else None, key, value]
        for index, (key, value) in enumerate(original["Допуск"].items())
    ]
    if main[admission:] != expected_admission or any(
        [None, key, None, original[key]] not in main for key in ("Status", "CURRENT")
    ):
        raise invalid("Excel/Паспорт/версия и допуск")

    start, material_rows, rules, finish = (passport["17 Сценарий Dialogue"][key] for key in SCENARIO_FIELDS)
    expected_scenario = [
        ["Раздел или ID", "Элемент", "Содержание"],
        ["17.1", "Старт", None],
        *[[None, key, _display(value)] for key, value in start.items()],
        ["17.2", "Материалы", "См. лист «Материалы»."],
        ["17.3", "Правила реакции и событий", None],
    ]
    for rule in rules:
        for index, (key, value) in enumerate((item for item in rule.items() if item[0] != "ID")):
            expected_scenario.append([rule["ID"] if index == 0 else None, key, _display(value)])
    expected_scenario.extend([["17.4", "Завершение", None], *[[None, key, value] for key, value in finish.items()]])
    if scenario != expected_scenario:
        raise invalid("Excel/Сценарий/поле 17")
    if materials != _table(material_rows):
        raise invalid("Excel/Материалы/поле 17.2")
    if indicators != _table(passport["22 IndicatorIDs"]["Проектные условия"]):
        raise invalid("Excel/Индикаторы M2/поле 22")
