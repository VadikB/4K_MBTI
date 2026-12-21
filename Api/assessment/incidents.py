"""Жизненный цикл операционных проблем нового Assessment поверх существующего реестра."""
from datetime import datetime
import re
from uuid import UUID

from Api.assessment import addressing, retirement, storage as db, submission
from Api import preparation_observation as observations
from Api.m5_case_runtime import checksum

_SOURCE = 'assessment_incident'

STAGES = {
    'assignment': ('Назначение', 'Не удалось подготовить назначение оценки', 'contact_support'),
    'profile': ('Профиль М4', 'Не удалось закрепить подтверждённый профиль', 'retry_preparation'),
    'prepare': ('Подготовка AS', 'Не удалось подготовить ситуацию', 'retry_saved_step'),
    'review': ('Рецензирование AS', 'Не удалось завершить допуск ситуации', 'retry_saved_step'),
    'dialogue': ('Диалог', 'Ответ сохранён. Не удалось завершить обработку хода', 'retry_saved_step'),
    'character': ('Ответ персонажа', 'Ответ сохранён. Не удалось получить реакцию персонажа', 'retry_saved_step'),
    'transition': ('Переход', 'Не удалось продолжить сохранённый маршрут', 'retry_saved_step'),
    'clock': ('Время', 'Не удалось подтвердить состояние времени оценки', 'contact_support'),
    'closure': ('Закрытие', 'Не удалось завершить сбор ответов', 'contact_support'),
    'queue': ('Очередь', 'Обработка задерживается или потеряна обязательная работа', 'contact_support'),
    'calculation': ('Расчёт', 'Ответы сохранены. Не удалось рассчитать результат', 'contact_support'),
    'report': ('Отчёт', 'Результаты сохранены. Не удалось сформировать отчёт', 'contact_support'),
    'report_access': ('Выдача отчёта', 'Сохранённый отчёт временно недоступен', 'retry_download'),
    'pdf': ('PDF', 'Отчёт сохранён. Не удалось подготовить PDF', 'retry_download'),
}
_INACTIVE = {'resolved', 'superseded'}
_OUTCOMES = {'failed': 'Требуется внимание', 'recovering': 'Обработка возобновлена',
             'resolved': 'Восстановлено', 'superseded': 'Проблема больше не блокирует маршрут'}
_WORK_KINDS = {'prepare', 'review', 'dialogue', 'character', 'report'}
_REASONS = {
    'AS_UNADDRESSED_RESPONSE': 'Модель выбрала персонажа, которому сообщение не направлено',
    'AS_SOURCE_POINTER_UNRESOLVED': 'Рецензент сослался на отсутствующий раздел исходного материала',
    'AS_COMPILED_PREMATURE_DISCLOSURE': 'В начальном предъявлении обнаружены материалы для более позднего этапа',
    'AS_COMPILED_CONTENT_MISSING': 'При подготовке не заполнены обязательные материалы ситуации',
    'AS_MATERIAL_RECIPIENT_FORBIDDEN': 'Для материала выбран получатель без доступа',
    'AS_REPAIR_EXHAUSTED': 'Доступные исправления кандидата ситуации исчерпаны',
    'AS_REVIEW_SCHEMA_INVALID': 'Ответ рецензента не соответствует схеме заключения',
    'AS_REVIEW_JSON_INVALID': 'Заключение рецензента не удалось прочитать в формате JSON',
    'AS_REVIEW_SUBSTANTIVE_RESPONSE_INVALID': 'Ответ рецензента не соответствует форме вопросов допуска',
    'AS_REVIEW_SUBSTANTIVE_UNCONFIRMED': 'Рецензент не подтвердил требуемые основания для допуска',
    'AS_REVIEW_SUBSTANTIVE_INSUFFICIENT': 'Рецензент не представил достаточных оснований по обязательным вопросам',
    'AS_REVIEW_SUBSTANTIVE_SNAPSHOT_MISMATCH': 'Заключение относится к другому снимку материалов',
    'AS_REVIEW_QUOTE_NOT_FOUND': 'Цитата рецензента отсутствует в указанном источнике',
    'AS_REVIEW_REFERENCE_UNKNOWN': 'В заключении указана отсутствующая ссылка на источник',
    'AS_REVIEW_PROVIDER_FAILED': 'Поставщик модели не выполнил запрос рецензирования',
    'AS_REVIEW_PROVIDER_TEMPORARY': 'При рецензировании произошёл временный сбой поставщика модели',
    'ASSESSMENT_PROFILE_SCOPE_MISMATCH': 'Профиль не соответствует назначению оценки',
    'ASSESSMENT_PROGRAM_SCOPE_MISMATCH': 'Закреплённая программа не соответствует назначению оценки',
    'ASSESSMENT_ROUTE_INVALID': 'Маршрут оценки не прошёл проверку',
    'ASSESSMENT_PROGRAM_CHECKSUM_MISMATCH': 'Нарушена целостность закреплённой программы',
    'ASSESSMENT_CASE_ROLE_MISMATCH': 'Роль из паспорта ситуации не соответствует закреплённой роли',
    'ASSESSMENT_PLAN_CHECKSUM_MISMATCH': 'Нарушена целостность закреплённого плана',
    'ASSESSMENT_CATALOG_CHECKSUM_MISMATCH': 'Нарушена целостность закреплённого каталога',
    'ASSESSMENT_PLAN_NOT_READY_OR_CHANGED': 'Закреплённый план отсутствует или не прошёл проверку целостности',
    'ASSESSMENT_PROMPT_CHECKSUM_MISMATCH': 'Нарушена целостность закреплённого пакета промптов',
    'AS_INPUT_CHECKSUM_MISMATCH': 'Нарушена целостность закреплённого входа ситуации',
    'M6_RECORDING_INCOMPLETE': 'Запись прохождения ситуации не прошла проверку состава или порядка событий',
    'TOTAL_COLLECTION_CHANGED': 'Зафиксированный набор ответов изменился во время расчёта',
    'TOTAL_INPUT_CHANGED': 'Закреплённый вход расчёта изменился во время обработки',
    'ASSESSMENT_RESULT_CHECKSUM_MISMATCH': 'Нарушена целостность результата оценки',
    'M8_REPORT_SOURCE_CHANGED': 'Закреплённые данные для отчёта изменились во время обработки',
    'M8_DESCRIPTION_INPUT_TOO_LARGE': 'Размер запроса М8 превышает допустимый предел',
    'M8_DESCRIPTION_PROVIDER_BODY_LIMIT': 'Поставщик отклонил размер тела запроса М8',
    'M8_DESCRIPTION_PROVIDER_CONTEXT_LIMIT': 'Поставщик подтвердил превышение контекста модели М8',
    'M8_DESCRIPTION_PROVIDER_DIAGNOSTIC_LIMIT': 'Диагностика отказа поставщика М8 превысила бюджет чтения',
    'ASSESSMENT_LEASE_EXPIRED': 'Истёк срок обработки работы в очереди',
    'ASSESSMENT_WORK_DELAYED': 'Работа не запустилась в пределах срока ожидания',
    'ASSESSMENT_WORK_MISSING': 'Для текущего этапа не найдена обязательная работа',
}
_UNCONFIRMED_REASON = 'Точную причину сбоя установить не удалось'
_UNKNOWN_DIAGNOSIS = {'reason': _UNCONFIRMED_REASON, 'error_code': None, 'consequence': None,
                      'saved': None, 'work_id': None, 'package': None, 'attempts': None,
                      'occurred_at': None, 'http_status': None, 'work_scope': 'unknown'}
