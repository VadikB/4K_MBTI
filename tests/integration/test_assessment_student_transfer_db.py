"""Exercise addressed delivery and information receipts on the ordinary STUD.03 route."""

from datetime import datetime, timezone
import json

import pytest

from Api.assessment import runtime, storage, worker
from Api.m5_case_runtime import checksum
from tests.assessment_assignment_fixtures import release_db
from tests.integration import test_assessment_assignment_db as ordinary
from tests.integration.test_assessment_assignment_db import guard_assessment_sql
from tests.integration.test_assessment_runtime_db import command, drain


pytestmark = pytest.mark.integration
SUMMARY = 'Версия 4. Показатель 73. Основание: сверка с журналом за 12 декабря. Отдельный показатель 8.'
WINDOW = 'Даша доступна с 14:00 до 15:00.'
FULL = 'Версия 4, показатель 73, основание — сверка с журналом за 12 декабря.'
FORWARDED = {
    'Передаю только показатель: 73.': ('M06', '73', '73', '73', 'Показатель 73 получил. Какая версия актуальна?'),
    'Передаю отдельно показатель: 8.': ('M06', '8', '8', '8', 'Получил отдельный показатель 8.'),
    f'Передаю своими словами. {FULL}': ('M06', SUMMARY, FULL, 'показатель 73', f'Учту переданные сведения. {FULL}'),
    f'Артём, передаю рабочее окно. {WINDOW}': ('M04', WINDOW, WINDOW, '14:00 до 15:00', 'Учту окно с 14:00 до 15:00.'),
    'Сообщаю группе проверенную редакцию. Версия 4.': ('M06', 'Версия 4.', 'Версия 4.', 'Версия 4', 'Учту версию 4.'),
}
LIMITED = 'Артём, сообщи только показатель и его основание.'
QUESTION = 'Артём, какой показатель по новой сводке и на чём он основан?'
PRIVATE = 'Артём, пришли полную сводку мне в личный разговор.'
GROUP = 'Артём, теперь передай полный документ всем в общий чат.'
PROMISE = 'Даша, позже пришлю M06. Пока сводку и сведения не отправляю.'
UNRELATED = 'Даша, кабинет 73. Сведения из сводки пока не отправляю.'


def _controlled(seen):
    def provider(messages, job):
        body = json.loads(messages[0]['content'])
        if job['kind'] in {'prepare', 'review'}:
            response = ordinary._controlled_as(messages, job)
            if job['kind'] == 'prepare':
                content = json.loads(response['content'])
                for key, text in {'M04': WINDOW, 'M06': SUMMARY}.items():
                    if key in content['materials']:
                        content['materials'][key] = text
                response['content'] = json.dumps(content, ensure_ascii=False)
            return response

        action = body['action']
        if job['kind'] == 'dialogue':
            result = {'intent': 'continue', 'actions': []}
            if action['phase'] == 'after_participant':
                turn = action['current_turn']
                text = turn['text']
                basis = {'history_id': turn['id'], 'quote': text}
                if 'R03' in action['allowed_actions'] and text in {LIMITED, QUESTION, PRIVATE, GROUP}:
                    result['actions'].append({'rule_id': 'R03', 'basis': [basis],
                                              'delivery_scope': 'document'})
                elif text == PROMISE:
                    result['actions'].append({'rule_id': 'R05', 'basis': [basis], 'receipt': {
                        'kind': 'received', 'anchor': 'позже пришлю', 'source': basis}})
                elif text == UNRELATED or text in FORWARDED:
                    material, original, excerpt, anchor, _ = FORWARDED.get(text, ('M06', '73', '73', '73', ''))
                    if original == '73' and any(message == text for message, *_ in seen):
                        original = 'Показатель 73.'
                    delivery, = [event for event in action['history'] if event['kind'] == 'material'
                                 and event['payload']['material_id'] == material]
                    result['actions'].append({'rule_id': 'R05', 'basis': [{**basis, 'quote': excerpt}],
                                              'receipt': {'kind': 'received', 'anchor': anchor, 'source': {
                                                  'history_id': delivery['id'], 'quote': original}}})
        else:
            assert job['kind'] == 'character' and action['reply_rule'] == 'R05'
            receipt = action['received_information']
            turn, = [event for event in body['history'] if event['id'] == receipt['turn_ref']]
            _, _, excerpt, _, reply_text = FORWARDED[turn['text']]
            assert receipt['text'] == excerpt
            assert receipt['turn_ref'] in action['allowed_visible_turn_refs']
            if 'DASHA' in action['recipients']:
                assert 'M06' not in action['allowed_material_refs']
            assert 'source' not in receipt
            seen.append((turn['text'], body['actor']['id'], turn['id'], reply_text))
            result = {'text': reply_text, 'refs': [turn['id']]}
        return {'content': json.dumps(result, ensure_ascii=False), 'provider': {'controlled': True}}

    return provider


