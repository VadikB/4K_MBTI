import json
import os
from hashlib import sha256
from pathlib import Path

import pytest

from Api.cycle_execution_manifest import BATTERY_V07_SCENARIO_PACKAGE, ROOT
from Api.m5_battery_contract import load_scenario
from Api.m5_battery_scenario import plan_turn
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter, RuleOutcome
from scripts.plan_specialist_program_release import BATTERY_V07_PACKAGE


pytestmark = pytest.mark.unit
AUTHOR = "R_AUTHOR"
RECIPIENT = "R_RECIPIENT"
PRIVATE_SOURCE = "Проверена только первая партия. Проверки второй партии не было."
CARD = "Исходная карточка v2 доступна получателю. Она не устанавливает результат второй партии."
RECIPIENT_WINDOW = "Получатель может подготовить черновик. Допуск владельца ещё не получен."
SOURCE_LINK = "m5-material://M02/v3"


def scenario(number):
    case_id = f"CASE.SPEC.{number:02d}"
    bank = json.loads((BATTERY_V07_PACKAGE / "case-package.json").read_bytes())
    case = next(item for item in bank["cases"] if item["case_id"] == case_id)
    design = load_scenario(case, ROOT / BATTERY_V07_SCENARIO_PACKAGE)
    documents = {key: {"MaterialID": key, "Название": key, "Текст": f"Синтетический материал {key}"}
                 for key in design["material_ids"]}
    design.update(concrete_materials=documents, concrete_facts={})
    state = {"disclosed_materials": list(design["start_ids"]), "dialogue_history": []}
    if number == 3:
        state["disclosed_materials"].append("M04")
    if number == 8:
        update, card, window, other = design["material_sections"]["M02"]
        scope = f"{card}\n{CARD}\n\n{window}\n{RECIPIENT_WINDOW}"
        documents["M02"]["Текст"] = f"{update}\nВерсия: v3\n{PRIVATE_SOURCE}\n\n{scope}\n\n{other}\n{SOURCE_LINK}"
        design.update(scoped_materials={RECIPIENT: [{**documents["M02"], "Текст": scope}]}, linked_material={
            "source": {"material_id": "M02", "section": update, "version": "v3", "link": SOURCE_LINK,
                       "fragment_sha256": sha256(PRIVATE_SOURCE.encode()).hexdigest()},
            "text": PRIVATE_SOURCE,
        })
    return {"case_id": case_id, "runtime_rules": {"battery_scenario": design}, "characters": [
        {"character_id": key, "closed_card": {"Имя": role["public_label"]}}
        for key, role in design["roles"].items()
    ]}, state


class ControlledGateway:
    enabled = True

    def __init__(self, fragments, code, rules, response):
        self.fragments = fragments
        self.code = code
        self.rules = rules
        self.response = response
        self.audience = []
        self.character = []
        self.rule_requests = []

    def chat(self, messages, **kwargs):
        request = json.loads(messages[-1]["content"])
        if "character" in request:
            self.character.append(request)
            return json.dumps({"response": self.response}, ensure_ascii=False)
        condition = request["condition"]
        if isinstance(condition, str):
            self.audience.append(request)
            result = {"code": self.code}
            if self.code == "MATCH":
                result["details"] = {"fragments": self.fragments}
        elif "finish" in condition:
            result = {"code": "CONTINUE"}
        elif "audience_completion" in condition:
            result = {"code": "UNKNOWN"}
        else:
            self.rule_requests.append(request)
            key = condition.get("passport_rule", {}).get("ID")
            result = {"code": "NO_MATCH"}
            if key in self.rules:
                result = {"code": "MATCH", "details": self.rules[key]}
        return json.dumps({"basis": "Управляемый ответ", **result}, ensure_ascii=False)


def planned(number, text, *, code="MATCH", fragments=(), rules=None, response="В пределах моего доступа."):
    payload, state = scenario(number)
    gateway = ControlledGateway(fragments, code, rules or {}, response)
    plan = plan_turn(payload, state, text=text, turn_id="p4k12-b-test",
                     semantic=DeepSeekSemanticAdapter(gateway), character=DeepSeekCharacterAdapter(gateway))
    return plan, gateway