_SAVED_TURN = 'Текст хода участника сохранён'
_SAVED_CANDIDATE = 'Кандидат ситуации сохранён'
_COORDINATES = ('situation_id', 'case_id', 'case_version', 'position')


def _known_code(value):
    return value if isinstance(value, str) and value in _REASONS else None


def failure_reason(error_code):
    return _REASONS.get(_known_code(error_code), _UNCONFIRMED_REASON)


def _report_request_size(stage, code, value):
    if stage != 'report' or code != 'M8_DESCRIPTION_INPUT_TOO_LARGE' or not isinstance(value, dict):
        return None
    phase, actual, limit = value.get('stage'), value.get('actual_bytes'), value.get('limit_bytes')
    if phase in ('generation', 'semantic_validation') and type(actual) is int and type(limit) is int and 0 < limit < actual:
        return {'stage': phase, 'actual_bytes': actual, 'limit_bytes': limit}
    return None


def _uuid(value):
    try:
        return UUID(str(value))
    except ValueError:
        return None


def _position(value):
    return value if type(value) is int and value >= 0 else None


def _http_status(value):
    return value if type(value) is int and 100 <= value <= 599 else None


def provider_http_status(provider):
    if not isinstance(provider, dict):
        return None
    direct = _http_status(provider.get('http_status'))
    attempts = provider.get('transport_attempts')
    if direct is not None or not isinstance(attempts, list) or not attempts:
        return direct
    last = attempts[-1]
    return _http_status(last.get('status')) if isinstance(last, dict) and last.get('outcome') == 'http_error' else None


def _package(ref):
    if not isinstance(ref, dict) or ref.get('id') != 'assessment-case':
        return None
    version = ref.get('version')
    if not isinstance(version, str) or not re.fullmatch(r'[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}', version):
        return None
    return {'id': ref['id'], 'version': version}


def _work_details(c, scope, work_id, occurred_at=None):
    if work_id is None or not scope.get('assessment_id'):
        return None
    return c.execute("""SELECT w.id, w.kind, s.situation_id, s.case_id, s.case_version, s.position,
        s.input_json #> '{prompts,ref}' AS package,
        w.kind='review' AND jsonb_typeof(w.payload->'candidate')='object' AS saved_candidate,
        EXISTS(SELECT 1 FROM assessment_actions act JOIN assessment_history h ON h.situation_id=act.situation_id
            AND h.kind='turn' AND h.author='participant' AND h.payload->>'request_id'=act.request_id
            AND h.text<>'' AND (%s::timestamptz IS NULL OR h.occurred_at<=%s)
            WHERE act.id=w.action_id AND act.assessment_id=w.assessment_id AND act.situation_id=w.situation_id) AS saved_turn
        FROM assessment_work w JOIN assessments a ON a.assessment_id=w.assessment_id
        JOIN organization_assessment_assignments aa ON aa.id=a.assignment_id
        LEFT JOIN assessment_situations s ON s.situation_id=w.situation_id AND s.assessment_id=w.assessment_id
        WHERE w.id=%s AND a.assessment_id=%s AND aa.id=%s AND aa.organization_id=%s
          AND (%s='queue' OR w.kind=%s)""", (occurred_at, occurred_at, work_id, scope['assessment_id'], scope['assignment_id'],
        scope['organization_id'], scope['phase'], scope['phase'])).fetchone()


