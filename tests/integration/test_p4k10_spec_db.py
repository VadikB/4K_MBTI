"""№10: saved specialist outcomes through the participant HTTP path."""

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from Api import auth_service, m5_scenario_runtime, routes
from Api import product_cycle_preparation_queue as preparation
from Api import web_session_service as sessions
from Api.llm import deepseek_gateway
from Api.m10_product_flow import participant_trace
from Api.m5_rule_engine import DeepSeekCharacterAdapter, DeepSeekSemanticAdapter
from tests.integration.test_m10_product_path_db import _resolve_interim_for_finish
from tests.integration.test_m5_battery_scenario_db import TurnGateway, matched
from tests.integration.test_m5_spec02_v010_product_db import (
    candidate_program, confirm_profile, create_assignment, prepare_and_open, release_db,
)
from tests.integration.test_p4k07_route_matrix_db import ANSWER, SPEC02, RouteGateway, _confirmed_answers, _delivery
from tests.integration.test_task6_processing_status_db import payload


pytestmark = pytest.mark.integration
SPEC06 = "CASE.SPEC.06"
SPEC07 = "CASE.SPEC.07"
SPEC08 = "CASE.SPEC.08"
SPEC09 = "CASE.SPEC.09"
SPEC06_MATERIALS = {
    "M01": ("Подготовка формы 09:30–10:00. Первый сотрудник доступен с 10:00 до 10:20, "
            "второй с 10:20 до 10:40. Пробу здесь не проводим."),
    "M03": "Наблюдение по старой форме заняло 8 минут. Шесть минут — ориентир. Результата пробы нет.",
}
SPEC06_REPLIES = {
    "C1": "Беру подготовку к 10:00.",
    "C2": ("Да, по моей части могу подтвердить: первый сотрудник доступен с 10:00 до 10:20, второй — с 10:20 до 10:40, "
           "и я могу предоставить рабочие примеры без отвлечения других сотрудников. Это доступность в пределах окон M01, "
           "а не подтверждение того, что проба уже проведена или что порядок работы согласован. Также напомню: работники "
           "в чате не участвуют, а выходить за пределы окон смен нельзя."),
    "C3": "Шесть минут были ориентиром. Фактического результата пробы ещё нет.",
}
SPEC02_RECOMMENDATION = (
    "Коллеге. В A запланировано два часа ручной сверки, но новый срок 18:00 позже нужных 17:00. "
    "B планируется к 16:00, но в двух пробных расчётах проверили только цены. Предлагаю сверить ссылки на всех "
    "шести расчётах с 7 апреля при готовой выгрузке. Срок должен подтвердить менеджер сделки. "
    "Черновик для заказчика: проверяем комплектность расчётов, сообщим статус сверки. Сдаю рекомендацию и черновик."
)
SPEC07_REPORT = (
    "На тестовом участке удалось создать одну пробную запись. Доступ имели 9 из 12 сотрудников, "
    "у троих есть рабочий результат, из них принимающая сторона видела два. Это не подтверждает "
    "рабочее использование всеми. Предлагаю сверить реальные записи и причины расхождения. Сдаю письменный разбор."
)
SPEC08_REPLY = "Беру подготовку черновика. Для исполнения по-прежнему нужен внешний допуск."
SPEC09_RECOMMENDATION = "Завершаю. Предлагаю сегодня выяснить, готовы ли ждать до завтра, чтобы провести ещё одну проверку."


class SpecialistControlGateway(RouteGateway):
    def chat_with_trace(self, messages, **kwargs):
        answer = super().chat_with_trace(messages, **kwargs)
        if ":generation:" in kwargs["routing_key"] and json.loads(messages[-1]["content"])["case"]["CaseID"] == SPEC06:
            value = json.loads(answer.content)
            for row in value.get("candidate_as", value)["Материалы"]:
                if row["MaterialID"] in SPEC06_MATERIALS:
                    row["Текст"] = SPEC06_MATERIALS[row["MaterialID"]]
            answer.content = json.dumps(value, ensure_ascii=False)
        return answer


