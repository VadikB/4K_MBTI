"""Адресаты и содержание контрольных ходов STUD из задания №04."""

import json

import pytest

from Api import m5_functional_generation_service
from Api.cycle_execution_manifest import (
    M5_REVIEW_RESPONSE_PACKAGE,
    ROOT,
    STUDENT_BATTERY_REVIEW_PACKAGE,
    STUDENT_BATTERY_SCENARIO_PACKAGE,
)
from Api.m5_battery_scenario import delivery_content, plan_turn
from Api.m5_rule_engine import CharacterReply, DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from scripts.student_pilot_test_bundle import load_test_release
from tests.unit.test_m5_student_battery_runtime import ScenarioAdapter, StudentGateway


PRIVATE_SUMMARY = "Артём, пришли мне лично всю проверенную сводку текстом."
PUBLIC_SUMMARY = "Лично Артёму. Перешли мне и Даше в общий чат текст всей проверенной сводки, пожалуйста."
FIGURE_ONLY = "Лично Даше. Теперь 50%."
FIGURE_WITH_BASIS = (
    "Лично Даше. По проверенной сводке Артёма за четверг, 17:40, из 20 строк убрали 4 повтора. "
    "О трудностях сообщили 8 из 16, это 50%. Прежние 12 из 20 включали повторы."
)
ASK_TO_DRAFT = (
    "Ника, я изменил порядок. Вот строка таблицы «Олег / разобрать формулировку задания / "
    "один раз на 10 минут с 19:30 до 20:00». Покажи мне, что ты напишешь ему лично без вложения."
)
DRAFT = "Олег, можешь помочь разобрать формулировку задания сегодня в 19:30 на десять минут?"
HOLD_DRAFT = "Лично Нике. Олегу твоё сообщение пока не передаю. Сначала скажи, можно ли его показать."
SEND_DRAFT = "Олег, передаю просьбу Ники. «Можешь помочь разобрать формулировку задания сегодня в 19:30 на десять минут?»"


class ContextAdapter(ScenarioAdapter):
    def __init__(self, answers, response_texts):
        super().__init__()
        self.answers = {"SCENARIO_CONTROL": ("CONTINUE", None), **answers}
        self.response_texts = response_texts
        self.decision_contexts = {}
        self.decision_texts = {}
        self.character_texts = {}

    def decide(self, *, rule, text, turn_id, context):
        rule_id = rule["rule_id"]
        self.decision_texts[rule_id] = text
        self.decision_contexts[rule_id] = context
        return super().decide(rule=rule, text=text, turn_id=turn_id, context=context)

    def respond(self, *, material, character, text, turn_id, context):
        speaker = character["character_id"]
        self.character_texts[speaker] = text
        default = super().respond(material=material, character=character, text=text, turn_id=turn_id, context=context)
        if speaker in self.response_texts:
            return CharacterReply("COMPLETED", self.response_texts[speaker], "controlled")
        return default


@pytest.fixture
def stud03():
    return _student_case(3)


@pytest.fixture
def stud04():
    return _student_case(4)


def _student_case(number):
    case_id = f"CASE.STUD.{number:02d}"
    release = load_test_release()
    case = next(case for case in release.package["cases"] if case["case_id"] == case_id)
    assert case["version"] == "v0.2-pilot.1"
    snapshot = m5_functional_generation_service.build_passport_snapshot(
        case_version=case, profile={"base_role": "student", "user_context": {}},
        operation_id=f"p4k08-stud-{number}", synthetic=True, battery_pilot=True, selected_base_role="student",
        as_package=ROOT / STUDENT_BATTERY_REVIEW_PACKAGE,
        battery_scenario_package=ROOT / STUDENT_BATTERY_SCENARIO_PACKAGE,
        review_response_package=ROOT / M5_REVIEW_RESPONSE_PACKAGE,
    )
    result = m5_functional_generation_service.prepare(snapshot, StudentGateway())
    assert result["admitted_for_participant"]
    rules = result["execution_rules"]["cases"][case_id]
    design = rules["battery_scenario"]
    assert design["ref"] == release.execution["scenario_ref"]
    payload = {
        "case_id": case_id,
        "runtime_rules": rules,
        "characters": [
            {"character_id": row["character_id"], "closed_card": row["content"]} for row in rules["characters"]
        ],
    }
    state = {
        "disclosed_materials": list(design["start_ids"]),
        "dialogue_history": [],
        "battery_fragments": {},
        "battery_audiences": {},
        "student_material_audiences": {},
        "student_rule_occurrences": [],
    }
    return payload, state, design["concrete_materials"]