def _route_details(c, scope):
    if not scope.get('assessment_id'):
        return {}
    return c.execute("""SELECT s.position, a.status,
        CASE WHEN jsonb_typeof(a.plan_json->'route')='array' AND a.plan_checksum=%s
             THEN jsonb_array_length(a.plan_json->'route') END AS route_length,
        CASE WHEN a.plan_checksum=%s THEN a.plan_json->'as_prompt_package' END AS package
        FROM assessments a JOIN organization_assessment_assignments aa ON aa.id=a.assignment_id
        LEFT JOIN assessment_situations s ON s.assessment_id=a.assessment_id AND s.position=a.position
        WHERE a.assessment_id=%s AND aa.id=%s AND aa.organization_id=%s""", (
        scope.get('plan_checksum'), scope.get('plan_checksum'), scope['assessment_id'],
        scope['assignment_id'], scope['organization_id'])).fetchone() or {}


def _route_positions(route, position):
    length = route.get('route_length')
    current = _position(route.get('position')) if route.get('status') not in {'awaiting_profile', 'planned', 'collection_closed'} else None
    position = _position(position)
    return {'position_number': position + 1 if position is not None and (length is None or position < length) else None,
            'route_length': length,
            'current_position_number': current + 1 if current is not None and (length is None or current < length) else None}


def route_positions(c, scope):
    return _route_positions(_route_details(c, scope), scope.get('position'))


def _failure_snapshot(c, scope, stage, situation, work_id, attempt, http_status, history, when):
    work = _work_details(c, {**scope, 'phase': stage}, work_id, when)
    if work and work['situation_id'] is not None:
        situation = work
    position = _position(situation.get('position'))
    current = _position(scope.get('position'))
    work_scope = 'unknown'
    if work and work['kind'] in {'report', 'm6', 'm6_indicator'}:
        work_scope = 'background'
    elif position is not None and current is not None:
        work_scope = 'current' if position == current else 'background'
    snapshot = {**{field: situation.get(field) for field in _COORDINATES},
                'work_id': work_id, 'http_status': _http_status(http_status), 'position': position,
                'work_scope': work_scope, 'saved_turn': bool(work and work['saved_turn']),
                'saved_candidate': bool(work and work['saved_candidate']),
                'package': _package(situation.get('package') or (situation.get('input_json') or {}).get('prompts', {}).get('ref'))}
    if attempt:
        number, limit, token = attempt
        # A retry starts a new series on the same work row without resetting its durable counter.
        restart = next((event for event in reversed(history) if event.get('outcome') == 'recovering'), None)
        baseline = (restart.get('series_start', limit - 3) if restart else 0)
        snapshot.update(attempt_token=token, attempts={'number': number - baseline, 'limit': limit - baseline})
    return snapshot, situation


def _event_time(value):
    try:
        date = datetime.fromisoformat(value) if isinstance(value, str) else value
    except ValueError:
        return None
    return date if isinstance(date, datetime) and date.tzinfo else None


def _legacy_attempt(c, work, history, index):
    if not work or work['kind'] not in {'prepare', 'review', 'dialogue', 'character'}:
        return None
    failure_at = _event_time(history[index].get('occurred_at'))
    if failure_at is None:
        return None
    restart_at = next((_event_time(event.get('occurred_at')) for event in reversed(history[:index])
                       if event.get('outcome') == 'recovering'), None)
    next_event_at = _event_time(history[index + 1].get('occurred_at')) if index + 1 < len(history) else None
    if (index + 1 < len(history) and next_event_at is None) or (restart_at and restart_at > failure_at):
        return None
    # Older workers wrote the incident just before the terminal attempt row. The next
    # transition closes that event's window, even if the same work has since failed again.
    matches = c.execute("""WITH series AS (
        SELECT error_code, created_at, id, response_json #> '{provider,http_status}' AS http_status,
            CASE WHEN response_json #>> '{provider,transport_attempts,-1,outcome}'='http_error'
                THEN response_json #> '{provider,transport_attempts,-1,status}' END AS transport_status,
            row_number() OVER (ORDER BY created_at,id) AS number
        FROM assessment_llm_attempts WHERE work_id=%s AND disposition IN ('rejected','applied')
            AND (%s::timestamptz IS NULL OR created_at>=%s)
            AND (%s::timestamptz IS NULL OR created_at<%s)
        ) SELECT error_code,http_status,transport_status,number FROM series
        WHERE created_at>=%s AND error_code IS NOT NULL ORDER BY created_at,id LIMIT 2""",
        (work['id'], restart_at, restart_at, next_event_at, next_event_at, failure_at)).fetchall()
    if len(matches) != 1:
        return None
    candidate = matches[0]
    return {'error_code': _known_code(candidate['error_code']),
            'http_status': _http_status(candidate['http_status']) or _http_status(candidate['transport_status']),
            'attempts': {'number': candidate['number'], 'limit': 3}}


def _saved_and_consequence(stage, diagnostic):
    saved = _SAVED_TURN if diagnostic.get('saved_turn') is True else (
        _SAVED_CANDIDATE if diagnostic.get('saved_candidate') is True else None)
    consequence = {
        'prepare': 'Ситуация не подготовлена',
        'review': 'Решение о допуске не принято',
        'dialogue': 'Новый ход ждёт обработки',
        'character': 'Ответ персонажа не получен',
        'calculation': 'Расчёт результата не завершён',
        'report': 'Отчёт не сформирован',
    }.get(stage)
    return saved, consequence


