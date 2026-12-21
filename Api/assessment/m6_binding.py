"""Проверка цепочки плана, предъявления и пары при повторном чтении М6."""
from datetime import datetime

from Api.assessment import addressing, m6_input, m6_policy, m6_result, submission
from Api.assessment.validation import require
from Api.m5_case_runtime import checksum


def presented(row):
    collection = row['collection_json']
    plan = row['plan_json']
    require(row['status'] == 'collection_closed' and collection
            and checksum(collection) == row['collection_checksum']
            and collection['plan'] == plan
            and collection['plan_checksum'] == row['plan_checksum'] == checksum(plan),
            'M6_COLLECTION_MISMATCH')
    return collection['presented']


def verify_closed_as(row, situation):
    """Связать ранний вход с записью закрытия AS и закреплённым планом."""
    plan = row['plan_json']
    final = situation['final_json']
    position = situation['position']
    require(checksum(plan) == row['plan_checksum'] and 0 <= position < len(plan['route'])
            and final and final['position'] == position
            and final['situation_id'] == str(situation['situation_id'])
            and final['assessment_id'] == str(row['assessment_id'])
            and final['plan_checksum'] == row['plan_checksum']
            and checksum(final) == situation['final_checksum']
            and final['source']['case'] == plan['route'][position]['case']
            and final['source']['targets'] == plan['route'][position]['targets']
            and (situation['case_id'], situation['case_version']) ==
                (final['source']['case']['id'], final['source']['case']['version'])
            and situation['close_reason'] == final['close_reason'],
            'M6_CLOSED_SOURCE_MISMATCH')
    for key in ('presented_at', 'closed_at'):
        require(final[key] and situation[key] and datetime.fromisoformat(final[key]) == situation[key],
                'M6_PRESENTED_TIME_MISMATCH')


def verify_situation(row, situation):
    """Используем только AS, вошедшие в сохранённый состав сбора."""
    final = situation['final_json']
    identity = str(situation['situation_id'])
    records = [item for item in presented(row) if item['situation_id'] == identity]
    require(len(records) == 1 and final['situation_id'] == identity
            and final['assessment_id'] == str(row['assessment_id'])
            and records[0]['position'] == final['position'] == situation['position']
            and records[0]['case_id'] == final['source']['case']['id']
            and records[0]['case_version'] == final['source']['case']['version']
            and records[0]['final_checksum'] == situation['final_checksum'] == checksum(final)
            and records[0]['close_reason'] == final['close_reason'],
            'M6_PRESENTED_SOURCE_MISMATCH')
    # PostgreSQL возвращает TIMESTAMPTZ в часовом поясе подключения.
    for key in ('presented_at', 'closed_at'):
        require(final[key] and records[0][key]
                and datetime.fromisoformat(records[0][key]) == datetime.fromisoformat(final[key]),
                'M6_PRESENTED_TIME_MISMATCH')


def verify_pair(c, row, pair, *, criterion=None, accepted=None):
    """Заново собрать вход из замороженной AS, без обращения к текущему банку."""
    source = pair['input_json']
    if not addressing.one_reply(row['plan_json']):
        require(source.get('schema_version') != 3, 'M6_EXECUTION_MISMATCH')
        return
    situation = c.execute("""SELECT situation_id,position,case_id,case_version,presented_at,closed_at,close_reason,
        final_json,final_checksum FROM assessment_situations WHERE assessment_id=%s AND situation_id=%s AND state='closed'""",
        (row['assessment_id'], pair['situation_id'])).fetchone()
    require(situation and str(pair['assessment_id']) == str(row['assessment_id']), 'M6_PAIR_OWNER_MISMATCH')
    early = m6_policy.starts_after_as(row['plan_json'])
    if early:
        verify_closed_as(row, situation)
    if not early or row['status'] == 'collection_closed':
        verify_situation(row, situation)
    final = situation['final_json']
    if early:
        require(final['close_reason'] == submission.TEXT, 'M6_UNEXPECTED_WORK_FOR_CLOSED_AS')
    targets = final['source']['targets']
    ordinal = pair['ordinal']
    require(0 <= ordinal < len(targets) and targets[ordinal]['indicator_id'] == pair['indicator_id']
            and pair['source_checksum'] == situation['final_checksum']
            and checksum(source) == pair['input_checksum'], 'M6_PAIR_SOURCE_CHANGED')
    package = source['mechanism']
    if early:
        package = m6_input.prompt_package(row['plan_json']['m6_mechanism']['version'])
        if criterion is None:
            criterion = m6_input.resolve_criteria(c, row)[pair['indicator_id']]
    expected = m6_input.build(row, final, pair['source_checksum'], targets[ordinal],
                              criterion or source['criterion'], [], package)
    require(expected == source, 'M6_PAIR_INPUT_CHANGED')
    if accepted is None:
        return
    value = accepted['result_json']
    require(checksum(value) == accepted['result_checksum']
            and value['contract'] == 'assessment-m6-result/1'
            and value['assessment_id'] == source['assessment_id'] and value['as_id'] == source['as']['id']
            and value['case'] == source['as']['case'] and value['source_checksum'] == pair['source_checksum']
            and value['input_checksum'] == pair['input_checksum'] and value['criterion_ref'] == source['criterion']['ref']
            and value['mechanism_ref'] == source['mechanism']['ref'], 'M6_ACCEPTED_SOURCE_MISMATCH')
    m6_result.validate(value['result'], source)
