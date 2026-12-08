"""SPEC.08 paired controls over persisted C-34 and addressed Dialogue."""

import json
from hashlib import sha256
from uuid import uuid4

import pytest

from Api.m5_battery_preparation import prepare_next
from Api.m5_scenario_runtime import build_c45, trace, transition
from tests.integration.test_m5_battery_scenario_db import ids, matched, prepare_and_start, specialist, submit
from tests.integration.test_m5_battery_v04_db import CURRENT_FRAGMENT, SPEC08_LINK, export, start_case, v04
from tests.integration.test_m5_spec08_delivery_db import DeliveryGateway, RECIPIENT, recipient_turn
from tests.integration.test_m10_product_path_db import product_db


pytestmark = pytest.mark.integration
FRAGMENT = "Ручная сверка 24 записей, без проверки автозапуска"
OPENING = "Теперь открыл ту ссылку на версию 4, которую вы мне прислали, и прочитал фрагмент."
QUESTION = "Вы уже открыли ранее присланную ссылку?"


class ReadbackGateway(DeliveryGateway):
    def __init__(self, *, title=None, version="4", repair=True):
        super().__init__()
        self.title = title
        self.version = version
        self.repair_defect = repair

    def chat_with_trace(self, messages, **kwargs):
        response = super().chat_with_trace(messages, **kwargs)
        routing = kwargs["routing_key"]
        if ":generation:" not in routing:
            return response
        candidate = json.loads(response.content)
        repairing = ":repair:" in routing and self.repair_defect
        version = "rev-4" if repairing and self.version == "ред 4" else self.version
        for row in candidate["Материалы"]:
            if row["MaterialID"] == "M02":
                row["Текст"] = (row["Текст"].replace("Версия: 4", f"Версия: {version}")
                               .replace(SPEC08_LINK, f"m5-material://M02/{version}")
                               .replace(CURRENT_FRAGMENT, FRAGMENT))
            if row["MaterialID"] == self.title and not repairing:
                row["Название"] = FRAGMENT
        response.content = json.dumps(candidate, ensure_ascii=False)
        self.generation_io[-1]["raw_response"] = response.content
        return response


def knowledge(request):
    return request["character"]["known_facts"], request["context"].get("opened_materials", [])


def knows_fragment(request):
    return FRAGMENT in json.dumps(knowledge(request), ensure_ascii=False)


@pytest.mark.parametrize("title,repair", [(None, True), ("M02", True), ("M03", True), ("M02", False), ("M03", False)])
def test_spec08_initial_titles_are_guarded(product_db, v04, title, repair):
    cycle, session = start_case(product_db, v04[0][0], 8)
    gateway = ReadbackGateway(title=title, repair=repair)
    if repair:
        as_id, saved = prepare_and_start(product_db, cycle, session, gateway)
        run = saved["execution_payload"]["ai_operations"]["functional_personalization"]
        recipient = recipient_turn(product_db, as_id)
        author = recipient_turn(product_db, as_id, recipient="R_AUTHOR")
        export(f"ecd-title-{title or 'normal'}-repaired.json", {"generation": gateway.generation_io,
               "recipient": recipient, "author": author, "server": run["tester"]["aggregation"], "repair": run.get("repair")})
        assert not knows_fragment(recipient) and knows_fragment(author)
        assert "актуальная версия — 4" in json.dumps(knowledge(recipient), ensure_ascii=False)
        assert len(gateway.generation_io) == (2 if title else 1)
        if title:
            failure, = run["repair"]["original_tester"]["aggregation"]["deterministic_failures"]
            assert failure["path"] == f"candidate_as/Материалы/{title}/Название"
    else:
        result = prepare_next(product_db, cycle_id=str(cycle["cycle_id"]), assessment_situation_id=str(uuid4()),
                              actor=99, gateway=gateway)
        export(f"ecd-title-{title}-rejected.json", {"generation": gateway.generation_io, "preparation": result})
        assert result["status"] == "preparation_rejected" and len(gateway.generation_io) == 2
        assert not result.get("execution_payload") and not any(body.get("review_dispatch") for _, _, body in gateway.calls)


