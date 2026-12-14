"""Адресная содержательная приёмка неизменяемого кандидата PM-03."""
from collections import defaultdict
from copy import deepcopy

from Api.assessment.as_review import ReviewIssue
from Api.assessment.validation import nonempty
from Api.m5_case_runtime import checksum


PREVIOUS_VERSION = '2.7.0'
VERSION = '2.7.1'


def enabled(source):
    return source.get('prompts', {}).get('ref', {}).get('version') in {PREVIOUS_VERSION, VERSION}


def packet(source, candidate):
    """Паспортные требования и тексты, без машинных полей кандидата."""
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
    return {'questions': public, 'sources': {key: value for key, value in nodes.items() if key in allowed},
            'response_schema': source['prompts']['texts']['review.schema.json']}


class IncompleteReview(ReviewIssue):
    def __init__(self, identity, retained, issues, *, retry):
        statuses = {issue['code'] for issue in issues}
        if statuses == {'verify_conflict'}:
            code = 'AS_REVIEW_SUBSTANTIVE_REASSESS'
        elif statuses == {'insufficient'}:
            code = 'AS_REVIEW_SUBSTANTIVE_INSUFFICIENT'
        elif retry and statuses & {'unconfirmed', 'insufficient'}:
            code = 'AS_REVIEW_SUBSTANTIVE_UNCONFIRMED'
        else:
            code = 'AS_REVIEW_SUBSTANTIVE_RESPONSE_INVALID'
        super().__init__(code, ['answers'], 'Проверь спорные вопросы')
        self.details = {'class': 'reassessment' if statuses == {'verify_conflict'} else 'response',
                        'code': code, 'snapshot': identity,
                        'question_ids': [issue['id'] for issue in issues], 'accepted': retained, 'issues': issues}


def _verify_snapshot(retry, identity):
    if retry['snapshot'] != identity:
        raise ReviewIssue('AS_REVIEW_SUBSTANTIVE_SNAPSHOT_MISMATCH', ['answers'], 'Снимок заключения изменился')


def _answer(question, value, nodes, *, retry):
    status = value.get('result')
    refs = value.get('refs', [])
    reason = value.get('reason')
    if status == 'clear':
        # Необязательная диагностика положительного ответа не влияет на решение.
        return {'result': 'clear'}, None
    if status not in {'conflict', 'insufficient'} or not nonempty(reason):
        return None, {'code': 'invalid_result', 'expected': 'Укажи результат и обоснуй отрицательный ответ'}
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


def evaluate(source, candidate, value, repair=None):
    identity, questions, nodes = packet(source, candidate)
    retry = repair is not None
    retained = {}
    expected = questions
    if repair and repair.get('snapshot'):
        _verify_snapshot(repair, identity)
        retained = dict(repair['accepted'])
        expected = {key: questions[key] for key in repair['question_ids']}
    answers = value.get('answers') if isinstance(value, dict) else None
    grouped = defaultdict(list)
    for answer in answers if isinstance(answers, list) else ():
        if isinstance(answer, dict) and isinstance(answer.get('id'), str) and answer['id'] in expected:
            grouped[answer['id']].append(answer)
    issues = []
    for key, question in expected.items():
        choices = grouped[key]
        if len(choices) != 1:
            issues.append({'id': key, 'code': 'missing_or_duplicate', 'expected': 'Верни ровно один ответ на вопрос'})
            continue
        result, issue = _answer(question, choices[0], nodes, retry=retry)
        if issue:
            issues.append({'id': key, **issue})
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
                issues.append({'id': alternative, 'code': 'reclassify', 'refs': refs,
                               'reason': issue['reason'], 'expected': 'Проверь, относится ли находка к этому требованию'})
                disputed.add(alternative)
    if issues and not any(answer['result']=='conflict' for answer in retained.values()):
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


def feedback(exc, content):
    from Api.assessment.as_review import feedback as catalog_feedback

    if isinstance(exc, IncompleteReview):
        return exc.details
    return catalog_feedback(exc, content)


def repair_content(candidate, result):
    """Первый источник кандидата локализует правку; прочие — её основания."""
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