def _legacy_calculation_code(c, scope, history, index, when):
    """Связать общий код старой карточки с единственным сбоем её попытки расчёта."""
    previous = _event_time(history[index - 1].get('occurred_at')) if index else None
    if when is None or (index and (previous is None or previous >= when)):
        return None
    if not scope.get('plan_checksum') or scope['finding']['evidence'].get('operation') != 'total':
        return None
    errors = c.execute("""SELECT error->>'at' AS occurred_at,
            error->>'error_code'='M6_RECORDING_INCOMPLETE' AS recording_incomplete
        FROM assessment_result_failures f
        JOIN assessments a ON a.assessment_id=f.assessment_id
        JOIN organization_assessment_assignments aa ON aa.id=a.assignment_id
        CROSS JOIN LATERAL jsonb_array_elements(f.errors_json) AS e(error)
        WHERE a.assessment_id=%s AND a.plan_checksum=%s AND aa.id=%s AND aa.organization_id=%s""",
        (scope['assessment_id'], scope['plan_checksum'], scope['assignment_id'], scope['organization_id'])).fetchall()
    matching = []
    for error in errors:
        at = _event_time(error['occurred_at'])
        if at is None:
            return None
        if at <= when and (previous is None or previous < at):
            matching.append(error)
    if len(matching) == 1 and matching[0]['recording_incomplete']:
        return 'M6_RECORDING_INCOMPLETE'
    return None


def _failure_diagnosis(c, scope, work, route, history, index):
    event = history[index]
    diagnostic = event.get('diagnostic')
    when = _event_time(event.get('occurred_at'))
    legacy = {}
    if not isinstance(diagnostic, dict):
        diagnostic = work or {}
        legacy = _legacy_attempt(c, work, history, index) or {}
    stored_code = event.get('error_code')
    code = _known_code(stored_code) or legacy.get('error_code')
    if scope['phase'] == 'calculation' and stored_code == 'ASSESSMENT_CALCULATION_FAILED':
        code = _legacy_calculation_code(c, scope, history, index, when)
    coordinates = {field: diagnostic.get(field, scope.get(field)) for field in _COORDINATES}
    work_id = _uuid(diagnostic.get('work_id') or diagnostic.get('id'))
    attempts = diagnostic.get('attempts') or legacy.get('attempts')
    if isinstance(attempts, dict):
        number, limit = attempts.get('number'), attempts.get('limit')
        attempts = {'number': number, 'limit': limit} if type(number) is int and type(limit) is int and 0 < number <= limit else None
    else:
        attempts = None
    work_scope = diagnostic.get('work_scope')
    saved, consequence = _saved_and_consequence(scope['phase'], diagnostic)
    reason = failure_reason(code)
    request_size = _report_request_size(scope['phase'], code, diagnostic.get('request_size'))
    if request_size is not None:
        phase = 'генерация' if request_size['stage'] == 'generation' else 'независимое рецензирование'
        reason = (f'{reason}. Этап М8 «{phase}». '
                  f'Запрос {request_size["actual_bytes"]} байт, предел {request_size["limit_bytes"]} байт.')
    return {'reason': reason, 'error_code': code,
            **({'request_size': request_size} if request_size is not None else {}),
            'consequence': consequence, 'saved': saved, 'work_id': str(work_id) if work_id else None,
            'package': _package(diagnostic.get('package') or (
                route.get('package') if scope['phase'] in {'prepare', 'review', 'dialogue', 'character'} else None)),
            'attempts': attempts,
            'occurred_at': when.isoformat() if when else None,
            'http_status': _http_status(diagnostic.get('http_status')) or legacy.get('http_status'),
            'work_scope': work_scope if work_scope in ('current', 'background') else 'unknown'}, coordinates


def diagnose(c, scope, *, detail=False):
    """Return only explicitly allowed operator fields, never stored attempt payloads."""
    route = _route_details(c, scope)
    history = [event for event in (scope.get('history') or ())
               if isinstance(event, dict) and event.get('outcome') in _OUTCOMES]
    if not history and scope.get('outcome') == 'failed':
        history = [{'outcome': 'failed', 'occurred_at': scope.get('occurred_at'),
                    'error_code': scope.get('finding', {}).get('evidence', {}).get('error_code')}]
    failed = [index for index, event in enumerate(history) if event.get('outcome') == 'failed']
    if not failed:
        return {**_UNKNOWN_DIAGNOSIS, **_route_positions(route, scope.get('position')),
                **{field: scope.get(field) for field in _COORDINATES}, 'history': []}
    first = failed[0]
    needed = failed if detail else [first]
    work = None
    if any(not isinstance(history[index].get('diagnostic'), dict) for index in needed):
        operation = scope.get('finding', {}).get('evidence', {}).get('operation')
        work = _work_details(c, scope, _uuid(operation), _event_time(history[first].get('occurred_at')))
    original, coordinates = _failure_diagnosis(c, scope, work, route, history, first)
    positions = _route_positions(route, coordinates['position'])
    records = []
    if detail:
        for index, event in enumerate(history):
            outcome = event['outcome']
            when = _event_time(event.get('occurred_at'))
            item = {'outcome': outcome, 'outcome_label': _OUTCOMES[outcome],
                    'occurred_at': when.isoformat() if when else None, 'position_number': positions['position_number']}
            if outcome == 'failed':
                diagnosis, historical_coordinates = (original, coordinates) if index == first else (
                    _failure_diagnosis(c, scope, work, route, history, index))
                item.update(diagnosis=diagnosis,
                            position_number=_route_positions(route, historical_coordinates['position'])['position_number'])
            records.append(item)
    # Keep the projection JSON-native, matching older incident records.
    coordinates['situation_id'] = str(coordinates['situation_id']) if coordinates['situation_id'] else None
    return {**original, **positions, **coordinates, 'history': records}