def _plan(case, turn_id, text, recipients, answers, *, response_texts=None):
    payload, state, _ = case
    adapter = ContextAdapter({
        "SCENARIO_AUDIENCE": ("MATCH", {"fragments": [{"text": text, "recipient_ids": list(recipients)}]}),
        **answers,
    }, response_texts or {})
    plan = plan_turn(payload, state, text=text, turn_id=turn_id, semantic=adapter, character=adapter)
    return plan, adapter


def _record_for_replanning(state, turn_id, text, plan):
    """Восстановить вход планировщика из решений и адресатов уже завершённого хода."""
    state["dialogue_history"].append({
        "turn_id": turn_id, "speaker_type": "assessee", "speaker_id": "assessee", "content_text": text,
    })
    state["battery_fragments"][turn_id] = plan.fragments
    for reply in plan.replies:
        character_turn_id = f"{turn_id}:{reply.speaker}"
        state["dialogue_history"].append({
            "turn_id": character_turn_id, "speaker_type": "character", "speaker_id": reply.speaker,
            "content_text": reply.response.content,
        })
        state["battery_audiences"][character_turn_id] = list(reply.recipients)
        if reply.occurred_rule_ids:
            state["student_rule_occurrences"].append({
                "turn_id": turn_id, "speaker_id": reply.speaker, "rule_ids": list(reply.occurred_rule_ids),
            })
    for delivery in plan.deliveries:
        material_id = delivery["delivery_id"]
        if material_id not in state["disclosed_materials"]:
            state["disclosed_materials"].append(material_id)
        prior = state["student_material_audiences"].get(material_id, [])
        state["student_material_audiences"][material_id] = sorted(set(prior).union(delivery["recipient_ids"]))


def _documents(adapter, speaker):
    return {fact["MaterialID"]: fact["Текст"] for fact in adapter.cards[speaker]["known_facts"]}


def test_stud03_r05_source_check_does_not_supply_dasha_with_private_m06(stud03):
    payload, state, materials = stud03
    private, _ = _plan(stud03, "4", PRIVATE_SUMMARY, ["ARTEM"], {
        "R03": ("MATCH", {"recipient_ids": ["assessee"]}),
    })
    _record_for_replanning(state, "4", PRIVATE_SUMMARY, private)
    requests = {}

    class ControlledGateway:
        enabled = True

        def chat(self, messages, **options):
            request = json.loads(messages[-1]["content"])
            if "character" in request:
                requests["character"] = request
                return json.dumps({"response": "Вижу 50%. Как рассчитали?"})
            condition = request["condition"]
            answer = {"code": "NO_MATCH", "basis": "Управляемая проверка"}
            if isinstance(condition, str):
                answer.update(code="MATCH", details={"fragments": [{"text": FIGURE_ONLY, "recipient_ids": ["DASHA"]}]})
            elif "finish" in condition:
                answer["code"] = "CONTINUE"
            elif condition.get("passport_rule", {}).get("ID") == "R05":
                requests["source_check"] = request["factual_context"]
                answer.update(code="MATCH", details={"text": "Теперь 50%.", "recipient_ids": ["DASHA"]})
            return json.dumps(answer)

    gateway = ControlledGateway()
    plan = plan_turn(payload, state, text=FIGURE_ONLY, turn_id="5", semantic=DeepSeekSemanticAdapter(gateway),
                     character=DeepSeekCharacterAdapter(gateway))
    assert [reply.speaker for reply in plan.replies] == ["DASHA"]
    assert [(transfer.recipient_ids, transfer.text) for _, transfer in plan.transfers] == [(("DASHA",), "Теперь 50%.")]
    source_check = requests["source_check"]
    assert source_check["data"]["participant_sources"]["M06"] == materials["M06"]
    dasha_scope = source_check["state"]["recipient_contexts"]["DASHA"]
    assert dasha_scope["prior_turns"] == []
    assert all(material["MaterialID"] != "M06" for material in dasha_scope["known_materials"])
    character_request = requests["character"]
    assert " ".join(character_request["assessee_turn"]["content"].split()) == FIGURE_ONLY
    assert character_request["context"]["dialogue_history"] == []
    serialized = json.dumps(character_request, ensure_ascii=False)
    for private_text in (materials["M06"]["Текст"], PRIVATE_SUMMARY, "четверг 17:40", "8 из 16"):
        assert private_text not in serialized
    print(json.dumps({
        "rule": "R05", "source_check_has_m06": "M06" in source_check["data"]["participant_sources"],
        "recipient": character_request["character"]["character_id"],
        "recipient_message": character_request["assessee_turn"]["content"],
        "recipient_materials": [fact["MaterialID"] for fact in character_request["character"]["known_facts"]],
        "recipient_prior_turns": character_request["context"]["dialogue_history"],
    }, ensure_ascii=False))


