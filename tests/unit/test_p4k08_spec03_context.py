"""Verify recipient bounds and facts at the handoff from turn planning."""

import pytest

from Api.cycle_execution_manifest import BATTERY_V07_CASE_PACKAGE, BATTERY_V07_SCENARIO_PACKAGE, ROOT
from Api.m5_battery_contract import load_scenario
from Api.m5_battery_scenario import plan_turn
from Api.m5_passport_generation import load_bank_case
from Api.m5_rule_engine import CharacterReply, Decision, RuleOutcome
from tests.unit.test_m5_student_battery_runtime import turn as student_turn


ROLES = ["C1", "C2", "C3"]
FULL_UPDATE = "Две площадки, на каждой по одному серверу. Срок ответа сохраняется до 17:00."
PRIVATE_UPDATE = "C1, сообщаю лично, площадок теперь две."
PUBLIC_FACT = "Две площадки, на каждой по одному серверу."
PUBLIC_UPDATE = f"Всем передаю уточнение заказчика. {PUBLIC_FACT} Сможете сверить свои части?"


class ControlledAdapter:
    def __init__(self, decisions):
        self.decisions = decisions
        self.messages = {}
        self.history = {}
        self.known_materials = {}

    def decide(self, *, rule, text, turn_id, context):
        code, details = self.decisions.get(rule["rule_id"], ("NO_MATCH", None))
        outcome = RuleOutcome.TRUE if code in rule["true_codes"] else RuleOutcome.FALSE
        return Decision(outcome, code, "Управляемый ответ", (turn_id,), details=details)

    def respond(self, *, material, character, text, turn_id, context):
        speaker = character["character_id"]
        self.messages[speaker] = text
        self.history[speaker] = context["dialogue_history"]
        self.known_materials[speaker] = {item["MaterialID"]: item["Текст"] for item in character["known_facts"]}
        return CharacterReply("COMPLETED", "Учту сведения в пределах своей части.", "controlled")


@pytest.fixture(scope="module")
def spec03():
    case_id = "CASE.SPEC.03"
    case, _ = load_bank_case(case_id, ROOT / BATTERY_V07_CASE_PACKAGE)
    assert case["version"] == "v0.6"
    design = load_scenario(case, ROOT / BATTERY_V07_SCENARIO_PACKAGE)
    materials = {key: {"MaterialID": key, "Название": key, "Текст": f"Исходный документ {key}."}
                 for key in design["start_ids"]}
    materials["M04"] = {"MaterialID": "M04", "Название": "Позднее уточнение", "Текст": FULL_UPDATE}
    design.update(concrete_materials=materials, concrete_facts={})
    return {"case_id": case_id, "runtime_rules": {"battery_scenario": design}, "characters": [
        {"character_id": role, "closed_card": {"Имя": name}}
        for role, name in zip(ROLES, ("Алексей", "Борис", "Вера"))
    ]}


def _plan(payload, text, *, update_delivered, history=(), fragments=None, **answers):
    adapter = ControlledAdapter({"SCENARIO_CONTROL": ("CONTINUE", None), **answers})
    start = payload["runtime_rules"]["battery_scenario"]["start_ids"]
    state = {"disclosed_materials": [*start, *(["M04"] if update_delivered else [])],
             "dialogue_history": list(history), "battery_fragments": fragments or {}}
    plan = plan_turn(payload, state, text=text, turn_id="current", semantic=adapter, character=adapter)
    return plan, adapter


def _match(**details):
    return "MATCH", details