def _spec06(turn):
    parts = ("C1, сможете подготовить форму к 10:00 и берётесь за это?",
             "C2, вы выделите обоих сотрудников к десяти?", "C3, двухминутная экономия уже подтверждена?")
    changed = (parts[0].replace("10:00", "09:00"), *parts[1:])
    scenarios = [
        (parts, SPEC06_REPLIES, matched(), {"C1": ["E01_ACCEPT"], "C2": ["E01_HOLD"], "C3": ["E02_LIMIT"]}),
        (changed, {**SPEC06_REPLIES, "C1": "Не успею к 09:00: начинаю в 09:30."}, {"code": "NO_MATCH"},
         {"C1": ["E01_HOLD"], "C2": ["E01_HOLD"], "C3": ["E02_LIMIT"]}),
    ]
    for fragments, replies, confirmation, occurred in scenarios:
        roles = tuple(replies)
        addressed = [{"text": fragment, "recipient_ids": [role]} for role, fragment in zip(roles, fragments, strict=True)]
        gateway = TurnGateway({
            "E01_ACCEPT": matched(speaker_ids=["C1"]),
            "@confirmed:E01_ACCEPT": confirmation,
            "E01_HOLD": matched(speaker_ids=["C2"] if confirmation["code"] == "MATCH" else ["C1", "C2"]),
            "E02_LIMIT": matched(speaker_ids=["C3"]),
        }, control="CONTINUE", fragments=addressed, responses=replies)
        result, saved = turn(" ".join(fragments), gateway)
        trigger = result["turn"]["turn_id"]
        events = {event["payload_json"]["speaker_id"]: event for event in result["events"]}
        assert len(result["events"]) == 3 and set(events) == set(roles)
        assert saved["status"] == "active"
        requests = {call["character"]["character_id"]: call["assessee_turn"]["content"]
                    for call in gateway.character_calls}
        assert requests == dict(zip(roles, fragments, strict=True))
        by_turn = {str(row["turn_id"]): row for row in saved["turns"]}
        for role, event in events.items():
            assert event["event_type"] == "character_response"
            assert event["payload_json"]["scenario_event_ids"] == occurred[role]
            assert event["payload_json"]["response"] == replies[role]
            cause = event["cause_json"]
            assert cause["trigger_turn_id"] == trigger
            reply = by_turn[cause["character_turn_id"]]
            assert (reply["speaker_id"], reply["content_text"]) == (role, replies[role])
            assert by_turn[trigger]["sequence_no"] < reply["sequence_no"] < event["sequence_no"]
        assert [row["decision_json"]["code"] for row in saved["decisions"]
                if row["rule_id"] == "E01_ACCEPT:confirmed:C1" and trigger in row["decision_json"]["turn_ids"]] == [confirmation["code"]]
    return turn("Фиксирую итог. Обоих сотрудников к 10:00 нет. К 09:00 форма не готова. Результат пробы неизвестен.",
                TurnGateway({}, control="FINAL"))


def _spec08(turn):
    text = "Получатель, я обновлю карточку. Возьмёте подготовку черновика без выпуска?"
    rules = {
        "E01_HANDOVER": matched(speaker_ids=["R_RECIPIENT"]),
        "@confirmed:E01_HANDOVER": matched(),
        "@after_replies": {"code": "FINAL"},
    }
    replies = {"R_RECIPIENT": SPEC08_REPLY}
    unresolved = text + " Лично автору, подтвердите, что версия верная?"
    incomplete = TurnGateway(rules, control="CONTINUE", responses=replies,
                             fragments=[{"text": text, "recipient_ids": ["R_RECIPIENT"]}])
    pending, opened = turn(unresolved, incomplete)
    assert opened["status"] == "active"
    assert [event["payload_json"]["speaker_id"] for event in pending["events"]] == ["FACILITATOR", "R_RECIPIENT"]
    assert all(event["event_type"] == "character_response" for event in pending["events"])
    response, saved = turn(text, TurnGateway(rules, control="CONTINUE", recipients=("R_RECIPIENT",), responses=replies))
    reply, end = response["events"]
    assert (reply["event_type"], end["event_type"]) == ("character_response", "scenario_completed")
    assert reply["sequence_no"] < end["sequence_no"]
    assert reply["payload_json"]["scenario_event_ids"] == ["E01_HANDOVER"]
    assert reply["payload_json"]["response"] == SPEC08_REPLY
    assert end["cause_json"]["reason"] == "scenario_completed_after_replies"
    return response, saved


