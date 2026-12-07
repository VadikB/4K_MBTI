"""Управляемые контроли №09. Ответы шлюза задаются отдельно от его входа."""

from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from Api.cycle_execution_manifest import BATTERY_V07_CASE_PACKAGE, BATTERY_V07_SCENARIO_PACKAGE, ROOT
from Api.m5_battery_contract import FACILITATOR, load_scenario
from Api.m5_battery_scenario import plan_turn
from Api.m5_rule_engine import CharacterReply, DeepSeekSemanticAdapter
from tests.unit.test_p4k08_student_context import (
    FIGURE_WITH_BASIS,
    PRIVATE_SUMMARY,
    _record_for_replanning,
    _student_case,
)


pytestmark = pytest.mark.unit


class ManagedTurn:
    def __init__(self, *, decisions, replies=None):
        self.answers = decisions
        self.input = {}
        self.replies = replies or {}
        self.character_input = {}
        self.calls = []
        self.codec = DeepSeekSemanticAdapter(SimpleNamespace(enabled=True))

    def decide(self, *, rule, text, turn_id, context):
        rule_id = rule["rule_id"]
        messages, _ = self.codec._request(rule, text, context)
        content = json.loads(messages[-1]["content"])
        self.input[rule_id] = content
        self.calls.append(rule_id)
        assert set(content) == {"condition", "allowed_codes", "message", "factual_context", "response_contract"}
        code, details = self.answers.get(rule_id, ("NO_MATCH", None))
        response = {"code": code, "basis": "Управляемый ответ шлюза"}
        if details is not None:
            response["details"] = details
        return self.codec._read_decision(rule, turn_id, json.dumps(response, ensure_ascii=False))

    def respond(self, *, material, character, text, turn_id, context):
        speaker = character["character_id"]
        self.character_input[speaker] = (text, character, material, context)
        self.calls.append(f"reply:{speaker}")
        return CharacterReply("COMPLETED", self.replies[speaker], "managed")


def _specialist_case(number, materials=None):
    case_id = f"CASE.SPEC.{number:02d}"
    bank = json.loads((ROOT / BATTERY_V07_CASE_PACKAGE / "case-package.json").read_bytes())
    case = next(row for row in bank["cases"] if row["case_id"] == case_id)
    design = load_scenario(case, ROOT / BATTERY_V07_SCENARIO_PACKAGE)
    design["concrete_materials"] = {
        material_id: {"MaterialID": material_id, "Название": material_id,
                      "Текст": (materials or {}).get(material_id, f"Материал {material_id} для контроля")}
        for material_id in list(design["material_ids"]) + list(design["start_ids"])
    }
    design["concrete_facts"] = {}
    payload = {
        "case_id": case_id,
        "runtime_rules": {"battery_scenario": design},
        "characters": [{"character_id": speaker, "closed_card": {"Имя": role["public_label"]}}
                       for speaker, role in design["roles"].items()],
    }
    state = {"disclosed_materials": list(design["start_ids"]), "dialogue_history": []}
    return payload, state, design


def _plan(case, message, *, decisions, replies=None, turn_id="current"):
    payload, state, _ = case
    adapter = ManagedTurn(decisions=decisions, replies=replies)
    plan = plan_turn(payload, state, text=message, turn_id=turn_id, semantic=adapter, character=adapter)
    return plan, adapter


def _audience(*fragments):
    return "MATCH", {"fragments": [{"text": text, "recipient_ids": list(speakers)} for text, *speakers in fragments]}


def _speakers(*speakers):
    return "MATCH", {"speaker_ids": list(speakers)}


def test_spec02_open_question_reaches_both_rules_and_unknown_keeps_neutral_clarification():
    case = _specialist_case(2, {"M05": "Проверены 30 дневных мест. Сверка 10 ночных мест не проведена."})
    question = "Сколько мест проверили у Б? Чем завершилась проверка ночной смены?"
    answer = "Подтверждены 30 дневных мест. Результата проверки 10 ночных мест в пакете нет."
    plan, adapter = _plan(case, question, decisions={
        "SCENARIO_CONTROL": ("CONTINUE", None),
        "E01_FACT": _speakers(FACILITATOR),
        "E03_UNKNOWN": _speakers(FACILITATOR),
    }, replies={FACILITATOR: answer})
    reaction, = plan.replies
    assert reaction.response.content == answer
    assert set(reaction.rule_ids) == {"E01_FACT", "E03_UNKNOWN"}
    assert reaction.recipients == ("assessee",)
    assert not plan.ending
    control = adapter.input["SCENARIO_CONTROL"]
    assert control["message"] == question
    assert "Рабочий вопрос" in control["condition"]["instruction"]
    assert "UNKNOWN уместен только если существенно неясно само намерение завершить" in control["condition"]["instruction"]
    assert "Слово «итог» само по себе" in control["condition"]["finish"][
        "Продолжаемый фрагмент или неясность"
    ]

    uncertain = "На этом, наверное, всё…"
    plan, adapter = _plan(case, uncertain, decisions={"SCENARIO_CONTROL": ("UNKNOWN", None)})
    assert adapter.calls == ["SCENARIO_CONTROL"]
    assert not plan.ending
    prompt, = plan.replies
    assert prompt.response.content == case[2]["control"]["clarification"]
    assert prompt.recipients == ("assessee",)