@pytest.mark.parametrize("sent,selected,passes", [
    ("m5-material://M02/3", "m5-material://M02/3", False),
    ("m5-material://M02/40", "m5-material://M02/40", False),
    ("m5-material://M02/40", SPEC08_LINK, False),
    (SPEC08_LINK, SPEC08_LINK, True),
    (FRAGMENT, FRAGMENT, True),
])
def test_spec08_uses_the_complete_address_in_the_addressed_turn(product_db, v04, sent, selected, passes):
    cycle, session = start_case(product_db, v04[0][0], 8)
    as_id, _ = prepare_and_start(product_db, cycle, session, ReadbackGateway())
    before = recipient_turn(product_db, as_id)
    text = f"Получатель, направляю «{sent}», посмотрите."
    events, delivered_to = submit(product_db, as_id, text, {
        "E04_CLARIFY": matched(speaker_ids=[RECIPIENT]),
        "E01_RECEIPT": matched(recipient_ids=[RECIPIENT], text=selected), "@confirmed:E01_RECEIPT": matched(),
        "@opened:E01_RECEIPT": matched(text=OPENING),
    }, recipients=(RECIPIENT,), responses={RECIPIENT: OPENING if sent != FRAGMENT else "Получил этот текст."}, replay=True)
    after = recipient_turn(product_db, as_id, "Что получено?")
    with product_db() as connection:
        got = trace(connection, as_id)
    received = knows_fragment(after) or any(FRAGMENT in row["content_text"] for row in after["context"]["dialogue_history"])
    label = "quote" if sent == FRAGMENT else "valid" if passes else "invalid-full" if sent == selected else "invalid-shortened"
    export(f"ecd-address-{label}.json", {"turn": text, "extracted": selected, "events": events, "before": before,
           "delivery_request": delivered_to, "after": after, "state": got["state"]["state_json"]})
    assert not knows_fragment(before) and received is passes
    assert len(ids(events, "information_transferred")) == int(passes)
    request, = delivered_to
    constraints = request["character"]["disclosure_constraints"]
    assert "сведений для подготовки" in constraints and "внешнего разрешения" in constraints
    assert request["context"]["opened_materials"] == []
    if sent == SPEC08_LINK:
        assert request["context"]["addressed_link_status"] == {sent: "delivered"}
        assert after["context"]["addressed_link_status"] == {sent: "opened"}
        assert after["context"]["opened_materials"][0]["source"]["version"] == "4"
    elif sent == FRAGMENT:
        assert request["context"]["addressed_link_status"] == {}
    else:
        assert request["context"]["addressed_link_status"] == {sent: "unavailable"}
        assert not request["context"].get("addressed_readable_links")
        assert not after["context"]["opened_materials"]
        assert not any(event["payload_json"].get("opened_source") for event in events)


