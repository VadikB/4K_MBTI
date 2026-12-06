"""Границы частных и общих сообщений из независимой приёмки №08."""

import json

import pytest

from Api.m5_battery_scenario import plan_turn
from tests.unit.test_p4k08_spec03_context import PUBLIC_FACT, _match, _plan, spec03  # noqa: F401
from tests.unit.test_p4k08_student_context import ContextAdapter, _record_for_replanning, stud04  # noqa: F401


NIKA_TEXT = "Лично Нике. Покажи черновик пока только мне."
OLEG_TEXT = "Олег, только для тебя: окно с 19:30 до 19:40. Подтверди, что получил."
PUBLIC_TEXT = "В общий чат: согласуем порядок без публикации личного черновика."
C1_TEXT = "Лично C1. Когда проверишь расчёт?"
C3_TEXT = f"C3, сообщаю лично: {PUBLIC_FACT}"


def _scopes(plan, text):
    return [(text[part["start"]:part["end"]].strip(), part["recipient_ids"]) for part in plan.fragments]


def _student_plan(payload, state, turn_id, text, fragments):
    adapter = ContextAdapter({
        "SCENARIO_AUDIENCE": _match(fragments=[{"text": quote, "recipient_ids": roles} for quote, roles in fragments]),
        "R04": _match(speaker_ids=["NIKA"]),
        "R05": _match(speaker_ids=["OLEG"]),
    }, {})
    return plan_turn(payload, state, text=text, turn_id=turn_id, semantic=adapter, character=adapter), adapter


@pytest.mark.parametrize(("second", "readers"), [
    pytest.param(OLEG_TEXT, ["OLEG"], id="direct"),
    pytest.param("Олег, подтверди окно с 19:30 до 19:40.", ["OLEG"], id="bounded-vocative"),
    pytest.param("Олегу лично, подтверди окно с 19:30 до 19:40.", ["OLEG"], id="private-comma"),
    pytest.param("Для Олега, подтверди окно с 19:30 до 19:40.", ["OLEG"], id="for-comma"),
    pytest.param(PUBLIC_TEXT, ["KOSTYA", "NIKA", "OLEG"], id="public"),
    pytest.param(PUBLIC_TEXT.replace(":", " —", 1), ["KOSTYA", "NIKA", "OLEG"], id="public-dash"),
    pytest.param("Лично Олегу. Подтверди окно с 19:30 до 19:40.", ["OLEG"], id="explicit-private"),
])
def test_stud04_switch_preserves_contiguous_fragments_and_resumed_history(stud04, second, readers):
    payload, state, _ = stud04
    text = f"{NIKA_TEXT} {second}"
    expected = [(NIKA_TEXT, ["NIKA"]), (second, readers)]
    plan, adapter = _student_plan(payload, state, "mixed", text, expected)
    assert _scopes(plan, text) == expected
    assert adapter.character_texts["OLEG"].strip() == second
    assert [line.strip() for line in adapter.character_texts["NIKA"].splitlines()] == [NIKA_TEXT] + ([second] if "NIKA" in readers else [])

    _record_for_replanning(state, "mixed", text, plan)
    restored = json.loads(json.dumps(state, ensure_ascii=False))
    follow_up = "Олег, что ты получил?"
    _, adapter = _student_plan(payload, restored, "resumed", follow_up, [(follow_up, ["OLEG"])])
    original, = [turn for turn in adapter.histories["OLEG"] if turn["turn_id"] == "mixed"]
    assert original["content_text"].strip() == second


@pytest.mark.parametrize("second", [C3_TEXT, f"Для C3: {PUBLIC_FACT}"], ids=["direct", "private-colon"])
def test_spec03_verified_switch_keeps_c3_transfer_after_m04(spec03, second):
    text = f"{C1_TEXT} {second}"
    plan, adapter = _plan(spec03, text, update_delivered=True,
                          SCENARIO_AUDIENCE=_match(fragments=[{"text": C1_TEXT, "recipient_ids": ["C1"]},
                                                             {"text": second, "recipient_ids": ["C3"]}]),
                          E02_TRANSFER=_match(recipient_ids=["C3"], text=PUBLIC_FACT),
                          E03_REPLY=_match(speaker_ids=["C1", "C3"]))
    assert _scopes(plan, text) == [(C1_TEXT, ["C1"]), (second, ["C3"])]
    assert adapter.messages == {"C1": C1_TEXT, "C3": second}
    rule, transfer = plan.transfers[0]
    assert (rule, transfer.recipient_ids, transfer.text) == ("E02_TRANSFER", ("C3",), PUBLIC_FACT)


