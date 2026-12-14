"""Каталог источников и техническая проверка заключения PM-03."""
from hashlib import sha256
from json import JSONDecodeError
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from Api.m5_case_runtime import checksum


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Evidence(Strict):
    ref_id: str = Field(min_length=1)
    quote: str | None = None


Criterion = Literal['role', 'coherence', 'independent_action', 'mechanics']


class Checks(Strict):
    role: bool
    coherence: bool
    independent_action: bool
    mechanics: bool


class Finding(Strict):
    criterion: Criterion
    kind: Literal['context_incompatibility', 'technical_defect']
    description: str = Field(min_length=1)
    impact: str = Field(min_length=1)
    evidence: list[Evidence] = Field(min_length=1)


class Review(Strict):
    working_material: bool
    checks: Checks
    issues: list[Finding]


def uses_catalog(source):
    return source.get('prompts', {}).get('ref', {}).get('version') in {'2.0.0', '2.1.0', '2.2.0', '2.3.0', '2.4.0', '2.5.0','2.6.0'}


def catalog(source, candidate):
    """IDs depend on the complete immutable input and candidate, not on model paths."""
    origins = {'passport': source['passport'], 'profile': source['allowed_context'], 'candidate': candidate}
    source_checksums = {name: checksum(value) for name, value in origins.items()}
    if source.get('prompts', {}).get('ref', {}).get('version') in {'2.3.0','2.4.0'}:
        origins['candidate'] = {
            'body': {key: candidate['body'][key] for key in ('scene','assignment')},
            'items': candidate['items'],
        }
    snapshot = checksum({'operation_id': source['operation_id'], 'sources': source_checksums})
    entries = {}

    def add(name, value, path, label=None):
        kind = {dict: 'object', list: 'array', str: 'string', int: 'number',
                float: 'number', bool: 'boolean', type(None): 'null'}[type(value)]
        ref_id = name[0].upper() + '-' + checksum([snapshot, name, path])[:24]
        entry = {'source': name, 'pointer': path, 'type': kind}
        if name != 'profile' and isinstance(value, dict) and isinstance(value.get('ID'), str):
            label = value['ID']
        if label:
            entry['label'] = label
        entries[ref_id] = entry
        if kind == 'object':
            for key, child in sorted(value.items()):
                token = key.replace('~', '~0').replace('/', '~1')
                add(name, child, path + '/' + token,
                    key if name == 'candidate' and path == '/items' else label)
        elif kind == 'array':
            for index, child in enumerate(value):
                add(name, child, path + '/' + str(index), label)
        else:
            entry['value'] = value

    for name, value in origins.items():
        add(name, value, '')
    return {'checksum': snapshot, 'source_checksums': source_checksums, 'entries': entries}


class ReviewIssue(ValueError):
    def __init__(self, code, path, expected, **hints):
        super().__init__(code)
        self.issue = {'code': code, 'path': path, 'expected': expected, **hints}


def _matching_refs(entries, quote, source=None):
    if not quote or not quote.strip():
        return []
    return [key for key, node in entries.items() if node['type'] == 'string'
            and (source is None or node['source'] == source) and quote in node['value']][:8]


def _resolve(ref, entries, path, source_checksums):
    node = entries.get(ref.ref_id)
    if node is None:
        raise ReviewIssue('AS_REVIEW_REFERENCE_UNKNOWN', path + ['ref_id'],
                          'Выбери ID из каталога текущего кандидата',
                          allowed_refs=_matching_refs(entries, ref.quote))
    proof = {key: node[key] for key in ('source', 'pointer', 'type')}
    proof.update(ref_id=ref.ref_id, source_checksum=source_checksums[node['source']])
    if ref.quote is not None:
        if node['type'] != 'string' or not ref.quote.strip() or ref.quote not in node['value']:
            raise ReviewIssue('AS_REVIEW_QUOTE_NOT_FOUND', path + ['quote'],
                              'Скопируй точную цитату из этого текстового узла или уточни узел',
                              ref_id=ref.ref_id, allowed_refs=_matching_refs(entries, ref.quote, node['source']))
        proof['quote'] = ref.quote
    return proof


