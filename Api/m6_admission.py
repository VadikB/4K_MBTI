"""PM-05: substantive admission over saved final revisions, never client flags."""
from __future__ import annotations

import json
from collections import Counter, defaultdict

from pydantic import ValidationError

from Api.assessment_configuration import definition_checksum
from Api.llm.frozen_transport import _call_with_trace, _gateway_for
from Api.m6_admission_contracts import Individual, Joint, OPPORTUNITY_NOT_ARISEN, validate_refs
from Api.m6_admission_material import resolve
from Api.m6_admission_package import load_mechanism, verify_mechanism

VERSION = 'm6_substantive_admission/2.0.0'
_TEXT_REF = '$text'


def _schema_errors(exc):
    return [{'path': [part if isinstance(part, int) or (part.isascii() and part.isidentifier() and len(part) <= 64)
                      else '?' for part in item['loc']], 'code': item['type']}
            for item in exc.errors(include_url=False, include_context=False, include_input=False)]


def _long_texts(value, minimum_bytes):
    if isinstance(value, str) and len(value.encode('utf-8')) >= minimum_bytes:
        yield value
    elif isinstance(value, dict):
        if set(value) == {_TEXT_REF}:
            raise ValueError('M6_ADMISSION_CONTEXT_LIMIT')
        for child in value.values():
            yield from _long_texts(child, minimum_bytes)
    elif isinstance(value, list):
        for child in value:
            yield from _long_texts(child, minimum_bytes)


def _share_duplicate_text(value, *, minimum_bytes=256):
    counts = Counter(_long_texts(value, minimum_bytes))
    shared = [text for text, count in counts.items() if count > 1]
    indices = {text: index for index, text in enumerate(shared)}

    def replace(node):
        if isinstance(node, dict):
            return {key: replace(child) for key, child in node.items()}
        if isinstance(node, list):
            return [replace(child) for child in node]
        if isinstance(node, str) and node in indices:
            return {_TEXT_REF: indices[node]}
        return node

    return {**replace(value), 'shared_text': shared}


def _joint_transport_context(context: dict) -> dict:
    material = context['material']
    indicator = context['target']['indicator_id']
    criteria = [item for item in material['criteria'] if item['id'] == indicator]
    if criteria != [context['criterion']]:
        raise ValueError('M6_ADMISSION_M2_UNVERIFIED')
    # The full context remains the saved admission basis and reference scope.
    return {**context, 'material': {**material, 'criteria': criteria}}