def test_spec03_private_mention_does_not_transfer_m04_fact_to_c3(spec03):
    text = f"{C1_TEXT} Для C3, если он согласится, подготовлю отдельный ответ. {PUBLIC_FACT}"
    plan, adapter = _plan(spec03, text, update_delivered=True,
                          SCENARIO_AUDIENCE=_match(fragments=[{"text": text, "recipient_ids": ["C1"]}]),
                          E02_TRANSFER=_match(recipient_ids=["C3"], text=PUBLIC_FACT),
                          E03_REPLY=_match(speaker_ids=["C1"]))

    assert _scopes(plan, text) == [(C1_TEXT, ["C1"])]
    assert adapter.messages == {"C1": C1_TEXT}
    assert not plan.transfers
    assert any(reply.speaker == "FACILITATOR" and reply.recipients == ("assessee",)
               and not reply.occurred_rule_ids for reply in plan.replies)


@pytest.mark.parametrize("code", ["UNKNOWN", "NO_MATCH"])
def test_spec03_abstention_does_not_extend_first_recipient_over_dash_heading(spec03, code):
    first = "C1, когда проверишь расчёт?"
    second = f"C3 — сообщаю лично: {PUBLIC_FACT}"
    text = f"{first} {second}"
    plan, adapter = _plan(spec03, text, update_delivered=True, SCENARIO_AUDIENCE=(code, None),
                          E02_TRANSFER=_match(recipient_ids=["C1"], text=PUBLIC_FACT),
                          E03_REPLY=_match(speaker_ids=["C1"]))
    assert (first, ["C1"]) in _scopes(plan, text)
    assert adapter.messages == {"C1": first}
    assert not plan.transfers


def test_stud04_combined_model_fragment_cannot_cross_explicit_private_switch(stud04):
    payload, state, _ = stud04
    text = f"{NIKA_TEXT} {OLEG_TEXT}"
    plan, adapter = _student_plan(payload, state, "mixed", text, [(text, ["NIKA"])])
    assert (NIKA_TEXT, ["NIKA"]) in _scopes(plan, text)
    assert OLEG_TEXT not in adapter.character_texts["NIKA"]
    assert "OLEG" not in adapter.character_texts


@pytest.mark.parametrize(("opening_quote", "closing_quote"), [
    pytest.param("«", "\n»", id="closed"),
    pytest.param("«", "", id="in-progress"),
    pytest.param("„", "\n“", id="low-high"),
    pytest.param("„", "\n”", id="low-right"),
])
def test_stud04_quoted_vocative_does_not_change_the_private_channel(stud04, opening_quote, closing_quote):
    payload, state, _ = stud04
    text = f"{NIKA_TEXT} Образец: {opening_quote}\n{OLEG_TEXT}{closing_quote}"
    plan, adapter = _student_plan(payload, state, "quoted", text, [(NIKA_TEXT, ["NIKA"]), (OLEG_TEXT, ["OLEG"])])
    assert _scopes(plan, text) == [(text, ["NIKA"])]
    assert adapter.character_texts == {"NIKA": text}


@pytest.mark.parametrize("first", [
    pytest.param("Лично Нике. В файле „черновик“ уточни дату.", id="sentence-boundary"),
    pytest.param("Лично Нике. Проверь файл „черновик“", id="quote-boundary"),
])
def test_stud04_closed_quote_preserves_following_private_switch(stud04, first):
    payload, state, _ = stud04
    second = "Олегу лично: подтверди окно с 19:30 до 19:40."
    text = f"{first} {second}"
    plan, adapter = _student_plan(payload, state, "mixed", text, [(first, ["NIKA"]), (second, ["OLEG"])])

    assert _scopes(plan, text) == [(first, ["NIKA"]), (second, ["OLEG"])]
    assert adapter.character_texts == {"NIKA": first, "OLEG": second}


@pytest.mark.parametrize(("heading", "separate_span"), [
    pytest.param("Олегу лично:", False, id="without-model-span"),
    pytest.param("Олегу лично,", True, id="heading-only"),
])
def test_stud04_unconfirmed_heading_after_closing_quote_is_withheld(stud04, heading, separate_span):
    payload, state, _ = stud04
    first = "Лично Нике. Проверь файл „черновик“"
    text = f"{first} {heading} подтверди окно с 19:30 до 19:40."
    proposals = [(first, ["NIKA"]), (heading, ["OLEG"])] if separate_span else [(text, ["NIKA"])]
    plan, adapter = _student_plan(payload, state, "unconfirmed", text, proposals)

    assert _scopes(plan, text) == [(first, ["NIKA"])]
    assert adapter.character_texts == {"NIKA": first}
    assert any(reply.speaker == "FACILITATOR" and reply.recipients == ("assessee",)
               and not reply.occurred_rule_ids for reply in plan.replies)