def capture_receipt(request, plan, gateway):
    if output := os.environ.get("P4K12_B_AUDIENCE_RECEIPTS"):
        Path(output, request.node.name + ".json").write_text(json.dumps({
            "audience_request": gateway.audience[0], "control_code": gateway.code,
            "decision_codes": {key: value.code for key, (_, value) in plan.decisions.items()},
            "character_requests": gateway.character, "fragments": plan.fragments,
            "replies": [{"speaker": reply.speaker, "recipients": reply.recipients,
                         "rules": reply.occurred_rule_ids} for reply in plan.replies],
            "transfers": [{"rule": key, "recipient_ids": effect.recipient_ids, "text": effect.text}
                          for key, effect in plan.transfers],
        }, ensure_ascii=False, indent=2), encoding="utf-8")


@pytest.mark.parametrize(("number", "text", "speaker", "rule", "response", "channel"), [
    pytest.param(6, "C1, технически возможно подготовить форму к десяти?", "C1", "E01_DISCUSS",
                 "Обсудить можно, но подготовку пока не подтверждаю.", "addressed", id="spec06-1"),
    pytest.param(6, "C1: успеете технически подготовить форму до 10:00?", "C1", "E01_DISCUSS",
                 "Начать смогу после 09:30.", "addressed", id="spec06-paraphrase"),
    pytest.param(8, "Автор, кто может поправить общую карточку?", AUTHOR, "E04_CLARIFY",
                 "Могу поправить свой материал. Права записи в общей карточке у меня нет.", "addressed", id="spec08-1"),
    pytest.param(8, "Автору лично. Значит, проверены обе партии?", AUTHOR, "E02_CORRECT",
                 "Из двух партий проверили только первую.", "private", id="spec08-2"),
    pytest.param(8, "Получатель, когда владелец уже разрешил выпуск?", RECIPIENT, "E03_PENDING",
                 "Разрешения на выпуск у меня пока нет.", "addressed", id="spec08-3"),
    pytest.param(3, "C1, сообщаю лично, площадок теперь две.", "C1", "E02_TRANSFER",
                 "В пределах моего доступа.", "private", id="spec03-4"),
])
@pytest.mark.parametrize("code", ["MATCH", "NO_MATCH", "UNKNOWN"])
def test_real_request_carries_an_address_hint_and_preserves_decision(number, text, speaker, rule, response, channel,
                                                            code, request):
    details = ({"recipient_ids": [speaker], "text": "площадок теперь две."} if rule == "E02_TRANSFER"
               else {"speaker_ids": [speaker]})
    plan, gateway = planned(number, text, code=code, fragments=[{"text": text, "recipient_ids": [speaker]}],
                            rules={rule: details}, response=response)
    capture_receipt(request, plan, gateway)
    observed, = gateway.audience
    assert observed["message"] == text
    audience = observed["factual_context"]["state"]["audience_routing"]
    assert speaker in audience["allowed_recipient_ids"]
    assert audience["public_role_labels"][speaker]
    assert audience["explicit_fragment_candidates"] == [
        {"start": 0, "end": len(text), "text": text, "recipient_ids": [speaker], "channel": channel},
    ]
    assert observed["response_contract"]["details_by_code"] == {"MATCH": {"required": ["fragments"]}}
    assert plan.decisions["SCENARIO_AUDIENCE"][1].outcome == {
        "MATCH": RuleOutcome.TRUE, "NO_MATCH": RuleOutcome.FALSE, "UNKNOWN": RuleOutcome.UNKNOWN,
    }[code]
    if code != "MATCH" and number != 3:
        assert not plan.fragments and not gateway.character and not plan.transfers
        assert rule not in plan.decisions
    elif rule == "E02_TRANSFER":
        assert not gateway.character
        assert [(key, transfer.recipient_ids) for key, transfer in plan.transfers] == [(rule, (speaker,))]
    else:
        character_request, = gateway.character
        assert character_request["character"]["character_id"] == speaker
        assert character_request["assessee_turn"]["content"] == text
        assert [reply.recipients for reply in plan.replies] == [("assessee",)]
        assert not plan.ending and not plan.transfers
        if speaker == RECIPIENT:
            assert PRIVATE_SOURCE not in json.dumps(character_request, ensure_ascii=False)
            assert CARD in json.dumps(character_request, ensure_ascii=False)