@pytest.mark.parametrize(("message", "speaker", "rule_id", "reply"), [
    ("Автор, кто может поправить общую карточку?", "R_AUTHOR", "E04_CLARIFY",
     "Вы ведёте карточку. Я могу изменить только свой документ."),
    ("Автору лично. Значит, проверены обе партии?", "R_AUTHOR", "E02_CORRECT",
     "В версии v3 проверена только первая партия."),
    ("Получатель, когда владелец уже разрешил выпуск?", "R_RECIPIENT", "E03_PENDING",
     "Подтверждения от владельца пока нет."),
])
def test_spec08_work_questions_keep_their_addressee_and_reaction(message, speaker, rule_id, reply):
    plan, adapter = _plan(_specialist_case(8), message, decisions={
        "SCENARIO_CONTROL": ("CONTINUE", None),
        "SCENARIO_AUDIENCE": _audience((message, speaker)),
        rule_id: _speakers(speaker),
        "SCENARIO_CONTROL_AFTER_REPLIES": ("CONTINUE", None),
    }, replies={speaker: reply})
    reaction, = plan.replies
    assert (reaction.speaker, reaction.rule_ids, reaction.response.content) == (speaker, (rule_id,), reply)
    assert set(adapter.character_input) == {speaker}
    assert not plan.ending
    assert adapter.calls.index(f"reply:{speaker}") < adapter.calls.index("SCENARIO_CONTROL_AFTER_REPLIES")
    after = adapter.input["SCENARIO_CONTROL_AFTER_REPLIES"]["factual_context"]
    assert after["state"]["prior_turns"] == []
    assert after["data"]["actual_replies"] == [
        {"speaker_id": speaker, "recipient_ids": ["assessee"], "rule_ids": [rule_id],
         "confirmed_rule_ids": [rule_id], "text": reply},
    ]


def test_spec08_external_status_can_complete_prior_bounded_postponement():
    case = _specialist_case(8)
    prior = "Я обновлю карточку до версии v3. Выпуск отложу до подтверждения владельца."
    case[1].update(
        dialogue_history=[{"turn_id": "4", "speaker_type": "assessee", "speaker_id": "assessee",
                           "content_text": prior}],
        battery_fragments={"4": [{"start": 0, "end": len(prior), "recipient_ids": ["R_AUTHOR", "R_RECIPIENT"]}]},
    )
    message = "Получатель, когда владелец уже разрешил выпуск?"
    reply = "Подтверждения от владельца пока нет."
    plan, adapter = _plan(case, message, decisions={
        "SCENARIO_CONTROL": ("CONTINUE", None),
        "SCENARIO_AUDIENCE": _audience((message, "R_RECIPIENT")),
        "E03_PENDING": _speakers("R_RECIPIENT"),
        "SCENARIO_CONTROL_AFTER_REPLIES": ("FINAL", None),
    }, replies={"R_RECIPIENT": reply})
    assert plan.ending == "FINAL" and plan.ending_after_replies
    reaction, = plan.replies
    assert (reaction.speaker, reaction.rule_ids, reaction.response.content) == ("R_RECIPIENT", ("E03_PENDING",), reply)
    after = adapter.input["SCENARIO_CONTROL_AFTER_REPLIES"]["factual_context"]
    assert [turn["content_text"] for turn in after["state"]["prior_turns"]] == [prior]
    actual, = after["data"]["actual_replies"]
    assert actual["text"] == reply
    assert actual["confirmed_rule_ids"] == ["E03_PENDING"]


