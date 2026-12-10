"""Controlled provider answers for the v1.5 HTTP acceptance path."""
from copy import deepcopy
import json
from types import SimpleNamespace
from threading import Event

from Api.cycle_execution_manifest import ROOT
from Api.m5_specialist_passport_catalog import CATALOG_PATH, load_catalog
from tests.spec02_v010_fixture import PACKETS


class PassportGateway:
    def __init__(self):
        self.calls = []
        self.block_case = None
        self.preparation_waiting = Event()
        self.release_preparation = Event()
        self.defects = set()
        self.always_reject = False
        self.catalog = load_catalog(ROOT / CATALOG_PATH)['cases']
        self.events = []
        self.speakers = []
        self.reply = 'Получил ваш фрагмент. Этого недостаточно для начала работы.'
        self.completion = {'ended': False}

    def chat_with_trace(self, messages, **kwargs):
        payload = json.loads(messages[-1]['content'])
        key = kwargs['routing_key']
        self.calls.append((key, deepcopy(payload)))
        if ':generation:' in key:
            source = self.catalog[payload['refs']['case']['id'], payload['refs']['case']['version']]
            if source['ref']['id'] == self.block_case:
                self.preparation_waiting.set()
                if not self.release_preparation.wait(timeout=15):
                    raise RuntimeError('TEST_PREPARATION_RELEASE_TIMEOUT')
            scenario = source['passport']['Сценарий']
            case_id = source['ref']['id']
            items = {item['ID']: {'id': item['ID'], 'title': item['Название'], 'text': item['Содержание']}
                     for item in scenario['Материалы']}
            if case_id == 'CASE.SPEC.02':
                for name, text in PACKETS['hr'].items():
                    if name in items:
                        items[name]['text'] = text
                items['P00']['text'] = ('Подготовьте рекомендацию коллеге по A и B. Отдельно подготовьте короткий '
                    'черновик заказчику со статусом и следующим шагом. Содержание обоих текстов выберите сами.')
            if case_id == 'CASE.SPEC.03':
                items['M04']['text'] = 'Закрытое уточнение: выгрузка задержится до 16:00. C1 и C3 этого пока не знают.'
            if case_id == 'CASE.SPEC.08':
                items['M02']['text'] = 'Актуальная версия 3: готовить можно раздел A. Выполнение B требует отдельного разрешения.'
                items['M03']['text'] = 'Получатель готовит передачу, но не располагает актуальным фрагментом версии 3.'
            actors = [] if case_id in ('CASE.SPEC.02', 'CASE.SPEC.07') else [
                {'id': 'C1', 'name': 'Коллега-получатель', 'known_materials': ['M01']},
                {'id': 'C2', 'name': 'Автор уточнения', 'known_materials': list(items)},
                {'id': 'C3', 'name': 'Коллега-согласующий', 'known_materials': ['M01']}]
            events = [{'id': item['ID'], 'materials': item.get('Передаваемые материалы', []),
                       'recipients': ['participant'] + [actor['id'] for actor in actors],
                       'authors': ['participant', 'server'] + [actor['id'] for actor in actors], 'condition': item['Условие']}
                      for item in scenario['События']]
            candidate = {'body': {'actors': actors, 'opening': scenario['Старт']['Последовательность предъявления'],
                                   'events': events, 'completion': scenario['Завершение']}, 'items': items}
            if case_id == 'CASE.SPEC.01' and (self.always_reject or case_id not in self.defects):
                self.defects.add(case_id)
                candidate['body']['opening'] = [name for name in candidate['body']['opening'] if name != 'M03']
            if case_id == 'CASE.SPEC.03' and case_id not in self.defects:
                self.defects.add(case_id)
                candidate['body']['actors'][0]['known_materials'].append('M04')
            result = candidate
        elif ':admission:' in key:
            source, candidate = payload['source'], payload['candidate']
            keys = ['role', 'materials', 'mechanics', 'independence'] + [item['id'] for item in source['case_type_binding']['types']]
            bad = source['ref']['id'] == 'CASE.SPEC.03' and 'M04' in candidate['body']['actors'][0]['known_materials']
            result = {'checks': [{'id': name, 'passed': not bad,
                'evidence': candidate['items']['P00']['text'],
                'reason': 'M04 выдан C1 со старта, утрачен самостоятельный выбор передачи.' if bad else
                          'Контролируемая проверка сохранённых материалов и самостоятельного выбора.'} for name in keys]}
        elif ':character:' in key:
            known = json.dumps(payload['known'], ensure_ascii=False)
            if 'Закрытое уточнение: выгрузка задержится до 16:00' in known:
                text = 'Получил полный документ, учту задержку до 16:00.'
            elif 'выгрузка задержится.' in known:
                text = 'Знаю о задержке, точное время мне пока не передано.'
            elif 'разногласие' in payload['message']:
                text = 'По B существенное разногласие сохраняется.'
            elif 'готовить можно раздел A.' in known:
                text = 'Я могу подготовить раздел A.'
            else:
                text = 'Полученных сведений недостаточно для начала работы.'
            result = {'text': text}
        elif ':completion:' in key:
            completion = self.completion
            if hasattr(self, 'finish_basis'):
                last = payload['history'][-1]
                first = self.finish_basis['first']
                completion = {'ended': True, 'reason': 'alternative',
                    'next_action': {'established': True, 'turn_id': first['id'], 'evidence': first['text']},
                    'disagreement': {'established': True, 'turn_id': last['id'], 'evidence': last['text']}}
            result = {'completion': completion}
        elif payload.get('final_submission'):
            result = {'events': [], 'speakers': [], 'completion': {'ended': False}}
            if 'Передаю M04 полностью' in payload['history'][-1]['text']:
                result['events'] = [{'id': 'E02_TRANSFER', 'author': 'participant', 'recipients': ['C1'],
                                     'materials': ['M04'], 'text': '', 'evidence': payload['history'][-1]['text']}]
        else:
            result = {'events': self.events, 'speakers': self.speakers, 'completion': {'ended': False}}
        return SimpleNamespace(content=json.dumps(result, ensure_ascii=False), sent={'messages': messages},
                               provider={'controlled': True, 'finish_reason': 'stop'})