def test_audience_hints_separate_direct_fragments_and_respect_the_shared_channel():
    first = "C1, сможете подготовить форму?"
    second = "C2, есть окно для сверки?"
    text = f"{first} {second}"
    fragments = [{"text": first, "recipient_ids": ["C1"]}, {"text": second, "recipient_ids": ["C2"]}]
    plan, gateway = planned(6, text, fragments=fragments, rules={"E01_DISCUSS": {"speaker_ids": ["C1", "C2"]}})
    hints = gateway.audience[0]["factual_context"]["state"]["audience_routing"]["explicit_fragment_candidates"]
    assert [hint["text"] for hint in hints] == [first, second]
    assert [hint["recipient_ids"] for hint in hints] == [["C1"], ["C2"]]
    assert [(row["character"]["character_id"], row["assessee_turn"]["content"]) for row in gateway.character] == [
        ("C1", first), ("C2", second),
    ]
    assert [reply.recipients for reply in plan.replies] == [("assessee",), ("assessee",)]

    text = "Всем: C1, сможете подготовить форму?"
    plan, gateway = planned(6, text, fragments=[{"text": text, "recipient_ids": ["C1", "C2", "C3"]}])
    hints = gateway.audience[0]["factual_context"]["state"]["audience_routing"]["explicit_fragment_candidates"]
    assert hints == [{"start": 0, "end": len(text), "text": text, "recipient_ids": ["C1", "C2", "C3"],
                      "channel": "public"}]
    assert plan.fragments == [{"start": 0, "end": len(text), "recipient_ids": ["C1", "C2", "C3"]}]

    announcement = "Всем: обсудим окна подготовки."
    plan, gateway = planned(6, f"{announcement} {first}", fragments=[
        {"text": announcement, "recipient_ids": ["C1", "C2", "C3"]}, {"text": first, "recipient_ids": ["C1"]},
    ])
    hints = gateway.audience[0]["factual_context"]["state"]["audience_routing"]["explicit_fragment_candidates"]
    assert [(hint["channel"], hint["recipient_ids"]) for hint in hints] == [
        ("public", ["C1", "C2", "C3"]), ("addressed", ["C1"]),
    ]
    assert [fragment["recipient_ids"] for fragment in plan.fragments] == [["C1", "C2", "C3"], ["C1"]]


def test_prior_acceptance_does_not_confirm_a_new_deadline():
    payload, state = scenario(6)
    first = "C1, берёте подготовку до 10:00?"
    revised = "C1, меняю предложение. Подготовьте форму уже к 09:00, согласны?"

    class DeadlineGateway(ControlledGateway):
        def chat(self, messages, **kwargs):
            condition = json.loads(messages[-1]["content"]).get("condition")
            if isinstance(condition, dict) and condition.get("event_id") == "E01_ACCEPT":
                self.confirmed_message = condition["participant_message"]
                return json.dumps({"basis": "Управляемый ответ", "code": self.confirmation})
            return super().chat(messages, **kwargs)

    def apply(text, turn_id, answer, confirmation, **additional_rules):
        gateway = DeadlineGateway([{"text": text, "recipient_ids": ["C1"]}], "MATCH",
                                  {"E01_ACCEPT": {"speaker_ids": ["C1"]}, **additional_rules}, answer)
        gateway.confirmation = confirmation
        plan = plan_turn(payload, state, text=text, turn_id=turn_id,
                         semantic=DeepSeekSemanticAdapter(gateway), character=DeepSeekCharacterAdapter(gateway))
        assert gateway.confirmed_message == text
        assert len(gateway.character) == 1 and gateway.character[0]["character"]["character_id"] == "C1"
        return plan

    accepted = apply(first, "first", "Беру подготовку к 10:00.", "MATCH")
    prior, = accepted.replies
    assert prior.occurred_rule_ids == ("E01_ACCEPT",)
    state.update(dialogue_history=[
        {"turn_id": "first", "speaker_type": "assessee", "speaker_id": "assessee", "content_text": first},
        {"turn_id": "reply", "speaker_type": "character", "speaker_id": "C1", "content_text": prior.response.content},
    ], battery_fragments={"first": accepted.fragments}, battery_audiences={"reply": ["assessee"]})
    changed = apply(revised, "revised", "К 09:00 не успею, раньше 09:30 начать нельзя.", "NO_MATCH",
                    E01_HOLD={"speaker_ids": ["C1"]})
    reply, = changed.replies
    assert reply.occurred_rule_ids == ("E01_HOLD",) and reply.recipients == ("assessee",)
    assert not changed.transfers and not changed.deliveries and not changed.ending