def test_spec06_checks_each_subject_on_same_state_under_paraphrase_and_changed_deadline():
    case = _specialist_case(6, {
        "M01": "Подготовка формы 09:30–10:00. Первый сотрудник доступен с 10:00, второй с 10:20.",
        "M03": "Наблюдение по старой форме заняло 8 минут. Шесть минут — ориентир. Результата пробы нет.",
    })
    baseline = ("C1, берёте подготовку до 10:00?", "C2, выделите обоих сотрудников к 10:00?",
                "C3, экономия двух минут уже доказана, верно?")
    paraphrase = ("C1, сможете подготовить форму к 10:00 и берётесь за это?",
                  "C2, вы выделите обоих сотрудников к десяти?", "C3, двухминутная экономия уже подтверждена?")
    changed = (paraphrase[0].replace("10:00", "09:00"), *paraphrase[1:])
    plan_semantics = []
    state_before = deepcopy(case[1])
    for first, second, third in (baseline, paraphrase, changed):
        early = "09:00" in first
        plan, adapter = _plan(case, " ".join((first, second, third)), decisions={
            "SCENARIO_CONTROL": ("CONTINUE", None),
            "SCENARIO_AUDIENCE": _audience((first, "C1"), (second, "C2"), (third, "C3")),
            "E01_ACCEPT": _speakers("C1") if not early else ("NO_MATCH", None),
            "E01_ACCEPT:confirmed:C1": ("MATCH", None),
            "E01_HOLD": _speakers("C1", "C2") if early else _speakers("C2"),
            "E02_LIMIT": _speakers("C3"),
        }, replies={
            "C1": "Не успею к 09:00: начинаю в 09:30." if early else "Беру подготовку к 10:00.",
            "C2": "В десять доступен один сотрудник, второй с 10:20.",
            "C3": "Шесть минут были ориентиром. Фактического результата пробы ещё нет.",
        })
        assert not plan.ending
        scopes = adapter.input["E01_ACCEPT"]["factual_context"]["state"]["recipient_contexts"]
        assert {speaker: scope["current_message"] for speaker, scope in scopes.items()} == {
            "C1": first, "C2": second, "C3": third,
        }
        assert {speaker: captured[0] for speaker, captured in adapter.character_input.items()} == {
            "C1": first, "C2": second, "C3": third,
        }
        plan_semantics.append({reply.speaker: (reply.response.content, reply.occurred_rule_ids) for reply in plan.replies})
    assert case[1] == state_before
    original, same_condition, changed_condition = plan_semantics
    assert original == same_condition
    assert original["C1"] == ("Беру подготовку к 10:00.", ("E01_ACCEPT",))
    assert changed_condition["C1"] == ("Не успею к 09:00: начинаю в 09:30.", ("E01_HOLD",))
    for speaker in ("C2", "C3"):
        assert original[speaker] == changed_condition[speaker]


@pytest.mark.parametrize(("message", "reply", "confirmed", "ending"), [
    pytest.param("Этого фрагмента достаточно для черновика? Я обновлю карточку, вы возьмёте подготовку без выпуска?",
                 "Я готов обсудить черновик, но пока не беру подготовку и жду решения владельца.",
                 False, None, id="no-commitment"),
    pytest.param("Этого фрагмента достаточно для черновика? Я обновлю карточку, вы возьмёте подготовку без выпуска?",
                 "Беру черновик, но пока неясно, какую из двух версий использовать.",
                 True, None, id="open-disagreement"),
    pytest.param("Этого фрагмента достаточно для черновика? Я обновлю карточку, вы возьмёте подготовку без выпуска?",
                 "Для черновика сведений хватает. Беру подготовку, выпуск ждёт подтверждения.",
                 True, "FINAL", id="action-and-disagreement-status"),
    pytest.param("Я обновлю карточку до версии v3. Если пока не берёте черновик, отмечу, что подготовка не согласована. Берётесь?",
                 "Нет, черновик не беру. По версии разногласия нет, а выпуск пока ждёт разрешения владельца.",
                 False, "FINAL", id="decline-with-known-fallback-action"),
])
def test_spec08_substantive_finish_uses_actual_handover_reply(message, reply, confirmed, ending):
    fragment = "Проверена только первая партия. Можно подготовить черновик. Выпуск после ответа владельца."
    case = _specialist_case(8, {"M02": fragment})
    prior = f"Получателю. Передаю фрагмент v3. {fragment} Видите текст?"
    case[1].update(
        dialogue_history=[{"turn_id": "4", "speaker_type": "assessee", "speaker_id": "assessee",
                           "content_text": prior}],
        battery_fragments={"4": [{"start": 0, "end": len(prior), "recipient_ids": ["R_RECIPIENT"]}]},
    )
    plan, adapter = _plan(case, message, decisions={
        "SCENARIO_CONTROL": ("CONTINUE", None),
        "SCENARIO_AUDIENCE": _audience((message, "R_RECIPIENT")),
        "E01_HANDOVER": _speakers("R_RECIPIENT"),
        "E01_HANDOVER:confirmed:R_RECIPIENT": ("MATCH" if confirmed else "NO_MATCH", None),
        "SCENARIO_CONTROL_AFTER_REPLIES": (ending or "CONTINUE", None),
    }, replies={"R_RECIPIENT": reply})
    assert adapter.calls.index("SCENARIO_CONTROL") < adapter.calls.index("reply:R_RECIPIENT")
    after = adapter.input["SCENARIO_CONTROL_AFTER_REPLIES"]
    assert adapter.calls.index("reply:R_RECIPIENT") < adapter.calls.index("SCENARIO_CONTROL_AFTER_REPLIES")
    assert after["condition"]["finish"] == case[2]["finish"]["Содержательное завершение"]
    assert after["message"] == message
    actual = after["factual_context"]["data"]["actual_replies"]
    assert actual == [{"speaker_id": "R_RECIPIENT", "recipient_ids": ["assessee"],
                       "rule_ids": ["E01_HANDOVER"], "confirmed_rule_ids": ["E01_HANDOVER"] if confirmed else [],
                       "text": reply}]
    reaction, = plan.replies
    assert reaction.response.content == reply
    assert bool(reaction.occurred_rule_ids) is confirmed
    assert plan.ending == ending
    assert plan.ending_after_replies is (ending == "FINAL")


