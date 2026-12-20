from collections import Counter
import json
from shutil import copytree

import pytest

from Api import m5_one_reply_catalog as bank
from Api import m5_specialist_passport_catalog as old
from Api.m5_case_runtime import checksum
from scripts.student_pilot_test_bundle import load_test_release

DIRECTORY = bank.ROOT / bank.CATALOG_PATH
ORIGINAL = bank.ROOT / old.CATALOG_PATH


@pytest.fixture
def package(tmp_path):
    return copytree(DIRECTORY, tmp_path / "bank")


def _edit(path, mutate):
    data = json.loads(path.read_bytes())
    mutate(data)
    path.write_bytes((json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())


def test_independent_bindings_and_all_m2_targets():
    prior = old.load_catalog(ORIGINAL)
    current = bank.load_catalog(DIRECTORY)
    assert prior["ref"]["checksum"] == "201b0750299864c2d7ec26298a3e238941d9dd26f22488b7f3c0fc18a58d3ae6"
    assert current["ref"]["checksum"] == bank.MANIFEST_SHA256
    assert checksum(load_test_release().bank_manifest) == "f8298522bc181ca7d1a5d99edc0277007c6e52c558c55d3a680dd229c3d2aa31"
    assert len(prior["cases"]) == 9
    assert ("CASE.SPEC.08", "v0.8") in prior["cases"]
    assert current["manifest"]["source_status"] == "WORKING" and current["manifest"]["CURRENT"] is False
    assert current["manifest"]["program_timing"] == prior["manifest"]["program_timing"]
    assert len(current["cases"]) == 8
    content = {"cases": list(current["cases"].values())}
    assert checksum({"manifest": current["manifest"], "package": content}) == (
        "963a5e3a2e96dee8283dc35331b5c8b5876622a6bf5fe8a0c0123a3d05bc3d82")
    with pytest.raises(ValueError):
        old.load_catalog(DIRECTORY)
    with pytest.raises(ValueError):
        bank.load_catalog(ORIGINAL)
    with pytest.raises(ValueError):
        bank.load_passport(DIRECTORY, "CASE.SPEC.01", "v0.11")
    indicators, changes, categories = [], Counter(), Counter()
    minutes = []
    m2 = bank.verified_m2()
    for (cid, version), item in current["cases"].items():
        previous, = [v for k, v in prior["cases"].items() if k[0] == cid]
        by_id = {t["IndicatorID"]: t for t in previous["passport"]["Цели"]["Наблюдаемость"]}
        case = item["passport"]
        minutes.append(case["Шапка"]["Примерное время прохождения, мин"])
        categories.update(p["Источник"] for p in case["Сценарий"]["Параметры персонализации"])
        for target in case["Цели"]["Наблюдаемость"]:
            iid = target["IndicatorID"]
            assert target != by_id[iid]
            changes.update(k for k in target if target[k] != by_id[iid][k])
            indicators.append(iid)
            assert m2[iid]["m2_version"] == {"K1": "v1.1", "K2": "v1.0", "K3": "v1.1", "K4": "v1.0"}[iid[:2]]
    assert minutes == [8, 18, 22, 18, 14, 18, 12, 10]
    assert categories == {bank.M4: 8, bank.MIXED: 39, bank.TRAINING: 28}
    assert (len(indicators), len(set(indicators))) == (40, 29)
    assert len({m2[i]["component_id"] for i in indicators}) == 22
    assert len({m2[i]["skill_id"] for i in indicators}) == 14
    assert changes == {"Место": 35, "Условие": 37, "Самостоятельное действие": 13}


@pytest.mark.parametrize("path,value", [
    ("id", "other"), ("version", "1.0.0"), ("schema_version", 1), ("schema_version", 2.0),
    ("passport_schema_version", "1.5"), ("catalog/id", "other"), ("catalog/version", "1.4.7"),
    ("program/code", "other"), ("program/version", "2.3"), ("program/name", "other"),
    ("execution/contract", "dialogue"), ("source_status", "FROZEN"), ("status", "published"), ("CURRENT", True),
    ("cases/2/reply/label/slot", "роль_c3"), ("cases/2/name", "../other.json"),
    ("cases/1/case_id", "CASE.SPEC.01"), ("cases/1/position", 1), ("cases/7/case_id", "CASE.SPEC.08"),
    ("cases/3/source_entry", "wrong"), ("cases/0/sha256", "0" * 64),
])
def test_manifest_binding_is_exact(package, path, value):
    def change(manifest):
        *parts, field = path.split("/")
        current = manifest
        for key in parts:
            current = current[int(key)] if isinstance(current, list) else current[key]
        current[field] = value

    _edit(package / "manifest.json", change)
    with pytest.raises(ValueError, match=path):
        bank.load_catalog(package)


@pytest.mark.parametrize("mutation", [
    lambda items: items.reverse(),
    lambda items: items.append({**items[-1], "case_id": "CASE.SPEC.08"}),
    lambda items: items.pop(1),
])
def test_route_cannot_be_substituted(package, mutation):
    _edit(package / "manifest.json", lambda m: mutation(m["cases"]))
    with pytest.raises(ValueError, match="cases"):
        bank.load_catalog(package)


@pytest.mark.parametrize("mutate,path", [
    (lambda p: p["Шапка"].update(Версия="v0.11"), "Версия"),
    (lambda p: p["Шапка"].update({"Допустимые базовые роли": ["other"]}), "базовые роли"),
    (lambda p: p["Цели"]["Версии M2"].update(K1="v1.0"), "Версии M2/K1"),
    (lambda p: p["Цели"]["Наблюдаемость"][0].update(IndicatorID="K1.I99"), "IndicatorID"),
    (lambda p: p["Цели"]["Наблюдаемость"][0]["Место"].append("Завершение"), "Место"),
    (lambda p: p["Цели"]["Наблюдаемость"][0].update(Условие="несогласованное условие"), "sha256"),
    (lambda p: p["Цели"]["Наблюдаемость"].pop(), "sha256"),
    (lambda p: p["Сценарий"]["Старт"]["Последовательность предъявления"].pop(2), "Последовательность"),
    (lambda p: p["Сценарий"]["Старт"]["Первая реплика"].update(Получатель="other"), "Получатель"),
    (lambda p: p["Сценарий"]["События"][0].update(Кому="other"), "События"),
    (lambda p: p["Сценарий"]["События"][0].update(Кто="other"), "События/0/Кто"),
    (lambda p: p["Сценарий"]["События"].append({"ID": "DIALOGUE"}), "События"),
    (lambda p: p["Сценарий"]["Завершение"].update({"Иное условие окончания основного сценария": ""}), "Завершение"),
    (lambda p: p["Сценарий"].pop("Параметры персонализации"), "Параметры"),
    (lambda p: p["Сценарий"]["Материалы"][0].update(Содержание="[[слово]]"), "Содержание"),
])
def test_altered_passports_fail_before_import(package, mutate, path):
    first = bank.trusted_manifest()["cases"][0]
    _edit(package / first["name"], mutate)
    with pytest.raises(ValueError, match=path) as exc:
        bank.load_catalog(package)
    assert first["case_id"] in str(exc.value) and first["case_version"] in str(exc.value)


def test_sealed_files_duplicate_fields_and_extra_file(package):
    file = package / "passports/hidden.json"
    file.write_bytes(b"{}")
    with pytest.raises(ValueError, match="passports"):
        bank.load_catalog(package)
    file.unlink()
    path = package / "manifest.json"
    path.write_bytes(path.read_bytes().replace(b"{", b'{"id":"other",', 1))
    with pytest.raises(ValueError, match="DUPLICATE"):
        bank.load_catalog(package)


def test_background_draft_preserves_passports_and_separates_versioned_policy():
    from Api.assessment import m6_policy

    old = bank.load_catalog(bank.ROOT / bank.CATALOG_PATH)
    version = bank.BACKGROUND_PACKAGE_VERSION
    draft = bank.load_catalog(bank.ROOT / bank.package_path(version), package_version=version)
    assert old["cases"] == draft["cases"]
    assert old["manifest"]["cases"] == draft["manifest"]["cases"]
    assert old["manifest"]["program_timing"] == draft["manifest"]["program_timing"]
    assert old["manifest"]["program"]["version"] != draft["manifest"]["program"]["version"]
    assert draft["manifest"]["execution"] == {**old["manifest"]["execution"], "m6_start": m6_policy.AFTER_AS}
    assert old["ref"]["checksum"] != draft["ref"]["checksum"]