def evaluate(stage, contexts, mechanism, *, gateway=None):
    verify_mechanism(mechanism, definition_checksum(mechanism))
    value = {'stage': stage, 'contexts': contexts}
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
    limit = mechanism['max_input_bytes']
    prompt = mechanism['prompt']
    if stage == 'joint' and len(encoded.encode('utf-8')) > limit:
        compact = {'ensure_ascii': False, 'allow_nan': False, 'separators': (',', ':')}
        encoded = json.dumps(value, **compact)
        if len(encoded.encode('utf-8')) > limit:
            scoped = {**value, 'contexts': [_joint_transport_context(context) for context in contexts]}
            # Keep the entire context whenever the lossless form fits.
            for minimum_bytes in (256, 224):
                packed = json.dumps(_share_duplicate_text(value, minimum_bytes=minimum_bytes), **compact)
                if len(packed.encode('utf-8')) <= limit:
                    encoded = packed
                    prompt += ('\nВ этом входе объект {"$text": n} обозначает точный текст shared_text[n] '
                               '(индексация с нуля). Используй этот текст на месте ссылки. '
                               'Авторство, порядок и область каждой записи задаёт её исходное место в contexts.')
                    break
            else:
                value = scoped
                encoded = json.dumps(value, **compact)
    if len(encoded.encode('utf-8')) > limit:
        raise ValueError('M6_ADMISSION_CONTEXT_LIMIT')
    resolved = _gateway_for(mechanism['operation'], gateway)
    if not resolved.enabled:
        raise ValueError('M6_ADMISSION_GATEWAY_UNAVAILABLE')
    messages = [
        {'role': 'system', 'content': prompt + '\nJSON Schema:\n' + json.dumps(mechanism['schema'][stage])},
        {'role': 'user', 'content': encoded},
    ]
    input_checksum = definition_checksum(value)
    routing_key = 'm6-admission:' + input_checksum
    from Api import cycle_review_capture

    def request(current, *, attempt, previous=None):
        raw, trace = _call_with_trace(resolved, current, operation=mechanism['operation'], routing_key=routing_key,
                                     capture_refs={"call_attempt": attempt, "retry_of_attempt_id": previous})
        if trace['identity_status'] != 'sent_matches_snapshot':
            cycle_review_capture.record_processing(
                {"status": "rejected", "code": "M6_ADMISSION_AI_IDENTITY_MISMATCH"},
                attempt_id=cycle_review_capture.last_attempt_id(),
            )
            raise ValueError('M6_ADMISSION_AI_IDENTITY_MISMATCH')
        return raw, trace

    raw, trace = request(messages, attempt=1)
    first_attempt = cycle_review_capture.last_attempt_id()
    schema = Individual if stage == 'individual' else Joint
    try:
        try:
            candidate = schema.model_validate_json(raw)
        except ValidationError as exc:
            errors = _schema_errors(exc)
            cycle_review_capture.record_processing({"status": "rejected", "validation_errors": errors},
                                                   attempt_id=first_attempt)
            repair = {'role': 'system', 'content': messages[0]['content'] +
                      '\nПервая попытка не соответствовала схеме ответа. Повтори проверку тех же данных. '
                      'Верни только экземпляр JSON по схеме, без ключей схемы и настроек формата запроса. '
                      'Ошибки формы первой попытки: ' + json.dumps(errors)}
            raw, retry_trace = request([repair, messages[1]], attempt=2, previous=first_attempt)
            candidate = schema.model_validate_json(raw)
            trace = {**retry_trace, 'first_schema_failure': {'errors': errors, 'provider': trace['provider'],
                                                           'response_checksum': trace['response']['checksum']}}
        output = validate_refs(candidate.model_dump(), contexts)
        ids = [x['revision_id'] for x in contexts]
        actual = [output['revision_id']] if stage == 'individual' else output['considered_revision_ids']
        if sorted(actual) != sorted(ids):
            raise ValueError('M6_ADMISSION_COMPOSITION_MISMATCH')
    except (ValueError, KeyError, TypeError) as exc:
        details = {"validation_errors": _schema_errors(exc)} if isinstance(exc, ValidationError) else {}
        if _failure(exc) != 'M6_ADMISSION_AI_IDENTITY_MISMATCH':
            cycle_review_capture.record_processing({"status": "rejected", "code": _failure(exc), **details},
                                                   attempt_id=cycle_review_capture.last_attempt_id())
        raise
    cycle_review_capture.record_processing({"status": "accepted", "decision": output},
                                           attempt_id=cycle_review_capture.last_attempt_id())
    return {**output, 'ai_trace': trace, 'input_checksum': input_checksum}


def _failure(exc):
    # Do not persist provider messages, material or credentials in exception text.
    code = str(exc)
    return code if (code.startswith('M6_') or code in {'CHECKSUM_MISMATCH', 'SOURCE_UNRESOLVED', 'TARGET_SET_MISMATCH'}) and code.replace('_', '').isalnum() else type(exc).__name__


def _stage_failure(exc, stage, contexts):
    result = {'status': 'PROCESSING_FAILED', 'reason_code': _failure(exc),
              'input_checksum': definition_checksum({'stage': stage, 'contexts': contexts})}
    if isinstance(exc, ValidationError):
        result['validation_errors'] = _schema_errors(exc)
    return result


