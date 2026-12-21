"""Закреплённые М2 и факты одной AS. Ни current fallback, ни анкеты участника."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from Api.assessment.validation import require
from Api.assessment.m6_result import ACTION_PROOF_VERSION, IDENTICAL_KEYS_VERSION, FRAGMENT_REFERENCE_VERSION, FRAGMENT_DECISION_VERSION, FRAGMENT_RANGE_VERSION, WIRE_RECOVERY_VERSION, DECISION_VERSIONS, EPISODE_ANCHOR_VERSION, EPISODE_DECISION_VERSION, MANIFESTATION_VERSION, PROJECTED_WIRE_VERSION
from Api.assessment_configuration import definition_checksum
from Api.m5_case_runtime import checksum
from Api.assessment import addressing, m6_fragments, m6_observation, m6_policy, submission
from Api.assessment.m6_result import ONE_REPLY_OPPORTUNITY_VERSION, ONE_REPLY_VERSION, ONE_REPLY_VERSIONS

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT/'assessment_definitions/prompts/assessment_m6/v1'
ADDRESSABLE_VERSION = '2.0.0'
LEGACY_VERSION = '1.0.0'
FACTUAL_INITIAL_VERSION = '3.0.0'
FACTUAL_PREVIOUS_VERSION = '3.1.0'
FACTUAL_PROOF_VERSION = '3.2.0'
FACTUAL_RUBRIC_VERSION = '3.3.0'
FACTUAL_VERSION = WIRE_RECOVERY_VERSION
FACTUAL_VERSIONS = {FACTUAL_INITIAL_VERSION, FACTUAL_PREVIOUS_VERSION, FACTUAL_PROOF_VERSION,
                    FACTUAL_RUBRIC_VERSION, ACTION_PROOF_VERSION, MANIFESTATION_VERSION, EPISODE_DECISION_VERSION, EPISODE_ANCHOR_VERSION, PROJECTED_WIRE_VERSION, IDENTICAL_KEYS_VERSION, FRAGMENT_REFERENCE_VERSION, *DECISION_VERSIONS}
SOURCE_REGISTRY = ROOT/'docs/methodology/source-sets/2026-10-01/manifest.json'


def prompt_package(version=LEGACY_VERSION):
    directories = {LEGACY_VERSION: 'v1', ADDRESSABLE_VERSION: 'v2',
                   FACTUAL_INITIAL_VERSION: 'v3', FACTUAL_PREVIOUS_VERSION: 'v4',
                   FACTUAL_PROOF_VERSION: 'v5', FACTUAL_RUBRIC_VERSION: 'v6',
                   ACTION_PROOF_VERSION: 'v7', MANIFESTATION_VERSION: 'v8', EPISODE_DECISION_VERSION: 'v9', EPISODE_ANCHOR_VERSION: 'v10', PROJECTED_WIRE_VERSION: 'v11', IDENTICAL_KEYS_VERSION: 'v12', FRAGMENT_REFERENCE_VERSION: 'v13', FRAGMENT_DECISION_VERSION: 'v14', FRAGMENT_RANGE_VERSION: 'v15', WIRE_RECOVERY_VERSION: 'v16'}
    directories.update({ONE_REPLY_VERSION: 'v17', ONE_REPLY_OPPORTUNITY_VERSION: 'v18'})
    require(version in directories, 'M6_PROMPT_PACKAGE_INVALID')
    directory = PACKAGE.with_name(directories[version])
    raw = (directory/'manifest.json').read_bytes()
    manifest = json.loads(raw)
    require((manifest['id'],manifest['version']) == ('assessment-m6',version), 'M6_PROMPT_PACKAGE_INVALID')
    files = {}
    for artifact in manifest['artifacts']:
        data = (directory/artifact['name']).read_bytes()
        require(hashlib.sha256(data).hexdigest() == artifact['sha256'], 'M6_PROMPT_CHECKSUM_MISMATCH')
        files[artifact['name']] = data.decode('utf-8')
    expected = {'prompt.md', 'request.txt', 'source-m6-v1.9.txt'}
    if version != LEGACY_VERSION:
        expected.update({'response.schema.json', 'repair.txt'})
    if version in FACTUAL_VERSIONS:
        expected.add('reassess.txt')
    require(set(files) == expected, 'M6_PROMPT_PACKAGE_INCOMPLETE')
    return {'ref':{'id':manifest['id'],'version':manifest['version'],'checksum':hashlib.sha256(raw).hexdigest()},
            'manifest':manifest,'files':files}


def resolve_criteria(c,row):
    """Разрешить реальную опубликованную версию именно выбранной программы."""
    found = c.execute('''SELECT p.definition_checksum,p.source_refs_json,
        conf.methodology_version_id,conf.status AS configuration_status,
        m.definition_json,m.checksum,m.status,pub.id AS publication_id,
        pub.source_artifact_checksum,pub.source_manifest_json,pub.decision_basis
        FROM assessment_program_definitions p
        JOIN assessment_configurations conf ON conf.id=p.assessment_configuration_id
        JOIN assessment_methodology_versions m ON m.id=conf.methodology_version_id
        JOIN assessment_methodology_publications pub ON pub.methodology_version_id=m.id
        WHERE p.id=%s AND pub.source_artifact_checksum=%s''',
        (row['program_definition_id'],row['plan_json']['catalog']['m2_checksum'])).fetchall()
    require(len(found) == 1, 'M6_CRITERIA_PUBLICATION_UNRESOLVED')
    source = dict(found[0])
    require(source['definition_checksum'] == row['program_checksum'] and
            source['source_refs_json'].get('methodology_version_id') == source['methodology_version_id'], 'M6_PROGRAM_METHODOLOGY_MISMATCH')
    require(source['status'] in {'published','retired'} and source['configuration_status'] in {'published','retired'}
            and bool(source['decision_basis'].strip()), 'M6_CRITERIA_NOT_PUBLISHED')
    require(definition_checksum(source['definition_json']) == source['checksum'], 'M6_CRITERIA_CHECKSUM_MISMATCH')
    manifest = source['source_manifest_json']
    require(manifest['artifact']['sha256'] == source['source_artifact_checksum'], 'M6_MATRIX_ARTIFACT_MISMATCH')
    registry = json.loads(SOURCE_REGISTRY.read_bytes())['entries']
    matrices = {}
    for entry in manifest['sources']:
        # Собственный подтверждённый конструкт может иметь явные id/version в своём manifest.
        ref = entry if all(entry.get(k) for k in ('id','version','sha256')) else next(
            (item for item in registry if item['sha256'] == entry['sha256'] and item['id'].endswith('.matrix')), None)
        if ref is not None and ref['id'].endswith('.matrix'):
            matrices[ref['id'].split('.')[1]] = deepcopy(ref)
    criteria = {}
    for competency in source['definition_json']['competencies']:
        matrix = matrices.get(competency['id'])
        require(matrix is not None, 'M6_MATRIX_VERSION_UNRESOLVED')
        for skill in competency['skills']:
            for component in skill['components']:
                for indicator in component['indicators']:
                    require(indicator['id'] not in criteria, 'M6_DUPLICATE_CRITERION')
                    require(bool(indicator['name'].strip()) and bool(indicator['evidence_pattern'].strip()) and
                            set(indicator['levels']) == {'L0','L1','L2','L3'} and
                            all(isinstance(t,str) and t.strip() for t in indicator['levels'].values()), 'M6_CRITERION_INCOMPLETE')
                    criteria[indicator['id']] = {k:deepcopy(indicator[k]) for k in ('id','name','evidence_pattern','levels')}
                    criteria[indicator['id']].update(skill_id=skill['id'],component_id=component['id'],
                        m2_version='v'+matrix['version'],ref={'methodology_version_id':source['methodology_version_id'],
                            'definition_checksum':source['checksum'],'publication_id':source['publication_id'],
                            'artifact_checksum':source['source_artifact_checksum'],'matrix':matrix})
    return criteria


def target_contract(target,criterion):
    require(all(target.get(k) == criterion.get(k) for k in ('m2_version','skill_id','component_id')),
            'M6_TARGET_CRITERION_MISMATCH')
    raw = target['target_json']
    if 'Место' in raw:
        place,condition,action = (raw[k] for k in ('Место','Условие','Самостоятельное действие'))
    else:
        place,condition,action = (raw[k] for k in ('scenario_locations','observation_condition','observable_action'))
    require(bool(place) and isinstance(condition,str) and condition.strip() and isinstance(action,str) and action.strip(), 'M6_TARGET_INCOMPLETE')
    if raw.get('normative_source'):
        declared = raw['normative_source'];actual = criterion['ref']['matrix']
        require(all(declared[k] == actual[k] for k in ('id','version','sha256')), 'M6_TARGET_MATRIX_SOURCE_MISMATCH')
    return {'indicator_id':target['indicator_id'],'m2_version':target['m2_version'],
            'Место':deepcopy(place),'Условие':condition,'Самостоятельное действие':action}


def recording(final,problems):
    generated = final['generated']
    body = generated['body']
    history = deepcopy(final['history'])
    require(len({h['id'] for h in history}) == len(history) and
            len({h['sequence_no'] for h in history}) == len(history), 'M6_RECORDING_DUPLICATE_ID')
    require([h['sequence_no'] for h in history] == list(range(1,len(history)+1)), 'M6_RECORDING_INCOMPLETE')
    require(all(h['situation_id'] == final['situation_id'] for h in history), 'M6_RECORDING_CROSS_AS')
    require(any(h['kind'] == 'opened' for h in history) and history[-1]['kind'] == 'closed', 'M6_RECORDING_NOT_CLOSED')
    if addressing.one_reply(final['source']):
        return _written_recording(final, history)
    return {'scene':body['scene'],'assignment':body['assignment'],
        'actors':[{k:a[k] for k in ('id','name','role','active')} for a in body['actors']],
        'prepared_materials':deepcopy(generated['items']), 'history':history,
        'participant_state':deepcopy(final['runtime']), 'draft':deepcopy(final['draft']),
        'presented_at':final['presented_at'],'closed_at':final['closed_at'],
        'close_reason':final['close_reason'],'problems':deepcopy(problems)}


def _written_recording(final, history):
    """Проверить прохождение по проекции уже проверенной полной истории AS."""
    passage = [event for event in history if event['kind'] != 'problem']
    body = final['generated']['body']
    recipient = addressing.fixed_recipient(body)
    reply = body['reply']
    materials = body['materials']
    order = [item['id'] for item in materials]
    items = final['generated']['items']
    require(order and len(set(order)) == len(order) and set(order) == items.keys()
            and reply['material_id'] == order[-1], 'M6_OPENING_DELIVERY_UNCONFIRMED')
    end = passage[-1]['payload']
    submitted = final['close_reason'] in {submission.TEXT, submission.EMPTY}
    has_text = end.get('has_text')
    require(end.get('event_id') == body['end_event'] and end.get('reason') == final['close_reason']
            and end.get('submission') is submitted and isinstance(has_text, bool)
            and (not has_text or final['close_reason'] == submission.TEXT), 'M6_SUBMISSION_MISMATCH')
    kinds = ['opened', *(['material'] * len(order)), *(['turn'] if has_text else []), 'closed']
    require([event['kind'] for event in passage] == kinds, 'M6_RECORDING_INCOMPLETE')
    if has_text:
        turn = passage[-2]
        require(turn['author'] == 'participant' and turn['recipients'] == recipient
                and turn['payload'].get('submission') is True and isinstance(turn['text'], str)
                and turn['text'].strip(), 'M6_SUBMISSION_MISMATCH')
    visible = []
    cards = iter(materials)
    for event in passage:
        kind = event['kind']
        projected = {key: event[key] for key in ('id', 'sequence_no', 'kind', 'author', 'recipients')}
        projected['text'] = event['text'] if kind == 'turn' else None
        if kind == 'material':
            card = next(cards)
            payload = event['payload']
            require(event['recipients'] == ['participant'] and payload.get('complete') is True
                    and payload.get('material_id') == card['id'] and payload.get('text') == items[card['id']]
                    and isinstance(payload['text'], str) and payload['text'].strip(),
                    'M6_OPENING_DELIVERY_UNCONFIRMED')
            projected['payload'] = {'material_id': card['id'], 'title': card['title'],
                                    'text': payload['text'], 'complete': True}
        visible.append(projected)
    return {'contract': addressing.ONE_REPLY, 'history': visible,
            'reply': {key: reply[key] for key in ('author', 'label', 'material_id')},
            'opening_delivery': {'unconfirmed_material_ids': [], 'confirmed_count': len(order)},
            'close_reason': final['close_reason'], 'submission': submitted, 'has_text': has_text}


def factual_recording(final, *, before_submission=False):
    """Project the same perspective as the participant runtime from the frozen history."""
    original = recording(final, [])
    if original.get('contract') == addressing.ONE_REPLY:
        return original
    history = []
    opened = next(h for h in original['history'] if h['kind'] == 'opened')
    boundary = next((h['sequence_no'] for h in original['history'] if h['kind'] == 'turn'
                     and h['author'] == 'participant' and h['payload'].get('submission')), float('inf'))
    for event in original['history']:
        kind = event['kind']
        visible = 'participant' in event['recipients']
        own = event['author'] == 'participant'
        if event['sequence_no'] < opened['sequence_no'] or not (
            kind in {'opened', 'closed'} or (kind == 'material' and visible)
            or (kind == 'turn' and (visible or own))
        ):
            continue
        if before_submission and event['sequence_no'] > boundary and kind != 'closed':
            continue
        item = {key: event[key] for key in ('id', 'sequence_no', 'kind', 'author', 'recipients', 'text')}
        if kind == 'material':
            payload = event['payload']
            item['payload'] = {key: payload[key] for key in ('material_id', 'text')}
            item['payload']['complete'] = payload.get('complete', True)
        history.append(item)
    expected_opening = set(final['source']['spec']['body']['opening']['order'])
    first_turn = next((h['sequence_no'] for h in history if h['kind'] == 'turn' and h['author'] == 'participant'), float('inf'))
    confirmed_opening = {h['payload']['material_id'] for h in history if
                         h['kind'] == 'material' and h['payload']['complete'] and h['sequence_no'] < first_turn}
    body = final['generated']['body']
    return {'scene': original['scene'], 'assignment': original['assignment'], 'history': history,
            'visible_dialogue': {
                'active_addressee_ids': [actor['id'] for actor in body['actors'] if actor['active']],
                'default_recipient_ids': body['default_recipients'],
            },
            'opening_delivery': {'unconfirmed_material_ids': sorted(expected_opening - confirmed_opening)}}


def build(row,final,source_checksum,target,criterion,problems,package):
    require(checksum(final) == source_checksum and final['assessment_id'] == str(row['assessment_id'])
            and final['plan_checksum'] == row['plan_checksum'], 'M6_CLOSED_SOURCE_MISMATCH')
    version = package['ref']['version']
    factual = version in FACTUAL_VERSIONS
    written = addressing.one_reply(row['plan_json'])
    require(written == (version in ONE_REPLY_VERSIONS) == addressing.one_reply(final['source']),
            'M6_EXECUTION_MISMATCH')
    observation_enabled = version == WIRE_RECOVERY_VERSION or written
    episode = (factual_recording(final, before_submission=observation_enabled)
               if factual else recording(final, problems))
    target_data = target_contract(target, criterion)
    if written:
        plan = row['plan_json']
        entry = plan['route'][final['position']]
        source = final['source']
        expected = entry['source']['passport']['Сценарий']['Старт']['Последовательность предъявления']
        require(source['execution'] == plan['execution'] and plan['m6_mechanism'] == package['ref']
                and source['case'] == entry['case'] and source['targets'] == entry['targets']
                and target in entry['targets'] and target['indicator_id'] == criterion['id']
                and all(episode['reply'][key] == entry['reply'][key] for key in ('author', 'material_id'))
                and [item['id'] for item in final['generated']['body']['materials']] == expected,
                'M6_FROZEN_ROUTE_MISMATCH')
    observation = (m6_observation.project(final, episode, target_data, problems)
                   if observation_enabled else None)
    return {'schema_version':3 if written else 2 if factual else 1,'assessment_id':str(row['assessment_id']),
        **({'plan_checksum': row['plan_checksum']} if written else {}),
        **({'collection_checksum': row['collection_checksum']}
           if written and not m6_policy.starts_after_as(row['plan_json']) else {}),
        'as':{'id':final['situation_id'],'case':deepcopy(final['source']['case']),
            'snapshot_checksum':source_checksum, 'recording':episode},
        **({'observation': observation} if observation is not None else {}),
        'context':{'role':{k:row['plan_json']['role'][k] for k in ('code','name')}},
        'target':target_data,'criterion':deepcopy(criterion),
        'mechanism':deepcopy(package), 'provider':deepcopy(final['source']['provider']),
        'request_parameters':deepcopy(final['source']['request_parameters'])}


def is_addressable(source):
    return source['mechanism']['ref']['version'] in {ADDRESSABLE_VERSION, *FACTUAL_VERSIONS}


def uses_factual_episode(source):
    return source['mechanism']['ref']['version'] in FACTUAL_VERSIONS


def messages(source, *, repair=None, previous=None):
    payload = {k:source[k] for k in ('schema_version','assessment_id','as','context','target','criterion')}
    if uses_factual_episode(source):
        if 'observation' in source:
            payload['observation'] = source['observation']
        else:
            payload['target'] = {key: source['target'][key] for key in ('indicator_id', 'm2_version')}
        payload['as'] = deepcopy(payload['as'])
        opening = payload['as']['recording']['opening_delivery']
        opening['unconfirmed_count'] = len(opening.pop('unconfirmed_material_ids'))
    files = source['mechanism']['files']
    request = files['request.txt']
    if 'observation' in source and source['mechanism']['ref']['version'] not in ONE_REPLY_VERSIONS:
        request += ('\nПроверь место, условие и самостоятельное действие из target по фактической истории. '
                    'Граница наблюдения указана в observation.boundary_history_id. '
                    'Для условной цели absent означает отсутствие необходимой опоры: укажи no_opportunity '
                    'и ссылку на границу. Evidence_available обозначает возможные фактические опоры, '
                    'сами по себе они не определяют возможность и уровень. Для числового решения '
                    'сошлись на подходящей опоре из candidate_history_ids и объясни роль её содержания. '
                    'При unresolved обоснуй недостаток доказательств, при interrupted учитывай '
                    'неполноту записи и техническую причину независимо от поведения участника.')
    if is_addressable(source):
        history = payload['as']['recording']['history']
        payload['allowed_refs'] = {
            'history_ids': [h['id'] for h in history],
            'participant_turn_ids': [h['id'] for h in history if h['kind']=='turn' and h['author']=='participant'],
        }
        if source['mechanism']['ref']['version'] in {FRAGMENT_REFERENCE_VERSION, *DECISION_VERSIONS}:
            payload['participant_fragments'] = m6_fragments.catalog(source)[1]
        request += '\n' + files['response.schema.json']
    messages = [{'role':'system','content':files['prompt.md']},
                {'role':'user','content':request+'\n'+json.dumps(payload,ensure_ascii=False)}]
    if repair:
        feedback = {'feedback': repair}
        template = 'repair.txt'
        if uses_factual_episode(source):
            if repair['class'] == 'reassessment':
                template = 'reassess.txt'
            else:
                feedback['previous_decision'] = repair.get('previous_decision')
        else:
            feedback['previous_output'] = (previous or '')[:96000]
        # Новые квитанции должны воспроизводить тот же запрос после записи в JSONB.
        sort_keys = 'opportunity' in (feedback.get('previous_decision') or {})
        messages.append({'role':'user','content':files[template]+'\n'+json.dumps(
            feedback, ensure_ascii=False, sort_keys=sort_keys)})
    return messages
