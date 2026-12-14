"""Выгрузка видимого участнику и проверенного входа оценивания."""
from html import escape
from io import BytesIO
import json
from zipfile import ZIP_DEFLATED, ZipFile

from Api.assessment import research, runtime, storage as db
from Api.assessment.validation import require


def safe_attempt(attempt):
    response = attempt['response_json']
    sent = response.get('sent') or {}
    audit = sent.get('input_audit')
    provider = response.get('provider') or {}
    result = {key: attempt[key] for key in ('id', 'created_at', 'error_code', 'disposition')}
    transport_attempts = provider.get('transport_attempts') or []
    result.update(input_audit=audit, dispatch=('response_received' if provider.get('request_id')
            else 'transport_attempted' if transport_attempts else 'serialized_not_sent'
            if audit and audit.get('status') == 'invalid' else 'not_observed'), transport={
        key: provider[key] for key in ('request_id', 'http_status', 'model', 'revision', 'finish_reason', 'usage', 'transport_attempts')
        if key in provider
    })
    if not audit or audit['status'] != 'verified':
        result['withheld'] = 'Запрос и содержимое ответа скрыты. Вход не подтверждён перед отправкой.'
        return result
    submitted = json.loads(sent['messages'][1]['content'].rsplit('\n', 1)[1])
    result.update(request={'model': sent['model'], 'parameters': sent['parameters'],
                           'evaluation_input': submitted, 'withheld': 'Служебные инструкции исключены.'},
                  original_response_content=response.get('content'),
                  normalization=response.get('wire_normalization', []),
                  feedback=response.get('m6_feedback'))
    try:
        initial = json.loads(response.get('content') or '')
        if isinstance(initial, dict):
            result['decision'] = {key: initial[key] for key in (
                'decision', 'outcome', 'level', 'opportunity', 'rationale') if key in initial}
    except ValueError:
        pass
    return result


def build(connection, identity, user_id):
    row = db.assessment(connection, identity, owner=user_id, lock=False)
    if not research.test_contour() or not research.marked(row):
        raise PermissionError('ASSESSMENT_NOT_AVAILABLE')
    require(row['status'] == 'collection_closed', 'ASSESSMENT_EXPORT_NOT_READY')
    situations = connection.execute("""SELECT situation_id,position,case_id,case_version,
        state,presented_at,close_reason,final_checksum,generated_checksum,
        generated_json->'body'->>'scene' AS scene,generated_json->'body'->>'assignment' AS task,draft_json,
        admission_json->>'status' AS admission_status
        FROM assessment_situations WHERE assessment_id=%s ORDER BY position""", (identity,)).fetchall()
    pairs = connection.execute("""SELECT p.id,p.situation_id,p.indicator_id,p.work_id,
        p.input_json->'criterion' AS criterion,p.input_json#>>'{target,Условие}' AS observation_condition,w.state,w.error_code,r.result_json
        FROM assessment_m6_pairs p JOIN assessment_work w ON w.id=p.work_id
        LEFT JOIN assessment_m6_results r ON r.pair_id=p.id
        WHERE p.assessment_id=%s ORDER BY p.ordinal""", (identity,)).fetchall()
    attempts = connection.execute("""SELECT t.id,t.work_id,t.created_at,t.error_code,t.disposition,t.response_json
        FROM assessment_llm_attempts t JOIN assessment_work w ON w.id=t.work_id
        WHERE w.assessment_id=%s AND w.kind='m6_indicator' ORDER BY t.created_at,t.id""", (identity,)).fetchall()
    by_work = {}
    for attempt in attempts:
        by_work.setdefault(attempt['work_id'], []).append(safe_attempt(attempt))
    by_case = {}
    for pair in pairs:
        work_id = pair['work_id']
        history = by_work.get(work_id, [])
        result = pair.get('result_json') or {}
        by_case.setdefault(pair['situation_id'], []).append({
            **{key: pair[key] for key in ('id', 'indicator_id', 'work_id', 'criterion', 'observation_condition', 'state', 'error_code')},
            'attempts': history, 'first': history[0].get('decision') if history else None,
            'accepted': result.get('result'),
            'recovery': ('Адресный повтор администратором' if pair['state'] == 'failed' else None),
        })
    output = []
    for situation in situations:
        data = {**situation}
        if data['presented_at'] is None:
            for key in ('scene', 'task', 'generated_checksum', 'admission_status', 'draft_json'):
                data[key] = None
        events = runtime.visible_history(connection, situation, 'participant') if data['presented_at'] else []
        data['events'] = [{**{key: event[key] for key in ('id', 'sequence_no', 'kind', 'author', 'recipients', 'text')},
            **({'material': {key: event['payload'].get(key) for key in ('material_id', 'text', 'event_id', 'complete')}}
               if event['kind'] == 'material' else {}),
            **({'submission': bool(event['payload'].get('submission'))} if event['kind'] == 'turn' else {}),
        } for event in events]
        data['pairs'] = by_case.get(situation['situation_id'], [])
        if data['admission_status'] == 'admitted_with_context_issue':
            data['review_note'] = 'Показана первая редакция с содержательным замечанием. Служебное обоснование хранится на сервере.'
        output.append(data)
    report = connection.execute("""SELECT state,error_code FROM assessment_work
        WHERE assessment_id=%s AND kind='report' ORDER BY created_at DESC LIMIT 1""", (identity,)).fetchone()
    planned_pairs = sum(len(item['targets']) for item in row['plan_json']['route'])
    return db.encoded({'contract': 'assessment-research-export/1', 'assessment_id': identity,
            'assignment_id': row['assignment_id'], 'status': row['status'], 'close_reason': row['close_reason'],
            'planned_situations': len(row['plan_json']['route']),
            'planned_pairs': planned_pairs, 'report_processing': report, 'registered_pairs': len(pairs),
            'accepted_pairs': sum(bool(p['result_json']) for p in pairs), 'situations': output,
            'scope': 'События участника и доступные ему материалы. Проверяется журнал предъявления, а не прочтение текста человеком.',
            'redaction': 'Чужие материалы, закрытые служебные сведения и неподтверждённые запросы исключены.'})