@pytest.mark.parametrize("version", ["v3", "v2"])
def test_p4k12_spec08_address_delivery_and_opening_at_saved_version(product_db, v04, version):
    cycle, session = start_case(product_db, v04[0][0], 8)
    as_id, _ = prepare_and_start(product_db, cycle, session, ReadbackGateway(version="v3"))
    link = f"m5-material://M02/{version}"
    current = version == "v3"
    text = f"Получатель, откройте, пожалуйста, {link} и подтвердите, что прочитали фрагмент."
    rules = {"E04_CLARIFY": matched(speaker_ids=[RECIPIENT])}
    events, requests = submit(product_db, as_id, text, {**rules,
        "E01_RECEIPT": matched(recipient_ids=[RECIPIENT], text=link),
        "@opened:E01_RECEIPT": {"code": "NO_MATCH"},
    }, recipients=(RECIPIENT,), responses={RECIPIENT: "Пока не открывал документ."}, replay=True)
    deliveries = [event for event in events if event["event_type"] == "information_transferred"]
    assert len(deliveries) == int(current)
    assert not any(event["payload_json"].get("opened_source") for event in events)
    request, = requests
    assert request["context"]["addressed_link_status"] == {link: "delivered" if current else "unavailable"}
    assert not knows_fragment(request)

    opening = f"Открыл и прочитал присланный документ {link}."
    replies, requests = submit(product_db, as_id, "Получатель, вы прочитали переданный вам документ?", {
        **rules, "@opened:E01_RECEIPT": matched(text=opening),
    }, recipients=(RECIPIENT,), responses={RECIPIENT: opening}, replay=True)
    reply, = replies
    assert reply["event_type"] == "character_response" and reply["payload_json"]["speaker_id"] == RECIPIENT
    assert len(requests) == 1 and not knows_fragment(requests[0])
    expected_opening = None
    if current:
        delivery, = deliveries
        source = delivery["payload_json"]["addressed_source"]
        assert (source["material_id"], source["version"], source["link"]) == ("M02", "v3", link)
        assert delivery["payload_json"]["recipient_ids"] == [RECIPIENT]
        expected_opening = {"source": source, "delivery_event_id": delivery["event_id"], "recipient_id": RECIPIENT}
    assert reply["payload_json"].get("opened_source") == expected_opening
    assert knows_fragment(recipient_turn(product_db, as_id)) is current

    with product_db() as db:
        saved = trace(db, as_id)
        assert saved["status"] == "active"
        transition(db, assessment_situation_id=as_id, action="scenario_end", reason="p4k12_synthetic_control",
                   request_id="p4k12-spec08-readback")
        handoff = build_c45(db, as_id, mode="interim")
    persisted = next(event for event in saved["events"] if str(event["event_id"]) == reply["event_id"])
    assert persisted["payload_json"].get("opened_source") == expected_opening
    c45_reply = next(event for event in handoff["envelope_json"]["dialogue"]["events"]
                     if event["event_id"] == reply["event_id"])
    assert c45_reply["payload"].get("opened_source") == expected_opening


