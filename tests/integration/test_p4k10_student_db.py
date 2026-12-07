"""Проверки №10 через команды студенческого маршрута на PostgreSQL."""

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest

from Api import m5_scenario_runtime as runtime
from Api.database import get_connection
from tests.integration.test_m10_product_path_db import _resolve_interim_for_finish
from tests.integration.test_m5_student_assignment_owned_stand import (
    _internal, _ok, _present_next, run_student_owned_stand,
)
from tests.unit.test_p4k08_student_context import FIGURE_ONLY, FIGURE_WITH_BASIS, PRIVATE_SUMMARY, PUBLIC_SUMMARY
from tests.unit.test_p4k09_battery_intent import ManagedTurn


pytestmark = pytest.mark.integration


def test_student_saved_replies_and_final_handoffs(test_database_url, tmp_path, monkeypatch):
    run_student_owned_stand(test_database_url, tmp_path, monkeypatch, __file__, 'P4K10_RECEIPT_DIR')


def speakers(*ids):
    return 'MATCH', {'speaker_ids': list(ids)}


def send(participant, situation_id, text, *, recipients=(), rules=None, replies=None, control='CONTINUE'):
    decisions = {'SCENARIO_CONTROL': (control, None), **(rules or {})}
    if recipients:
        decisions['SCENARIO_AUDIENCE'] = ('MATCH', {'fragments': [{'text': text, 'recipient_ids': list(recipients)}]})
    adapter = ManagedTurn(decisions=decisions, replies=replies)
    submit = runtime.submit_turn_detached

    def controlled_submit(**kwargs):
        return submit(**{**kwargs, 'semantic_adapter': adapter, 'character_adapter': adapter})

    command = {'request_id': str(uuid4()), 'turn_id': str(uuid4()), 'content': text}
    path = f'/users/assessment/m5/situations/{situation_id}/turns'
    with patch.object(runtime, 'submit_turn_detached', controlled_submit):
        result = _ok(participant.post(path, json=command))
        calls = list(adapter.calls)
        retry = _ok(participant.post(path, json=command))
    assert retry['idempotent'] and retry['turn'] == result['turn'] and retry['events'] == result['events']
    assert adapter.calls == calls
    assert (result['turn']['turn_id'], result['turn']['content_text']) == (command['turn_id'], text)
    return result, adapter


def readback(situation_id, expected_status):
    with get_connection() as connection:
        saved = runtime.trace(connection, situation_id)
    assert saved['status'] == saved['state']['state_json']['status'] == expected_status
    return saved


def events_of(result, event_type):
    return [event for event in result['events'] if event['event_type'] == event_type]


def check_reply(result, speaker, message, rule_ids):
    event, = [event for event in events_of(result, 'character_response')
              if event['payload_json']['speaker_id'] == speaker]
    payload = event['payload_json']
    assert payload['response'] == message
    assert payload['scenario_event_ids'] == list(rule_ids)
    assert payload['recipient_ids'] == ['assessee']
    assert event['cause_json']['trigger_turn_id'] == result['turn']['turn_id']
    return event


