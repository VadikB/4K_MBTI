"""Проверка внешней поставки против установленных артефактов. Без БД, сети и провайдера."""
from __future__ import annotations

import argparse
from html.parser import HTMLParser
import json
from pathlib import Path
from zipfile import ZipFile

from Api import m5_one_reply_catalog as package
from Api.assessment.one_reply_templates import render
from Api.assessment.validation import decode_json, require
from Api.m5_case_runtime import checksum
from Api.xlsx_values import read_xlsx


class Examples(HTMLParser):
    """Независимый эталон. Порядок и текст всех карточек внутри учебных комплектов."""
    def __init__(self, html):
        super().__init__()
        self.bundles = []
        self.current = None
        self.reading = False
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        kind = dict(attrs).get("class")
        if tag == "details" and kind == "bundle":
            self.current = []
            self.bundles.append(self.current)
        elif self.current is not None and (tag in {"summary", "code"} or kind == "copy"):
            self.current.append("")
            self.reading = True

    def handle_data(self, data):
        if self.reading:
            self.current[-1] += data

    def handle_endtag(self, tag):
        if tag in {"summary", "code", "div"}:
            self.reading = False
        if tag == "details":
            self.current = None


def _matrices(qa_index):
    entries = decode_json(package.SOURCES.read_bytes())["entries"]
    matrices = {}
    for key, meta in qa_index["matrices"].items():
        entry, = [item for item in entries if item["id"] == f"M2.{key}.matrix"]
        raw = (package.ROOT / entry["path"]).read_bytes()
        require(meta["sha256"] == entry["sha256"] == package.digest(raw)
                and meta["version"] == "v" + entry["version"], "M2_SOURCE_MISMATCH:" + key)
        rows = read_xlsx(raw)[meta["sheet"]]
        matrices[key] = {r["cells"]["E"]: r for r in rows if "E" in r["cells"]}
    return matrices


def _coverage(rows):
    return {"pairs": len(rows), "unique_indicators": len({r["IndicatorID"] for r in rows}),
            "components": len({r["ComponentID"] for r in rows}), "skills": len({r["SkillID"] for r in rows})}


def _verify_targets(source, cases, index):
    m2 = package.verified_m2()
    matrices = _matrices(index)
    rows, reverse = [], {}
    for (cid, ver), case in cases.items():
        goals = case["passport"]["Цели"]
        for goal in goals["Наблюдаемость"]:
            iid = goal["IndicatorID"]
            key = iid[:2]
            descriptor = m2[iid]
            row = matrices[key][iid]
            fields = {"IndicatorID": iid, "SkillID": descriptor["skill_id"], "ComponentID": descriptor["component_id"]}
            require((fields["SkillID"], fields["ComponentID"]) == (row["cells"]["A"], row["cells"]["C"]),
                    f"M2_HIERARCHY:{iid}")
            reverse.setdefault(iid, {**fields, "CaseIDs": []})["CaseIDs"].append(cid)
            rows.append({**fields, "CaseID": cid, "CaseVersion": ver, "matrix": key,
                         "m2_version": goals["Версии M2"][key], "row": row["row"]})
    require(rows == index["targets"], "M2_INDEX_MISMATCH")
    require(len(reverse) == len(source["by_indicator"])
            and reverse == {r["IndicatorID"]: r for r in source["by_indicator"]}, "INDICATOR_GROUPS")
    require({k: _coverage([r for r in rows if r["matrix"] == k]) for k in matrices} == source["by_competency"]
            and _coverage(rows) == source["coverage"], "COMPETENCY_GROUPS")
    return _coverage(rows)


def _verify_examples(source, cases, html):
    templates_by_case = {k: v["passport"]["Сценарий"] for k, v in cases.items()}
    demos = decode_json((source / "qa/examples.json").read_bytes())
    # Учебные примеры могут идти в другом порядке, чем в исходном HTML.
    reference = Examples(html).bundles
    rendered = 0
    for demo in demos:
        key = demo["case_id"], demo["version"]
        items = render(templates_by_case[key], demo["values"])
        expected = [demo["example"]]
        for mid, text in items.items():
            expected.extend([mid, text])
        require(expected in reference and {mid: package.digest(text.encode()) for mid, text in items.items()}
                == demo["material_sha256"], f"ONE_REPLY_EXAMPLE_MISMATCH:{key}")
        reference.remove(expected)
        rendered += len(items)
    require(not reference and (len(demos), rendered) == (22, 120), "ONE_REPLY_EXAMPLES_INCOMPLETE")
    return {"examples": len(demos), "rendered": rendered}