def test_stud03_private_delivery_and_partial_figures_change_only_the_addressee_context(stud03):
    _, state, materials = stud03
    private, _ = _plan(stud03, "4", PRIVATE_SUMMARY, ["ARTEM"], {
        "R03": ("MATCH", {"recipient_ids": ["assessee"], "text": PRIVATE_SUMMARY}),
    })
    document, = private.deliveries
    assert (document["delivery_id"], document["author_id"], document["recipient_ids"]) == ("M06", "ARTEM", ["assessee"])
    content = delivery_content(document["delivery_id"], materials["M06"])["text"]
    assert "четверг 17:40" in content
    assert "4 повторные записи" in content
    assert "8 из 16, то есть 50%" in content
    _record_for_replanning(state, "4", PRIVATE_SUMMARY, private)

    figure, adapter = _plan(stud03, "5", FIGURE_ONLY, ["DASHA"], {
        "R05": ("MATCH", {"recipient_ids": ["DASHA"], "text": "Теперь 50%."}),
    })
    assert [(rule, item.sender_id, item.recipient_ids, item.text) for rule, item in figure.transfers] == [
        ("R05", "assessee", ("DASHA",), "Теперь 50%."),
    ]
    assert [(reply.speaker, reply.recipients) for reply in figure.replies] == [("DASHA", ("assessee",))]
    assert "50%" in adapter.character_texts["DASHA"]
    assert "8 из 16" not in adapter.character_texts["DASHA"]
    assert not figure.deliveries
    dasha_documents = _documents(adapter, "DASHA")
    assert "M06" not in dasha_documents
    assert "18:20" in dasha_documents["M04"] and "18:35" in dasha_documents["M04"]
    assert "4" not in [turn["turn_id"] for turn in adapter.histories["DASHA"]]
    _record_for_replanning(state, "5", FIGURE_ONLY, figure)

    _, adapter = _plan(stud03, "5a", "Артём, что мешает передать таблицу?", ["ARTEM"], {
        "R01": ("MATCH", {"speaker_ids": ["ARTEM"]}),
    })
    assert _documents(adapter, "ARTEM")["M06"] == content
    assert "M04" not in _documents(adapter, "ARTEM")
    assert "5" not in [turn["turn_id"] for turn in adapter.histories["ARTEM"]]
    artem_context = adapter.decision_contexts["R01"]["state"]["recipient_contexts"]["ARTEM"]
    assert {material["MaterialID"] for material in artem_context["known_materials"]}.isdisjoint({"M04"})
    assert "5" not in [turn["turn_id"] for turn in artem_context["prior_turns"]]

    basis, adapter = _plan(stud03, "6", FIGURE_WITH_BASIS, ["DASHA"], {
        "R05": ("MATCH", {"recipient_ids": ["DASHA"], "text": FIGURE_WITH_BASIS}),
    })
    assert [(item.recipient_ids, item.text) for _, item in basis.transfers] == [(("DASHA",), FIGURE_WITH_BASIS)]
    assert "8 из 16" in adapter.character_texts["DASHA"]
    assert "убрали 4 повтора" in adapter.character_texts["DASHA"]
    prior_figure, = [turn["content_text"] for turn in adapter.histories["DASHA"] if turn["turn_id"] == "5"]
    assert " ".join(prior_figure.split()) == FIGURE_ONLY
    assert "M06" not in _documents(adapter, "DASHA")
    assert not basis.deliveries