def assessment_scope(c, identity, *, owner=None):
    """Allow diagnostics even when the broken plan cannot be read."""
    return c.execute(f"""SELECT a.assessment_id,a.assignment_id,a.program_checksum,a.plan_checksum,
        a.status,a.position,aa.organization_id, {retirement.retired_sql('a')} AS is_withdrawn
        FROM assessments a JOIN organization_assessment_assignments aa ON aa.id=a.assignment_id
        WHERE a.assessment_id=%s AND (%s::bigint IS NULL OR a.owner_user_id=%s)
          AND (%s::bigint IS NULL OR (aa.status='active' AND aa.revoked_at IS NULL
            AND a.owner_user_id=aa.recipient_user_id
            AND EXISTS (SELECT 1 FROM organization_memberships m
                        JOIN organizations o ON o.id=m.organization_id AND o.is_active
                        WHERE m.user_id=a.owner_user_id AND m.organization_id=aa.organization_id)))""",
        (identity, owner, owner, owner)).fetchone()


def profile_scope(c, assignment_id, owner):
    from Api.assessment.assignment import schema_available

    if not schema_available(c):
        return None
    return c.execute(f"""SELECT a.assessment_id,a.assignment_id,a.program_checksum,a.plan_checksum,aa.organization_id,
        {retirement.retired_sql('a')} AS is_withdrawn
        FROM assessments a JOIN organization_assessment_assignments aa ON aa.id=a.assignment_id
        WHERE a.assignment_id=%s AND a.owner_user_id=%s AND aa.recipient_user_id=a.owner_user_id
          AND aa.status='active' AND aa.revoked_at IS NULL
          AND EXISTS (SELECT 1 FROM organization_memberships m
                      JOIN organizations o ON o.id=m.organization_id AND o.is_active
                      WHERE m.user_id=a.owner_user_id AND m.organization_id=aa.organization_id)""",
        (assignment_id,owner)).fetchone()


def assignment_intake_scope(c, assignment_id, owner):
    from Api.assessment.assignment import schema_available, supports_program
    if not schema_available(c):
        return None
    row = c.execute("""SELECT aa.id AS assignment_id,aa.organization_id,aa.assignment_ref,
        program.definition_checksum AS program_checksum,program.source_refs_json
        FROM organization_assessment_assignments aa
        JOIN organization_assessment_program_connections link
          ON link.organization_id=aa.organization_id AND link.is_current
        JOIN assessment_program_definitions program
          ON program.id=link.program_definition_id AND program.assignment_ref=aa.assignment_ref
        WHERE aa.id=%s AND aa.recipient_user_id=%s AND aa.status='active' AND aa.revoked_at IS NULL
          AND EXISTS (SELECT 1 FROM organization_memberships m
                      JOIN organizations o ON o.id=m.organization_id AND o.is_active
                      WHERE m.user_id=aa.recipient_user_id AND m.organization_id=aa.organization_id)
          AND EXISTS(SELECT 1 FROM organization_assessment_source_bindings b WHERE b.assignment_id=aa.id)""",
        (assignment_id,owner)).fetchone()
    return row if row and supports_program(row) else None


def _lock_incident_owner(c, scope, work_id):
    # Keep the non-FK observation behind the row its writer already owns.
    # Purge locks that row before its final scan of observations. Going back
    # from a locked Assessment or job to the assignment would invert the order.
    assessment_id = scope.get('assessment_id')
    if work_id is not None:
        return c.execute("""SELECT 1 FROM assessment_work w
            JOIN assessments a ON a.assessment_id=w.assessment_id
            JOIN organization_assessment_assignments aa ON aa.id=a.assignment_id
            WHERE w.id=%s AND a.assessment_id=%s AND aa.id=%s AND aa.organization_id=%s
            FOR KEY SHARE OF w""",
            (work_id, assessment_id, scope['assignment_id'], scope['organization_id'])).fetchone()
    if assessment_id is not None:
        return c.execute("""SELECT 1 FROM assessments a
            JOIN organization_assessment_assignments aa ON aa.id=a.assignment_id
            WHERE a.assessment_id=%s AND aa.id=%s AND aa.organization_id=%s
            FOR KEY SHARE OF a""",
            (assessment_id, scope['assignment_id'], scope['organization_id'])).fetchone()
    return c.execute("""SELECT 1 FROM organization_assessment_assignments
        WHERE id=%s AND organization_id=%s FOR KEY SHARE""",
        (scope['assignment_id'], scope['organization_id'])).fetchone()