def build(source: Path, output: Path | None = None):
    """Вход — каталог поставки. К чтению допускается только известный архив с проверенным SHA."""
    candidate = source / "candidate"
    raw = (candidate / "manifest.json").read_bytes()
    require(package.digest(raw) == package.MANIFEST_SHA256, "ONE_REPLY_CANDIDATE_MISMATCH")
    plan = decode_json(raw)
    ref = plan["source"]
    archive = source / "inputs" / ref["attachment"]
    require(package.digest(archive.read_bytes()) == ref["attachment_sha256"], "ONE_REPLY_ARCHIVE_MISMATCH")
    files = {"manifest.json": raw}
    with ZipFile(archive) as z:
        require(len(z.namelist()) == len(set(z.namelist())), "ONE_REPLY_DUPLICATE_ENTRY")
        source_files = {}
        for role in ("manifest", "dictionary"):
            document = z.read(ref[role + "_entry"])
            require(package.digest(document) == ref[role + "_sha256"], "ONE_REPLY_SOURCE_MISMATCH:" + role)
            source_files[role] = decode_json(document)
        original = source_files["manifest"]
        require(original["case_passport"] == source_files["dictionary"]["Версия"] == "v" + plan["passport_schema_version"]
                and original["status"] == plan["source_status"] and original["CURRENT"] is plan["CURRENT"],
                "ONE_REPLY_SOURCE_IDENTITY")
        require({name for name in z.namelist() if name.startswith("cases/")} ==
                {row["path"] for row in original["cases"]}, "ONE_REPLY_FILE_SET")
        minutes = 0
        for position, (row, item) in enumerate(zip(original["cases"], plan["cases"], strict=True), 1):
            require(position == row["position"] == item["position"]
                    and (row["CaseID"], row["CaseVersion"], row["path"])
                    == (item["case_id"], item["case_version"], item["source_entry"]), "ONE_REPLY_CASE_MAPPING")
            data = z.read(row["path"])
            require(package.digest(data) == item["sha256"] and (candidate / item["name"]).read_bytes() == data,
                    "ONE_REPLY_SOURCE_BYTES:" + row["CaseID"])
            passport = decode_json(data)
            require(passport["Шапка"]["Примерное время прохождения, мин"] == row["planned_minutes"]
                    and [g["IndicatorID"] for g in passport["Цели"]["Наблюдаемость"]] == row["IndicatorIDs"],
                    "ONE_REPLY_TARGET_OR_TIMING:" + row["CaseID"])
            files[item["name"]] = data
            minutes += row["planned_minutes"]
        require(original["planned_minutes"] == minutes and original["case_count"] == len(plan["cases"]),
                "ONE_REPLY_SOURCE_TOTALS")
        html = z.read("SPEC_8_OneReply_WORKING.html").decode()
    if output is not None:
        output.mkdir(parents=True, exist_ok=False)
        (output / "passports").mkdir()
        for name, data in files.items():
            (output / name).write_bytes(data)
    installed = package.load_catalog(output or package.ROOT / package.CATALOG_PATH)
    cases = installed["cases"]
    coverage = _verify_targets(original, cases, decode_json((source / "qa/m2-index.json").read_bytes()))
    examples = _verify_examples(source, cases, html)
    material_count = fixed_count = 0
    rows = []
    for case in cases.values():
        passport = case["passport"]
        materials = passport["Сценарий"]["Материалы"]
        material_count += len(materials)
        fixed_count += sum(not package.SLOT.search(m["Содержание"]) for m in materials)
        rows.append({**case["ref"], "targets": len(passport["Цели"]["Наблюдаемость"]),
                     "passport_checksum": checksum(passport), "content_checksum": checksum(case)})
    return {"cases": rows, "catalog": installed["ref"], "minutes": minutes, "materials": material_count,
            "fixed": fixed_count, **coverage, **examples,
            "package_checksum": checksum({"manifest": plan, "package": {"cases": list(cases.values())}})}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Распакованный комплект OneReply")
    parser.add_argument("--output", type=Path, help="Новый каталог. По умолчанию только сверка установленного пакета")
    args = parser.parse_args()
    print(json.dumps(build(args.source, args.output), ensure_ascii=False, indent=2))
