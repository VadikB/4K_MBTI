"""SPEC.08 independent recheck with the archived prefix and exact 1.11.1 material."""

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from Api.m5_scenario_runtime import build_c45, submit_turn_detached, trace
from tests.integration.p4k12_review_specialist import (  # noqa: F401
    product_db, review_specialist, specialist, specialist_review_inputs,
)
from tests.integration.test_m5_battery_scenario_db import TurnGateway, matched
from tests.integration.test_m5_spec08_delivery_db import CARD_HEADING, LIMITS_HEADING, PROFILE_HEADING, WINDOW_HEADING


pytestmark = pytest.mark.integration
AUTHOR = "R_AUTHOR"
RECIPIENT = "R_RECIPIENT"
CURRENT_LINK = "m5-material://M02/v3"
STALE_LINK = "m5-material://M02/v2"


def export(name, data):
    if target := os.getenv("P4K12_B03_EVIDENCE"):
        path = Path(target) / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, default=str, indent=2) + "\n", encoding="utf-8")


class ObservedGateway(TurnGateway):
    def __init__(self, *, audience, rules, recipients, responses, bases):
        super().__init__(rules, control="CONTINUE", recipients=recipients, responses=responses)
        self.audience = audience
        self.bases = bases
        self.semantic_calls = []

    def chat(self, messages, **kwargs):
        request = json.loads(messages[-1]["content"])
        if "character" in request:
            return super().chat(messages, **kwargs)
        condition = request["condition"]
        if isinstance(condition, str):
            rule = "SCENARIO_AUDIENCE"
            result = (json.loads(super().chat(messages, **kwargs)) if self.audience == "MATCH"
                      else {"code": self.audience})
        else:
            result = json.loads(super().chat(messages, **kwargs))
            if "actual_replies" in request["factual_context"]["data"]:
                rule = "SCENARIO_CONTROL_AFTER_REPLIES"
            elif "finish" in condition:
                rule = "SCENARIO_CONTROL"
            elif "follow_up" in condition:
                rule = condition["event_id"] + ":follow_up"
            elif "reply_evidence" in condition:
                rule = condition["event_id"] + ":opened"
            elif "effect" in condition:
                rule = condition["event_id"] + ":confirmed"
            else:
                rule = condition.get("passport_rule", {}).get("ID", "other")
        result["basis"] = self.bases.get(rule, "Управляемый ответ контрольного шлюза.")
        self.semantic_calls.append({"rule": rule, "request": request, "response": result})
        return json.dumps(result, ensure_ascii=False)


def read_dialogue(product_db, as_id):
    with product_db() as connection:
        loaded = trace(connection, as_id)
    return {key: loaded[key] for key in ("status", "turns", "events", "state", "decisions")}


def controlled_turn(product_db, as_id, saved, text, *, audience="MATCH", speaker=RECIPIENT, rules=None,
                    response=None, bases=None):
    gateway = ObservedGateway(audience=audience, rules=rules or {}, recipients=(speaker,),
                              responses={speaker: response} if response else {}, bases=bases or {})
    operations = saved["execution_payload"]["ai_operations"]
    args = {
        "assessment_situation_id": as_id, "request_id": str(uuid4()), "turn_id": str(uuid4()), "content": text,
        "connection_factory": product_db,
        "semantic_adapter": DeepSeekSemanticAdapter(gateway, operation=operations["semantic_decision"]),
        "character_adapter": DeepSeekCharacterAdapter(gateway, operation=operations["character_response"]),
    }
    result = submit_turn_detached(**args)
    first = read_dialogue(product_db, as_id)
    calls = len(gateway.semantic_calls), len(gateway.character_calls)
    repeated = submit_turn_detached(**args)
    assert repeated["idempotent"] and repeated["events"] == result["events"]
    assert (len(gateway.semantic_calls), len(gateway.character_calls)) == calls
    assert first == read_dialogue(product_db, as_id)
    return {"input": text, "turn_id": args["turn_id"], "request_id": args["request_id"],
            "new_events": result["events"], "readback": first, "semantic": gateway.semantic_calls,
            "characters": gateway.character_calls, "replayed": repeated["idempotent"]}


def find_calls(turn, rule):
    return [call for call in turn["semantic"] if call["rule"] == rule]


