from copy import deepcopy
from threading import Thread

from Api.cycle_execution_manifest import ROOT
from Api.m5_specialist_passport_catalog import CATALOG_PATH, load_catalog
from Api.specialist_dialogue import completion_valid
from Api.specialist_preparation import ProviderQueue, candidate_errors, review_errors


def test_live_turn_precedes_queued_preparation():
    queue = ProviderQueue()
    order = []

    def enter(name, live):
        with queue.slot(live=live):
            order.append(name)

    with queue.slot(live=False):
        background = Thread(target=enter, args=('background', False))
        background.start()
        with queue.condition:
            assert queue.condition.wait_for(lambda: len(queue.waiters) == 1, timeout=2)
        live = Thread(target=enter, args=('live', True))
        live.start()
        with queue.condition:
            assert queue.condition.wait_for(lambda: len(queue.waiters) == 2, timeout=2)
    background.join(timeout=2)
    live.join(timeout=2)
    assert order == ['live', 'background']


def test_spec08_requires_both_evidenced_bases():
    source = load_catalog(ROOT / CATALOG_PATH)['cases']['CASE.SPEC.08', 'v0.8']
    history = [{'id': 'participant', 'author': 'participant', 'text': 'Подготовлю раздел A.'},
               {'id': 'colleague', 'author': 'C1', 'text': 'По B разногласие сохраняется.'}]
    completion = {'ended': True, 'reason': 'alternative',
        'next_action': {'established': True, 'turn_id': 'participant', 'evidence': 'Подготовлю раздел A.'},
        'disagreement': {'established': False, 'turn_id': 'colleague', 'evidence': 'По B разногласие сохраняется.'}}
    assert not completion_valid(source, completion, history)
    completion['disagreement']['established'] = True
    assert completion_valid(source, completion, history)
    completion['disagreement']['evidence'] = 'Все согласны.'
    assert not completion_valid(source, completion, history)


def test_ct17_admission_requires_all_checks_and_actual_quote():
    source = load_catalog(ROOT / CATALOG_PATH)['cases']['CASE.SPEC.02', 'v0.11']
    candidate = {'items': {'P00': {'text': 'Коллеге — рекомендация. Заказчику — отдельный статус «на проверке».'}}}
    response = {'checks': [{'id': key, 'passed': True, 'evidence': candidate['items']['P00']['text'],
        'reason': 'Различимые адресные результаты.'} for key in ['role', 'materials', 'mechanics', 'independence'] +
        [item['id'] for item in source['case_type_binding']['types']]]}
    assert not review_errors(source, candidate, response)
    invalid = deepcopy(response)
    invalid['checks'] = [row for row in invalid['checks'] if row['id'] != 'CT17']
    assert review_errors(source, candidate, invalid)
    invalid = deepcopy(response)
    invalid['checks'][-1]['evidence'] = 'Несуществующая цитата.'
    assert review_errors(source, candidate, invalid)


def test_missing_start_material_has_concrete_finding():
    source = load_catalog(ROOT / CATALOG_PATH)['cases']['CASE.SPEC.01', 'v0.11']
    assert any('Стартовые' in finding for finding in candidate_errors(source, {'body': {'opening': ['P00']}}))


def test_after_reply_event_uses_the_actual_colleague_turn():
    from Api.specialist_dialogue import apply_events
    packet = {'body': {'events': [{'id': 'E1', 'authors': ['C2'], 'recipients': ['participant'], 'materials': ['M']}]},
              'items': {'M': {'text': 'Контрольный закрытый материал.'}}}
    history = [{'id': 'own', 'author': 'participant', 'text': 'Предлагаю порядок работы.'},
               {'id': 'reply', 'author': 'C1', 'text': 'Согласен выполнить свою часть.'}]
    result = apply_events(packet, [{'id': 'E1', 'author': 'C2', 'recipients': ['participant'],
        'materials': ['M'], 'evidence_turn_id': 'reply', 'evidence': history[1]['text']}],
        history, 'own', history[0]['text'], ['C1'])
    assert len(history) == 2
    assert result[-1]['author'] == 'C2'
    assert result[-1]['recipients'] == ['participant']
    assert result[-1]['material_id'] == 'M'


def test_transfer_cannot_change_the_participants_recipient():
    import pytest
    from Api.specialist_dialogue import apply_events
    packet = {'body': {'events': [{'id': 'E1', 'authors': ['participant'], 'recipients': ['C1','C2'], 'materials': ['M']}]},
              'items': {'M': {'text': 'Контрольный материал.'}}}
    history = [{'id': 'own', 'author': 'participant', 'text': 'Передаю C1.'}]
    with pytest.raises(ValueError, match='ASSESSMENT_EVENT_DELIVERY_INVALID'):
        apply_events(packet, [{'id': 'E1', 'author': 'participant', 'recipients': ['C2'], 'materials': ['M'],
            'evidence': history[0]['text']}], history, 'own', history[0]['text'], ['C1'])


def test_automatic_document_is_not_issued_after_explicit_submission():
    import pytest
    from Api.specialist_dialogue import apply_events
    packet = {'body': {'events': [{'id': 'E1', 'authors': ['C2'], 'recipients': ['participant'], 'materials': ['M']}]},
              'items': {'M': {'text': 'Контрольный материал.'}}}
    history = [{'id': 'own', 'author': 'participant', 'text': 'Сдаю имеющийся результат.'}]
    with pytest.raises(ValueError, match='ASSESSMENT_EVENT_AFTER_EXPLICIT_SUBMISSION'):
        apply_events(packet, [{'id': 'E1', 'author': 'C2', 'recipients': ['participant'], 'materials': ['M'],
            'evidence': history[0]['text']}], history, 'own', history[0]['text'], [], final=True)