def render(data):
    def html(value):
        return escape(str(value if value is not None else ''))

    def paragraph(value):
        return '<p>' + html(value) + '</p>'

    def field(name, record):
        if not record:
            return paragraph(name + ': решение отсутствует')
        level = record.get('level') or record.get('decision') or record.get('outcome')
        basis = (record.get('opportunity') or {}).get('basis')
        return paragraph(f"{name}: {level}") + paragraph(record.get('rationale')) + (paragraph(basis) if basis else '')

    parts = ['<!doctype html><html lang="ru"><meta charset="utf-8"><title>Разбор Specialist 2.3</title>',
        '<style>body{max-width:60rem;margin:2rem auto;font:1rem/1.5 system-ui;color:#172734;padding:0 1rem}'
        'p,li,blockquote{white-space:pre-wrap} details{border:1px solid #d5dde3;padding:.6rem;margin:.5rem 0}'
        'summary{cursor:pointer} section{border-top:2px solid #d5dde3;margin-top:2rem}</style>',
        '<h1>Разбор Specialist 2.3</h1>',
        paragraph(f"Сбор ответов завершён. Принято {data['accepted_pairs']} из {data['planned_pairs']} плановых пар."),
        paragraph(data['scope']), paragraph(data['redaction']), '<h2>Требуют внимания</h2><ul>']
    for case in data['situations']:
        if case['state'] != 'closed' or case.get('review_note') or any(not p['accepted'] for p in case['pairs']):
            parts.append('<li>' + html(case['case_id']) + ' — ' + html(case.get('review_note') or case['close_reason'] or 'М6 не завершён') + '</li>')
    if data['report_processing'] and data['report_processing']['state'] == 'failed':
        parts.append('<li>Сбой формирования отчёта. Разбор ответов доступен.</li>')
    if data['registered_pairs'] < data['planned_pairs']:
        parts.append('<li>Часть плановых пар ещё не зарегистрирована или относится к несданным ситуациям.</li>')
    parts.append('</ul>')
    for case in data['situations']:
        parts.extend(['<section><h2>' + html(case['case_id']) + '</h2>', paragraph(case.get('scene')),
                      paragraph(case.get('task')), paragraph(case.get('review_note'))])
        own = []
        for event in case['events']:
            material = event.get('material') or {}
            if event['author'] == 'participant' and event['text']:
                own.append(event['text'])
            label = (str(event['sequence_no']) + ' · ' + str(material.get('material_id') or event['author'])
                     + (' · Сданный итог' if event.get('submission') else '')
                     + ' → ' + ', '.join(event['recipients']))
            parts.append('<details open><summary>' + html(label) + '</summary>' +
                         paragraph(material.get('text') if material else event['text']) + '</details>')
        if (case.get('draft_json') or {}).get('text'):
            parts.append(paragraph('Сохранённый черновик: ' + case['draft_json']['text']))
        for pair in case['pairs']:
            criterion = pair['criterion']
            parts.extend(['<h3>' + html(criterion['id'] + ' — ' + criterion['name']) + '</h3>',
                paragraph(criterion.get('m2_version')), paragraph(criterion.get('definition')),
                paragraph(criterion['evidence_pattern']), '<ul>'])
            parts.extend('<li>' + html(f'{level} — {text}') + '</li>' for level, text in criterion['levels'].items())
            parts.append('</ul><h4>Ответ участника</h4>')
            parts.extend(paragraph(text) for text in own)
            parts.append('<details><summary>Решения М6</summary>')
            parts.extend([field('Первичный ответ', pair['first']), field('Итог', pair['accepted'])])
            if (pair['accepted'] or {}).get('level') == 'L0' and not pair['accepted'].get('fragments'):
                parts.append(paragraph(pair['observation_condition']))
            if not pair['accepted']:
                parts.append(paragraph(pair['error_code'] or 'В обработке'))
                if pair['recovery']:
                    parts.append(paragraph(pair['recovery']))
            for fragment in (pair['accepted'] or {}).get('fragments', []):
                parts.append('<blockquote><mark>' + html(fragment['quote']) + '</mark></blockquote>')
            parts.append('</details>')
        parts.append('</section>')
    parts.append('</html>')
    return '\n'.join(parts)


def archive(data):
    output = BytesIO()
    with ZipFile(output, 'w', compression=ZIP_DEFLATED) as zipped:
        zipped.writestr('research.html', render(data))
        zipped.writestr('research.json', json.dumps(data, ensure_ascii=False, indent=2))
    return output.getvalue()