def prepare(connection, *, cycle_id: str, observations: list[dict],
            mechanism_directory=None, source_set=None, provider_contract=None) -> dict:
    """Resolve and freeze every DB-owned IA/material input before provider work."""
    mechanism = load_mechanism(VERSION, mechanism_directory, source_set, provider_contract)
    by_indicator = defaultdict(list)
    seen = set()
    for item in observations:
        identity = (item['indicator_id'], item['assessment_situation_id'])
        if identity in seen:
            raise ValueError('M6_ADMISSION_AMBIGUOUS_REVISION')
        seen.add(identity)
        by_indicator[item['indicator_id']].append(item)
    requirements = connection.execute(
        '''SELECT p.observation_requirements_json FROM m7_cycle_plans p
           JOIN m5_cycles c ON c.id=p.cycle_db_id WHERE c.cycle_id=%s''', (cycle_id,),
    ).fetchone()
    requirement_map = {x['indicator_id']: x for x in (requirements['observation_requirements_json'] if requirements else [])}
    indicators = []
    for indicator, rows in sorted(by_indicator.items()):
        preliminary, contexts = [], []
        for observation in sorted(rows, key=lambda x: x['revision_id']):
            rid = observation['revision_id']
            if observation.get('outcome') not in {'L0', 'L1', 'L2', 'L3'}:
                preliminary.append({'revision_id': rid, 'status': 'PROCESSING_FAILED' if observation.get('status') == 'TECHNICAL_FAILURE' else 'NOT_NUMERIC_IA',
                                    'reason_code': observation.get('status', 'NO_NUMERIC_OUTCOME')})
                continue
            try:
                context = resolve(connection, cycle_id=cycle_id, observations=[observation])[0]
            except (ValueError, KeyError, IndexError) as exc:
                preliminary.append({'revision_id': rid, 'status': 'MATERIAL_INVALID', 'reason_code': _failure(exc)})
                continue
            contexts.append(context)
        indicators.append({
            'indicator_id': indicator, 'observations': rows, 'contexts': contexts,
            'preliminary': preliminary, 'requirement': requirement_map.get(indicator),
        })
    return {
        'schema_version': 1, 'cycle_id': cycle_id, 'observations': observations,
        'mechanism': mechanism, 'indicators': indicators,
        'input_checksum': definition_checksum({
            'cycle_id': cycle_id, 'observations': observations,
            'requirements': requirement_map,
            'context_checksums': [definition_checksum(item) for group in indicators for item in group['contexts']],
            'mechanism_checksum': definition_checksum(mechanism),
        }),
    }


def _evaluate_or_reuse(stage, contexts, mechanism, previous, previous_id, *, gateway):
    if (previous and (previous.get('ai_trace') or {}).get('identity_status') == 'sent_matches_snapshot'
            and previous.get('input_checksum') == definition_checksum({'stage': stage, 'contexts': contexts})):
        return {**previous, 'reused_from_calculation_id': previous_id}
    return evaluate(stage, contexts, mechanism, gateway=gateway)