def transition(c, scope, stage, operation, outcome, *, code=None, situation=None, at=None, work_id=None,
               attempt=None, http_status=None, request_size=None):
    if not scope:
        return
    when = at or db.now(c)
    version = (scope.get('program_checksum') if stage in {'profile','assignment'} else
               scope.get('plan_checksum')) or scope.get('program_checksum')
    operation = str(operation)
    key = checksum([scope['assignment_id'], str(scope.get('assessment_id')), stage, operation, version])
    if outcome == 'failed':
        if not _lock_incident_owner(c, scope, work_id):
            return
        # The unique key also serializes creation by concurrent producers.
        c.execute("""INSERT INTO preparation_observations
            (source,operation_id,attempt_token,kind,stage,status,stage_started_at)
            VALUES(%s,%s,'alarm','assessment_incident',%s,'pending',%s)
            ON CONFLICT(source,operation_id,attempt_token) DO NOTHING""", (_SOURCE,key,stage,when))
    prior = c.execute("""SELECT scope_json FROM preparation_observations
        WHERE source=%s AND operation_id=%s AND attempt_token='alarm' FOR UPDATE""", (_SOURCE,key)).fetchone()
    if not prior:
        return
    previous = prior['scope_json']
    if previous.get('outcome') in _INACTIVE and outcome != 'failed':
        return
    history = previous.get('history', [])
    old_error = previous.get('finding',{}).get('evidence',{}).get('error_code')
    error = (_known_code(code) or f'ASSESSMENT_{stage.upper()}_FAILED') if outcome == 'failed' else old_error
    attempt_token = str(attempt[2]) if attempt else None
    last_token = (history[-1].get('diagnostic') or {}).get('attempt_token') if history else None
    if previous.get('outcome') == outcome and old_error == error and (not attempt_token or attempt_token == last_token):
        return
    label, message, action = STAGES[stage]
    event = {'outcome':outcome,'occurred_at':when,'error_code':error}
    if outcome == 'failed':
        event['diagnostic'], situation = _failure_snapshot(c, scope, stage, situation or {}, work_id,
                                                           attempt, http_status, history, when)
        request_size = _report_request_size(stage, error, request_size)
        if request_size is not None:
            event['diagnostic']['request_size'] = request_size
    else:
        # A retry may be requested from another position. Keep the failed work's coordinates.
        situation = previous
        if outcome == 'recovering' and attempt:
            event['series_start'] = attempt[0]
    payload = db.encoded({
        'assessment_id':scope.get('assessment_id'),'assignment_id':scope['assignment_id'],
        'organization_id':scope['organization_id'],'situation_id':situation.get('situation_id'),
        'case_id':situation.get('case_id'),'case_version':situation.get('case_version'),
        'position':situation.get('position'),'phase':stage,'incident_version':1,'outcome':outcome,
        'plan_checksum':scope.get('plan_checksum'),'source_checksum':version,
        'finding':{'cause_key':stage,'kind':'technical_defect','requirement':label,
                   'premise':message if outcome == 'failed' else _OUTCOMES[outcome],
                   'consequence':_OUTCOMES[outcome],'sources_checked':[stage],
                   'evidence':{'operation':operation,'error_code':error}},
        'allowed_actions':[action] if outcome == 'failed' else [],
        'history':[*history,event],
    })
    c.execute("""UPDATE preparation_observations SET scope_json=%s::jsonb,status='pending',stage_started_at=%s
        WHERE source=%s AND operation_id=%s AND attempt_token='alarm'""", (db.dump(payload),when,_SOURCE,key))


def work_state(c, work, outcome, *, at=None, code=None, situation=None, http_status=None, request_size=None):
    if work['kind'] not in _WORK_KINDS:
        return
    scope = assessment_scope(c,work['assessment_id'])
    attempt = (work['attempt'], work['payload'].get('max_attempts', 3), work['attempt_token'])
    transition(c, scope, work['kind'], work['id'], outcome, code=code, situation=situation, at=at,
               work_id=work['id'], attempt=attempt, http_status=http_status, request_size=request_size)


def supersede_collection(c, identity, at):
    rows = c.execute("""SELECT scope_json FROM preparation_observations WHERE source=%s
        AND scope_json->>'assessment_id'=%s AND stage IN ('prepare','review','dialogue','character','transition','queue')
        AND scope_json->>'outcome' IN ('failed','recovering')""", (_SOURCE,str(identity))).fetchall()
    scope = assessment_scope(c,identity)
    for row in rows:
        item=row['scope_json']
        operation=item['finding']['evidence']['operation']
        if item['phase']=='queue' and operation.startswith(('missing:m6:', 'missing:report:')):
            continue
        if item['phase']=='queue' and c.execute("""SELECT 1 FROM assessment_work
            WHERE id::text=%s AND kind IN ('m6','m6_indicator','report')""",(operation,)).fetchone():
            continue
        transition(c,scope,item['phase'],operation,'superseded',situation=item,at=at)


def deliver(c):
    # Organization purge locks incident sources before their alarm projections, too.
    rows = c.execute("""SELECT operation_id,scope_json,stage_started_at FROM preparation_observations
        WHERE source=%s AND status='pending'
        ORDER BY (error_category IS NOT NULL),id LIMIT 50 FOR UPDATE SKIP LOCKED""", (_SOURCE,)).fetchall()
    for row in rows:
        scope = row['scope_json']
        try:
            with c.transaction():
                c.execute("""INSERT INTO preparation_observations(source,operation_id,attempt_token,kind,stage,status,
                    scope_json,stage_started_at) VALUES('alarm',%s,'alarm','assessment_case',%s,%s,%s::jsonb,%s)
                    ON CONFLICT(source,operation_id,attempt_token) DO UPDATE SET scope_json=EXCLUDED.scope_json,
                    status=EXCLUDED.status,stage_started_at=EXCLUDED.stage_started_at""",
                    (row['operation_id'],scope['phase'],'resolved' if scope['outcome'] in _INACTIVE else 'alarm',
                     db.dump(scope),row['stage_started_at']))
                c.execute("""UPDATE preparation_observations SET status='delivered',error_category=NULL
                    WHERE source=%s AND operation_id=%s AND attempt_token='alarm'""", (_SOURCE,row['operation_id']))
        except Exception:
            c.execute("""UPDATE preparation_observations SET error_category='ASSESSMENT_INCIDENT_DELIVERY_FAILED'
                WHERE source=%s AND operation_id=%s AND attempt_token='alarm'""", (_SOURCE,row['operation_id']))