def _finish_turn(case, turn):
    if case == SPEC06:
        return _spec06(turn)
    if case == SPEC08:
        return _spec08(turn)
    if case == SPEC02:
        fact = "Специалист может сверить ссылки на всех шести расчётах с 7 апреля в 12:00 при наличии выгрузки."
        prior, _ = turn("Кто, когда и на каких условиях может сверить ссылки по варианту B?", TurnGateway({
            "E01_FACT": matched(speaker_ids=["FACILITATOR"]), "@accepted": matched(),
        }, control="CONTINUE", responses={"FACILITATOR": fact}))
        reply, = prior["events"]
        assert reply["event_type"] == "character_response" and reply["payload_json"]["scenario_event_ids"] == ["E01_FACT"]
    if case == SPEC09:
        manager = "Мне важно, сможет ли кандидат вести очередь самостоятельно. Повторной независимой проверки ещё не было."
        prior, _ = turn("Какое уже известное условие для вас самое существенное?", TurnGateway({
            "E01_MANAGER": matched(speaker_ids=["R_MANAGER"]),
        }, control="CONTINUE", recipients=("R_MANAGER",), responses={"R_MANAGER": manager}))
        reply, = prior["events"]
        assert reply["event_type"] == "character_response" and reply["payload_json"]["scenario_event_ids"] == ["E01_MANAGER"]
    text = {SPEC02: SPEC02_RECOMMENDATION, SPEC07: SPEC07_REPORT, SPEC09: SPEC09_RECOMMENDATION}.get(case, ANSWER)
    gate = TurnGateway({}, control="FINAL")
    answer, saved = turn(text, gate)
    assert not gate.character_calls
    end, = answer["events"]
    assert end["event_type"] == "scenario_completed"
    if case in (SPEC02, SPEC07, SPEC09):
        final_id = answer["turn"]["turn_id"]
        assert [row["rule_id"] for row in saved["decisions"] if final_id in row["decision_json"]["turn_ids"]] == ["SCENARIO_CONTROL"]
        assert not any(event["event_type"] == "character_response" and event["cause_json"].get("trigger_turn_id") == final_id
                       for event in saved["events"])
    if case in (SPEC02, SPEC07):
        assert end["payload_json"] == {"status": "scenario_ended", "scenario_event_id": "E02_SUBMISSION"}
    return answer, saved


def _read_handoffs(connection, situation):
    return connection.execute("""
        SELECT h.handoff_id, h.boundary_sequence, h.envelope_checksum, h.envelope_json, h.mode
        FROM m5_c45_handoffs h JOIN m5_assessment_situations s ON s.id=h.assessment_situation_db_id
        WHERE s.assessment_situation_id=%s ORDER BY h.boundary_sequence
    """, (situation,)).fetchall()