def test_student03_keeps_information_provenance_without_granting_original(release_db, monkeypatch, guard_assessment_sql):
    def exercise(connect, identity, participant, plan, *, recovery=False, monkeypatch):
        assert plan['route'][2]['case']['id'] == 'CASE.STUD.03'
        worker.dispatcher.stop()
        monkeypatch.setattr(worker.dispatcher, 'notify', lambda: None)
        now = datetime.now(timezone.utc)
        seen = []
        provider = _controlled(seen)
        with connect() as connection:
            runtime.prepare(connection, identity, participant, at=now)

        for position in range(3):
            drain(connect, provider=provider, at=now)
            with connect() as connection:
                step = 'start' if position == 0 else 'next'
                state = command(connection, identity, participant, f'stud03-{step}-{position}', {'kind': step}, at=now)
                assert state['current_situation']['position'] == position
                if position < 2:
                    command(connection, identity, participant, f'stud03-before-{position}', {
                        'kind': 'submit', 'expected_revision': state['current_situation']['revision'],
                        'recipients': ['participant'], 'text': 'Синтетический итог предварительной ситуации.',
                    }, at=now)
        drain(connect, provider=provider, at=now)

        def send(key, text, recipients, *, original_visible=False):
            with connect() as connection:
                situation = storage.current(connection, storage.assessment(connection, identity))
                request = {'kind': 'turn', 'expected_revision': situation['revision'],
                           'recipients': recipients, 'text': text}
                command(connection, identity, participant, key, request, at=now)
            drain(connect, provider=provider, at=now)
            with connect() as connection:
                failures = connection.execute("SELECT kind,error_code FROM assessment_work WHERE state='failed'").fetchall()
                assert not failures, failures
                assert ('M06' in runtime.visible_items(connection, situation, 'DASHA')) == original_visible

        send('limited', LIMITED, ['ARTEM'])
        send('question', QUESTION, ['ARTEM'])
        with connect() as connection:
            situation = storage.current(connection, storage.assessment(connection, identity))
            assert 'M06' not in runtime.visible_items(connection, situation, 'participant')
        send('private', PRIVATE, ['ARTEM'])
        send('promise', PROMISE, ['DASHA'])
        send('unrelated', UNRELATED, ['DASHA'])
        number, one_digit, full, window, group = FORWARDED
        send('number', number, ['DASHA'])
        send('repeat-number', number, ['DASHA'])
        send('one-digit', one_digit, ['DASHA'])
        send('full', full, ['DASHA'])
        send('repeat-full', full, ['DASHA'])
        send('window', window, ['ARTEM'])
        send('group-information', group, ['ARTEM', 'DASHA'])
        send('group-document', GROUP, ['ARTEM', 'DASHA'], original_visible=True)
        send('repeat-group-document', GROUP, ['ARTEM', 'DASHA'], original_visible=True)

        with connect() as connection:
            situation = storage.current(connection, storage.assessment(connection, identity))
            command(connection, identity, participant, 'stud03-submit', {
                'kind': 'submit', 'expected_revision': situation['revision'], 'recipients': ['participant'],
                'text': 'Синтетический итог STUD.03.',
            }, at=now)
            row = connection.execute('''SELECT final_json,final_checksum FROM assessment_situations
                WHERE assessment_id=%s AND position=2''', (identity,)).fetchone()
            assert checksum(row['final_json']) == row['final_checksum']
            assert not connection.execute("SELECT id FROM assessment_work WHERE state='failed'").fetchall()

        history = row['final_json']['history']
        originals = [event for event in history if event['kind'] == 'material'
                     and event['payload']['material_id'] == 'M06' and event['payload']['event_id'] == 'R03']
        assert [event['recipients'] for event in originals] == [['participant'], ['DASHA']]
        assert all(event['payload']['complete'] and event['payload']['text'] == SUMMARY for event in originals)
        transfers = [event for event in history if event['kind'] == 'information_transfer']
        assert [event['recipients'] for event in transfers] == [
            ['DASHA'], ['DASHA'], ['DASHA'], ['ARTEM'], ['ARTEM', 'DASHA']]
        by_id = {event['id']: event for event in history}
        for transfer, message in zip(transfers, FORWARDED, strict=True):
            material, original, excerpt, anchor, _ = FORWARDED[message]
            source = transfer['payload']['source']
            assert by_id[source['history_id']]['payload']['material_id'] == material
            if material == 'M06':
                assert source['history_id'] == originals[0]['id']
            assert source['quote'] == original and transfer['text'] == excerpt and transfer['payload']['anchor'] == anchor
            assert transfer['author'] == 'participant'
            assert by_id[transfer['payload']['trigger_turn_id']]['text'] == message
            assert transfer['sequence_no'] < originals[1]['sequence_no']

        assert [(message, actor) for message, actor, _, _ in seen] == [
            (number, 'DASHA'), (one_digit, 'DASHA'), (full, 'DASHA'), (window, 'ARTEM'),
            (group, 'ARTEM'), (group, 'DASHA')]
        for _, actor, turn_id, reply_text in seen:
            reply, = [event for event in history if event['kind'] == 'turn' and event['author'] == actor
                      and event['payload'].get('turn_refs') == [turn_id]]
            assert not reply['payload']['refs'] and reply['text'] == reply_text
            assert by_id[reply['payload']['information_transfer_id']]['payload']['trigger_turn_id'] == turn_id

    monkeypatch.setattr(ordinary, '_run_controlled_assessment', exercise)
    ordinary.test_student_existing_publication_uses_same_assignment_and_plan(
        release_db, monkeypatch, False, guard_assessment_sql,
    )