def decide_prepared(prepared: dict, *, gateway=None, previous_calculation=None) -> tuple[str, list[dict], list[str]]:
    """Evaluate a frozen admission composition without accessing a database."""
    cycle_id = prepared['cycle_id']
    mechanism = prepared['mechanism']
    mechanism_ref = {'ref': VERSION, 'checksum': definition_checksum(mechanism)}
    previous_id = previous_calculation['id'] if previous_calculation else None
    previous_groups = {item['indicator_id']: item for item in previous_calculation['c56']['admissions']
                       if item.get('mechanism_ref') == mechanism_ref} if previous_calculation else {}
    decisions, limitations = [], []
    for group in prepared['indicators']:
        indicator = group['indicator_id']
        rows = group['observations']
        contexts = group['contexts']
        individual = list(group['preliminary'])
        admitted = []
        previous = previous_groups.get(indicator, {})
        previous_individual = {item['revision_id']: item for item in previous.get('individual', [])}
        for context in contexts:
            rid = context['revision_id']
            if 'm5_conditional_opportunity' in context:
                individual.append({'revision_id': rid, 'status': 'NOT_ADMITTED',
                                   'reason_code': OPPORTUNITY_NOT_ARISEN})
                continue
            try:
                result = _evaluate_or_reuse('individual', [context], mechanism, previous_individual.get(rid),
                                            previous_id, gateway=gateway)
            except Exception as exc:
                result = {'revision_id': rid, **_stage_failure(exc, 'individual', [context])}
            individual.append(result)
            if result['status'] == 'ADMITTED':
                admitted.append(context)
        interpreted = sorted(x['revision_id'] for x in admitted)
        unresolved = any(x['status'] in {'PROCESSING_FAILED', 'MATERIAL_INVALID', 'INSUFFICIENT_MATERIAL'} for x in individual)
        if unresolved:
            joint = {'status': 'INPUT_NOT_READY', 'reason_code': 'M6_ADMISSION_INDIVIDUAL_UNRESOLVED'}
        elif admitted:
            # Different normative packages require an explicitly approved mapping; none is installed.
            identities = {(x['criterion']['m2_version'], x['criterion']['package_sha256']) for x in admitted}
            if len(identities) != 1:
                joint = {'status': 'MATERIAL_INVALID', 'reason_code': 'M6_ADMISSION_M2_MAPPING_UNVERIFIED'}
            else:
                try:
                    joint = _evaluate_or_reuse('joint', admitted, mechanism, previous.get('joint'),
                                               previous_id, gateway=gateway)
                except Exception as exc:
                    joint = _stage_failure(exc, 'joint', admitted)
        else:
            joint = {'status': 'NO_INTERPRETABLE_IA'}
        requirement = group['requirement']
        required = requirement.get('distinct_as_required') if requirement else None
        count = len({x['material']['as_id'] for x in admitted})
        sufficient = type(required) is int and required > 0 and count >= required
        numeric = joint['status'] == 'COMPARABLE' and sufficient
        reason = ('ADMITTED' if numeric else 'SUFFICIENCY_NOT_ESTABLISHED'
                  if joint['status'] == 'COMPARABLE' else joint['status'])
        decision = {
            'schema_version': 2, 'cycle_id': cycle_id, 'indicator_id': indicator,
            'considered_revision_ids': sorted(x['revision_id'] for x in rows),
            'interpretable_revision_ids': interpreted,
            'included_revision_ids': interpreted if numeric else [],
            'excluded_revision_ids': sorted(x['revision_id'] for x in rows if not numeric or x['revision_id'] not in interpreted),
            'interpretation_admissible': bool(interpreted), 'numeric_admissible': numeric,
            'reason_code': reason, 'individual': individual, 'joint': joint,
            'processing_status': 'failed' if joint['status'] == 'PROCESSING_FAILED' or
                any(x['status'] == 'PROCESSING_FAILED' for x in individual) else 'completed',
            'sufficiency': {'requirement': requirement, 'distinct_as_count': count, 'met': sufficient},
            'source': mechanism['manifest']['source'],
            'mechanism_ref': mechanism_ref,
            'mechanism': {**mechanism_ref, 'snapshot': mechanism},
            'contexts': contexts,
        }
        decisions.append(decision)
        for item in individual:
            limitations.extend(f'{indicator}: {text}' for text in item.get('limitations', []))
        limitations.extend(f'{indicator}: {text}' for text in joint.get('limitations', []))
        if not numeric:
            limitations.append(f'{indicator}: {reason}; ' + joint.get('rationale', joint.get('reason_code', reason)))
    return VERSION, decisions, limitations


def decide(connection, *, cycle_id: str, observations: list[dict], gateway=None,
           mechanism_directory=None, source_set=None, provider_contract=None) -> tuple[str, list[dict], list[str]]:
    return decide_prepared(prepare(
        connection, cycle_id=cycle_id, observations=observations,
        mechanism_directory=mechanism_directory, source_set=source_set,
        provider_contract=provider_contract,
    ), gateway=gateway)