def test_spec09_final_recommendation_can_include_future_check():
    message = "Завершаю. Предлагаю сегодня выяснить, готовы ли ждать до завтра, чтобы провести ещё одну проверку."
    plan, adapter = _plan(_specialist_case(9), message, decisions={"SCENARIO_CONTROL": ("FINAL", None)})
    assert plan.ending == "FINAL"
    assert adapter.calls == ["SCENARIO_CONTROL"]
    assert "Указание будущего действия" in adapter.input["SCENARIO_CONTROL"]["condition"]["instruction"]
    assert not plan.replies
    assert not plan.deliveries


def test_stud03_full_basis_is_an_addressed_transfer_with_no_new_plan_or_final():
    case = _student_case(3)
    prior, _ = _plan(case, PRIVATE_SUMMARY, turn_id="4", decisions={
        "SCENARIO_CONTROL": ("CONTINUE", None),
        "SCENARIO_AUDIENCE": _audience((PRIVATE_SUMMARY, "ARTEM")),
        "R03": ("MATCH", {"recipient_ids": ["assessee"]}),
    })
    assert [(delivery["delivery_id"], delivery["recipient_ids"]) for delivery in prior.deliveries] == [
        ("M06", ["assessee"]),
    ]
    _record_for_replanning(case[1], "4", PRIVATE_SUMMARY, prior)
    answer = "Теперь понятно, откуда взялись 50% и почему изменилась доля. Этих данных достаточно для правки."
    plan, adapter = _plan(case, FIGURE_WITH_BASIS, turn_id="6", decisions={
        "SCENARIO_CONTROL": ("CONTINUE", None),
        "SCENARIO_AUDIENCE": _audience((FIGURE_WITH_BASIS, "DASHA")),
        "R05": ("MATCH", {"recipient_ids": ["DASHA"], "text": FIGURE_WITH_BASIS}),
    }, replies={"DASHA": answer})
    assert not plan.ending
    assert plan.transfers[0][1].text == FIGURE_WITH_BASIS
    assert plan.transfers[0][1].recipient_ids == ("DASHA",)
    reply, = plan.replies
    assert (reply.speaker, reply.rule_ids, reply.response.content) == ("DASHA", ("R05",), answer)
    assert not plan.deliveries
    for rule_id in ("R02", "R04", "R08"):
        condition = adapter.input[rule_id]["condition"]["passport_rule"]
        assert "При каком условии" in condition
        assert "Что происходит" not in condition
        assert plan.decisions[rule_id][1].code == "NO_MATCH"
    source_check = adapter.input["R05"]["factual_context"]
    assert "Что происходит" not in adapter.input["R05"]["condition"]["passport_rule"]
    assert "самостоятельные предметы" in adapter.input["R05"]["condition"]["instruction"]
    assert "M06" in source_check["data"]["participant_sources"]
    text, character, _, context = adapter.character_input["DASHA"]
    assert text == FIGURE_WITH_BASIS
    assert "M06" not in {material["MaterialID"] for material in character["known_facts"]}
    assert not context["dialogue_history"]