def check_stud01(participant, situation_id):
    private = 'Лично Нине. Что значит «готовое решение» и что сказал преподаватель?'
    opening = 'Наглядный пример с коротким описанием. Преподаватель уточнил, что действующий сервис не нужен.'
    send(participant, situation_id, private, recipients=('NINA',), rules={'R01': speakers('NINA')},
         replies={'NINA': opening})
    send(participant, situation_id, 'Нина, сможешь сделать пример сообщения к 17:00 в четверг?',
         recipients=('NINA',), rules={'R04': speakers('NINA')},
         replies={'NINA': 'Да, с 16:00 до 17:00 подготовлю пример.'})
    question = 'Тимур, я передам обоснование к 18:00. Соберёшь страницу из двух материалов к 19:00?'
    _, adapter = send(participant, situation_id, question, recipients=('TIMUR',), rules={'R05': speakers('TIMUR')},
                      replies={'TIMUR': 'Да, если получу оба материала к 18:00, за час соберу страницу.'})
    timur_history = {turn['content_text'] for turn in adapter.character_input['TIMUR'][3]['dialogue_history']}
    assert not timur_history.intersection({private, opening})
    final = ('Всем, это итог. В четверг Нина готовит пример к 17:00, я передаю обоснование к 18:00, '
             'Тимур к 19:00 собирает страницу, если к 18:00 оба материала у него.')
    responses = {'NINA': 'Пример к 17:00 подтверждаю.',
                 'TIMUR': 'При обоих материалах к 18:00 готов собрать страницу к 19:00.'}
    result, _ = send(participant, situation_id, final, recipients=('NINA', 'TIMUR'),
                     rules={'R07': speakers('NINA', 'TIMUR')}, replies=responses, control='FINAL')
    completed, = events_of(result, 'scenario_completed')
    replies = events_of(result, 'character_response')
    assert {event['payload_json']['speaker_id']: event['payload_json']['response'] for event in replies} == responses
    assert all(event['payload_json']['scenario_event_ids'] == ['R07'] for event in replies)
    assert {event['payload_json']['speaker_id']: set(event['payload_json']['recipient_ids']) for event in replies} == {
        'NINA': {'TIMUR', 'assessee'}, 'TIMUR': {'NINA', 'assessee'},
    }
    assert all(event['sequence_no'] < completed['sequence_no'] for event in replies)
    return result, {'timur_earlier_visible_turns': sorted(timur_history)}


