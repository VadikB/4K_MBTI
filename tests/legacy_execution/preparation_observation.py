"""Проекция сохранённых операций прежнего контура для исторических тестов."""

from datetime import datetime, timezone

from Api.preparation_observation import delay_seconds, reference


STAGES = {
    'queued': ('Запрос принят. Ожидаем начала подготовки', 'Выполнение ещё не началось.'),
    'plan': ('Составляем план оценки', 'Определяем последовательность ситуаций для назначенной оценки.'),
    'first': ('Готовим первую ситуацию', 'Подготавливаем условие и материалы, с которых вы начнёте.'),
    'next': ('Готовим следующую ситуацию', 'Подготавливаем условие и материалы следующего задания.'),
    'checking': ('Проверяем материалы ситуации', 'Проверяем, что ситуацию можно открыть для прохождения.'),
    'answers': ('Обрабатываем сохранённые ответы', 'Подготавливаем данные для итоговых результатов.'),
    'results': ('Формируем итоговые результаты', 'Объединяем результаты по сохранённому материалу.'),
    'report': ('Собираем отчёт', 'Оформляем результаты и пояснения.'),
}


def read(connection, source, operation_id):
    row = connection.execute('''SELECT * FROM preparation_observations
        WHERE source=%s AND operation_id=%s ORDER BY id DESC LIMIT 1''', (source, str(operation_id))).fetchone()
    return dict(row) if row else None


def _utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value


def project(operation, observation=None, *, source='cycle', now=None, kind=None):
    now = _utc(now) or datetime.now(timezone.utc)
    status = operation.get('status') or 'unknown'
    kind = kind or (observation or {}).get('kind') or ('next' if (operation.get('request_json') or {}).get('kind') == 'next' else 'assessment')
    stage = (observation or {}).get('stage')
    if status == 'queued':
        stage = 'queued'
    label, explanation = STAGES.get(stage, ('Подготовка выполняется', 'Подробности этапа пока недоступны.'))
    if status in {'completed', 'ready'}:
        label, explanation = (('Отчёт готов' if kind == 'report' else 'Подготовка завершена'), 'Доступность результата определяется условиями его открытия.')
    elif status == 'failed':
        explanation = 'Не удалось завершить подготовку. ' + (label + '.' if stage in STAGES else 'Подробности этапа пока недоступны.')
    started = (_utc((observation or {}).get('started_at')) if source in {'cycle','sync'} else None) or _utc(operation.get('created_at')) or _utc((observation or {}).get('started_at'))
    changed = (_utc(operation.get('updated_at')) or started) if status == 'queued' else _utc((observation or {}).get('stage_started_at'))
    heartbeat = _utc((observation or {}).get('heartbeat_at'))
    active = status in {'queued', 'running', 'processing'}
    notice_start = changed or started
    delayed = bool(active and notice_start and (now-notice_start).total_seconds() >= delay_seconds())
    freshness = ('unconfirmed' if active and status != 'queued' and
                 (not heartbeat or (now-heartbeat).total_seconds() > 90) else 'confirmed')
    actions = ['check'] if active else []
    if operation.get('retry_allowed') is True:
        actions.append('retry')
    return {'operation_id': str(operation['operation_id']), 'kind': kind, 'status': status,
            'stage_code': stage if stage in STAGES else None,
            'stage_label': label, 'explanation': explanation,
            'started_at': started.isoformat() if started else None,
            'stage_started_at': changed.isoformat() if changed else None,
            'last_progress_at': changed.isoformat() if changed else None,
            'finished_at': (_utc(operation.get('completed_at') or operation.get('updated_at')).isoformat() if status in {'completed','ready','failed'} and (operation.get('completed_at') or operation.get('updated_at')) else None),
            'read_at': now.isoformat(), 'freshness': freshness, 'delayed': delayed,
            'delay_notice_seconds': delay_seconds(), 'allowed_actions': actions,
            'reference': reference(source, operation['operation_id'])}


def attach(connection, operation, *, source='cycle', kind=None):
    if operation is None:
        return None
    operation = dict(operation)
    time_fields = ('created_at','updated_at','completed_at')
    if source == 'cycle' and any(isinstance(operation.get(key),datetime) and operation[key].tzinfo is None for key in time_fields):
        # Queue timestamps predate timestamptz. Interpret them in their DB session timezone,
        # not the browser or process timezone; never rewrite the stored row.
        normalized = connection.execute('''SELECT %s::timestamp AT TIME ZONE current_setting('TimeZone') AS created_at,
            %s::timestamp AT TIME ZONE current_setting('TimeZone') AS updated_at,
            %s::timestamp AT TIME ZONE current_setting('TimeZone') AS completed_at''',
            tuple(operation.get(key) for key in time_fields)).fetchone()
        operation.update(normalized)
    if source == 'cycle':
        from .preparation_history import retry_allowed
        operation['retry_allowed'] = retry_allowed(operation)
    observed = read(connection, source, operation['operation_id'])
    if operation.get('status') == 'running' and operation.get('attempt_token') and observed and observed['attempt_token'] != str(operation['attempt_token']):
        observed = None
    operation['preparation'] = project(operation, observed, source=source, kind=kind)
    return operation