@pytest.mark.parametrize("mention", [
    pytest.param("Олегу лично, без твоего согласия, я не напишу.", id="personal-mention"),
    pytest.param("Для Олега, если он согласится, выделим десять минут.", id="for-mention"),
])
def test_stud04_private_mention_stays_unavailable_after_restoring_state(stud04, mention):
    payload, state, _ = stud04
    text = f"{NIKA_TEXT} {mention} Пока это только между нами."
    plan, adapter = _student_plan(payload, state, "private", text, [(text, ["NIKA"])])

    assert plan.fragments == [{"start": 0, "end": len(NIKA_TEXT), "recipient_ids": ["NIKA"]}]
    assert adapter.character_texts == {"NIKA": NIKA_TEXT}
    assert any(reply.speaker == "FACILITATOR" and reply.recipients == ("assessee",)
               and not reply.occurred_rule_ids for reply in plan.replies)

    _record_for_replanning(state, "private", text, plan)
    restored = json.loads(json.dumps(state, ensure_ascii=False))
    follow_up = "Олег, что ты получил?"
    _, adapter = _student_plan(payload, restored, "resumed", follow_up, [(follow_up, ["OLEG"])])
    assert all(turn["turn_id"] != "private" for turn in adapter.histories["OLEG"])


def test_stud04_confirmed_comma_heading_stops_at_end_of_verified_fragment(stud04):
    payload, state, _ = stud04
    second = "Для Олега, подтверди время встречи."
    text = f"{NIKA_TEXT} {second} Резерв обсудим только после согласования."
    plan, adapter = _student_plan(payload, state, "partial", text, [(NIKA_TEXT, ["NIKA"]), (second, ["OLEG"])])

    assert _scopes(plan, text) == [(NIKA_TEXT, ["NIKA"]), (second, ["OLEG"])]
    assert adapter.character_texts == {"NIKA": NIKA_TEXT, "OLEG": second}
    assert any(reply.speaker == "FACILITATOR" and reply.recipients == ("assessee",)
               and not reply.occurred_rule_ids for reply in plan.replies)


@pytest.mark.parametrize("heading", ["Олег", "Олегу лично"], ids=["direct", "private-comma"])
def test_stud04_verified_heading_uses_original_coordinates_with_indentation(stud04, heading):
    payload, state, _ = stud04
    oleg = f"\n\u202f\t{heading}, отложи проверку до завтра."
    kostya = "Для Кости\u00a0лично — подтвердите новый порядок."
    text = f"{NIKA_TEXT}{oleg}\n{kostya}"
    plan, adapter = _student_plan(payload, state, "indented", text, [
        (NIKA_TEXT, ["NIKA"]), (oleg, ["OLEG"]), (kostya, ["KOSTYA"]),
    ])

    assert _scopes(plan, text) == [(NIKA_TEXT, ["NIKA"]), (oleg.strip(), ["OLEG"]), (kostya, ["KOSTYA"])]
    assert plan.fragments[1] == {
        "start": len(NIKA_TEXT), "end": len(NIKA_TEXT + oleg), "recipient_ids": ["OLEG"],
    }
    assert adapter.character_texts == {"NIKA": NIKA_TEXT, "OLEG": oleg}


@pytest.mark.parametrize(("second", "readers"), [
    ("Олегу пока не передаю окно.", ["OLEG"]),
    ("Олег, подтверди окно с 19:30 до 19:40.", ["NIKA", "OLEG"]),
])
def test_stud04_uncertain_second_fragment_is_withheld(stud04, second, readers):
    payload, state, _ = stud04
    text = f"{NIKA_TEXT} {second}"
    plan, adapter = _student_plan(payload, state, "disputed", text, [(NIKA_TEXT, ["NIKA"]), (second, readers)])

    assert _scopes(plan, text) == [(NIKA_TEXT, ["NIKA"])]
    assert adapter.character_texts == {"NIKA": NIKA_TEXT}
    assert any(reply.recipients == ("assessee",) and reply.occurred_rule_ids == () for reply in plan.replies)


def test_stud04_unresolved_intervening_scope_keeps_other_verified_parts(stud04):
    payload, state, _ = stud04
    intervening = "О сроке пока не сообщаю Косте."
    text = f"{NIKA_TEXT} {intervening} {OLEG_TEXT}"
    plan, adapter = _student_plan(payload, state, "intervening", text, [
        (NIKA_TEXT, ["NIKA"]), (intervening, ["KOSTYA"]), (OLEG_TEXT, ["OLEG"]),
    ])

    assert _scopes(plan, text) == [(NIKA_TEXT, ["NIKA"]), (OLEG_TEXT, ["OLEG"])]
    assert adapter.character_texts == {"NIKA": NIKA_TEXT, "OLEG": OLEG_TEXT}
    assert any(reply.recipients == ("assessee",) and reply.occurred_rule_ids == () for reply in plan.replies)