def evaluate(source, candidate, value, previous=None):
    from Api.assessment.validation import review_decision

    result = Review.model_validate(value)
    if isinstance(previous, dict):
        working = previous.get('working_material')
        if type(working) is bool and working != result.working_material:
            raise ReviewIssue('AS_REVIEW_REPAIR_CHANGED_DECISION', ['working_material'],
                              'Сохрани исходное решение о пригодности при исправлении ссылок')
        checks = previous.get('checks')
        if isinstance(checks, dict):
            for key, passed in result.checks.model_dump().items():
                if type(checks.get(key)) is bool and checks[key] != passed:
                    raise ReviewIssue('AS_REVIEW_REPAIR_CHANGED_DECISION', ['checks', key],
                                      'Сохрани исходный исход предметной проверки')
        old_issues = previous.get('issues')
        if isinstance(old_issues, list):
            actual = {(item.kind, item.criterion) for item in result.issues}
            for item in old_issues:
                if isinstance(item, dict) and item.get('kind') in ('technical_defect', 'context_incompatibility'):
                    criterion = item.get('criterion')
                    if criterion in ('role', 'coherence', 'independent_action', 'mechanics') and (item['kind'], criterion) not in actual:
                        raise ReviewIssue('AS_REVIEW_REPAIR_DROPPED_FINDING', ['issues'],
                                          'Сохрани замечание и исправь его ссылки')
    nodes = catalog(source, candidate)
    findings = []
    causes = set()
    for i, finding in enumerate(result.issues):
        path = ['issues', i]
        for field in ('description', 'impact'):
            if not getattr(finding, field).strip():
                raise ReviewIssue('AS_REVIEW_FINDING_TEXT_REQUIRED', path+[field], 'Укажи непустой текст')
        proofs = [_resolve(ref, nodes['entries'], path + ['evidence', j], nodes['source_checksums'])
                  for j, ref in enumerate(finding.evidence)]
        origins = {proof['source'] for proof in proofs}
        expected = ({'candidate', 'passport'} if finding.kind == 'technical_defect' else {'profile'})
        if not expected <= origins or (finding.kind == 'context_incompatibility' and origins == {'profile'}):
            raise ReviewIssue('AS_REVIEW_EVIDENCE_ORIGINS_INVALID', path+['evidence'],
                              'Свяжи профиль с паспортом или кандидатом' if finding.kind == 'context_incompatibility'
                              else 'Свяжи дефект кандидата с требованием паспорта')
        keys = sorted({(x['source'], x['pointer']) for x in proofs})
        cause = 'as-review:' + checksum([finding.criterion, finding.kind, keys])[:24]
        if cause in causes:
            raise ReviewIssue('AS_REVIEW_FINDING_DUPLICATE', path, 'Объедини одинаковые замечания')
        causes.add(cause)
        findings.append({'cause_key': cause, 'kind': finding.kind, 'criterion': finding.criterion,
                         'requirement': finding.criterion, 'premise': finding.description,
                         'consequence': finding.impact, 'sources_checked': sorted(origins),
                         'evidence': proofs})
    checks = result.checks.model_dump()
    for criterion, passed in checks.items():
        if not passed and not any(f['criterion'] == criterion for f in findings):
            raise ReviewIssue('AS_REVIEW_FAILED_CHECK_UNGROUNDED', ['checks', criterion],
                              'Приведи замечание с основаниями для проваленной проверки')
    if not result.working_material and not any(f['kind'] == 'technical_defect' for f in findings):
        raise ReviewIssue('AS_REVIEW_WORKING_MATERIAL_UNGROUNDED', ['working_material'],
                          'Обоснуй неработоспособность техническим дефектом с источниками')
    return review_decision({'working_material': result.working_material, 'checks': checks,
                            'issues': findings, 'catalog_checksum': nodes['checksum']})


def registry_finding(finding, work_id, catalog_checksum):
    """The report archive retains the exact excerpts, the registry carries trace references."""
    defect = finding['kind'] == 'technical_defect'
    return {**{key: finding[key] for key in ('cause_key', 'kind', 'criterion', 'requirement', 'sources_checked')},
            'premise': ('Рецензент подтвердил дефект подготовки AS' if defect
                        else 'Рецензент зафиксировал замечание к контексту AS'),
            'consequence': ('Требуется исправление кандидата' if defect
                            else 'Замечание учитывается при допуске'),
            'evidence': {'work_id': str(work_id), 'catalog_checksum': catalog_checksum,
                         'references': [{key: proof[key] for key in ('ref_id', 'source', 'source_checksum')}
                                        for proof in finding['evidence']]}}


_FIELDS = {'working_material', 'checks', 'issues', 'criterion', 'kind', 'description',
           'impact', 'evidence', 'ref_id', 'quote', 'role', 'coherence', 'independent_action', 'mechanics'}


def feedback(exc, content):
    if isinstance(exc, ReviewIssue):
        code, issues = str(exc), [exc.issue]
    elif isinstance(exc, ValidationError):
        code = 'AS_REVIEW_SCHEMA_INVALID'
        issues = [{'code': item['type'],
                   'path': [part for part in item['loc'] if isinstance(part, int) or part in _FIELDS],
                   'expected': 'Сверь этот элемент со схемой заключения'}
                  for item in exc.errors(include_input=False, include_context=False, include_url=False)[:32]]
    elif isinstance(exc, JSONDecodeError) or str(exc) == 'AS_DUPLICATE_JSON_FIELD':
        code = 'AS_REVIEW_JSON_INVALID'
        issues = [{'code': code, 'path': [], 'expected': 'Верни один JSON-объект с уникальными ключами'}]
    else:
        return None
    content = content if isinstance(content, str) else ''
    return {'class': 'response', 'code': code, 'issues': issues,
            'previous_response_sha256': sha256(content.encode()).hexdigest()}