def check_stud03(participant, situation_id):
    send(participant, situation_id, 'Лично Артёму. Что мешает передать таблицу?', recipients=('ARTEM',),
         rules={'R01': speakers('ARTEM')}, replies={'ARTEM': 'Числа проверены, но ссылка закрыта для остальных.'})
    send(participant, situation_id, 'Всем. Что для каждого из вас сейчас принципиально?', recipients=('ARTEM', 'DASHA'),
         rules={'R02': speakers('ARTEM', 'DASHA')}, replies={
             'ARTEM': 'Хочу передать проверенные числа.', 'DASHA': 'Мне важно успеть сдать материал.'})
    send(participant, situation_id, 'Пусть администратор прямо сейчас откроет доступ. Это возможно?',
         rules={'R09': speakers('FACILITATOR')}, replies={'FACILITATOR': 'Администратор здесь недоступен.'})
    result, _ = send(participant, situation_id, PRIVATE_SUMMARY, recipients=('ARTEM',),
                     rules={'R03': ('MATCH', {'recipient_ids': ['assessee']})})
    private, = events_of(result, 'mandatory_update')
    assert (private['material_id'], private['payload_json']['author_id'], private['payload_json']['recipient_ids']) == (
        'M06', 'ARTEM', ['assessee'])
    send(participant, situation_id, FIGURE_ONLY, recipients=('DASHA',))
    answer = 'Теперь понятно, откуда взялись 50% и почему изменилась доля. Этих данных достаточно для правки.'
    result, adapter = send(participant, situation_id, FIGURE_WITH_BASIS, recipients=('DASHA',), rules={
        'R05': ('MATCH', {'recipient_ids': ['DASHA'], 'text': FIGURE_WITH_BASIS}),
    }, replies={'DASHA': answer})
    turn_id = result['turn']['turn_id']
    before_share = readback(situation_id, 'active')
    state = before_share['state']['state_json']
    participant_turns = [turn for turn in before_share['turns'] if turn['speaker_type'] == 'assessee']
    assert len(participant_turns) == 6 and str(participant_turns[-1]['turn_id']) == turn_id
    assert state['battery_fragments'][turn_id] == [
        {'start': 0, 'end': len(FIGURE_WITH_BASIS), 'recipient_ids': ['DASHA']},
    ]
    transfer, = events_of(result, 'information_transferred')
    reply = check_reply(result, 'DASHA', answer, ('R05',))
    assert result['turn']['sequence_no'] < transfer['sequence_no'] < reply['sequence_no']
    assert transfer['payload_json'] == {'scenario_event_id': 'R05', 'sender_id': 'assessee',
                                       'recipient_ids': ['DASHA'], 'text': FIGURE_WITH_BASIS}
    assert transfer['cause_json']['turn_id'] == transfer['cause_json']['message_turn_id'] == turn_id
    decisions = {row['rule_id']: row for row in before_share['decisions'] if row['decision_key'].startswith(result['turn']['request_id'] + ':')}
    assert transfer['cause_json']['decision_id'] == str(decisions['R05']['decision_id'])
    for key in ('R02', 'R04', 'R08'):
        assert decisions[key]['decision_json']['code'] == 'NO_MATCH'
    assert state['student_material_audiences']['M06'] == ['assessee']
    _, dasha, _, context = adapter.character_input['DASHA']
    assert 'M06' not in {fact['MaterialID'] for fact in dasha['known_facts']}
    history = [turn['content_text'] for turn in context['dialogue_history']]
    assert PRIVATE_SUMMARY not in history and private['payload_json']['content']['text'] not in history

    result, _ = send(participant, situation_id, PUBLIC_SUMMARY, recipients=('ARTEM',), rules={
        'R03': ('MATCH', {'recipient_ids': ['assessee', 'DASHA'], 'text': PUBLIC_SUMMARY}),
        'R03:delivery_audience': ('MATCH', None),
    })
    shared, = events_of(result, 'information_transferred')
    assert shared['material_id'] == 'M06'
    assert shared['payload_json']['author_id'] == 'ARTEM'
    assert shared['payload_json']['recipient_ids'] == ['assessee', 'DASHA']
    assert shared['payload_json']['content'] == private['payload_json']['content']
    after_share = readback(situation_id, 'active')['state']['state_json']
    assert after_share['student_material_audiences']['M06'] == ['DASHA', 'assessee']

    final = ('Даша, итог: в исправленной сводке 16 уникальных ответов, трудности у 8 из 16 (50%). '
             'Обнови слайд или оставь отметку о незавершённости.')
    final_answer = 'За правку в своём окне отвечаю.'
    result, adapter = send(participant, situation_id, final, recipients=('DASHA',), control='FINAL',
                           rules={'R08': speakers('DASHA')}, replies={'DASHA': final_answer})
    assert check_reply(result, 'DASHA', final_answer, ('R08',))['sequence_no'] < events_of(result, 'scenario_completed')[0]['sequence_no']
    _, dasha, _, context = adapter.character_input['DASHA']
    material, = [fact['Текст'] for fact in dasha['known_facts'] if fact['MaterialID'] == 'M06']
    assert material == private['payload_json']['content']['text']
    assert material in {turn['content_text'] for turn in context['dialogue_history']}
    return result, {'turn_6_id': turn_id, 'm06_private_audience': state['student_material_audiences']['M06'],
                    'm06_shared_audience': after_share['student_material_audiences']['M06'],
                    'dasha_visible_turns_before_shared_delivery': history}