def test_joint_reply_classifier_only_receives_verified_current_fragments(spec03):
    unaddressed = "Сторонняя запись: вопрос уже снят."
    first = "C1, проверьте состав расчёта."
    second = "C2, уточните предел поддержки."
    text = f"{unaddressed} {first} {second}"

    class ScopedAdapter(ControlledAdapter):
        def decide(self, *, rule, text, turn_id, context):
            if rule["rule_id"] == "E04_BOUNDARY":
                return Decision(RuleOutcome.UNKNOWN, "UNKNOWN", "Управляемый ответ", (turn_id,))
            if rule["rule_id"] == "E03_REPLY":
                self.joint_request = (text, context["state"]["recipient_contexts"])
                if unaddressed in text:
                    return Decision(RuleOutcome.UNKNOWN, "UNKNOWN", "Неясно, снят ли вопрос", (turn_id,))
            return super().decide(rule=rule, text=text, turn_id=turn_id, context=context)

    adapter = ScopedAdapter({"SCENARIO_CONTROL": ("CONTINUE", None), "SCENARIO_AUDIENCE": _match(fragments=[
        {"text": first, "recipient_ids": ["C1"]}, {"text": second, "recipient_ids": ["C2"]},
    ]), "E03_REPLY": _match(speaker_ids=["C1", "C2"])})
    start = spec03["runtime_rules"]["battery_scenario"]["start_ids"]
    plan = plan_turn(spec03, {"disclosed_materials": start, "dialogue_history": []}, text=text,
                     turn_id="current", semantic=adapter, character=adapter)

    current_message, contexts = adapter.joint_request
    assert current_message.splitlines() == [first, second]
    assert {key: value["current_message"] for key, value in contexts.items()} == {"C1": first, "C2": second}
    assert adapter.messages == {"C1": first, "C2": second}
    assert [(reply.speaker, reply.recipients, reply.occurred_rule_ids) for reply in plan.replies] == [
        ("C1", ("assessee",), ("E03_REPLY",)), ("C2", ("assessee",), ("E03_REPLY",)),
    ]
    assert not plan.transfers and not plan.deliveries


@pytest.mark.parametrize("code", ["UNKNOWN", "NO_MATCH"])
def test_spec03_unambiguous_heading_preserves_address_when_audience_model_abstains(spec03, code):
    question = "C3, вы уже проверили новые условия?"
    plan, adapter = _plan(spec03, question, update_delivered=False, SCENARIO_AUDIENCE=(code, None),
                          E04_BOUNDARY=_match(speaker_ids=["C3"]))
    assert adapter.messages == {"C3": question}
    assert plan.replies[0].recipients == ("assessee",)
    assert "E02_TRANSFER" not in plan.decisions
    assert not plan.deliveries and not plan.transfers


def test_spec03_promised_private_and_group_transfer_remain_separate(spec03):
    c2_private_reply = {"turn_id": "h3-reply", "speaker_type": "character", "speaker_id": "C2",
                        "content_text": "Срок ответа сохраняется до 17:00."}
    promise, adapter = _plan(spec03, "C2, сможете позднее переслать уточнение C1?", update_delivered=True,
                             history=[c2_private_reply], SCENARIO_AUDIENCE=("NO_MATCH", None),
                             E03_REPLY=_match(speaker_ids=["C2"]))
    assert not promise.transfers
    assert promise.fragments[0]["recipient_ids"] == ["C2"]
    assert promise.replies[0].recipients == ("assessee",)
    assert adapter.known_materials["C2"]["M04"] == FULL_UPDATE
    assert adapter.history["C2"] == [c2_private_reply]

    partial, adapter = _plan(spec03, PRIVATE_UPDATE, update_delivered=True, SCENARIO_AUDIENCE=("UNKNOWN", None),
                             E02_TRANSFER=_match(recipient_ids=["C1"], text="площадок теперь две."),
                             E03_REPLY=_match(speaker_ids=["C1"]))
    _, transfer = partial.transfers[0]
    assert transfer.recipient_ids == ("C1",) and transfer.text == "площадок теперь две."
    assert adapter.messages == {"C1": PRIVATE_UPDATE}

    answers = {"SCENARIO_AUDIENCE": _match(fragments=[{"text": PUBLIC_UPDATE, "recipient_ids": ROLES}]),
               "E02_TRANSFER": _match(recipient_ids=["C2"], text=PUBLIC_FACT),
               "E03_REPLY": _match(speaker_ids=ROLES)}
    before_delivery, _ = _plan(spec03, PUBLIC_UPDATE, update_delivered=False, **answers)
    assert "E02_TRANSFER" not in before_delivery.decisions and not before_delivery.transfers

    public, adapter = _plan(spec03, PUBLIC_UPDATE, update_delivered=True, **answers,
                            history=[c2_private_reply,
                                     {"turn_id": "h4", "speaker_type": "assessee", "speaker_id": "assessee",
                                      "content_text": PRIVATE_UPDATE}], fragments={"h4": partial.fragments})
    rule, transfer = public.transfers[0]
    assert rule == "E02_TRANSFER"
    assert (transfer.sender_id, transfer.recipient_ids, transfer.text) == ("assessee", tuple(ROLES), PUBLIC_FACT)
    assert adapter.messages == dict.fromkeys(ROLES, PUBLIC_UPDATE)
    assert all(not history for history in adapter.history.values())
    c2_reply = next(reply for reply in public.replies if reply.speaker == "C2")
    assert c2_reply.recipients == ("C1", "C3", "assessee")
    assert "M04" not in adapter.known_materials["C2"]
    assert PUBLIC_FACT in adapter.messages["C2"]
    assert c2_private_reply["content_text"] not in adapter.messages["C2"]