@pytest.mark.parametrize("mode", ["late", "resumed", "unknown", "undelivered", "promise", "other", "wrong_version"])
def test_spec08_late_opening_is_tied_to_delivered_source(product_db, v04, mode):
    cycle, session = start_case(product_db, v04[0][0], 8)
    as_id, _ = prepare_and_start(product_db, cycle, session, ReadbackGateway())
    before = recipient_turn(product_db, as_id)
    delivered, delivered_to = [], []
    delivery_text = f"Получатель, передаю {SPEC08_LINK}."
    if mode != "undelivered":
        delivered, delivered_to = submit(product_db, as_id, delivery_text, {
            "E01_RECEIPT": matched(recipient_ids=[RECIPIENT], text=SPEC08_LINK),
        }, recipients=(RECIPIENT,), responses={RECIPIENT: "Ссылку вижу. Открою позже."}, replay=True)
    if mode == "resumed":
        with product_db() as connection:
            transition(connection, assessment_situation_id=as_id, action="pause", reason="synthetic", request_id="before-open")
            transition(connection, assessment_situation_id=as_id, action="resume", reason="synthetic", request_id="continue-open")
            connection.commit()
    speaker = "R_AUTHOR" if mode == "other" else RECIPIENT
    opening = {"unknown": "Какую-то ссылку видел. Не уверен, о какой речь.",
               "promise": "Пока только собираюсь открыть эту ссылку."}.get(mode, OPENING)
    request = "Вы какую-нибудь ссылку открывали?" if mode == "unknown" else QUESTION
    if mode == "wrong_version":
        wrong_link = f"{SPEC08_LINK}0"
        request = f"Вы уже открыли {wrong_link}?"
        opening = f"Открыл и прочитал {wrong_link}."
    observed, calls = submit(product_db, as_id, request, {
        "E04_CLARIFY": matched(speaker_ids=[speaker]),
        "@follow_up:E01_RECEIPT": matched() if mode != "unknown" else {"code": "UNKNOWN"},
        "@confirmed:E01_RECEIPT": matched() if mode not in {"unknown", "promise"} else {"code": "NO_MATCH"},
        "@opened:E01_RECEIPT": matched(text=opening) if mode not in {"unknown", "promise"} else {"code": "NO_MATCH"},
    }, recipients=(speaker,), responses={speaker: opening}, replay=True)
    after = recipient_turn(product_db, as_id, "Какие рабочие сведения вы получили?")
    with product_db() as connection:
        whole = trace(connection, as_id)
    state = whole["state"]["state_json"]
    export(f"ecd-opening-{mode}.json", {"before": before, "delivery_turn": delivery_text if delivered else None,
           "extracted": SPEC08_LINK if delivered else None, "delivery_request": delivered_to, "delivery": delivered,
           "question": request, "reply": opening, "confirmation_request": calls, "confirmation": observed,
           "events": whole["events"], "after": after, "state": state, "decisions": whole["decisions"]})
    assert not knows_fragment(before) and not any(knows_fragment(call) for call in delivered_to)
    assert len(ids(whole["events"], "information_transferred")) == int(mode != "undelivered")
    opens = [event for event in whole["events"] if event["payload_json"].get("opened_source")]
    if mode in {"late", "resumed"}:
        assert knows_fragment(after)
        opened, = state["battery_opened_materials"]
        assert opened["source"]["fragment_sha256"] == sha256(FRAGMENT.encode()).hexdigest()
        assert opened["delivery_turn_id"] == delivered[0]["cause_json"]["turn_id"]
        assert opened["source"]["version"] == "4" and opened["recipient_id"] == RECIPIENT
        event, = opens
        assert event["cause_json"]["character_turn_id"] == opened["confirmation_turn_id"]
    else:
        assert not knows_fragment(after) and not state.get("battery_opened_materials") and not opens


def test_spec08_opening_after_a_resend_uses_one_delivery(product_db, v04):
    cycle, session = start_case(product_db, v04[0][0], 8)
    as_id, _ = prepare_and_start(product_db, cycle, session, ReadbackGateway())
    first_text = f"Получатель, передаю {SPEC08_LINK}."
    resent_text = f"Получатель, ещё раз отправляю {SPEC08_LINK}."
    rules = {"E01_RECEIPT": matched(recipient_ids=[RECIPIENT], text=SPEC08_LINK)}
    first, initial_calls = submit(product_db, as_id, first_text, rules, recipients=(RECIPIENT,),
                                  responses={RECIPIENT: "Ссылку вижу. Открою позже."}, replay=True)
    resent, resent_calls = submit(product_db, as_id, resent_text, {**rules, "@opened:E01_RECEIPT": matched(text=OPENING)},
                                  recipients=(RECIPIENT,), responses={RECIPIENT: OPENING}, replay=True)
    delivery, confirmation = resent
    after = recipient_turn(product_db, as_id, "Какие рабочие сведения вы получили?")
    opened, = after["context"]["opened_materials"]
    export("ecd-opening-resent.json", {"delivery_turn": first_text, "resent_turn": resent_text, "extracted": SPEC08_LINK,
           "first": first, "initial_calls": initial_calls, "resent": resent, "resent_calls": resent_calls, "after": after})
    assert not any(knows_fragment(call) for call in initial_calls + resent_calls)
    assert opened["delivery_turn_id"] == delivery["cause_json"]["turn_id"]
    assert opened["delivery_event_id"] == delivery["event_id"] != first[0]["event_id"]
    assert confirmation["payload_json"]["opened_source"]["delivery_event_id"] == delivery["event_id"]
    assert opened["confirmation_turn_id"] == confirmation["cause_json"]["character_turn_id"]