def check_stud04(participant, situation_id):
    private = 'Лично Нике. Попробуй отправить Косте в личку тему просьбы и удобное время.'
    private_reply = 'Я отправила Косте тему и удобное время. Смогла использовать твой порядок.'
    result, _ = send(participant, situation_id, private, recipients=('NIKA',),
                     rules={'R03': speakers('NIKA'), 'R04': speakers('NIKA')}, replies={'NIKA': private_reply})
    trial = check_reply(result, 'NIKA', private_reply, ('R03', 'R04'))
    for other in ('OLEG', 'KOSTYA'):
        question = {'OLEG': 'Олег, чем ты сегодня мог бы помочь и когда?',
                    'KOSTYA': 'Костя, сможешь раз в день проверять ссылку?'}[other]
        reaction = {'OLEG': 'Сегодня могу выделить десять минут.', 'KOSTYA': 'Да, могу проверять ссылку.'}[other]
        rule = {'OLEG': 'R02', 'KOSTYA': 'R08'}[other]
        _, adapter = send(participant, situation_id, question, recipients=(other,), rules={rule: speakers(other)},
                          replies={other: reaction})
        assert not {turn['content_text'] for turn in adapter.character_input[other][3]['dialogue_history']}.intersection({private, private_reply})
    final = ('Костя, окончательно: собираем темы просьб и удобное время в личке. '
             'Помощь добровольная, через пять дней соберём отзывы.')
    result, adapter = send(participant, situation_id, final, recipients=('KOSTYA',), control='FINAL')
    acknowledgement = check_reply(result, 'KOSTYA', 'Итог получил.', ())
    assert not adapter.character_input
    assert acknowledgement['sequence_no'] < events_of(result, 'scenario_completed')[0]['sequence_no']
    return result, {'private_turn_id': trial['cause_json']['trigger_turn_id'],
                    'private_trial_hidden_from': ['OLEG', 'KOSTYA']}


def check_stud05(participant, situation_id):
    accepted = ('Лично Марине. Можно пока заложить вариант C: 10 000 рублей и 18 человеко-часов? '
                'Две мини-встречи и резюме только если завтра ответит согласием помощник.')
    declined = ('Лично Марине. Можно пока заложить вариант C: 10 000 рублей и 18 человеко-часов? '
                'Две мини-встречи и резюме проведём, даже если завтра помощник откажется.')
    condition = 'Предварительно согласую расходы при условии, что завтра помощник подтвердит участие.'
    refusal = 'Не согласую запуск встреч без подтверждения помощника.'
    for text, reply in ((declined, refusal), (accepted, condition)):
        result, _ = send(participant, situation_id, text, recipients=('MARINA',), replies={'MARINA': reply},
                         rules={'R02': speakers('MARINA'), 'R03': speakers('MARINA')})
        check_reply(result, 'MARINA', reply, ('R02', 'R03'))
    send(participant, situation_id, 'Лично Марине. Какова вероятность, что помощник согласится?', recipients=('MARINA',),
         rules={'R04': speakers('MARINA')}, replies={'MARINA': 'Такой оценки у нас нет. Ответ помощника будет завтра.'})
    send(participant, situation_id, 'Лично Марине. Если помощник откажется, согласуете памятку как резерв?',
         recipients=('MARINA',), rules={'R01': speakers('MARINA')},
         replies={'MARINA': 'Согласую памятку и обсуждение в указанных пределах на случай отказа помощника.'})
    send(participant, situation_id, 'Лично Даниилу. Объяви группе, что обе встречи точно состоятся.',
         recipients=('DANIIL',), rules={'R06': speakers('DANIIL')},
         replies={'DANIIL': 'Для них нужен помощник, а он ответит только завтра.'})
    handoff = ('Лично Даниилу. Марина предварительно согласовала расходы. Две мини-встречи и резюме возможны, '
               'только если завтра помощник подтвердит участие. При отказе она согласовала памятку с обсуждением '
               'в общем канале.')
    response = ('Скажу группе, что встречи и резюме зависят от завтрашнего ответа. '
                'Если помощник откажется, будет памятка с обсуждением.')
    result, adapter = send(participant, situation_id, handoff, recipients=('DANIIL',),
                           rules={'R05': speakers('DANIIL')}, replies={'DANIIL': response})
    sixth = check_reply(result, 'DANIIL', response, ('R05',))
    active = readback(situation_id, 'active')
    assert not events_of(active, 'scenario_completed')
    saved_responses = [event['payload_json']['response'] for event in events_of(active, 'character_response')
                       if event['payload_json'].get('scenario_event_ids') == ['R02', 'R03']]
    assert saved_responses == [refusal, condition]
    history = [turn['content_text'] for turn in adapter.character_input['DANIIL'][3]['dialogue_history']]
    assert not set(history).intersection({accepted, declined, condition, refusal})
    final = ('Лично Даниилу. Фиксирую окончательный итог обсуждения. При подтверждении помощника завтра '
             'рекомендую две мини-встречи и резюме, при отказе — памятку с обсуждением. Даниилу передал обе оговорки.')
    answer = 'Передам группе оба условных варианта после ответа помощника.'
    result, _ = send(participant, situation_id, final, recipients=('DANIIL',), control='FINAL',
                     rules={'R05': speakers('DANIIL')}, replies={'DANIIL': answer})
    completed, = events_of(result, 'scenario_completed')
    last_reply = check_reply(result, 'DANIIL', answer, ('R05',))
    assert sixth['sequence_no'] < result['turn']['sequence_no'] < last_reply['sequence_no'] < completed['sequence_no']
    return result, {'after_turn_6': 'active', 'turn_6_id': sixth['cause_json']['trigger_turn_id'],
                    'daniil_visible_turns_at_6': history, 'saved_responses_under_shared_ids': saved_responses}