@pytest.mark.parametrize(("number", "recipient", "other", "text", "rule"), [
    (3, "ARTEM", "DASHA", "Лично Артёму. Перешли мне и Даше в общий чат текст всей проверенной сводки.", "R02"),
    (4, "NIKA", "OLEG", "Лично Нике. Просьба пока остаётся здесь. Олег, подключайся после её отправки.", "R03"),
])
def test_named_private_channel_uses_the_recipient_even_when_model_adds_a_role(number, recipient, other, text, rule):
    plan, adapter = student_turn(number, text, {
        "SCENARIO_AUDIENCE": _match(fragments=[{"text": text, "recipient_ids": [recipient, other]}]),
        rule: _match(speaker_ids=[recipient]),
    })
    assert plan.fragments == [{"start": 0, "end": len(text), "recipient_ids": [recipient]}]
    assert other not in adapter.cards
    assert all(reply.speaker != "FACILITATOR" for reply in plan.replies)
    assert all(other not in reply.recipients for reply in plan.replies)


def test_unresolved_private_heading_withholds_text_instead_of_accepting_public_projection():
    text = "Лично Ивану. Прошу проверить внутренний черновик."
    plan, adapter = student_turn(3, text, {
        "SCENARIO_AUDIENCE": _match(fragments=[{"text": text, "recipient_ids": ["ARTEM", "DASHA"]}]),
        "R02": _match(speaker_ids=["ARTEM", "DASHA"]),
    })
    assert not plan.fragments and not adapter.cards
    assert len(plan.replies) == 1 and plan.replies[0].recipients == ("assessee",)


@pytest.mark.parametrize("continuation", [
    "Всем показывать эту цифру пока не нужно.",
    "Проверь черновик:\n«\nВсем: эту цифру пока не используем.\n»",
])
def test_private_channel_does_not_end_on_public_word_in_its_content(continuation):
    heading = "Лично Артёму."
    text = f"{heading} {continuation}"
    plan, _ = student_turn(3, text, {
        "SCENARIO_AUDIENCE": _match(fragments=[
            {"text": heading, "recipient_ids": ["ARTEM"]},
            {"text": continuation, "recipient_ids": ["ARTEM", "DASHA"]},
        ]),
        "R02": _match(speaker_ids=["ARTEM", "DASHA"]),
    })
    assert plan.fragments == [{"start": 0, "end": len(text), "recipient_ids": ["ARTEM"]}]
