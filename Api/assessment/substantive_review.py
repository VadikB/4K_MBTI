"""Адресная содержательная приёмка неизменяемого кандидата PM-03."""
from collections import defaultdict
from copy import deepcopy

from Api.assessment.as_review import ReviewIssue
from Api.assessment import one_reply_templates
from Api.assessment.validation import nonempty
from Api.m5_case_runtime import checksum


PREVIOUS_VERSION = '2.7.0'
VERSION = '2.7.1'


def enabled(source):
    return _strict(source) or source.get('prompts', {}).get('ref', {}).get('version') == PREVIOUS_VERSION


def _strict(source):
    return (one_reply_templates.enabled(source)
            or source.get('prompts', {}).get('ref', {}).get('version') == VERSION)


def packet(source, candidate):
    """Паспортные требования и тексты, без машинных полей кандидата."""
    if one_reply_templates.enabled(source):
        return one_reply_templates.review_packet(source, candidate)
    spec = source['spec']['body']
    profile = source['allowed_context']
    card = profile.get('role_profile', {})
    role_fields = ('mission', 'independent_authority', 'approval_required', 'role_constraints', 'escalation')
    authority = {key: card['card'][key] for key in role_fields if key in card.get('card', {})}
    materials = spec.get('material_requirements', spec.get('materials', {}))
    groups = {
        'candidate': [
            ('A-scene', '/body/scene', candidate['body']['scene']),
            ('A-assignment', '/body/assignment', candidate['body']['assignment']),
            *((f'A-{mid}', f'/items/{mid}', text) for mid, text in candidate['items'].items()),
        ],
        'material_rules': [
            (f'P-{mid}', f'/material_requirements/{mid}', rule) for mid, rule in materials.items()
        ],
        'situation': [('P-situation', '/situation', {
            key: spec[key] for key in ('role', 'intent', 'scene', 'assignment', 'actors') if key in spec
        })],
        'development': [('P-development', '/development', {
            key: spec[key] for key in ('opening', 'events', 'completion') if key in spec
        })],
        'observability': [('P-observability', '/observability', {
            'goals': spec.get('goals'), 'targets': [
                {key: target[key] for key in ('indicator_id', 'component_id', 'criterion') if key in target}
                for target in source['targets']
            ],
        })],
        'organization': [('C-organization', '/organization_context', profile.get('organization_context', {}))],
        'participant': [('C-participant', '/user_context', profile.get('user_context', {}))],
        'authority': [('C-authority', '/role_profile', {
            **{key: card[key] for key in ('code', 'kind', 'description') if key in card}, **authority
        })],
    }
    origins = {group: ('candidate' if group == 'candidate' else 'profile' if group in
                       {'organization', 'participant', 'authority'} else 'passport') for group in groups}
    nodes = {
        ref: {'source': origins[group], 'pointer': path, 'value': value}
        for group, values in groups.items() for ref, path, value in values
        if value not in ({}, [], None, '')
    }
    questions = {}
    for q in source['prompts']['texts']['review-questions.json']:
        allowed = [ref for group in q['groups'] for ref, _, _ in groups[group] if ref in nodes]
        questions[q['id']] = {**q, 'allowed_refs': allowed}
    identity = checksum({'operation': source['operation_id'], 'candidate': candidate, 'questions': questions,
                         'sources': nodes})
    return identity, questions, nodes


def request(source, candidate, retry=None):
    identity, questions, nodes = packet(source, candidate)
    if retry and retry.get('snapshot'):
        _verify_snapshot(retry, identity)
        questions = {key: questions[key] for key in retry['question_ids']}
    public = [
        {key: question[key] for key in ('id', 'question', 'pass_condition', 'repair_condition', 'allowed_refs')}
        for question in questions.values()
    ]
    allowed = {ref for question in public for ref in question['allowed_refs']}
    schema = source['prompts']['texts']['review.schema.json']
    if _strict(source):
        schema = deepcopy(schema)
        schema['additionalProperties'] = False
        answers = schema['properties']['answers']
        answers.update(minItems=len(questions), maxItems=len(questions))
        answer = answers['items']
        answer['additionalProperties'] = False
        fields = answer['properties']
        if questions:
            fields['id']['enum'] = list(questions)
        fields['refs']['uniqueItems'] = True
    return {'questions': public, 'sources': {key: value for key, value in nodes.items() if key in allowed},
            'response_schema': schema}