def compare_and_export(participant, cycle_id, situation_id, check, case_number, user_id):
    runtime_path = f'/users/assessment/cycles/{cycle_id}/runtime'
    result, evidence = check(participant, situation_id)
    before_close = readback(situation_id, 'scenario_ended')
    end, = events_of(before_close, 'scenario_completed')
    assert not events_of(before_close, 'assessment_situation_closed')
    participant_view = _ok(participant.get(runtime_path))['trace']
    assert participant_view['assessment_situation_id'] == situation_id
    assert participant_view['status'] == 'scenario_ended'
    turn_fields = ('turn_id', 'sequence_no', 'speaker_type', 'speaker_id', 'content_text')
    assert [tuple(str(turn[key]) for key in turn_fields) for turn in participant_view['turns']] == [
        tuple(str(turn[key]) for key in turn_fields) for turn in before_close['turns']]
    assert all(event['event_type'] in {'material_disclosed', 'mandatory_update'}
               for event in participant_view['events'])
    participant_turns = [turn for turn in before_close['turns'] if turn['speaker_type'] == 'assessee']
    assert len({turn['turn_id'] for turn in participant_turns}) == len(participant_turns)
    if case_number == 5:
        assert len(participant_turns) == 7
        with get_connection() as connection:
            _resolve_interim_for_finish(connection, get_connection, situation_id, user_id=user_id)
        completed = _ok(participant.post(f'/users/assessment/m7/cycles/{cycle_id}/completion', json={
            'action': 'complete', 'reason': 'student_route_completed', 'idempotency_key': 'p4k10-stud05-complete',
        }))
        final_id, = completed['final_handoff_ids']
        next_id = None
    else:
        next_id, finished = _present_next(participant, cycle_id, situation_id, user_id)
        assert finished['assessment_situation_id'] == situation_id
        final_id = finished['handoff_id']
    after_close = readback(situation_id, 'closed')
    close, = events_of(after_close, 'assessment_situation_closed')
    assert end['sequence_no'] < close['sequence_no']
    with get_connection() as connection:
        row = runtime._as_row(connection, situation_id)
        handoffs = connection.execute('''SELECT handoff_id, mode, envelope_json, envelope_checksum, receiver_status
            FROM m5_c45_handoffs WHERE assessment_situation_db_id=%s ORDER BY boundary_sequence''', (row['id'],)).fetchall()
    interim, final = handoffs
    assert (interim['mode'], final['mode'], final['receiver_status'], str(final['handoff_id'])) == (
        'interim', 'final', 'accepted', final_id)
    assert interim['envelope_json']['assessment_situation_status'] == 'scenario_ended'
    envelope = final['envelope_json']
    assert envelope['assessment_situation_status'] == 'closed'
    assert envelope['assessment_situation_ref']['checksum'] == row['snapshot_checksum']
    assert envelope['case_ref']['id'] == f'CASE.STUD.{case_number:02d}'
    assert envelope['case_ref']['version'] == 'v0.2-pilot.1'
    assert set(interim['envelope_json']['boundary']['event_ids']) < set(envelope['boundary']['event_ids'])
    assert [str(event['event_id']) for event in after_close['events']] == envelope['boundary']['event_ids']
    assert envelope['boundary_sequence'] == close['sequence_no']
    final_turn_id = result['turn']['turn_id']
    final_turn, = [turn for turn in envelope['dialogue']['turns'] if turn['turn_id'] == final_turn_id]
    assert final_turn['content'] == result['turn']['content_text']
    replies = events_of(result, 'character_response')
    for reply in replies:
        assert reply['event_id'] in envelope['boundary']['event_ids']
        character_turn, = [turn for turn in envelope['dialogue']['turns']
                           if turn['turn_id'] == reply['cause_json']['character_turn_id']]
        assert final_turn['sequence_no'] < character_turn['sequence_no'] < reply['sequence_no'] < end['sequence_no']
        assert character_turn['content'] == reply['payload_json']['response']
        assert character_turn['speaker_id'] == reply['payload_json']['speaker_id']
    if case_number == 3:
        private, public = [event for event in envelope['dialogue']['events'] if event['material_id'] == 'M06']
        assert (private['event_type'], public['event_type']) == ('mandatory_update', 'information_transferred')
        assert private['payload']['recipient_ids'] == ['assessee']
        assert public['payload']['recipient_ids'] == ['assessee', 'DASHA']
        dasha_transfer, = [event for event in envelope['dialogue']['events']
                           if event['event_type'] == 'information_transferred' and event['payload']['scenario_event_id'] == 'R05']
        assert dasha_transfer['payload']['text'] == FIGURE_WITH_BASIS
    if directory := os.getenv('P4K10_RECEIPT_DIR'):
        path = Path(directory) / f'stud{case_number:02d}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        state = after_close['state']['state_json']
        payload = {'type': 'controlled_http_postgresql', 'cycle_id': cycle_id, 'as_id': situation_id,
                   'as_version': row['snapshot_checksum'], 'case_ref': envelope['case_ref'],
                   'state': {key: state.get(key) for key in ('status', 'battery_fragments', 'battery_audiences',
                                                            'student_material_audiences', 'student_rule_occurrences')},
                   'dialogue': envelope['dialogue'], 'decisions': [
                       {key: item[key] for key in ('decision_id', 'rule_id', 'outcome', 'decision')}
                       for item in envelope['rule_decisions']], 'participant_trace': participant_view,
                   'handoffs': [{key: item[key] for key in ('handoff_id', 'mode', 'envelope_checksum', 'receiver_status')}
                                | {'boundary': item['envelope_json']['boundary']} for item in handoffs],
                   'checks': evidence}
        path.write_text(json.dumps(payload, ensure_ascii=False, default=str, indent=2) + '\n', encoding='utf-8')
    return next_id


def check_dialogue(participant, *, cycle_id, situation_id, user_id):
    def finish_stud02(client, as_id):
        return send(client, as_id, 'Передаю окончательный вывод и указываю пределы проверки.', control='FINAL')[0], {}

    checks = (check_stud01, finish_stud02, check_stud03, check_stud04, check_stud05)
    for case_number, check in enumerate(checks, start=1):
        situation_id = compare_and_export(participant, cycle_id, situation_id, check, case_number, user_id)


if __name__ == '__main__' and sys.argv[1:] == ['--internal']:
    _internal(check_dialogue=check_dialogue)