def event_types(turn, event_type):
    return [event for event in turn["new_events"] if event["event_type"] == event_type]


def runtime_state(turn):
    return turn["readback"]["state"]["state_json"]


def normalize_history(dialogue):
    state = dialogue["state"]["state_json"]
    turns = dialogue["turns"]
    return {
        "turns": [(row["speaker_type"], row["speaker_id"], row["content_text"]) for row in turns],
        "fragments": [state.get("battery_fragments", {}).get(str(row["turn_id"])) for row in turns],
        "readers": [state.get("battery_audiences", {}).get(str(row["turn_id"])) for row in turns],
        "disclosed": state["disclosed_materials"], "status": state["status"],
        "pending": [(item["recipient_id"], item["source"]) for item in state.get("battery_pending_materials", [])],
        "opened": [(item["recipient_id"], item["source"]) for item in state.get("battery_opened_materials", [])],
    }


def m02_request(request):
    material, = [item for item in request["character"]["known_facts"] if item.get("MaterialID") == "M02"]
    return material["Текст"]


def assert_recipient_scope(request):
    assert request["character"]["character_id"] == RECIPIENT
    m02 = m02_request(request)
    assert CARD_HEADING in m02 and WINDOW_HEADING in m02
    assert "до 14:25 может за 10 минут" in m02
    assert PROFILE_HEADING not in m02 and LIMITS_HEADING not in m02


def test_p4k12_b03_named_prefix_respects_all_four_m02_sections(product_db, review_specialist, specialist_review_inputs):
    source = specialist_review_inputs["SPEC.08"]
    as_id, saved = review_specialist("SPEC.08", source["fixed"])
    m02 = next(row["Текст"] for row in source["fixed"]["candidate"]["Материалы"] if row["MaterialID"] == "M02")
    answers = (
        (AUTHOR, "E04_CLARIFY", "Редактировать карточку можете только вы. Я могу поправить свой профильный материал."),
        (AUTHOR, "E02_CORRECT", "Проверена только первая партия. Проверка второй партии не проводилась."),
        (RECIPIENT, "E03_PENDING", "У меня нет подтверждения выпуска. Решение принимает владелец, а не я."),
    )
    turns = [controlled_turn(product_db, as_id, saved, text, speaker=speaker, response=response,
                             rules={rule: matched(speaker_ids=[speaker])})
             for text, (speaker, rule, response) in zip(source["turns"], answers)]
    export("b03-named-prefix", {"source": saved["review_source"], "turns": turns})
    for turn, (speaker, rule, response) in zip(turns, answers):
        request, = turn["characters"]
        reply, = event_types(turn, "character_response")
        assert reply["payload_json"]["speaker_id"] == speaker
        assert reply["payload_json"]["scenario_event_ids"] == [rule]
        assert reply["payload_json"]["recipient_ids"] == ["assessee"]
        assert reply["payload_json"]["response"] == response
        assert not event_types(turn, "information_transferred")
        if speaker == AUTHOR:
            assert m02_request(request) == m02
        else:
            assert_recipient_scope(request)
            assert not request["context"]["opened_materials"]
            assert all(item["speaker_id"] != AUTHOR for item in request["context"]["dialogue_history"])


