"""Persisted preparation attempts and admission of a v1.5 AS."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from Api.cycle_execution_manifest import ROOT, checksum
from Api.m5_passport import allowed_profile
from Api.llm.deepseek_gateway import DeepSeekGateway, OperationBudget

PACKAGE = ROOT / 'assessment_definitions/prompts/m5_specialist_v15/v1'


class ProviderQueue:
    """Waiting live turns precede waiting speculative preparation calls."""
    def __init__(self):
        self.condition = threading.Condition()
        self.waiters = []
        self.active = False
        self.sequence = 0

    @contextmanager
    def slot(self, *, live):
        with self.condition:
            self.sequence += 1
            ticket = (0 if live else 1, self.sequence)
            self.waiters.append(ticket)
            self.condition.notify_all()
            self.condition.wait_for(lambda: not self.active and ticket == min(self.waiters))
            self.waiters.remove(ticket)
            self.active = True
        try:
            yield
        finally:
            with self.condition:
                self.active = False
                self.condition.notify_all()


provider_queue = ProviderQueue()


def prompt_snapshot():
    manifest = json.loads((PACKAGE / 'manifest.json').read_bytes())
    texts = {}
    for artifact in manifest['artifacts']:
        raw = (PACKAGE / artifact['name']).read_bytes()
        if hashlib.sha256(raw).hexdigest() != artifact['sha256']:
            raise ValueError('SPECIALIST_PROMPT_CHECKSUM_MISMATCH')
        texts[artifact['name']] = raw.decode()
    return {'manifest': manifest, 'texts': texts}


def call(gateway, prompts, name, payload, routing_key, *, live=False):
    messages = [{'role': 'system', 'content': prompts['texts'][name]},
                {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}]
    with provider_queue.slot(live=live):
        response = gateway.chat_with_trace(messages, routing_key=routing_key,
            operation_budget=OperationBudget(1, 120), response_format={'type': 'json_object'})
    return {'assistant': response.content, 'sent': response.sent, 'provider': response.provider}


def candidate_errors(source, candidate):
    errors = []
    if not isinstance(candidate, dict):
        return ['Ответ должен быть JSON-объектом body/items.']
    scenario = source['passport']['Сценарий']
    expected = {item['ID'] for item in scenario['Материалы']}
    items = candidate.get('items')
    body = candidate.get('body')
    if not isinstance(items, dict) or set(items) != expected:
        errors.append('Состав items должен точно совпадать с ID материалов паспорта.')
    elif any(not isinstance(item, dict) or item.get('id') != key
             or not isinstance(item.get('text'), str) or not item['text'].strip()
             or not isinstance(item.get('title'), str) or not item['title'].strip()
             for key, item in items.items()):
        errors.append('Каждый материал должен иметь точные id, title и непустой text.')
    if not isinstance(body, dict) or body.get('opening') != scenario['Старт']['Последовательность предъявления']:
        errors.append('Стартовые материалы и их порядок должны совпадать с паспортом.')
    if not isinstance(body, dict):
        return errors
    actors = body.get('actors')
    if (not isinstance(actors, list) or any(not isinstance(actor, dict)
            or not isinstance(actor.get('id'), str) or not actor['id'].strip()
            or not isinstance(actor.get('name'), str) or not actor['name'].strip()
            or not isinstance(actor.get('known_materials'), list)
            or any(not isinstance(key, str) or key not in expected for key in actor['known_materials'])
            for actor in actors)):
        errors.append('Неверные собеседники или исходная осведомлённость.')
        return errors
    actor_ids = [actor['id'] for actor in actors]
    if len(actor_ids) != len(set(actor_ids)):
        errors.append('Повтор ID собеседника.')
    allowed = set(actor_ids) | {'participant', 'server'}
    events = body.get('events')
    source_events = {item['ID']: item for item in scenario['События']}
    if (not isinstance(events, list) or len(events) != len(source_events)
            or {item.get('id') for item in events if isinstance(item, dict)} != set(source_events)):
        errors.append('Набор событий должен совпадать с паспортом.')
        return errors
    for item in events:
        if (not isinstance(item.get('recipients'), list) or not item['recipients']
                or any(key not in allowed for key in item['recipients'])
                or not isinstance(item.get('authors'), list) or not item['authors']
                or any(key not in allowed for key in item['authors'])
                or not isinstance(item.get('materials'), list)
                or set(item['materials']) != set(source_events[item['id']].get('Передаваемые материалы', []))):
            errors.append(f"{item['id']}: неверные авторы, адресаты или материалы события.")
    return errors


def review_errors(source, candidate, response):
    if not isinstance(response, dict):
        return ['Ответ проверки допуска должен быть JSON-объектом.']
    checks = response.get('checks')
    expected = {'role', 'materials', 'mechanics', 'independence'} | {
        item['id'] for item in source['case_type_binding']['types']}
    if (not isinstance(checks, list) or len(checks) != len(expected)
            or {item.get('id') for item in checks if isinstance(item, dict)} != expected):
        return ['Не подтверждены все обязательные проверки допуска и CaseType.']
    serialized = json.dumps(candidate, ensure_ascii=False)
    return [f"{item['id']}: {item.get('reason') or 'Отсутствует конкретное доказательство сохранности.'}"
            for item in checks if item.get('passed') is not True or not isinstance(item.get('evidence'), str) or not item['evidence'].strip()
            or json.dumps(item['evidence'], ensure_ascii=False)[1:-1] not in serialized or not item.get('reason')]


def prepare(factory, *, assessment_id, as_id, user_id, gateway=None):
    from Api import specialist_assessment as assessment
    gateway = gateway or DeepSeekGateway(operation_max_attempts=1)
    token = str(uuid4())
    with factory() as connection:
        owner = assessment.owned(connection, assessment_id, user_id)
        row = connection.execute('''SELECT *,preparation_lease>NOW() AS lease_active FROM specialist_assessment_situations
            WHERE assessment_id=%s AND as_id=%s FOR UPDATE''', (assessment_id, as_id)).fetchone()
        if not row:
            raise ValueError('AS_PREPARATION_OUTSIDE_CURRENT_AND_NEXT')
        if row['status'] in ('admitted', 'completed'):
            return
        if row['ordinal'] not in (owner['position'], owner['position'] + 1):
            raise ValueError('AS_PREPARATION_OUTSIDE_CURRENT_AND_NEXT')
        if row['preparation_token'] and row['lease_active']:
            return
        connection.execute('''UPDATE specialist_assessment_situations SET status='preparing',
            preparation_token=%s,preparation_lease=NOW()+INTERVAL '10 minutes' WHERE as_id=%s''', (token, as_id))
        snapshot = owner['snapshot_json']
        source = row['source_json']
        if checksum(source) != row['source_checksum']:
            raise ValueError('SPECIALIST_CASE_CHANGED')
        attempts = row['attempts_json']
        connection.commit()
    from Api.m5_specialist_passport_preparation import assemble_specialist_passport_input
    assembled = assemble_specialist_passport_input(source, program=snapshot['program'],
        catalog=snapshot['catalog'], role=snapshot['role'], profile=snapshot['profile']['content'],
        profile_checksum=snapshot['profile']['checksum'], operation_id=str(as_id))
    payload = {**assembled['generator_input'], 'refs': assembled['refs'],
               'mechanics': {key: assembled['server'][key] for key in ('opening', 'events', 'completion')},
               'case_type_binding': source['case_type_binding']}
    prompts = snapshot['preparation_prompts']
    admitted = None
    limit = snapshot['execution']['generation_attempt_limit']
    while len(attempts) < limit and admitted is None:
        attempt = {'attempt': len(attempts) + 1}
        try:
            trace = call(gateway, prompts, 'generation.md', {**payload, 'previous_findings': attempts[-1:]},
                         f'{as_id}:generation:{attempt["attempt"]}')
            attempt['generation'] = trace
            candidate = json.loads(trace['assistant'])
            errors = candidate_errors(source, candidate)
            if not errors:
                review = call(gateway, prompts, 'review.md', {'source': source, 'candidate': candidate},
                              f'{as_id}:admission:{attempt["attempt"]}')
                attempt['review'] = review
                errors = review_errors(source, candidate, json.loads(review['assistant']))
            attempt['findings'] = errors
            if not errors:
                admitted = candidate
        except (ValueError, KeyError, TypeError, RuntimeError) as exc:
            if getattr(exc, 'response_content', None) is not None:
                attempt['provider_error'] = {'assistant': exc.response_content,
                    'sent': getattr(exc, 'sent', {}), 'provider': getattr(exc, 'provider', {})}
            attempt['findings'] = [str(exc)]
        attempts.append(attempt)
        with factory() as connection:
            changed = connection.execute('''UPDATE specialist_assessment_situations
                SET attempts_json=%s::jsonb WHERE as_id=%s AND preparation_token=%s RETURNING as_id''',
                (json.dumps(attempts), as_id, token)).fetchone()
            if not changed:
                raise ValueError('AS_PREPARATION_LEASE_LOST')
            connection.commit()
    with factory() as connection:
        changed = connection.execute('''UPDATE specialist_assessment_situations
            SET status=%s,admitted_json=%s::jsonb,admitted_checksum=%s,
                preparation_token=NULL,preparation_lease=NULL
            WHERE as_id=%s AND preparation_token=%s RETURNING as_id''',
            ('admitted' if admitted else 'failed', json.dumps(admitted) if admitted else None,
             checksum(admitted) if admitted else None, as_id, token)).fetchone()
        if not changed:
            raise ValueError('AS_PREPARATION_LEASE_LOST')
        connection.commit()


# Persistent AS status/lease owns work. This executor only wakes the next local worker.
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='specialist-as')
_futures = {}
_future_lock = threading.Lock()


def schedule_next(factory, *, assessment_id, user_id):
    from Api import specialist_assessment as assessment
    with factory() as connection:
        owner = assessment.owned(connection, assessment_id, user_id)
        if owner['status'] != 'active':
            return
        rows = connection.execute('''SELECT as_id,ordinal,status FROM specialist_assessment_situations
            WHERE assessment_id=%s AND ordinal BETWEEN %s AND %s ORDER BY ordinal''',
            (assessment_id, owner['position'], owner['position'] + 1)).fetchall()
        connection.commit()
    if len(rows) != 2 or rows[0]['status'] != 'admitted' or rows[1]['status'] not in ('pending', 'preparing'):
        return
    as_id = rows[1]['as_id']
    with _future_lock:
        existing = _futures.get(str(as_id))
        if existing and not existing.done():
            return
        _futures[str(as_id)] = _executor.submit(prepare, factory, assessment_id=assessment_id,
                                               as_id=as_id, user_id=user_id)
        for key, future in list(_futures.items()):
            if key != str(as_id) and future.done() and future.exception() is None:
                del _futures[key]


def drain():
    """Join work before an isolated stand is closed or its database is removed."""
    with _future_lock:
        futures = list(_futures.values())
    for future in futures:
        future.result(timeout=130)
