"""UI-03 presentation of the versioned Specialist 2.4 passports."""

from collections import Counter
from copy import deepcopy
import json

import pytest

from Api import m5_one_reply_catalog as catalog
from Api.assessment import assignment, one_reply
from Api.assessment import one_reply_presentation as presentation, one_reply_templates, passport, runtime
from Api.m5_case_runtime import checksum
from tests.one_reply_support import logistics_context, logistics_response, provider_response, user_context
from tests.unit.test_one_reply_templates import make_plan

OLD_REF = {
    "id": "specialist-one-reply-presentation",
    "version": "1.0.0",
    "checksum": "aa4985649f9f4912094c372519d1f73ef74d8622f8eb69a49ce2b2f8a095965d",
}
BODY_RANGE_REF = {
    **OLD_REF,
    "version": "1.1.0",
    "checksum": "dc2498768f41e9dd17e7f73784f662cacd9a4fb54cf13e299d17464771a74e5a",
}


@pytest.fixture(scope="module")
def bank():
    return catalog.load_catalog(catalog.ROOT / catalog.CATALOG_PATH)


@pytest.fixture
def package():
    return json.loads((presentation.DIRECTORY / presentation.REF["version"] / "presentation.json").read_bytes())


def test_package_matches_the_eight_passports_and_all_materials(package, bank):
    presentation.validate_reference(presentation.REF, bank)
    presentation.validate_package(package, bank)

    cases = package["cases"]
    assert [case["id"] for case in cases] == [
        "CASE.SPEC.01", "CASE.SPEC.02", "CASE.SPEC.03", "CASE.SPEC.04",
        "CASE.SPEC.05", "CASE.SPEC.06", "CASE.SPEC.07", "CASE.SPEC.09",
    ]
    assert [len(case["materials"]) for case in cases] == [5, 7, 5, 7, 6, 5, 5, 4]
    assert [material["id"] for material in cases[0]["materials"]] == ["P00", "M01", "M03", "M02", "M04"]
    assert [material["id"] for material in cases[3]["materials"]] == ["P00", "M01", "M02", "M03", "M04", "M06", "M05"]
    assert Counter(
        fragment["kind"] for case in cases for material in case["materials"] for fragment in material["fragments"]
    ) == {"intro": 8, "assignment": 8, "message": 24, "document": 17}


@pytest.mark.parametrize("mutate", [
    pytest.param(lambda fragments: fragments.pop(1), id="missing-fragment"),
    pytest.param(lambda fragments: fragments.insert(1, deepcopy(fragments[0])), id="duplicate-fragment"),
    pytest.param(lambda fragments: fragments[0].update(author=fragments[1]["author"]), id="author-from-next-message"),
    pytest.param(lambda fragments: fragments[0].pop("author"), id="missing-author"),
    pytest.param(lambda fragments: fragments[0].pop("body"), id="missing-body"),
    pytest.param(lambda parts: parts[0].update(body=[parts[0]["start"], parts[0]["end"]]), id="repeated-header"),
    pytest.param(lambda parts: parts[0].update(body=[parts[0]["body"][0] + 1, parts[0]["end"]]), id="lost-body"),
    pytest.param(lambda fragments: fragments[0].update(heading=fragments[0]["author"]), id="overlapping-labels"),
])
def test_package_rejects_broken_fragments(package, bank, mutate):
    third_material = package["cases"][6]["materials"][3]
    assert third_material["id"] == "M03"
    mutate(third_material["fragments"])
    with pytest.raises(ValueError):
        presentation.validate_package(package, bank)


@pytest.mark.parametrize("heading", [[15, 42], [0, 49]], ids=["partial-author", "overlapping-time"])
def test_combined_heading_must_contain_the_author_and_leave_time_separate(package, bank, heading):
    message = package["cases"][3]["materials"][3]["fragments"][0]
    message["heading"] = heading
    with pytest.raises(ValueError, match=presentation.INVALID):
        presentation.validate_package(package, bank)


@pytest.mark.parametrize("case,material,value", [
    pytest.param(4, 2, True, id="document"),
    pytest.param(2, 3, True, id="multiple-messages"),
    pytest.param(4, 1, 1, id="not-a-boolean"),
])
def test_message_title_requires_exactly_one_message_and_explicit_true(package, bank, case, material, value):
    package["cases"][case]["materials"][material]["message_title"] = value
    with pytest.raises(ValueError, match=presentation.INVALID):
        presentation.validate_package(package, bank)


def test_package_rejects_a_different_passport_and_material(package, bank):
    cases = package["cases"]
    passport_checksum = cases[6]["passport_sha256"]
    cases[6]["passport_sha256"] = cases[7]["passport_sha256"]
    with pytest.raises(ValueError):
        presentation.validate_package(package, bank)

    cases[6]["passport_sha256"] = passport_checksum
    cases[6]["materials"][3]["id"] = "M02"
    with pytest.raises(ValueError):
        presentation.validate_package(package, bank)


