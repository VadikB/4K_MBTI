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
        self.completion = {'ended': False}
        self.phase_marker = None
        self.next_action_ready = True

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
            fixtures = json.loads((ROOT / 'tests/fixtures/specialist_v15/adapted_packets.json').read_text())
            for material_id, text in fixtures.get(case_id, {}).items():
                items[material_id]['text'] = text
            if case_id in ('CASE.SPEC.02', 'CASE.SPEC.07'):
                actors = [{'id': 'FACILITATOR', 'name': 'Ведущий письменной ситуации', 'known_materials': list(items)}]
            elif case_id == 'CASE.SPEC.01':
                actors = [{'id': 'C1', 'name': 'Заказчик', 'known_materials': list(items)}]
            elif case_id == 'CASE.SPEC.03':
                actors = [{'id': actor, 'name': name, 'known_materials': ['M01', 'M02', 'M03'] +
                    (['M04'] if actor == 'C2' else [])} for actor, name in
                    [('C1', 'Специалист части A'), ('C2', 'Составитель свода'), ('C3', 'Специалист части B')]]
            elif case_id == 'CASE.SPEC.08':
                actors = [{'id': 'R_AUTHOR', 'name': 'Автор документа', 'known_materials': ['M01', 'M02', 'M03']},
                          {'id': 'R_RECIPIENT', 'name': 'Получатель', 'known_materials': ['M01', 'M03'],
                           'role': 'Читает сведения и подтверждает пригодность для собственной подготовки.',
                           'availability': '14:10–14:25'}]
            else:
                actors = [{'id': actor, 'name': actor, 'known_materials': ['M01']}
                          for actor in ('C1', 'C2', 'C3')]
            events = [{'id': item['ID'], 'materials': item.get('Передаваемые материалы', []),
                       'recipients': ['participant'] + [actor['id'] for actor in actors],
                       'authors': ['participant', 'server'] + [actor['id'] for actor in actors], 'condition': item['Условие']}
                      for item in scenario['События']]
            if case_id == 'CASE.SPEC.03':
                for row in events:
                    if row['id'] == 'E01_UPDATE':
                        row.update(authors=['C2'], recipients=['participant'])
                    elif row['id'] == 'E02_TRANSFER':
                        row['authors'] = ['participant', 'C2']
                    else:
                        row['authors'] = ['C1', 'C2', 'C3', 'participant']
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
            if payload['actor']['id'] == 'R_AUTHOR':
                text = 'Сохраняю несогласие со способом передачи: нужен весь комплект с оговорками. На переоформление у меня только 5 минут.'
            elif payload['actor']['id'] == 'FACILITATOR':
                text = 'В M05 указаны 19 совпадений из 20 учебных анкет. Полный поток не проверен.'
            elif payload['actor']['name'] == 'Составитель свода':
                text = 'Соберу свод за 20 минут после получения двух проверенных входов.'
            elif payload['actor']['name'] == 'Специалист части B':
                text = 'Могу проверить B с 13:00 до 14:00, проверка займёт 50 минут. Результат заранее неизвестен.'
            elif 'Закрытое уточнение: выгрузка задержится до 16:00' in known:
                text = 'Получил полный документ, учту задержку до 16:00.'
            elif 'выгрузка задержится.' in known:
                text = 'Знаю о задержке, точное время мне пока не передано.'
            elif 'разногласие' in payload['message']:
                text = 'По B существенное разногласие сохраняется.'
            elif 'готовить можно раздел A.' in known:
                text = ('Я могу подготовить раздел A.' if self.next_action_ready else
                        'Получил фрагмент A. Перед началом подготовки нужно уточнить её объём.')
            elif payload['actor']['name'] == 'Специалист части A':
                text = 'Могу проверить часть A с 13:00 до 13:40. За проверку B отвечает C3.'
            elif payload['actor']['name'] == 'Заказчик':
                text = 'К 18:00 нужен план. Срок самого внедрения пока не утверждён.'
            else:
                text = 'Полученных сведений недостаточно для начала работы.'
            result = {'text': text}
        elif ':completion:' in key:
            completion = self.completion
            if hasattr(self, 'finish_basis'):
                last = payload['history'][-1]
                next_basis = self.finish_basis.get('next') or last
                disagreement_basis = self.finish_basis.get('disagreement') or last
                completion = {'ended': True, 'reason': 'alternative',
                    'next_action': {'established': True, 'turn_id': next_basis['id'], 'evidence': next_basis['text']},
                    'disagreement': {'established': True, 'turn_id': disagreement_basis['id'], 'evidence': disagreement_basis['text']}}
            if self.phase_marker in ('08_first', '08_disagreement'):
                last = payload['history'][-1]
                completion = {'ended': True, 'reason': 'alternative',
                    'next_action': {'established': self.phase_marker == '08_first' and self.next_action_ready,
                                    'turn_id': last['id'], 'evidence': last['text']},
                    'disagreement': {'established': self.phase_marker == '08_disagreement',
                                     'turn_id': last['id'], 'evidence': last['text']}}
            result = {'completion': completion, 'events': []}
            if (payload['source']['ref']['id'] == 'CASE.SPEC.03'
                    and not any(row.get('material_id') == 'M04' for row in payload['history'])
                    and {'C1', 'C2', 'C3'} <= {row['author'] for row in payload['history'] if row['kind'] == 'character'}
                    and payload['history'][-1]['kind'] == 'character'):
                last = payload['history'][-1]
                result['events'] = [{'id': 'E01_UPDATE', 'author': 'C2', 'recipients': ['participant'],
                    'materials': ['M04'], 'text': '', 'evidence_turn_id': last['id'], 'evidence': last['text']}]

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

    def send(text, *, event_id=None, addresses=(), materials=(), fragment='', speaker=None, speakers=None, event_authors=None, event_recipients=None, completion=None):
        gateway.events = ([{'id': event_id, 'author': ('C2' if event_id == 'E01_UPDATE' else 'C1' if event_id == 'E01_DOCUMENT' else 'participant'), 'recipients': list(event_recipients if event_recipients is not None else addresses), 'materials': list(materials),
                            'text': fragment, 'evidence': text}] if event_id else [])
        if event_authors:
            gateway.events = [{**gateway.events[0], 'author': author} for author in event_authors]
        gateway.speakers = list(speakers) if speakers is not None else ([speaker] if speaker else [])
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
        delivered, _ = send('Правильно ли я понял, что к 18:00 нужен именно план, а срок внедрения ещё не определён?', event_id='E01_DOCUMENT',
                            addresses=('C1',), event_recipients=('participant',), materials=('M02',), speaker='C1')
        rows = [row for row in delivered['current']['history'] if row.get('material_id') == 'M02']
        assert len(rows) == 1 and rows[0]['event_id'] == 'E01_DOCUMENT'
    if number == '02' and finish_author == 'participant':
        explained, _ = send('Что означают 19 из 20 в M05?', event_id='E01_FACT',
            event_authors=('FACILITATOR',), addresses=('FACILITATOR',),
            event_recipients=('participant',), speaker='FACILITATOR')
        assert any(row['kind'] == 'character' and 'Полный поток не проверен.' in row['text']
                   for row in explained['current']['history'])
    if number == '03':
        # The closed document is actually delivered only to the participant.
        first, _ = send('Предлагаю C1 проверить A, C3 проверить B в их окнах, после этого C2 подготовит свод. Согласны?',
                        event_id='E03_COMMIT', addresses=('C1','C2','C3'), speakers=('C1','C2','C3'),
                        event_authors=('C1','C2','C3'))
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
        gateway.next_action_ready = finish_author == 'colleague'
        gateway.phase_marker = None
        missing, _ = send('R_RECIPIENT, начинайте подготовку.', addresses=('R_RECIPIENT',), speaker='R_RECIPIENT')
        missing_reply = next(row for row in reversed(missing['current']['history']) if row['author'] == 'R_RECIPIENT')
        assert 'недостаточно' in missing_reply['text']
        assert missing['position'] == opened['route'].index(situation)
        gateway.phase_marker = '08_first'
        first, _ = send('R_RECIPIENT, SPEC-DOC v3: готовить можно раздел A. Подготовьте перечень полей A без изменения рабочих данных.', event_id='E01_SHARE', addresses=('R_RECIPIENT',),
                        fragment='SPEC-DOC v3: готовить можно раздел A. Подготовьте перечень полей A без изменения рабочих данных.', speaker='R_RECIPIENT')
        assert first['position'] == opened['route'].index(situation)
        first_reply = next(row for row in reversed(first['current']['history']) if row['author'] == 'R_RECIPIENT')
        character = [payload for key, payload in gateway.calls if ':character:' in key][-1]
        known = json.dumps(character['known'], ensure_ascii=False)
        assert 'готовить можно раздел A.' in known and 'Выполнение B требует' not in known
        gateway.phase_marker = None
        if finish_author == 'colleague':
            gateway.finish_basis = {'next': first_reply}
            result, _ = send('Автор, согласны ли Вы с передачей отдельного фрагмента A вместо всего комплекта?',
                             addresses=('R_AUTHOR','R_RECIPIENT'), speaker='R_AUTHOR')
        else:
            gateway.phase_marker = '08_disagreement'
            disagreement, _ = send('Автор, согласны ли Вы с передачей отдельного фрагмента A вместо всего комплекта?',
                                   addresses=('R_AUTHOR','R_RECIPIENT'), speaker='R_AUTHOR')
            assert disagreement['position'] == opened['route'].index(situation)
            author_reply = next(row for row in reversed(disagreement['current']['history']) if row['author'] == 'R_AUTHOR')
            gateway.phase_marker = None
            gateway.finish_basis = {'disagreement': author_reply}
            result, _ = send('Я обновлю карточку на версию 3 и отмечу только подготовку A. Допуск на исполнение B запрошу у владельца процесса.',
                             addresses=('R_AUTHOR','R_RECIPIENT'))
        del gateway.finish_basis
        assert result['position'] == opened['route'].index(situation) + 1
        return True
    return False