class IncompleteReview(ReviewIssue):
    def __init__(self, identity, retained, issues, *, retry):
        statuses = {issue['code'] for issue in issues}
        if statuses == {'verify_conflict'}:
            code = 'AS_REVIEW_SUBSTANTIVE_UNCONFIRMED' if retry else 'AS_REVIEW_SUBSTANTIVE_REASSESS'
        elif statuses == {'insufficient'}:
            code = 'AS_REVIEW_SUBSTANTIVE_INSUFFICIENT'
        elif retry and statuses & {'unconfirmed', 'insufficient'}:
            code = 'AS_REVIEW_SUBSTANTIVE_UNCONFIRMED'
        else:
            code = 'AS_REVIEW_SUBSTANTIVE_RESPONSE_INVALID'
        super().__init__(code, ['answers'], 'Проверь спорные вопросы')
        self.details = {'class': 'reassessment' if statuses == {'verify_conflict'} else 'response',
                        'code': code, 'snapshot': identity,
                        'question_ids': list(dict.fromkeys(issue['id'] for issue in issues if 'id' in issue)),
                        'accepted': retained, 'issues': issues}


class SnapshotMismatch(ReviewIssue):
    def __init__(self):
        super().__init__('AS_REVIEW_SUBSTANTIVE_SNAPSHOT_MISMATCH', ['answers'], 'Снимок заключения изменился')


def _verify_snapshot(retry, identity):
    if retry['snapshot'] != identity:
        raise SnapshotMismatch()


def _wire_issue(question, value):
    if 'quote' in value:
        return {'code': 'unexpected_field', 'field': 'quote',
                'expected': 'Убери цитату. Сервер возьмёт точный текст из указанных источников'}
    if value.keys() - {'id', 'result', 'refs', 'reason'}:
        return {'code': 'unexpected_field', 'field': 'answer',
                'expected': 'Используй только id, result, refs и reason'}
    if not isinstance(value.get('result'), str):
        return {'code': 'invalid_result', 'field': 'result',
                'expected': 'Укажи результат clear, conflict или insufficient'}
    if 'reason' in value and not isinstance(value['reason'], str):
        return {'code': 'invalid_reason', 'field': 'reason', 'expected': 'Укажи обоснование строкой'}
    if 'refs' not in value:
        return None
    refs = value['refs']
    if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
        return {'code': 'invalid_refs', 'field': 'refs', 'expected': 'Верни массив строковых ID источников'}
    if len(set(refs)) != len(refs):
        return {'code': 'duplicate_refs', 'field': 'refs', 'expected': 'Укажи каждый источник один раз'}
    if value['result'] != 'conflict' and any(ref not in question['allowed_refs'] for ref in refs):
        return {'code': 'invalid_refs', 'field': 'refs', 'expected': 'Укажи допустимые источники этого вопроса'}
    return None