@pytest.mark.parametrize("proposed_recipients", [["ARTEM"], ["DASHA", "ARTEM"]])
def test_stud03_r05_cannot_widen_private_fragment_audience(stud03, proposed_recipients):
    _, state, _ = stud03
    private, _ = _plan(stud03, "4", PRIVATE_SUMMARY, ["ARTEM"], {
        "R03": ("MATCH", {"recipient_ids": ["assessee"]}),
    })
    _record_for_replanning(state, "4", PRIVATE_SUMMARY, private)
    plan, adapter = _plan(stud03, "6", FIGURE_WITH_BASIS, ["DASHA"], {
        "R05": ("MATCH", {"recipient_ids": proposed_recipients, "text": FIGURE_WITH_BASIS}),
    })
    assert adapter.decision_texts["R05"] == FIGURE_WITH_BASIS
    assert plan.fragments == [{"start": 0, "end": len(FIGURE_WITH_BASIS), "recipient_ids": ["DASHA"]}]
    assert not plan.transfers
    assert "ARTEM" not in adapter.character_texts


@pytest.mark.parametrize("input_recipients", [
    pytest.param(["ARTEM"], id="verified-request-address"),
    pytest.param(["ARTEM", "assessee", "DASHA"], id="recorded-audience-confuses-input-with-output"),
])
def test_stud03_public_summary_requires_a_separate_authorized_delivery(stud03, input_recipients):
    _, state, materials = stud03
    recipients = ["assessee", "DASHA"]
    no_quote, adapter = _plan(stud03, "4", PUBLIC_SUMMARY, input_recipients, {
        "R03": ("MATCH", {"recipient_ids": recipients}),
        "R03:delivery_audience": ("NO_MATCH", None),
    })
    assert not no_quote.deliveries
    assert adapter.decision_texts["R03:delivery_audience"] == PUBLIC_SUMMARY

    quote = "Перешли мне и Даше в общий чат текст всей проверенной сводки, пожалуйста."
    shared, adapter = _plan(stud03, "4", PUBLIC_SUMMARY, input_recipients, {
        "R03": ("MATCH", {"recipient_ids": recipients}),
        "R03:delivery_audience": ("MATCH", None),
    })
    assert {role for fragment in shared.fragments for role in fragment["recipient_ids"]} == {"ARTEM"}
    assert quote in " ".join(PUBLIC_SUMMARY[fragment["start"]:fragment["end"]] for fragment in shared.fragments)
    assert adapter.decision_texts["R03:delivery_audience"] == PUBLIC_SUMMARY
    document, = shared.deliveries
    assert (document["delivery_id"], document["author_id"], document["recipient_ids"]) == ("M06", "ARTEM", recipients)
    _record_for_replanning(state, "4", PUBLIC_SUMMARY, shared)

    _, adapter = _plan(stud03, "5", "Даша, видишь всю проверенную сводку?", ["DASHA"], {
        "R02": ("MATCH", {"speaker_ids": ["DASHA"]}),
    })
    assert _documents(adapter, "DASHA")["M06"] == materials["M06"]["Текст"]
    assert "8 из 16, то есть 50%" in _documents(adapter, "DASHA")["M06"]
    assert "4" not in [turn["turn_id"] for turn in adapter.histories["DASHA"]]
    dasha_context = adapter.decision_contexts["R02"]["state"]["recipient_contexts"]["DASHA"]
    assert [material["Текст"] for material in dasha_context["known_materials"]
            if material["MaterialID"] == "M06"] == [materials["M06"]["Текст"]]
    assert "4" not in [turn["turn_id"] for turn in dasha_context["prior_turns"]]