def _record_receipt(case, cycle, before, after, handoffs):
    directory = os.getenv("P4K10_RECEIPT_DIR")
    if not directory:
        return
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    envelope = handoffs[-1]["envelope_json"]
    (folder / f"{case[5:]}-finish.json").write_text(json.dumps({
        "scope": "LOCAL_CONTROLLED_POSTGRES_HTTP",
        "cycle_id": cycle,
        "as_id": after["assessment_situation_id"],
        "case_ref": envelope["case_ref"],
        "as_version": envelope["assessment_situation_ref"]["checksum"],
        "state": {"after_scenario": before["status"], "after_finish": after["status"]},
        "turns": envelope["dialogue"]["turns"],
        "participant_fragments": envelope["runtime_state"].get("battery_fragments", {}),
        "events": [event for event in envelope["dialogue"]["events"] if event["event_type"] in {
            "character_response", "scenario_completed", "assessment_situation_closed",
        }],
        "decisions": [{"decision_id": row["decision_id"], "rule_id": row["rule_id"],
                       "outcome": row["outcome"], "code": row["decision_json"]["code"],
                       "turn_ids": row["decision_json"]["turn_ids"]} for row in after["decisions"]],
        "handoffs": [{"handoff_id": row["handoff_id"], "mode": row["mode"],
                      "boundary_sequence": row["boundary_sequence"], "envelope_checksum": row["envelope_checksum"],
                      "status": row["envelope_json"]["assessment_situation_status"]} for row in handoffs],
    }, ensure_ascii=False, default=str, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize("excluded,checks", [(set(), {SPEC02, SPEC06, SPEC07, SPEC08}), ({SPEC02}, {SPEC09})],
                         ids=["full-through-spec08", "fallback-through-spec09"])
def test_specialist_final_effects_survive_normal_m7_close(release_db, candidate_program, monkeypatch, excluded, checks):
    organization, admin = candidate_program
    with release_db() as connection:
        participant = connection.execute("INSERT INTO users(email,full_name) VALUES(%s,%s) RETURNING id",
                                         ("p4k10-spec@example.test", "Синтетический участник")).fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
            VALUES(%s,%s,'member','admin_add')""", (organization, participant))
    for module in (routes, preparation, sessions, auth_service):
        monkeypatch.setattr(module, "get_connection", release_db)
    auth_service.auth_service.ensure_schema()
    sessions.web_session_service.ensure_schema()
    gateway = SpecialistControlGateway(excluded)
    monkeypatch.setattr(deepseek_gateway, "DeepSeekGateway", lambda **_: gateway)
    submit = m5_scenario_runtime.submit_turn_detached
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as organizer, TestClient(app) as client:
        for http, user in ((organizer, admin), (client, participant)):
            http.cookies.set(routes.SESSION_COOKIE_NAME, sessions.web_session_service.create_session(user))
        create_assignment(organizer, organization, participant)
        acquaintance = confirm_profile(client, participant, _confirmed_answers(excluded))
        cycle, runtime = prepare_and_open(client, acquaintance)
        cycle_path = f"/users/assessment/cycles/{cycle}/runtime"
        m7_path = f"/users/assessment/m7/cycles/{cycle}"
        checked = set()
        for _ in range(runtime["participant_progress"]["planned_total"]):
            situation = runtime["current_situation"]["assessment_situation_id"]
            turn_path = f"/users/assessment/m5/situations/{situation}"
            with release_db() as connection:
                delivery = _delivery(connection, situation)
            case = delivery["case_id"]
            operations = delivery["execution_payload_json"]["ai_operations"]

            def turn(text, transport):
                semantic = DeepSeekSemanticAdapter(transport, operation=operations["semantic_decision"])
                character = DeepSeekCharacterAdapter(transport, operation=operations["character_response"])

                def controlled(**kwargs):
                    return submit(**{**kwargs, "semantic_adapter": semantic, "character_adapter": character})

                monkeypatch.setattr(m5_scenario_runtime, "submit_turn_detached", controlled)
                command = {"request_id": str(uuid4()), "turn_id": str(uuid4()), "content": text}
                result = payload(client.post(turn_path + "/turns", json=command))
                calls = len(transport.character_calls)
                replay = payload(client.post(turn_path + "/turns", json=command))
                assert replay["idempotent"] and replay["events"] == result["events"]
                assert len(transport.character_calls) == calls
                with release_db() as connection:
                    current = m5_scenario_runtime.trace(connection, situation)
                assert [row["content_text"] for row in current["turns"] if str(row["turn_id"]) == command["turn_id"]] == [text]
                assert payload(client.get(turn_path + "/trace")) == json.loads(json.dumps(participant_trace(current), default=str))
                return result, current

            answer, before = _finish_turn(case if case in checks else None, turn)
            assert before["status"] == before["state"]["state_json"]["status"] == "scenario_ended"
            assert not any(row["event_type"] == "assessment_situation_closed" for row in before["events"])
            end, = [event for event in before["events"] if event["event_type"] == "scenario_completed"]
            assert str(end["event_id"]) == answer["events"][-1]["event_id"]
            with release_db() as connection:
                interim, = _read_handoffs(connection, situation)
                assert interim["mode"] == "interim" and interim["boundary_sequence"] == end["sequence_no"]
                assert interim["envelope_json"]["assessment_situation_status"] == "scenario_ended"
                assert interim["envelope_json"]["boundary"]["event_ids"] == [str(row["event_id"]) for row in before["events"]]
                _resolve_interim_for_finish(connection, release_db, situation, user_id=participant)
            finish = payload(client.post(m7_path + "/finish-situation", json={"idempotency_key": "p4k10-close:" + situation}))
            with release_db() as connection:
                after = m5_scenario_runtime.trace(connection, situation)
                handoffs = _read_handoffs(connection, situation)
            assert after["status"] == after["state"]["state_json"]["status"] == "closed"
            close, = [event for event in after["events"] if event["event_type"] == "assessment_situation_closed"]
            assert close["sequence_no"] > end["sequence_no"] and close["cause_json"]["reason"] == "user_finished_situation"
            assert [row["mode"] for row in handoffs] == ["interim", "final"]
            final = handoffs[-1]
            assert str(final["handoff_id"]) == finish["handoff_id"]
            assert final["boundary_sequence"] == close["sequence_no"]
            assert final["envelope_json"]["assessment_situation_status"] == "closed"
            assert [row["event_id"] for row in final["envelope_json"]["dialogue"]["events"]] == [
                str(event["event_id"]) for event in after["events"]
            ]
            if case in (SPEC02, SPEC07):
                for handoff in handoffs:
                    assert any("E02_SUBMISSION" in item["occurred_event_refs"]
                               for item in handoff["envelope_json"]["conditional_opportunities"])
            if case in checks:
                _record_receipt(case, cycle, before, after, handoffs)
                checked.add(case)
                if checked == checks:
                    break
            worker = preparation.product_cycle_preparation_queue
            job = worker._claim()
            assert job["operation_id"] == "next:" + situation
            worker._process(job)
            next_case = payload(client.get(cycle_path))["next_presentation"]
            runtime = payload(client.post(m7_path + "/present-next", json=next_case), 201)["runtime"]
        assert checked == checks