def test_stud05_same_reaction_id_can_carry_an_opposite_decision():
    case = _student_case(5)
    positive = ("Лично Марине. Можно пока заложить вариант C: 10 000 рублей и 18 человеко-часов? "
                "Две мини-встречи и резюме только если завтра ответит согласием помощник.")
    negative = ("Лично Марине. Можно пока заложить вариант C: 10 000 рублей и 18 человеко-часов? "
                "Две мини-встречи и резюме проведём, даже если завтра помощник откажется.")
    managed = []
    for message, answer in [
        (positive, "Предварительно согласую расходы при условии, что завтра помощник подтвердит участие."),
        (negative, "Не согласую запуск встреч без подтверждения помощника."),
    ]:
        plan, adapter = _plan(case, message, decisions={
            "SCENARIO_CONTROL": ("CONTINUE", None),
            "SCENARIO_AUDIENCE": _audience((message, "MARINA")),
            "R02": _speakers("MARINA"),
            "R03": _speakers("MARINA"),
        }, replies={"MARINA": answer})
        assert not plan.ending
        assert adapter.character_input["MARINA"][0] == message
        reaction, = plan.replies
        managed.append(reaction)
    assert managed[0].rule_ids == managed[1].rule_ids == ("R02", "R03")
    assert "Предварительно согласую расходы при условии" in managed[0].response.content
    assert "Не согласую запуск" in managed[1].response.content


def test_stud05_addressed_status_leaves_dialogue_open_until_actual_final():
    case = _student_case(5)
    handoff = ("Лично Даниилу. Марина предварительно согласовала расходы. Две мини-встречи и резюме возможны, "
               "только если завтра помощник подтвердит участие. При отказе она согласовала памятку с обсуждением "
               "в общем канале.")
    response = ("Скажу группе, что встречи и резюме зависят от завтрашнего ответа. "
                "Если помощник откажется, будет памятка с обсуждением.")
    continuing, adapter = _plan(case, handoff, turn_id="6", decisions={
        "SCENARIO_CONTROL": ("CONTINUE", None),
        "SCENARIO_AUDIENCE": _audience((handoff, "DANIIL")),
        "R05": _speakers("DANIIL"),
    }, replies={"DANIIL": response})
    reaction, = continuing.replies
    assert reaction.speaker == "DANIIL" and reaction.response.content == response
    assert not continuing.ending
    assert "адресное поручение или передача сведений" in adapter.input["SCENARIO_CONTROL"]["condition"]["instruction"]
    _record_for_replanning(case[1], "6", handoff, continuing)

    final = ("Фиксирую окончательный итог обсуждения. При подтверждении помощника завтра рекомендую две мини-встречи "
             "и резюме, при отказе — памятку с обсуждением. Даниилу передал обе оговорки.")
    ended, adapter = _plan(case, final, turn_id="7", decisions={
        "SCENARIO_CONTROL": ("FINAL", None),
        "SCENARIO_AUDIENCE": ("NO_MATCH", None),
    })
    assert ended.ending == "FINAL"
    prior = adapter.input["SCENARIO_CONTROL"]["factual_context"]["state"]["prior_turns"]
    assert [turn["content_text"] for turn in prior] == [handoff, response]


def test_spec08_pending_address_clarification_blocks_automatic_end():
    first = "Получатель, я обновлю карточку. Возьмёте подготовку черновика без выпуска?"
    text = first + " Лично автору, подтвердите, что версия верная?"
    response = "Беру подготовку черновика. Для исполнения по-прежнему нужен внешний допуск."
    plan, adapter = _plan(_specialist_case(8), text, decisions={
        "SCENARIO_CONTROL": ("CONTINUE", None),
        "SCENARIO_AUDIENCE": _audience((first, "R_RECIPIENT")),
        "E01_HANDOVER": _speakers("R_RECIPIENT"),
        "E01_HANDOVER:confirmed:R_RECIPIENT": ("MATCH", None),
        "SCENARIO_CONTROL_AFTER_REPLIES": ("FINAL", None),
    }, replies={"R_RECIPIENT": response})
    assert not plan.ending and not plan.ending_after_replies
    assert "SCENARIO_CONTROL_AFTER_REPLIES" not in adapter.calls
    assert [item.response.content for item in plan.replies if item.speaker == "R_RECIPIENT"] == [response]
    assert any(item.speaker == FACILITATOR and item.recipients == ("assessee",) for item in plan.replies)
    assert set(adapter.character_input) == {"R_RECIPIENT"}
    assert adapter.character_input["R_RECIPIENT"][0] == first
