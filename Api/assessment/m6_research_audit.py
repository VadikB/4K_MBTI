"""Сверка фактического показа с сериализованным входом М6."""
import hashlib
import json

from Api.m5_case_runtime import checksum


def compare(final, criterion, payload):
    """События закрытого снимка служат независимым источником фактов."""
    actual = payload['as']['recording']
    visible = {}
    for event in final['history']:
        recipients = event['recipients']
        kind = event['kind']
        if kind == 'material' and 'participant' in recipients:
            source = event['payload']
            body = {key: source.get(key) for key in ('material_id', 'text', 'event_id')}
            body['complete'] = source.get('complete', True)
        elif kind == 'turn' and ('participant' in recipients or event['author'] == 'participant'):
            body = None
        else:
            continue
        visible[event['id']] = (event, body)
    transmitted = {event['id']: event for event in actual['history'] if event['kind'] in {'material', 'turn'}}
    issues = []
    if final.get('source') and (payload['as'].get('snapshot_checksum') != checksum(final)
                               or payload['as'].get('case') != final['source']['case']):
        issues.append({'code': 'M6_AS_SNAPSHOT_MISMATCH'})
    comparisons = []
    for identity, (event, material) in visible.items():
        seen = transmitted.get(identity)
        fields = ['sequence_no', 'kind', 'author', 'recipients', 'text']
        different = [] if seen is None else [key for key in fields if event[key] != seen.get(key)]
        if seen is not None and material is not None:
            incoming = seen.get('payload') or {}
            different.extend('material.' + key for key in material if material[key] != incoming.get(key))
        state = 'missing' if seen is None else 'different' if different else 'match'
        if state != 'match':
            issues.append({'code': 'M6_VISIBLE_EVENT_' + state.upper(), 'event_id': identity,
                           'material_id': material['material_id'] if material else None, 'fields': different})
        comparisons.append({'event_id': identity, 'material_id': material['material_id'] if material else None,
                            'visible_sequence': event['sequence_no'], 'sent_sequence': seen.get('sequence_no') if seen else None,
                            'result': state})
    if transmitted.keys() - visible.keys() or len(transmitted) != sum(
        item['kind'] in {'material', 'turn'} for item in actual['history']
    ):
        issues.append({'code': 'M6_EXTRA_OR_DUPLICATED_EVENT'})
    if list(transmitted) != [key for key in visible if key in transmitted]:
        issues.append({'code': 'M6_EVENT_ORDER_MISMATCH'})
    differences = [key for key in criterion.keys() | payload['criterion'].keys()
                   if criterion.get(key) != payload['criterion'].get(key)]
    if differences or payload['target'] != {'indicator_id': criterion['id'], 'm2_version': criterion['m2_version']}:
        issues.append({'code': 'M6_FROZEN_CRITERION_MISMATCH', 'indicator_id': criterion['id'],
                       'fields': sorted(differences)})
    if payload['as']['id'] != final['situation_id'] or payload['assessment_id'] != final['assessment_id']:
        issues.append({'code': 'M6_AS_SNAPSHOT_MISMATCH'})
    for field in ('scene', 'assignment'):
        if actual.get(field) != final['generated']['body'][field]:
            issues.append({'code': 'M6_VISIBLE_TASK_MISMATCH', 'field': field})
    return {'status': 'invalid' if issues else 'verified', 'events': comparisons, 'issues': issues}


def inspect_serialized(body, final, criterion):
    try:
        wire = json.loads(body)
        result = compare(final, criterion, json.loads(wire['messages'][1]['content'].rsplit('\n', 1)[1]))
    except (ValueError, KeyError, TypeError, IndexError):
        result = {'status': 'invalid', 'events': [], 'issues': [{'code': 'M6_SERIALIZED_INPUT_INVALID'}]}
    return {**result, 'serialized_sha256': hashlib.sha256(body).hexdigest(),
            'stage': 'serialized_request_before_dispatch'}