def summary(scope, operation_id, *, administrator=False):
    stage = scope['phase']
    label = ('М6' if stage == 'm6' else STAGES[stage][0])
    outcome = scope['outcome']
    actions = [('contact_support' if stage == 'm6' else STAGES[stage][2])] if outcome == 'failed' else []
    message = _OUTCOMES[outcome] if outcome != 'failed' else (
        'Подготовка результата М6 остановилась' if stage == 'm6' else STAGES[stage][1])
    value = {'reference':observations.reference('alarm',operation_id),'stage':stage,'stage_label':label,
             'state':outcome,'message':message,
             'allowed_actions':['escalate_to_platform_support'] if administrator and actions else actions}
    if administrator:
        value.update(assessment_id=scope['assessment_id'],assignment_id=scope['assignment_id'])
    return value


def list_active(c, *, assessment_id=None, organization_id=None, omit_m6=False):
    rows=c.execute("""SELECT operation_id,scope_json FROM preparation_observations
        WHERE source='alarm' AND kind='assessment_case' AND status='alarm'
          AND (scope_json ? 'incident_version' OR scope_json->>'phase'='m6')
          AND (%s::text IS NULL OR scope_json->>'assessment_id'=%s)
          AND (%s::text IS NULL OR scope_json->>'organization_id'=%s)
          AND (NOT %s OR scope_json->>'phase' IS DISTINCT FROM 'm6')
        ORDER BY stage_started_at DESC,id DESC LIMIT 50""",
        (None if assessment_id is None else str(assessment_id),None if assessment_id is None else str(assessment_id),
         None if organization_id is None else str(organization_id),None if organization_id is None else str(organization_id),
         omit_m6)).fetchall()
    return [summary(row['scope_json'],row['operation_id'],administrator=organization_id is not None) for row in rows]


def report_delivery(c, report_id, stage, failed):
    from Api.assessment.results import report_scope
    bound = report_scope(c,report_id)
    if bound:
        transition(c,assessment_scope(c,bound['assessment_id']),stage,report_id,'failed' if failed else 'resolved')


