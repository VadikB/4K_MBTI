"""Project visible facts for opportunity checks without choosing M2 levels."""

from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path

from Api.assessment.validation import require
from Api.assessment.addressing import ONE_REPLY


_CONTRACT = json.loads(Path(__file__).with_name('m6_observation_contract.json').read_bytes())
_RECOVERED = {'resolved', 'superseded', 'admitted_with_context_issue'}
_INTERACTION_PHASES = {'dialogue', 'character', 'queue'}
_FEEDBACK_KINDS = ('trial_feedback', 'limitation', 'other')


def _case_contract(source):
    structure = source.get('as_structure', {})
    projection = structure.get('source', {}).get('checksum')
    return _CONTRACT.get(projection, {}).get(source.get('case', {}).get('id'), {})


def _conditional(source, target):
    rule = _case_contract(source).get(target['indicator_id'])
    if rule:
        condition = sha256(target['Условие'].encode('utf-8')).hexdigest()
        require(condition == rule['condition_sha256']
                and set(rule['event_ids']) <= source['as_structure']['events'].keys(),
                'M6_OBSERVATION_CONTRACT_MISMATCH')
    return rule


def observes_reply(source, rule_id):
    return any(rule['receipt_kind'] == 'reply' and rule_id in rule['event_ids']
               for rule in _case_contract(source).values())


def reply_fact(value, text):
    if not isinstance(value, dict) or set(value) != {'kind', 'quote'} or value['kind'] not in _FEEDBACK_KINDS:
        return None
    quote = value['quote']
    return value if isinstance(quote, str) and quote.strip() and quote in text else None


def trial_fact(value, turn):
    if not turn or not isinstance(value, dict) or set(value) != {'turn_id', 'quote'}:
        return None
    quote = value['quote']
    if value['turn_id'] == turn['id'] and isinstance(quote, str) and quote.strip() and quote in turn['text']:
        return value
    return None


def _visible_facts(final, projected):
    visible = {entry['id'] for entry in projected['history']}
    history = final['history']
    opened = next(entry for entry in history if entry['kind'] == 'opened')
    boundary = next((entry for entry in history if entry['kind'] == 'turn' and entry['author'] == 'participant'
                     and entry['payload'].get('submission')), history[-1])
    actual = [entry for entry in history if opened['sequence_no'] < entry['sequence_no'] < boundary['sequence_no']]
    return actual, visible, boundary


def _reply_receipts(events, visible):
    turns = {entry['id']: entry for entry in events if entry['kind'] == 'turn' and entry['id'] in visible}
    replies = {(entry['payload']['action_id'], entry['author']): entry for entry in turns.values()
               if entry['author'] != 'participant' and entry['payload'].get('action_id')}
    for event in events:
        if event['kind'] != 'event' or 'participant' not in event['recipients']:
            continue
        payload = event['payload']
        if payload.get('mode') not in {'reply', 'transfer_reply'}:
            continue
        response = replies.get((payload.get('operation_id'), event['author']))
        trigger = turns.get(payload.get('trigger_turn_id'))
        if (response and trigger and trigger['author'] == 'participant'
                and trigger['sequence_no'] < response['sequence_no'] < event['sequence_no']):
            witness = {'kind': 'reply', 'event_id': payload['id'], 'actor': event['author'],
                       'history_id': response['id'], 'trigger_turn_id': trigger['id']}
            trial = trial_fact(payload.get('trial'), trigger)
            fact = reply_fact(payload.get('observation'), response['text'])
            if trial and fact:
                witness['trial'] = trial
                witness['feedback'] = fact
            yield witness


def _material_receipts(events, visible):
    for event in events:
        if event['kind'] != 'material' or event['id'] not in visible:
            continue
        payload = event['payload']
        if payload.get('event_id') and payload.get('complete', True):
            yield {'kind': 'material', 'event_id': payload['event_id'], 'actor': event['author'],
                   'history_id': event['id'], 'material_id': payload['material_id']}


def _at_or_before(when, bound):
    if not when or not bound:
        return True
    return datetime.fromisoformat(when) <= datetime.fromisoformat(bound)


def project(final, recording, target, problems):
    """Record proof boundaries and references from the immutable, participant-visible episode."""
    source = final['source']
    if recording.get('contract') == ONE_REPLY:
        history = recording['history']
        boundary = history[-2] if recording['has_text'] else history[-1]
        receipts = [{'kind': 'material', 'history_id': entry['id'],
                     'material_id': entry['payload']['material_id']}
                    for entry in history if entry['kind'] == 'material']
        return {'boundary_history_id': boundary['id'], 'receipts': receipts}
    rule = _conditional(source, target)
    events, visible, boundary = _visible_facts(final, recording)
    witnesses = [*_reply_receipts(events, visible), *_material_receipts(events, visible)]
    result = {'boundary_history_id': boundary['id'], 'receipts': witnesses}
    if rule is None:
        return result

    matching = [item for item in witnesses if item['kind'] == rule['receipt_kind']
                and item['event_id'] in rule['event_ids']]
    anchors = [item['history_id'] for item in matching if item['kind'] == 'material'
               or item.get('feedback', {}).get('kind') in rule['feedback_kinds']]
    classified = {item['history_id'] for item in matching if 'feedback' in item}
    relevant_roles = {role for key in rule['event_ids'] for role in source['as_structure']['events'][key]['actors']}
    unbound_reply = rule['receipt_kind'] == 'reply' and any(
        event['kind'] == 'turn' and event['id'] in visible and event['author'] in relevant_roles
        and not event['payload'].get('initial') and event['id'] not in classified
        for event in events
    )
    interrupted = any(problem['phase'] in _INTERACTION_PHASES and problem['outcome'] not in _RECOVERED
                      and _at_or_before(problem.get('occurred_at'), boundary.get('occurred_at') or final.get('closed_at'))
                      for problem in problems)
    if interrupted or recording['opening_delivery']['unconfirmed_material_ids']:
        status = 'interrupted'
    elif anchors:
        status = 'evidence_available'
    elif unbound_reply:
        status = 'unresolved'
    else:
        status = 'absent'
    result['conditional'] = {'status': status, 'event_ids': rule['event_ids'], 'candidate_history_ids': anchors}
    return result
