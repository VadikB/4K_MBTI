"""Addressed factual history and passport-driven dialogue for admitted AS."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from uuid import uuid4

from Api import specialist_assessment as assessments
from Api.cycle_execution_manifest import checksum
from Api.specialist_preparation import call
from Api.llm.deepseek_gateway import DeepSeekGateway


def event(*, kind, author, recipients, text, **fields):
    return {'id': str(uuid4()), 'at': datetime.now(timezone.utc).isoformat(), 'kind': kind,
            'author': author, 'recipients': recipients, 'text': text, **fields}


def knowledge(situation, actor):
    packet = situation['admitted_json']
    declaration = next(item for item in packet['body']['actors'] if item['id'] == actor)
    known = [{'material_id': key, 'text': packet['items'][key]['text']}
             for key in declaration['known_materials']]
    for item in situation['history_json']:
        if actor in item['recipients']:
            known.append({'material_id': item.get('material_id'), 'text': item['text']})
    return known


def completion_valid(source, completion, history):
    if not isinstance(completion, dict) or completion.get('ended') is not True:
        return False
    if completion.get('reason') == 'explicit_submission':
        evidence = completion.get('evidence')
        return bool(evidence) and evidence in history[-1]['text'] and history[-1]['author'] == 'participant'
    ending = source['passport']['Сценарий']['Завершение']
    if 'Иное условие окончания основного сценария' not in ending:
        return False
    turns = {item['id']: item for item in history}
    for key in ('next_action', 'disagreement'):
        basis = completion.get(key) or {}
        turn = turns.get(basis.get('turn_id'))
        if (basis.get('established') is not True or not turn or not basis.get('evidence')
                or basis['evidence'] not in turn['text']):
            return False
    return True


def turn(factory, *, assessment_id, as_id, user_id, request_id, content, recipients, final=False, gateway=None):
    gateway = gateway or DeepSeekGateway(operation_max_attempts=1)
    request_hash = checksum({'as_id': str(as_id), 'content': content, 'recipients': recipients, 'final': final})
    token = str(uuid4())
    with factory() as connection:
        owner = assessments.owned(connection, assessment_id, user_id)
        prior = connection.execute('''SELECT * FROM specialist_assessment_commands
            WHERE assessment_id=%s AND request_id=%s''', (assessment_id, request_id)).fetchone()
        if prior:
            if prior['request_checksum'] != request_hash:
                raise ValueError('ASSESSMENT_COMMAND_CONFLICT')
            return prior['result_json']
        row = connection.execute('''SELECT *,turn_lease>NOW() AS lease_active
            FROM specialist_assessment_situations WHERE as_id=%s AND assessment_id=%s
            AND ordinal=%s FOR UPDATE''', (as_id, assessment_id, owner['position'])).fetchone()
        if not row or row['status'] != 'admitted':
            raise ValueError('ASSESSMENT_SITUATION_NOT_READY')
        if row['turn_token'] and row['lease_active']:
            raise ValueError('ASSESSMENT_TURN_PENDING')
        situation = dict(row)
        actors = {item['id'] for item in situation['admitted_json']['body']['actors']}
        if set(recipients) - (actors | {'participant'}):
            raise ValueError('ASSESSMENT_RECIPIENT_UNKNOWN')
        history = situation['history_json']
        previous = next((item for item in history if item['id'] == request_id), None)
        if previous and (previous['text'] != content or previous['recipients'] != recipients):
            raise ValueError('ASSESSMENT_COMMAND_CONFLICT')
        if previous is None:
            item = event(kind='final_submission' if final else 'participant', author='participant', recipients=recipients, text=content)
            item['id'] = request_id
            history = history + [item]
        situation['history_json'] = history
        connection.execute('''UPDATE specialist_assessment_situations SET history_json=%s::jsonb,
            turn_token=%s,turn_lease=NOW()+INTERVAL '10 minutes' WHERE as_id=%s''',
            (json.dumps(history), token, as_id))
        prompts = owner['snapshot_json']['preparation_prompts']
        connection.commit()
    try:
        payload = {'phase': 'events', 'source': situation['source_json'],
                   'candidate': situation['admitted_json'], 'history': history, 'final_submission': final}
        trace = call(gateway, prompts, 'dialogue.md', payload, f'{as_id}:turn:{request_id}', live=True)
        decision = json.loads(trace['assistant'])
        if not isinstance(decision, dict) or not isinstance(decision.get('events'), list):
            raise ValueError('ASSESSMENT_EVENT_RESPONSE_INVALID')
        packet = situation['admitted_json']
        declared = {item['id']: item for item in packet['body']['events']}
        deliveries = []
        for triggered in decision['events']:
            if not isinstance(triggered, dict) or triggered.get('id') not in declared:
                raise ValueError('ASSESSMENT_EVENT_UNKNOWN')
            rule = declared[triggered['id']]
            author = triggered.get('author')
            if author not in rule['authors']:
                raise ValueError('ASSESSMENT_EVENT_AUTHOR_INVALID')
            addresses = triggered['recipients']
            materials = triggered['materials']
            if (not isinstance(addresses, list) or not isinstance(materials, list)
                    or (author == 'participant' and set(addresses) - set(recipients))
                    or set(addresses) - set(rule['recipients']) or set(materials) - set(rule['materials'])
                    or not triggered.get('evidence') or triggered['evidence'] not in content):
                raise ValueError('ASSESSMENT_EVENT_DELIVERY_INVALID')
            for material in materials:
                deliveries.append(event(kind='material_delivery', author=author, recipients=addresses,
                    text=packet['items'][material]['text'], material_id=material, event_id=triggered['id']))
            if triggered.get('text'):
                if triggered['text'] not in content:
                    raise ValueError('ASSESSMENT_TRANSFER_QUOTE_INVALID')
                deliveries.append(event(kind='addressed_transfer', author='participant', recipients=addresses,
                                        text=triggered['text'], event_id=triggered['id']))
        history = history + deliveries
        situation['history_json'] = history
        responses = []
        for actor in ([] if final else decision.get('speakers', [])):
            if actor not in actors:
                raise ValueError('ASSESSMENT_SPEAKER_UNKNOWN')
            response = call(gateway, prompts, 'character.md', {
                'actor': next(item for item in packet['body']['actors'] if item['id'] == actor),
                'known': knowledge(situation, actor),
                'message': content if actor in recipients else '',
            }, f'{as_id}:character:{request_id}:{actor}', live=True)
            text = json.loads(response['assistant'])['text']
            if not isinstance(text, str) or not text.strip():
                raise ValueError('ASSESSMENT_CHARACTER_RESPONSE_INVALID')
            responses.append(response)
            history.append(event(kind='character', author=actor, recipients=['participant'], text=text))
        # The completion decision includes the actual colleague reply when one was needed.
        if final:
            completion_trace = {'source': 'explicit_submission'}
            completion = {'ended': True, 'reason': 'explicit_submission', 'evidence': content}
        else:
            completion_trace = call(gateway, prompts, 'dialogue.md', {**payload, 'phase': 'completion', 'history': history},
                                    f'{as_id}:completion:{request_id}', live=True)
            completion = json.loads(completion_trace['assistant'])['completion']
        ended = final or completion_valid(situation['source_json'], completion, history)
    except Exception as exc:
        with factory() as connection:
            connection.execute("""UPDATE specialist_assessment_situations
                SET turn_token=NULL,turn_lease=NULL,dialogue_traces_json=dialogue_traces_json||%s::jsonb
                WHERE as_id=%s AND turn_token=%s""",
                (json.dumps([{'request_id': request_id, 'error': str(exc),
                              'decision': locals().get('trace')}]), as_id, token))
            connection.commit()
        raise
    with factory() as connection:
        assessments.owned(connection, assessment_id, user_id)
        locked = connection.execute('SELECT * FROM specialist_assessment_situations WHERE as_id=%s FOR UPDATE',
                                    (as_id,)).fetchone()
        if locked['turn_token'] != token:
            raise ValueError('ASSESSMENT_TURN_LEASE_LOST')
        connection.execute('''UPDATE specialist_assessment_situations SET history_json=%s::jsonb,
            turn_token=NULL,turn_lease=NULL,dialogue_traces_json=dialogue_traces_json||%s::jsonb WHERE as_id=%s''',
            (json.dumps(history), json.dumps([{'request_id': request_id, 'decision': trace,
                'responses': responses, 'completion': completion_trace}]), as_id))
        if ended:
            participant_turns = [item for item in history if item['author'] == 'participant'
                                 and item['kind'] in ('participant', 'final_submission')]
            completion = {**completion, 'final_turn_id': request_id if final else history[-1]['id'],
                          'last_participant_turn_id': participant_turns[-1]['id'],
                          'explicit_submission_turn_id': request_id if completion.get('reason') == 'explicit_submission' else None}
            assessments.finish(connection, assessment_id=assessment_id, as_id=as_id,
                               position=owner['position'], history=history, completion=completion)
        result = assessments.present(connection, assessment_id=assessment_id, user_id=user_id)
        connection.execute('INSERT INTO specialist_assessment_commands VALUES(%s,%s,%s,%s::jsonb)',
                           (assessment_id, request_id, request_hash, json.dumps(result)))
        connection.commit()
        return result