def test_presentation_reference_rejects_a_modified_author(package, bank, monkeypatch, tmp_path):
    message = package["cases"][6]["materials"][3]["fragments"][0]
    message["author"], message["heading"] = message["heading"], message["author"]
    changed = tmp_path / presentation.REF["version"] / "presentation.json"
    changed.parent.mkdir()
    changed.write_text(json.dumps(package, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(presentation, "DIRECTORY", tmp_path)

    with pytest.raises(ValueError, match="ONE_REPLY_PRESENTATION_CHECKSUM_MISMATCH"):
        presentation.validate_reference(presentation.REF, bank)


def _situation(source, generated):
    return {"input_json": source, "input_checksum": checksum(source),
            "generated_json": generated, "generated_checksum": checksum(generated)}


def _assert_fragment_ranges(projection, scenario, generated):
    fragments = projection["presentation"]["fragments"]
    by_material = {}
    for fragment in fragments:
        assert fragment.keys() <= {"id", "kind", "material_index", "material_id", "range",
                                   "title", "author", "time", "first_reply", "heading", "body_range", "group_title"}
        key = fragment["material_id"]
        assert generated["body"]["materials"][fragment["material_index"]]["id"] == key
        by_material.setdefault(key, []).append(fragment)
    assert list(by_material) == scenario["Старт"]["Последовательность предъявления"]
    assert len({fragment["id"] for fragment in fragments}) == len(fragments)
    assert [fragment["material_id"] for fragment in fragments if fragment.get("first_reply")] == [
        scenario["Старт"]["Первая реплика"]["Материал"]]
    for key, parts in by_material.items():
        encoded = generated["items"][key].encode("utf-16-le")
        end = 0
        for part in parts:
            start, next_end = part["range"]
            assert start == end and next_end > start
            text = encoded[2 * start:2 * next_end].decode("utf-16-le")
            if part["kind"] == "assignment":
                assert text.startswith(scenario["Старт"]["Задание"])
            for name in ("author", "time", "heading"):
                if name in part:
                    assert part[name] in text.split("\n", 1)[0]
            if part["kind"] == "message":
                body_start, body_end = part["body_range"]
                assert start < body_start < body_end == next_end
                assert encoded[2 * body_start:2 * body_end].decode("utf-16-le") == text.split("\n", 1)[1].lstrip("\n")
            else:
                assert "body_range" not in part
            end = next_end
        assert 2 * end == len(encoded)
    return by_material


@pytest.mark.parametrize("context,respond", [(user_context, provider_response), (logistics_context, logistics_response)])
def test_pinned_runtime_projection_preserves_legacy_text_and_reply(monkeypatch, context, respond):
    plain_plan = make_plan(context())
    prior_plan = {**plain_plan, presentation.FIELD: BODY_RANGE_REF}
    pinned_plan = {**plain_plan, presentation.FIELD: presentation.REF}
    assert runtime._written_projection(None, {"plan_json": pinned_plan}, {}, False) == {
        "materials": [], "reply_to": None,
    }

    for position in range(len(plain_plan["route"])):
        operation = f"test-presentation/{position}"
        old_source = passport.prepare_input(plain_plan, position, operation)
        prior_source = passport.prepare_input(prior_plan, position, operation)
        new_source = passport.prepare_input(pinned_plan, position, operation)
        assert new_source[presentation.FIELD]["ref"] == presentation.REF
        assert {key: value for key, value in new_source.items() if key != presentation.FIELD} == old_source
        request = passport.messages(new_source, "generation")
        assert request == passport.messages(old_source, "generation")
        values = respond(request)
        if position == 6 and context is logistics_context:
            values["причина_ожидания"] += " 🚀"
        if position == 7 and context is logistics_context:
            values["работа"] += " 🚀"
        generated = one_reply_templates.assemble(new_source, values)
        assert generated == one_reply_templates.assemble(old_source, values)
        monkeypatch.setattr(runtime, "visible_items", lambda *_: generated["items"])
        legacy = runtime._written_projection(None, {"plan_json": plain_plan}, _situation(old_source, generated), True)
        prior = runtime._written_projection(None, {"plan_json": prior_plan}, _situation(prior_source, generated), True)
        current = runtime._written_projection(None, {"plan_json": pinned_plan}, _situation(new_source, generated), True)
        assert set(legacy) == {"materials", "reply_to"}
        assert {key: value for key, value in current.items() if key != "presentation"} == legacy
        scenario = old_source["passport"]["Сценарий"]
        assert prior["presentation"]["version"] == "1.1.0"
        assert current["presentation"]["version"] == "1.2.0"
        fragments = _assert_fragment_ranges(current, scenario, generated)
        expected = deepcopy(prior)
        expected["presentation"]["version"] = "1.2.0"
        previous = {item["id"]: item for item in expected["presentation"]["fragments"]}
        if position == 3:
            message, = fragments["M03"]
            assert message["heading"] == "сообщение заказчику от руководства"
            assert message["time"] == "Среда, 09:00" and "author" not in message
            assert current["reply_to"] == values["заказчик"]
            assert previous["M03.1"]["author"] == "руководства"
            previous["M03.1"].pop("author")
            previous["M03.1"]["heading"] = "сообщение заказчику от руководства"
        if position == 4:
            titles = {"M01.1": "Письмо заказчика", "M05.1": "Входящее письмо коллеги"}
            for key, title in titles.items():
                previous[key]["title"] = title
            assert current["reply_to"] == values["коллега"]
            assert fragments["M01"][0]["author"] == values["заказчик"]
            assert fragments["M05"][0]["author"] == values["коллега"]
        assert current == expected
        if position == 6:
            assert [item["author"] for item in fragments["M03"]] == [
                "отправитель", "другой отправитель", "сотрудник принимающей группы"]
            assert all("time" not in item for item in fragments["M03"])
            assert [item["heading"] for item in fragments["M03"]] == ["Понедельник", "Среда", "Пятница"]
            assert [item["group_title"] for item in fragments["M03"] if "group_title" in item] == [
                "Три случая за ту же неделю"]
        if position == 7:
            document, message = fragments["M01"]
            assert document["kind"] == "document" and document["title"] == "Условия работы и срок ответа"
            assert message["kind"] == "message" and message["author"] == "Координатор подбора"
            assert message["time"] == "четверг, 13:30"
            encoded = generated["items"]["M01"].encode("utf-16-le")
            start = message["range"][0]
            assert encoded[:2 * start].decode("utf-16-le").endswith("\n\n")
            assert encoded[2 * start:].decode("utf-16-le").startswith("Координатор подбора · четверг, 13:30\n")
            assert "Задание кандидату" in generated["items"]["M02"]


@pytest.mark.parametrize("ref", [OLD_REF, BODY_RANGE_REF, presentation.REF], ids=["1.0.0", "1.1.0", "1.2.0"])
def test_presentation_is_rejected_if_unavailable_for_new_input_but_kept_in_the_saved_input(monkeypatch, tmp_path, ref):
    plain_plan = make_plan(user_context())
    pinned_plan = {**plain_plan, presentation.FIELD: ref}
    operation = "test-frozen-presentation"
    saved = json.loads(json.dumps(passport.prepare_input(pinned_plan, 7, operation)))
    values = provider_response(passport.messages(saved, "generation"))
    generated = one_reply_templates.assemble(saved, values)
    monkeypatch.setattr(runtime, "visible_items", lambda *_: generated["items"])
    monkeypatch.setattr(presentation, "DIRECTORY", tmp_path)

    assert presentation.FIELD not in passport.prepare_input(plain_plan, 7, operation)
    with pytest.raises(ValueError, match="ONE_REPLY_PRESENTATION_UNAVAILABLE"):
        passport.prepare_input(pinned_plan, 7, operation)
    result = runtime._written_projection(None, {"plan_json": pinned_plan}, _situation(saved, generated), True)
    assert result["presentation"]["version"] == ref["version"]
    assert result["presentation"]["fragments"][-1]["first_reply"] is True
    assert ("body_range" in result["presentation"]["fragments"][-1]) == (ref != OLD_REF)


def test_program_definition_selects_presentation_explicitly(bank, monkeypatch, tmp_path):
    monkeypatch.setattr(one_reply, "admission", lambda: "synthetic_only")
    declared = bank["manifest"]["program"]
    program = {"code": declared["code"], "version": declared["version"], "name": declared["name"],
               "assignment_ref": "specialist-pilot", "mode": "dialogue"}
    legacy = one_reply.execution(bank, bank["ref"]["checksum"])
    pinned = one_reply.execution(bank, bank["ref"]["checksum"], material_presentation=presentation.REF)
    previous = one_reply.execution(bank, bank["ref"]["checksum"], material_presentation=OLD_REF)
    body_ranges = one_reply.execution(bank, bank["ref"]["checksum"], material_presentation=BODY_RANGE_REF)
    for execution in (legacy, previous, body_ranges, pinned):
        program["source_refs_json"] = {"assessment_execution": execution}
        assert assignment._execution(program) == execution
        assert assignment.supports_program(program)
    assert pinned == {**legacy, presentation.FIELD: presentation.REF}

    program["source_refs_json"]["assessment_execution"] = {**legacy, presentation.FIELD: None}
    assert not assignment.supports_program(program)

    monkeypatch.setattr(presentation, "DIRECTORY", tmp_path)
    assert not assignment.supports_program({**program, "source_refs_json": {"assessment_execution": pinned}})
    assert assignment.supports_program({**program, "source_refs_json": {"assessment_execution": legacy}})