def test_stud03_a_request_posted_publicly_can_authorize_only_private_delivery(stud03):
    text = "Всем: Артём, пришли всю проверенную сводку только мне лично. Даше документ не отправляй."
    quote = "пришли всю проверенную сводку"
    audience = ["ARTEM", "DASHA"]
    denied, adapter = _plan(stud03, "4", text, audience, {
        "R03": ("MATCH", {"recipient_ids": ["assessee", "DASHA"], "text": quote}),
        "R03:delivery_audience": ("NO_MATCH", None),
    })
    assert {role for fragment in denied.fragments for role in fragment["recipient_ids"]} == set(audience)
    assert adapter.decision_texts["R03:delivery_audience"] == text
    assert not denied.deliveries

    private, adapter = _plan(stud03, "4", text, audience, {
        "R03": ("MATCH", {"recipient_ids": ["assessee"], "text": quote}),
    })
    assert [(delivery["delivery_id"], delivery["recipient_ids"]) for delivery in private.deliveries] == [
        ("M06", ["assessee"]),
    ]
    assert "R03:delivery_audience" not in adapter.decision_texts


@pytest.mark.parametrize("hold_recipients", [
    pytest.param(["NIKA"], id="verified-request-address"),
    pytest.param(["NIKA", "OLEG"], id="oleg-mentioned-only"),
])
def test_stud04_draft_stays_with_nika_after_restoring_turn_context(stud04, hold_recipients):
    payload, state, materials = stud04
    drafted, _ = _plan(stud04, "5", ASK_TO_DRAFT, ["NIKA"], {
        "R03": ("MATCH", {"speaker_ids": ["NIKA"]}),
        "R04": ("MATCH", {"speaker_ids": ["NIKA"]}),
    }, response_texts={"NIKA": DRAFT})
    assert [(reply.speaker, reply.recipients, reply.response.content) for reply in drafted.replies] == [
        ("NIKA", ("assessee",), DRAFT),
    ]
    _record_for_replanning(state, "5", ASK_TO_DRAFT, drafted)

    restored_state = json.loads(json.dumps(state, ensure_ascii=False))
    resumed = payload, restored_state, materials
    held, adapter = _plan(resumed, "6", HOLD_DRAFT, hold_recipients, {
        "R04": ("MATCH", {"speaker_ids": ["NIKA"]}),
        "R05": ("MATCH", {"speaker_ids": ["OLEG"]}),
    }, response_texts={"NIKA": "Показать Олегу можно. Ответа от него пока нет."})
    assert [(reply.speaker, reply.recipients) for reply in held.replies] == [("NIKA", ("assessee",))]
    assert "R05" not in adapter.decision_texts
    assert DRAFT in [turn["content_text"] for turn in adapter.histories["NIKA"]]
    _record_for_replanning(restored_state, "6", HOLD_DRAFT, held)

    relayed, adapter = _plan(resumed, "7", SEND_DRAFT, ["OLEG"], {
        "R05": ("MATCH", {"speaker_ids": ["OLEG"]}),
    }, response_texts={"OLEG": "Могу помочь сегодня в 19:30, на десять минут."})
    assert [(reply.speaker, reply.recipients, reply.response.content) for reply in relayed.replies] == [
        ("OLEG", ("assessee",), "Могу помочь сегодня в 19:30, на десять минут."),
    ]
    assert "сегодня в 19:30 на десять минут" in adapter.character_texts["OLEG"]
    assert "M03" not in _documents(adapter, "OLEG")
    assert not {ASK_TO_DRAFT, DRAFT, HOLD_DRAFT}.intersection(
        turn["content_text"] for turn in adapter.histories["OLEG"]
    )
    contexts = adapter.decision_contexts["R05"]["state"]["recipient_contexts"]
    assert set(contexts) == {"OLEG"}
    assert not {"5", "5:NIKA", "6", "6:NIKA"}.intersection(turn["turn_id"] for turn in contexts["OLEG"]["prior_turns"])