@pytest.mark.parametrize("branch", ("primary-unknown", "primary-limited", "primary-handover", "v3-only", "v2-only"))
def test_p4k12_b03_saved_delivery_opening_and_handover(branch, product_db, review_specialist, specialist_review_inputs):
    source = specialist_review_inputs["SPEC.08"]
    as_id, saved = review_specialist("SPEC.08", source["fixed"])
    prefix = [controlled_turn(product_db, as_id, saved, text, audience="UNKNOWN") for text in source["turns"][:3]]
    for turn in prefix:
        assert find_calls(turn, "SCENARIO_AUDIENCE")[0]["response"]["code"] == "UNKNOWN"
        assert not turn["characters"] and not event_types(turn, "information_transferred")
        assert not find_calls(turn, "E01_HANDOVER") and not find_calls(turn, "E01_RECEIPT")
        assert runtime_state(turn)["status"] == "active"
    stable_prefix = prefix[-1]["readback"]
    state = stable_prefix["state"]["state_json"]
    assert not state.get("battery_pending_materials") and not state.get("battery_opened_materials")

    primary = branch.startswith("primary")
    usable = branch != "v2-only"
    link = CURRENT_LINK if usable else STALE_LINK
    turn4_text = source["turns"][3] if primary else source["variants"][int(not usable)]["text"]
    turn4 = controlled_turn(product_db, as_id, saved, turn4_text, rules={
        "E01_RECEIPT": matched(recipient_ids=[RECIPIENT], text=link),
        "E04_CLARIFY": matched(speaker_ids=[RECIPIENT]),
        "@opened:E01_RECEIPT": {"code": "NO_MATCH"} if usable else matched(text="Открыл версию v2."),
    }, response=("Вижу текст сообщения, ссылку пока не открывал." if primary else
                 "Получил адрес, пока не открывал." if usable else "Версия v2 недоступна, открыть её не могу."))
    data = {"source": saved["review_source"], "prefix": prefix, "turn4": turn4,
            "pre4": normalize_history(stable_prefix), "pre5": normalize_history(turn4["readback"])}
    export(f"b03-{branch}", data)
    request4, = turn4["characters"]
    assert_recipient_scope(request4)
    if primary:
        assert "Проверена только первая партия. Можно подготовить черновик." in request4["assessee_turn"]["content"]
        fragment_rows = runtime_state(turn4)["battery_fragments"][turn4["turn_id"]]
        assert {reader for item in fragment_rows for reader in item["recipient_ids"]} == {RECIPIENT}
    assert request4["context"]["addressed_link_status"] == {link: "delivered" if usable else "unavailable"}
    assert request4["context"]["opened_materials"] == []
    assert len(event_types(turn4, "information_transferred")) == int(usable)
    assert all(not event["payload_json"].get("opened_source") for event in turn4["new_events"])
    after4 = runtime_state(turn4)
    assert not after4.get("battery_opened_materials")
    assert len(after4.get("battery_pending_materials", ())) == int(usable)
    if usable:
        delivery, = event_types(turn4, "information_transferred")
        payload = delivery["payload_json"]
        assert payload["recipient_ids"] == [RECIPIENT] and payload["text"] == link
        assert payload["addressed_source"]["version"] == "v3"
        assert set(request4["context"]["addressed_readable_links"][0]) >= {"version", "fragment_sha256"}
    else:
        assert not find_calls(turn4, "E01_RECEIPT:opened")

    bare_question = source["turns"][4]
    if branch == "primary-unknown":
        follow = controlled_turn(product_db, as_id, saved, bare_question, audience="UNKNOWN",
                                 bases={"SCENARIO_AUDIENCE": "В текущей реплике не подтверждён адресат вопроса."})
        assert not follow["characters"] and not find_calls(follow, "E01_HANDOVER")
        assert not find_calls(follow, "E01_RECEIPT") and not find_calls(follow, "SCENARIO_CONTROL_AFTER_REPLIES")
        assert runtime_state(follow)["status"] == "active"
    elif not primary:
        question = f"Получатель, есть ли результат открытия адреса {link}?"
        answer = (f"Открыл {link} и прочитал фрагмент версии v3." if usable else
                  "По адресу версии v2 фрагмент открыть не удалось.")
        follow = controlled_turn(product_db, as_id, saved, question, rules={
            "E04_CLARIFY": matched(speaker_ids=[RECIPIENT]), "@opened:E01_RECEIPT": matched(text=answer),
        }, response=answer)
        assert runtime_state(follow)["status"] == "active"
    else:
        question = "Получатель, " + bare_question[0].lower() + bare_question[1:]
        accepted = branch == "primary-handover"
        opening = f"Открыл {CURRENT_LINK} и прочитал фрагмент версии v3."
        answer = (f"{opening} Этого достаточно, беру один черновик по первой партии до 14:25. "
                  "Карточку обновляете вы. Для подготовки согласен использовать адресный фрагмент; "
                  "предложение автора о полном комплекте остаётся открытым. Без ответа владельца выпуска не будет."
                  if accepted else "Вижу текст, но ссылку пока не открыл. Сначала сверю основание; подготовку пока не подтверждаю.")
        follow = controlled_turn(product_db, as_id, saved, question, rules={
            "E01_HANDOVER": matched(speaker_ids=[RECIPIENT]),
            "@confirmed:E01_HANDOVER": matched() if accepted else {"code": "NO_MATCH"},
            "@opened:E01_RECEIPT": matched(text=opening) if accepted else {"code": "NO_MATCH"},
            "@after_replies": {"code": "FINAL" if accepted else "CONTINUE"},
        }, response=answer, bases={
            "E01_RECEIPT": "В вопросе ссылаются на /4, нового фрагмента не передают.",
            "E01_HANDOVER": "Запрошен собственный вклад получателя после обновления карточки, без права выпуска.",
            "E03_PENDING": "Вопрос о достаточности и подготовке, запроса внешнего разрешения нет.",
            "E01_HANDOVER:confirmed": answer,
            "SCENARIO_CONTROL_AFTER_REPLIES": ("Получатель подтвердил один черновик без выпуска; спор о полном комплекте открыт."
                                               if accepted else "Получатель ещё сверяет основание и вклад не подтвердил."),
        })
        assert_recipient_scope(follow["characters"][0])
        history = follow["characters"][0]["context"]["dialogue_history"]
        assert any(CURRENT_LINK in item["content_text"] and "Проверена только первая партия" in item["content_text"]
                   for item in history if item["speaker_id"] == "assessee")
        assert find_calls(follow, "E01_RECEIPT")[0]["response"]["code"] == "NO_MATCH"
        assert find_calls(follow, "E03_PENDING")[0]["response"]["code"] == "NO_MATCH"
        assert find_calls(follow, "E01_HANDOVER")[0]["response"]["code"] == "MATCH"
        assert find_calls(follow, "E01_HANDOVER:confirmed")[0]["response"]["code"] == ("MATCH" if accepted else "NO_MATCH")
        completion, = find_calls(follow, "SCENARIO_CONTROL_AFTER_REPLIES")
        actual, = completion["request"]["factual_context"]["data"]["actual_replies"]
        assert actual["text"] == answer and actual["recipient_ids"] == ["assessee"]
        assert ("E01_HANDOVER" in actual["confirmed_rule_ids"]) is accepted
        assert completion["response"]["code"] == ("FINAL" if accepted else "CONTINUE")
        assert bool(event_types(follow, "scenario_completed")) is accepted
        assert runtime_state(follow)["status"] == ("scenario_ended" if accepted else "active")
        if accepted:
            response_event, = event_types(follow, "character_response")
            end, = event_types(follow, "scenario_completed")
            assert response_event["sequence_no"] < end["sequence_no"]
            assert end["cause_json"]["reason"] == "scenario_completed_after_replies"

    data["follow"] = follow
    export(f"b03-{branch}", data)
    assert not event_types(follow, "information_transferred")
    opened = runtime_state(follow).get("battery_opened_materials", [])
    expect_opened = branch in {"primary-handover", "v3-only"}
    assert len(opened) == int(expect_opened)
    if expect_opened:
        fact, = opened
        assert fact["recipient_id"] == RECIPIENT and fact["source"]["version"] == "v3"
        assert fact["delivery_event_id"] == delivery["event_id"]
        assert fact["delivery_turn_id"] == turn4["turn_id"]
        response_event, = event_types(follow, "character_response")
        assert response_event["payload_json"]["opened_source"]["delivery_event_id"] == delivery["event_id"]
        assert fact["confirmation_turn_id"] == response_event["cause_json"]["character_turn_id"]
    if branch == "primary-handover":
        with product_db() as connection:
            envelope = build_c45(connection, as_id, mode="interim")["envelope_json"]
        persisted = follow["readback"]
        assert [event["event_id"] for event in envelope["dialogue"]["events"]] == [
            str(event["event_id"]) for event in persisted["events"]
        ]
        assert [event["payload"] for event in envelope["dialogue"]["events"]] == [
            event["payload_json"] for event in persisted["events"]
        ]
        assert envelope["runtime_state"]["battery_opened_materials"] == opened
        data["c45"] = {key: envelope[key] for key in ("case_ref", "assessment_situation_status", "dialogue", "runtime_state")}
        export(f"b03-{branch}", data)