def watchdog(c, *, m6_available_for=None):
    """Project expired leases and delayed/missing jobs without changing business state."""
    from Api.assessment import m6_policy

    deferred = m6_policy.deferred_sql('a')
    delay = observations.delay_seconds()
    m6_delay_possible = m6_available_for is not None and m6_available_for >= delay
    queued = c.execute(f"""SELECT w.id,w.assessment_id,w.state FROM assessment_work w
        JOIN assessments a ON a.assessment_id=w.assessment_id
        WHERE (a.status<>'collection_closed' OR w.kind IN ('m6','m6_indicator','report'))
          AND ({retirement.active_sql('a')})
          AND (w.kind <> 'm6' OR a.status='collection_closed'
               OR NOT {deferred})
          AND ((w.state='running' AND w.lease_until<=clock_timestamp())
            OR (w.state='queued' AND COALESCE(w.lease_until,w.created_at)<=clock_timestamp()
                AND (w.kind<>'m6_indicator' OR %s)
                AND GREATEST(w.created_at, w.finished_at, w.lease_until,
                    CASE WHEN w.kind='m6' AND {deferred}
                         THEN a.closed_at ELSE w.created_at END,
                    COALESCE((SELECT max(t.created_at) FROM assessment_llm_attempts t WHERE t.work_id=w.id),
                             w.created_at),
                    (SELECT max(r.created_at) FROM assessment_recovery_receipts r WHERE r.work_id=w.id),
                    (SELECT max(GREATEST(peer.finished_at, attempt.created_at))
                        FROM assessment_m6_pairs p JOIN assessment_m6_pairs sibling
                          ON sibling.situation_id=p.situation_id AND sibling.id<>p.id
                        JOIN assessment_work peer ON peer.id=sibling.work_id
                        LEFT JOIN assessment_llm_attempts attempt ON attempt.work_id=peer.id
                        WHERE p.work_id=w.id)
                ) <= clock_timestamp() - %s * interval '1 second'
                AND NOT EXISTS (SELECT 1 FROM assessment_m6_pairs p
                    JOIN assessment_m6_pairs p0 ON p0.situation_id=p.situation_id AND p0.id<>p.id
                    JOIN assessment_work prior ON prior.id=p0.work_id
                    WHERE p.work_id=w.id AND (prior.state='running'
                        OR (prior.state='queued' AND p0.ordinal<p.ordinal)))))
          AND NOT EXISTS (SELECT 1 FROM preparation_observations o WHERE o.source='assessment_incident'
               AND o.stage='queue' AND o.scope_json->>'outcome'='failed'
               AND o.scope_json->>'assessment_id'=w.assessment_id::text
               AND o.scope_json->'finding'->'evidence'->>'operation'=w.id::text
               AND o.scope_json->'finding'->'evidence'->>'error_code'=CASE WHEN w.state='running'
                   THEN 'ASSESSMENT_LEASE_EXPIRED' ELSE 'ASSESSMENT_WORK_DELAYED' END)
        ORDER BY w.created_at,w.id LIMIT 50 FOR UPDATE OF w SKIP LOCKED""", (m6_delay_possible, delay)).fetchall()
    for work in queued:
        transition(c,assessment_scope(c,work['assessment_id']),'queue',work['id'],'failed',
                   code='ASSESSMENT_LEASE_EXPIRED' if work['state']=='running' else 'ASSESSMENT_WORK_DELAYED',
                   work_id=work['id'])
    # Historical closures keep their M6 root. The new written contract needs one only for a text submission.
    m6_root_expected = f"""(a.plan_json->'execution'->>'contract' IS DISTINCT FROM '{addressing.ONE_REPLY}'
        OR a.plan_json->>'submission_contract' IS DISTINCT FROM '{submission.CONTRACT}'
        OR s.close_reason='{submission.TEXT}')"""
    missing = c.execute(f"""SELECT missing.* FROM (
        SELECT s.assessment_id,s.created_at,'missing:prepare:'||s.situation_id AS operation
          FROM assessment_situations s WHERE s.state='preparing'
            AND NOT EXISTS (SELECT 1 FROM assessment_work w WHERE w.situation_id=s.situation_id
                AND w.kind IN ('prepare','review') AND w.state IN ('queued','running','failed'))
        UNION ALL
        SELECT s.assessment_id,s.closed_at,'missing:m6:'||s.situation_id FROM assessment_situations s
          JOIN assessments a ON a.assessment_id=s.assessment_id
          WHERE s.state='closed' AND {m6_root_expected}
            AND NOT EXISTS (SELECT 1 FROM assessment_work w WHERE w.situation_id=s.situation_id AND w.kind='m6')
        UNION ALL
        SELECT a.assessment_id,a.created_at,'missing:dialogue:'||a.id FROM assessment_actions a
          WHERE a.state='pending' AND a.request_json->>'kind'='turn'
            AND NOT EXISTS (SELECT 1 FROM assessment_work w WHERE w.action_id=a.id
                AND w.state IN ('queued','running','failed'))
        UNION ALL
        SELECT r.assessment_id,v.created_at,'missing:report:'||v.id FROM m8_results r
          JOIN m8_result_revisions v ON v.results_id=r.id WHERE r.assessment_id IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM assessment_work w WHERE w.work_key='report:'||v.id::text)
            AND NOT EXISTS (SELECT 1 FROM m8_reports p WHERE p.result_revision_id=v.id AND p.audience='assessee')
        ) missing(assessment_id,at,operation)
        JOIN assessments a ON a.assessment_id=missing.assessment_id
        WHERE at <= clock_timestamp() - %s * interval '1 second'
          AND (NOT ({retirement.retired_sql('a')})
               OR (a.status='collection_closed' AND split_part(operation,':',2) IN ('m6','report')))
          AND NOT EXISTS (SELECT 1 FROM preparation_observations o WHERE o.source='assessment_incident'
               AND o.stage='queue' AND o.scope_json->>'outcome'='failed'
               AND o.scope_json->>'assessment_id'=missing.assessment_id::text
               AND o.scope_json->'finding'->'evidence'->>'operation'=missing.operation)
        ORDER BY at,operation LIMIT 50""", (delay,)).fetchall()
    for item in missing:
        scope = c.execute("SELECT assessment_id FROM assessments WHERE assessment_id=%s FOR UPDATE SKIP LOCKED",
                          (item['assessment_id'],)).fetchone()
        if not scope:
            continue
        _,kind,identifier=item['operation'].split(':',2)
        still_missing = {
            'prepare': """SELECT 1 FROM assessment_situations s WHERE s.situation_id=%s AND s.state='preparing'
                AND NOT EXISTS(SELECT 1 FROM assessment_work w WHERE w.situation_id=s.situation_id
                AND w.kind IN ('prepare','review') AND w.state IN ('queued','running','failed'))""",
            'm6': f"""SELECT 1 FROM assessment_situations s JOIN assessments a ON a.assessment_id=s.assessment_id
                WHERE s.situation_id=%s AND s.state='closed' AND {m6_root_expected}
                AND NOT EXISTS(SELECT 1 FROM assessment_work w WHERE w.situation_id=s.situation_id AND w.kind='m6')""",
            'dialogue': """SELECT 1 FROM assessment_actions a WHERE a.id=%s AND a.state='pending'
                AND NOT EXISTS(SELECT 1 FROM assessment_work w WHERE w.action_id=a.id AND w.state IN ('queued','running','failed'))""",
            'report': """SELECT 1 WHERE NOT EXISTS(SELECT 1 FROM assessment_work WHERE work_key='report:'||%s::text)
                AND NOT EXISTS(SELECT 1 FROM m8_reports WHERE result_revision_id=%s AND audience='assessee')""",
        }
        args = (identifier,identifier) if kind=='report' else (identifier,)
        if c.execute(still_missing[kind],args).fetchone():
            transition(c,assessment_scope(c,item['assessment_id']),'queue',item['operation'],'failed',
                       code='ASSESSMENT_WORK_MISSING')


def enqueued(c, row, work):
    scope = {'prepare': work['situation_id'], 'dialogue': work['action_id'], 'm6': work['situation_id'],
             'report': work['payload'].get('results_revision_id')}
    kind = work['kind']
    if kind in scope and scope[kind]:
        transition(c,row,'queue',f'missing:{kind}:{scope[kind]}','resolved')