def _answer(question, value, nodes, *, retry, strict):
    if strict:
        issue = _wire_issue(question, value)
        if issue:
            return None, issue
    status = value.get('result')
    refs = value.get('refs', [])
    reason = value.get('reason')
    if status == 'clear':
        return {'result': 'clear'}, None
    if status not in {'conflict', 'insufficient'} or not nonempty(reason):
        issue = {'code': 'invalid_result', 'expected': 'Укажи результат и обоснуй отрицательный ответ'}
        if strict:
            issue['field'] = 'reason' if status in {'conflict', 'insufficient'} else 'result'
        return None, issue
    if status == 'insufficient':
        return None, {'code': 'insufficient', 'reason': reason, 'expected': 'Уточни, разрешают ли источники вопрос'}
    if (not isinstance(refs, list) or not refs
            or any(not isinstance(ref, str) or ref not in question['allowed_refs'] for ref in refs)):
        known = [ref for ref in refs if isinstance(ref, str) and ref in nodes] if isinstance(refs, list) else []
        return None, {'code': 'unconfirmed', 'reason': reason, 'refs': known,
                      'expected': 'Укажи допустимые источники этого вопроса'}
    refs = list(dict.fromkeys(refs))
    origins = {nodes[ref]['source'] for ref in refs}
    if (nodes[refs[0]]['source'] != 'candidate' or not set(question['conflict_sources']) <= origins):
        return None, {'code': 'unconfirmed', 'reason': reason, 'refs': refs,
                      'expected': 'Начни с исправляемого текста и укажи применимое требование и его источники'}
    if not retry:
        return None, {'code': 'verify_conflict', 'reason': reason, 'refs': refs,
                      'expected': 'Заново проверь, доказывают ли источники нарушение этого требования'}
    return {'result': 'conflict', 'refs': refs, 'reason': reason}, None


def _group_answers(value, expected, *, strict):
    grouped = defaultdict(list)
    issues = []
    answers = value.get('answers') if isinstance(value, dict) else None
    if strict and isinstance(value, dict) and value.keys() - {'answers'}:
        issues.append({'code': 'unexpected_field', 'field': 'response',
                       'expected': 'Верни объект с единственным полем answers'})
    if not isinstance(answers, list):
        if strict:
            issues.append({'code': 'invalid_answers', 'field': 'answers', 'expected': 'Верни массив ответов'})
        return grouped, issues
    for index, answer in enumerate(answers):
        key = answer.get('id') if isinstance(answer, dict) else None
        if isinstance(key, str) and key in expected:
            grouped[key].append(answer)
        elif strict:
            issues.append({'code': 'unexpected_answer', 'field': f'answers[{index}].id',
                           'allowed_question_ids': list(expected),
                           'expected': 'Убери лишний ответ. Если вопросов нет, верни пустой массив answers'})
    return grouped, issues