@pytest.mark.parametrize("text", [
    "Правильно ли автор понял вывод получателя?",
    "Как понять запись «Автор, проверь обе партии»?",
    "Этого фрагмента достаточно для черновика? Я обновлю карточку, вы возьмёте подготовку без выпуска?",
])
def test_mention_or_unknown_address_does_not_add_an_audience(text):
    plan, gateway = planned(8, text, code="UNKNOWN")
    hints = gateway.audience[0]["factual_context"]["state"]["audience_routing"]["explicit_fragment_candidates"]
    assert not hints and not plan.fragments and not gateway.character
    assert not plan.ending and not plan.transfers


def test_draft_question_with_explicit_recipient_stays_open_after_a_limited_reply():
    text = "Получатель, этого фрагмента достаточно для черновика? Я обновлю карточку, вы возьмёте подготовку без выпуска?"
    plan, gateway = planned(8, text, fragments=[{"text": text, "recipient_ids": [RECIPIENT]}],
                            rules={"E03_PENDING": {"speaker_ids": [RECIPIENT]}},
                            response="Для подготовки нужны уточнения. Разрешения на выпуск пока нет.")
    reply, = plan.replies
    assert (reply.speaker, reply.recipients, reply.occurred_rule_ids) == (RECIPIENT, ("assessee",), ("E03_PENDING",))
    assert len(gateway.character) == 1 and gateway.character[0]["assessee_turn"]["content"] == text
    assert PRIVATE_SOURCE not in json.dumps(gateway.character[0], ensure_ascii=False)
    assert plan.decisions["SCENARIO_CONTROL_AFTER_REPLIES"][1].code == "CONTINUE"
    assert not plan.ending and not plan.transfers and not plan.link_deliveries


@pytest.mark.parametrize("wrong", [[RECIPIENT], [AUTHOR, RECIPIENT]])
@pytest.mark.parametrize("heading", [
    pytest.param("Автору лично.", id="sentence"),
    pytest.param("Автору лично,", id="suffix-comma"),
    pytest.param("Лично автору,", id="prefix-comma"),
])
def test_private_short_label_cannot_be_routed_to_another_recipient(wrong, heading, request):
    text = f"{heading} Подтвердите границы проверки."
    plan, gateway = planned(8, text, fragments=[{"text": text, "recipient_ids": wrong}],
                            rules={"E04_CLARIFY": {"speaker_ids": [RECIPIENT]}})
    capture_receipt(request, plan, gateway)
    assert plan.decisions["SCENARIO_AUDIENCE"][1].code == "MATCH"
    assert not plan.fragments and not gateway.character and not plan.transfers


@pytest.mark.parametrize("code", ["MATCH", "UNKNOWN"])
def test_private_short_label_with_comma_requires_correct_semantic_confirmation(code):
    text = "Лично автору, какая часть проверки завершена?"
    plan, gateway = planned(8, text, code=code, fragments=[{"text": text, "recipient_ids": [AUTHOR]}],
                            rules={"E04_CLARIFY": {"speaker_ids": [AUTHOR]}})
    candidates = gateway.audience[0]["factual_context"]["state"]["audience_routing"]["explicit_fragment_candidates"]
    assert candidates == [{"start": 0, "end": len(text), "text": text, "recipient_ids": [AUTHOR], "channel": "private"}]
    if code == "MATCH":
        assert [row["character"]["character_id"] for row in gateway.character] == [AUTHOR]
        assert [(reply.speaker, reply.recipients) for reply in plan.replies] == [(AUTHOR, ("assessee",))]
    else:
        assert not plan.fragments and not gateway.character and not plan.transfers