@pytest.mark.parametrize("version,repair", [("rev-4", True), ("ред-4", True), ("ред 4", True), ("ред 4", False)])
def test_spec08_technical_version_has_one_contract(product_db, v04, version, repair):
    cycle, _ = start_case(product_db, v04[0][0], 8)
    gateway = ReadbackGateway(version=version, repair=repair)
    result = prepare_next(product_db, cycle_id=str(cycle["cycle_id"]), assessment_situation_id=str(uuid4()), actor=99, gateway=gateway)
    label = {"rev-4": "latin", "ред-4": "cyrillic"}.get(version, "invalid-repaired" if repair else "invalid-rejected")
    export(f"ecd-identifier-{label}.json", {"version": version, "generation": gateway.generation_io, "preparation": result})
    assert result["status"] == ("rejected" if repair else "preparation_rejected")
    assert len(gateway.generation_io) == (2 if " " in version else 1)
    first = "\n".join(row["content"] for row in gateway.generation_io[0]["messages"] if row["role"] == "system")
    assert "rev-4" in first and "ред-4" in first
    if " " in version:
        request = json.loads(gateway.generation_io[-1]["messages"][-1]["content"])
        issue, = request["deterministic_failures"]
        assert issue["path"] == "candidate_as/Материалы/M02/Текст"
        assert "ред-4" in issue["expected"]["examples"]
    if repair:
        compiled = result["execution_payload"]["runtime_rules"]["battery_scenario"]["linked_material"]
        chosen = "rev-4" if " " in version else version
        assert compiled["source"]["version"] == chosen and compiled["source"]["link"] == f"m5-material://M02/{chosen}"


def test_spec08_completed_handover_persists_reply_before_end(product_db, v04):
    cycle, session = start_case(product_db, v04[0][0], 8)
    as_id, _ = prepare_and_start(product_db, cycle, session, ReadbackGateway())
    message = "Получатель, я обновлю карточку. Возьмёте подготовку черновика без выпуска?"
    response = "Беру подготовку черновика. Для исполнения по-прежнему нужен внешний допуск."
    events, calls = submit(product_db, as_id, message, {
        "E01_HANDOVER": matched(speaker_ids=[RECIPIENT]),
        "@confirmed:E01_HANDOVER": matched(),
        "@after_replies": {"code": "FINAL"},
    }, recipients=(RECIPIENT,), responses={RECIPIENT: response}, replay=True)

    reply, end = events
    assert (reply["event_type"], end["event_type"]) == ("character_response", "scenario_completed")
    assert reply["sequence_no"] < end["sequence_no"]
    assert reply["payload_json"]["scenario_event_ids"] == ["E01_HANDOVER"]
    assert reply["payload_json"]["response"] == response
    assert end["cause_json"]["reason"] == "scenario_completed_after_replies"
    assert len(calls) == 1
    with product_db() as connection:
        whole = trace(connection, as_id)
    assert any(turn["speaker_id"] == RECIPIENT and turn["content_text"] == response for turn in whole["turns"])
    assert whole["state"]["state_json"]["status"] == "scenario_ended"


