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


def test_spec03_verified_switch_keeps_c3_transfer_after_m04(spec03):
    text = f"{C1_TEXT} {C3_TEXT}"
    plan, adapter = _plan(spec03, text, update_delivered=True,
                          SCENARIO_AUDIENCE=_match(fragments=[{"text": C1_TEXT, "recipient_ids": ["C1"]},
                                                             {"text": C3_TEXT, "recipient_ids": ["C3"]}]),
                          E02_TRANSFER=_match(recipient_ids=["C3"], text=PUBLIC_FACT),
                          E03_REPLY=_match(speaker_ids=["C1", "C3"]))
    assert _scopes(plan, text) == [(C1_TEXT, ["C1"]), (C3_TEXT, ["C3"])]
    assert adapter.messages == {"C1": C1_TEXT, "C3": C3_TEXT}
    rule, transfer = plan.transfers[0]
    assert (rule, transfer.recipient_ids, transfer.text) == ("E02_TRANSFER", ("C3",), PUBLIC_FACT)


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


@pytest.mark.parametrize("closing_quote", ["\n»", ""], ids=["closed", "in-progress"])
def test_stud04_quoted_vocative_does_not_change_the_private_channel(stud04, closing_quote):
    payload, state, _ = stud04
    text = f"{NIKA_TEXT} Образец: «\n{OLEG_TEXT}{closing_quote}"
    plan, adapter = _student_plan(payload, state, "quoted", text, [(NIKA_TEXT, ["NIKA"]), (OLEG_TEXT, ["OLEG"])])
    assert _scopes(plan, text) == [(text, ["NIKA"])]
    assert adapter.character_texts == {"NIKA": text}


def test_stud04_verified_heading_uses_original_coordinates_with_indentation(stud04):
    payload, state, _ = stud04
    oleg = "\n\u202f\tОлег, отложи проверку до завтра."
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