def evaluate(source, candidate, value, repair=None):
    identity, questions, nodes = packet(source, candidate)
    strict = _strict(source)
    retry = repair is not None
    retained = {}
    expected = questions
    reassessed = set()
    if repair and repair.get('snapshot'):
        _verify_snapshot(repair, identity)
        retained = dict(repair['accepted'])
        expected = {key: questions[key] for key in repair['question_ids']}
        if strict:
            reassessed = {issue['id'] for issue in repair['issues']
                          if issue['code'] in {'verify_conflict', 'reclassify'}}
    grouped, envelope_issues = _group_answers(value, expected, strict=strict)
    issues = []
    for key, question in expected.items():
        choices = grouped[key]
        question_details = {'id': key}
        if strict:
            question_details['allowed_refs'] = question['allowed_refs']
        if len(choices) != 1:
            issue = {'code': 'missing_or_duplicate', 'expected': 'Верни ровно один ответ на вопрос'}
            if strict:
                issue.update(field='answers',
                             expected='Убери дубли ответов на вопрос' if choices else 'Верни ответ на вопрос')
            issues.append({**question_details, **issue})
            continue
        result, issue = _answer(question, choices[0], nodes, retry=key in reassessed if strict else retry, strict=strict)
        if issue:
            if strict:
                issue.setdefault('field', 'reason' if issue['code'] == 'insufficient' else 'refs')
            issues.append({**question_details, **issue})
        else:
            retained[key] = result
    if issues and not retry:
        disputed = {issue['id'] for issue in issues}
        for issue in tuple(issues):
            targets = questions[issue['id']].get('alternative_without_profile', {})
            refs = issue.get('refs', [])
            if issue['code'] != 'unconfirmed' or not refs or not targets:
                continue
            origins = {nodes[ref]['source'] for ref in refs}
            if origins != {'candidate', 'passport'} or nodes[refs[0]]['source'] != 'candidate':
                continue
            alternative = targets['material' if nodes[refs[0]]['pointer'].startswith('/items/') else 'task']
            if alternative not in disputed:
                retained.pop(alternative, None)
                reassessment = {'id': alternative, 'code': 'reclassify', 'refs': refs, 'reason': issue['reason'],
                                'expected': 'Проверь, относится ли находка к этому требованию'}
                if strict:
                    reassessment.update(field='refs', allowed_refs=questions[alternative]['allowed_refs'])
                issues.append(reassessment)
                disputed.add(alternative)
    issues.extend(envelope_issues)
    malformed = strict and any(issue['code'] not in {'verify_conflict', 'insufficient', 'reclassify'} for issue in issues)
    if malformed or (issues and not any(answer['result'] == 'conflict' for answer in retained.values())):
        raise IncompleteReview(identity, retained, issues, retry=retry)
    source_checksums = {'candidate': checksum(candidate), 'passport': checksum(source['passport']),
                        'profile': checksum(source['allowed_context'])}
    findings = []
    for key, answer in retained.items():
        if answer['result'] != 'conflict':
            continue
        question = questions[key]
        refs = answer['refs']
        proofs = [{**nodes[ref], 'ref_id': ref, 'source_checksum': source_checksums[nodes[ref]['source']]}
                  for ref in refs]
        findings.append({
            'cause_key': 'as-review:' + checksum([key, sorted(proof['pointer'] for proof in proofs)])[:24],
            # Подтверждённая несовместимость требует repair так же, как иной дефект содержания.
            'kind': 'technical_defect', 'criterion': key, 'requirement': question['repair_condition'],
            'classification': ('context_incompatibility' if 'profile' in question['conflict_sources']
                               else 'technical_defect'),
            'premise': answer['reason'], 'consequence': question['repair_condition'],
            'sources_checked': sorted({proof['source'] for proof in proofs}), 'evidence': proofs,
        })
    admitted = not findings
    return {'admitted': admitted, 'status': 'admitted' if admitted else 'repair_required', 'issues': findings,
            'catalog_checksum': identity, 'answers': retained, 'unresolved': issues}


def feedback(exc, content, *, source, candidate):
    from Api.assessment.as_review import feedback as catalog_feedback

    if one_reply_templates.enabled(source) and str(exc) in {
        one_reply_templates.PROFILE_REQUIRED, one_reply_templates.FIXED_TEXT_REVIEW,
    }:
        # Повтор того же запроса не меняет ни подтверждённые права, ни исходник.
        return {'class': 'permanent', 'code': str(exc)}
    if isinstance(exc, IncompleteReview):
        return exc.details
    details = catalog_feedback(exc, content)
    if isinstance(exc, SnapshotMismatch):
        return {**details, 'class': 'snapshot'}
    if details and _strict(source):
        identity, questions, _ = packet(source, candidate)
        details.update(snapshot=identity, question_ids=list(questions), accepted={})
    return details


def repair_content(candidate, result):
    """Первый источник кандидата локализует правку; прочие — её основания."""
    if candidate['body'].get('contract') == 'one_reply_v1':
        return one_reply_templates.repair_content(candidate, result)
    retained = {**{key: candidate['body'][key] for key in ('scene', 'assignment')},
                'materials': deepcopy(candidate['items'])}
    for finding in result['issues']:
        pointer = finding['evidence'][0]['pointer']
        group, key = pointer[1:].split('/', 1)
        if group == 'items':
            retained['materials'].pop(key, None)
        else:
            retained.pop(key, None)
    return retained