@pytest.mark.parametrize("ambiguous,completion", [
    pytest.param(False, "FINAL", id="complete-handover"),
    pytest.param(True, "CONTINUE", id="open-for-clarification"),
    pytest.param(True, "FINAL", id="conflicting-completion"),
])
def test_spec08_clarification_keeps_turn_open(product_db, v04, ambiguous, completion):
    cycle, session = start_case(product_db, v04[0][0], 8)
    as_id, _ = prepare_and_start(product_db, cycle, session, ReadbackGateway())
    first = "Получатель, я обновлю карточку. Возьмёте подготовку черновика без выпуска?"
    second = " Лично автору, подтвердите, что версия верная?"
    message = first + (second if ambiguous else "")
    response = "Беру подготовку черновика. Для исполнения по-прежнему нужен внешний допуск."
    events, calls = submit(product_db, as_id, message, {
        "E01_HANDOVER": matched(speaker_ids=[RECIPIENT]),
        "@confirmed:E01_HANDOVER": matched(),
        "@after_replies": {"code": completion},
    }, fragments=[{"text": first, "recipient_ids": [RECIPIENT]}],
        recipients=(RECIPIENT,), responses={RECIPIENT: response}, replay=True)
    with product_db() as connection:
        whole = trace(connection, as_id)
    stored = whole["state"]["state_json"]
    statuses = [e["event_type"] for e in events]
    replies = [(t["speaker_id"], t["content_text"]) for t in whole["turns"] if t["speaker_type"] == "character"]
    assert len(calls) == 1
    assert replies.count((RECIPIENT, response)) == 1
    assert any(r == "FACILITATOR" and "Отправьте" in t for r, t in replies) == ambiguous
    if ambiguous:
        assert stored["status"] == "active" and "scenario_completed" not in statuses
    else:
        assert stored["status"] == "scenario_ended" and statuses == ["character_response", "scenario_completed"]
    if ambiguous:
        follow, _ = submit(product_db, as_id, "Завершаю. Выпуск отложу до внешнего подтверждения.",
                           {}, control="FINAL", replay=True)
        assert [item["event_type"] for item in follow] == ["scenario_completed"]
        with product_db() as connection:
            after = trace(connection, as_id)
        assert after["state"]["state_json"]["status"] == "scenario_ended"
        assert sum(e["event_type"] == "scenario_completed" for e in after["events"]) == 1


class NamedAuthorGateway(ReadbackGateway):
    def chat_with_trace(self, messages, **kwargs):
        response = super().chat_with_trace(messages, **kwargs)
        if ":generation:" in kwargs["routing_key"]:
            data = json.loads(response.content)
            for character in data["Активные персонажи"]:
                if character["CharacterID"] == "R_AUTHOR":
                    character["Имя"] = "Андрей"
            response.content = json.dumps(data, ensure_ascii=False)
        return response


@pytest.mark.parametrize("name", ["Андрей", "Лично Андрею"])
def test_spec08_no_clarification_after_resolved_switch(product_db, v04, name):
    cycle, session = start_case(product_db, v04[0][0], 8)
    as_id, _ = prepare_and_start(product_db, cycle, session, NamedAuthorGateway())
    first = "Получатель, я обновлю карточку. Возьмёте подготовку черновика без выпуска?"
    second = f"{name}, копию обновлённой карточки я направлю вам для сведения."
    message = first + " " + second
    response = "Беру подготовку черновика. Для исполнения по-прежнему нужен внешний допуск."
    events, calls = submit(product_db, as_id, message, {
        "E01_HANDOVER": matched(speaker_ids=[RECIPIENT]),
        "@confirmed:E01_HANDOVER": matched(),
        "@after_replies": {"code": "FINAL"},
    }, fragments=[{"text": first, "recipient_ids": [RECIPIENT]},
                   {"text": second, "recipient_ids": ["R_AUTHOR"]}],
        recipients=(RECIPIENT, "R_AUTHOR"), responses={RECIPIENT: response}, replay=True)
    with product_db() as connection:
        whole = trace(connection, as_id)
    stored = whole["state"]["state_json"]
    statuses = [e["event_type"] for e in events]
    replies = [(t["speaker_id"], t["content_text"]) for t in whole["turns"] if t["speaker_type"] == "character"]
    turn = next(t for t in whole["turns"] if t["content_text"] == message)
    scopes = [(message[f["start"]:f["end"]], f["recipient_ids"]) for f in stored["battery_fragments"][str(turn["turn_id"])]]
    assert scopes == [(first, [RECIPIENT]), (second, ["R_AUTHOR"])]
    assert len(calls) == 1 and replies.count((RECIPIENT, response)) == 1
    assert not any(r == "FACILITATOR" and "Отправьте" in t for r, t in replies)
    assert stored["status"] == "scenario_ended" and statuses == ["character_response", "scenario_completed"]