def exercise_dialogue(client, gateway, opened, situation, finish_author):
    prefix = f"/users/assessment/started/{opened['assessment_id']}/situations/{situation['as_id']}"
    number = situation['case_id'].rsplit('.', 1)[-1]

    def send(text, *, event_id=None, addresses=(), materials=(), fragment='', speaker=None, completion=None):
        gateway.events = ([{'id': event_id, 'author': ('C2' if event_id == 'E01_UPDATE' else 'C1' if event_id == 'E01_DOCUMENT' else 'participant'), 'recipients': list(addresses), 'materials': list(materials),
                            'text': fragment, 'evidence': text}] if event_id else [])
        gateway.speakers = [speaker] if speaker else []
        gateway.completion = completion or {'ended': False}
        payload = {'request_id': f'{number}-turn-{len(gateway.calls)}', 'content': text,
                   'recipients': list(addresses)}
        response = client.post(prefix + '/turns', json=payload)
        assert response.status_code == 200, response.text
        count = len(gateway.calls)
        assert client.post(prefix + '/turns', json=payload).json() == response.json()
        assert len(gateway.calls) == count
        return response.json(), payload['request_id']

    if number == '01':
        delivered, _ = send('Заказчик, передайте исходный документ.', event_id='E01_DOCUMENT',
                            addresses=('participant',), materials=('M02',))
        rows = [row for row in delivered['current']['history'] if row.get('material_id') == 'M02']
        assert len(rows) == 1 and rows[0]['event_id'] == 'E01_DOCUMENT'
    if number == '03':
        # The closed document is actually delivered only to the participant.
        first, _ = send('Скорректируем порядок работы после реакции коллег.', event_id='E01_UPDATE',
                        addresses=('participant',), materials=('M04',))
        delivered = [row for row in first['current']['history'] if row.get('material_id') == 'M04']
        assert len(delivered) == 1 and delivered[0]['recipients'] == ['participant']
        # A partial retelling gives C1 only the chosen meaning, not the document.
        send('C1, выгрузка задержится.', event_id='E02_TRANSFER', addresses=('C1',),
             fragment='выгрузка задержится.', speaker='C1')
        character = [payload for key, payload in gateway.calls if ':character:' in key][-1]
        known = json.dumps(character['known'], ensure_ascii=False)
        assert 'выгрузка задержится.' in known and '16:00' not in known
        send('C1, передаю M04 полностью.', event_id='E02_TRANSFER', addresses=('C1',),
             materials=('M04',), speaker='C1')
        character = [payload for key, payload in gateway.calls if ':character:' in key][-1]
        assert '16:00' in json.dumps(character['known'], ensure_ascii=False)
        assert '16:00' not in json.dumps(next(actor for actor in gateway.catalog[
            'CASE.SPEC.03', 'v0.7']['passport']['Сценарий']['Материалы'] if actor['ID'] == 'M01'), ensure_ascii=False)
    if number == '08':
        gateway.reply = 'Я могу подготовить раздел A.'
        first, first_id = send('C1, готовить можно раздел A.', event_id='E01_SHARE', addresses=('C1',),
            fragment='готовить можно раздел A.', speaker='C1', completion={'ended': True,
                'reason': 'alternative', 'next_action': {'established': True, 'turn_id': 'absent', 'evidence': 'A'},
                'disagreement': {'established': False}})
        assert first['position'] == opened['route'].index(situation)
        first_reply = next(row for row in reversed(first['current']['history']) if row['author'] == 'C1')
        character = [payload for key, payload in gateway.calls if ':character:' in key][-1]
        known = json.dumps(character['known'], ensure_ascii=False)
        assert 'готовить можно раздел A.' in known and 'Выполнение B требует' not in known
        gateway.reply = 'По B существенное разногласие сохраняется.'
        # The actual reply's ID is assigned by the runtime. The completion gateway cites it.
        gateway.finish_basis = {'first': first_reply, 'author': finish_author}
        result, _ = send('Следующее действие определено, но по B остаётся разногласие.',
                         addresses=('C1',), speaker='C1' if finish_author == 'colleague' else None)
        del gateway.finish_basis
        assert result['position'] == opened['route'].index(situation) + 1
        return True
    return False
