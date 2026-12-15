"""Compiled structure for new Assessment snapshots and the content-only generation contract."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re

from Api.assessment.validation import decode_json, nonempty, require, validate_generated
from Api.m5_case_runtime import checksum

_PACKAGE = (Path(__file__).resolve().parents[2] /
            'assessment_definitions/cases/competencies_4k/specialist-assessment-compiled/1.2.0')
_PACKAGE_IDENTITY = ('specialist-assessment-compiled-projection', '1.2.0')
_MANIFEST_CHECKSUM = '0c86460d4263b48bd717feec2fb6d9598f5a7e72147270443d445f848ef0c255'
_PROJECTION_CHECKSUM = 'fe0434fdb5625eabc5f470cd369eab98ad513c3dcf8fdff3c349f8ff4e3a70fe'
_FACILITATOR = 'FACILITATOR'
_TEMPLATE_SLOT = re.compile(r'\[[^\[\]\n]+\]')


class UnfilledMaterial(ValueError):
    def __init__(self, material_id, slots):
        super().__init__('AS_COMPILED_MATERIAL_PLACEHOLDER')
        self.details = {'material_id':material_id,'unfilled_slots':slots}


def _specialist(passport):
    try:
        data = (_PACKAGE / 'projection.json').read_bytes()
        manifest_bytes = (_PACKAGE / 'manifest.json').read_bytes()
    except FileNotFoundError as exc:
        raise ValueError('AS_COMPILED_PROJECTION_MISSING') from exc
    require(sha256(manifest_bytes).hexdigest() == _MANIFEST_CHECKSUM,
            'AS_COMPILED_PROJECTION_CHECKSUM_MISMATCH')
    manifest = json.loads(manifest_bytes)
    digest = sha256(data).hexdigest()
    require(digest == _PROJECTION_CHECKSUM
            and manifest['artifacts'] == [{'name': 'projection.json', 'sha256': digest}],
            'AS_COMPILED_PROJECTION_CHECKSUM_MISMATCH')
    package = json.loads(data)
    require((manifest['id'], manifest['version']) == _PACKAGE_IDENTITY
            and (package['id'], package['version']) == _PACKAGE_IDENTITY,
            'AS_COMPILED_PROJECTION_VERSION_MISMATCH')
    projection = package['passports'].get(checksum(passport))
    require(projection is not None, 'AS_COMPILED_PASSPORT_UNRESOLVED')
    return {**projection, 'source': {**projection['source'], 'checksum': digest}}


def _student(passport, scenario):
    roles = {
        key: {'name': role['public_label'], 'quote': role['source'], 'known': role['known_material_ids']}
        for key, role in scenario['roles'].items()
    }
    raw_roles = passport['11 Участники и позиции']
    if any(_FACILITATOR in event['speaker_ids'] for event in scenario['events']):
        roles[_FACILITATOR] = {'name': 'Ведущий', 'quote': raw_roles, 'known': [] if roles else scenario['start_ids']}
    events = {}
    for event in scenario['events']:
        events[event['id']] = {
            'mode': event['kind'], 'actors': event['speaker_ids'],
            'materials': [event['delivery_id']] if event['delivery_id'] else [],
            'addressed': event['audience'] == 'addressed',
            'condition': event.get('delivery_condition'),
            'requires_material': event.get('requires_material_id'),
            'after_any': event.get('requires_prior_response', []),
        }
    opening = scenario.get('opening')
    return {'roles': roles, 'events': events, 'default': list(scenario['roles']) or list(roles),
            'openings': [{'actor': opening['speaker_id'], 'material': opening['material_id']}] if opening else [],
            'source': scenario['ref']}


def freeze(source, scenario):
    passport = source['passport']
    structure = _student(passport, scenario) if scenario else _specialist(passport)
    return {**structure, 'passport_checksum': checksum(passport)}


def enabled(source):
    return 'as_structure' in source


def decode_content(text):
    try:
        return decode_json(text), False
    except json.JSONDecodeError as error:
        # Keep the entire object and reject trailing values, text and malformed fields.
        if error.msg != 'Extra data' or text[error.pos:].strip() != '}':
            raise
        return decode_json(text[:error.pos]), True


def addressable_content(source):
    return source.get('prompts', {}).get('ref', {}).get('version') in {'2.4.0','2.5.0','2.6.0','2.7.0','2.7.1'}


def _material_ids(source):
    return [row['id'] for row in source['spec']['demand']['items']]


def content_schema(source, retained=None):
    text = {'type':'string','minLength':1}
    missing = [key for key in _material_ids(source) if not retained or key not in retained['materials']]
    fields = {'materials': {'type':'object','properties':dict.fromkeys(missing,text),
                            'required':missing,'additionalProperties':False}}
    fields.update({key: text for key in ('scene', 'assignment') if not retained or key not in retained})
    return {'type':'object','properties':fields,'required':list(fields),'additionalProperties':False}


class MissingContent(ValueError):
    def __init__(self, retained, missing):
        super().__init__('AS_COMPILED_CONTENT_MISSING')
        self.retained = retained
        self.details = {'missing_material_ids': missing}


def complete_content(source, value, retained):
    schema = content_schema(source,retained)
    require(isinstance(value,dict) and set(value)==set(schema['required'])
            and isinstance(value['materials'],dict), 'AS_COMPILED_CONTENT_FIELDS_INVALID')
    expected = schema['properties']['materials']['required']
    require(set(value['materials'])<=set(expected), 'AS_MATERIAL_ID_OR_TEXT_INVALID')
    if retained:
        merged={**retained, **value, 'materials': {**retained['materials'], **value['materials']}}
    else:
        merged=value
    require(all(nonempty(merged[key]) for key in ('scene', 'assignment')), 'AS_SCENE_ASSIGNMENT_REQUIRED')
    valid = {key: value for key,value in merged['materials'].items() if nonempty(value)}
    missing = [key for key in _material_ids(source) if key not in valid]
    if missing:
        raise MissingContent({**merged,'materials':valid},missing)
    return merged


class PrematureDisclosure(ValueError):
    def __init__(self, value, exposed):
        super().__init__('AS_COMPILED_PREMATURE_DISCLOSURE')
        self.details = {'protected_copy': exposed}
        self.retained = {**value, 'materials': dict(value['materials'])}
        for issue in exposed:
            if issue['container'] == 'materials':
                self.retained['materials'].pop(issue['field'], None)
            else:
                self.retained.pop(issue['field'], None)


def guard_initial_text(source, value):
    opening = source['spec']['body']['opening']['order']
    materials = value['materials']
    hidden = {mid: text.strip() for mid, text in materials.items() if mid not in opening
              and len(text.split()) >= 8}
    visible = [('body', field, value[field]) for field in ('scene','assignment')]
    visible.extend(('materials', mid, materials[mid]) for mid in opening)
    exposed = [{'container': container, 'field': field, 'protected_material_id': mid}
               for container, field, text in visible for mid, protected in hidden.items()
               if protected in text]
    if exposed:
        raise PrematureDisclosure(value, exposed)


def assemble(source, value):
    require(isinstance(value, dict) and set(value) == {'scene', 'assignment', 'materials'},
            'AS_COMPILED_CONTENT_FIELDS_INVALID')
    structure = source['as_structure']
    spec = source['spec']['body']
    require(checksum(source['passport']) == structure['passport_checksum'], 'AS_COMPILED_PASSPORT_CHANGED')
    roles = structure['roles']
    opening = spec['opening']['order']
    require(isinstance(value['materials'], dict) and set(value['materials']) ==
            {row['id'] for row in source['spec']['demand']['items']} and
            all(nonempty(text) for text in value['materials'].values()), 'AS_MATERIAL_ID_OR_TEXT_INVALID')
    require(set(structure['events']) == {rule['ID'] for rule in spec['events']}, 'AS_EVENTS_INCOMPLETE')
    actors = [{'id': key, 'name': role['name'], 'role': role['name'], 'source_quote': role['quote'],
               'initial_items': role['known'], 'active': True} for key, role in roles.items()]
    events = []
    for key, rule in structure['events'].items():
        require(set(rule['actors']) <= {'system', 'participant', *roles}, 'AS_COMPILED_ROLE_UNRESOLVED')
        targets = ['participant', *roles] if rule.get('addressed') else ['participant']
        events.append({'id': key, 'kind': 'transfer' if rule['mode'] == 'transfer' else 'reveal',
                       'actor': rule['actors'], 'audience': 'actual' if rule.get('addressed') else 'fixed',
                       'recipients': targets, 'items': rule['materials'], 'repeatable': rule['mode'] != 'delivery'})
    alternative = spec['completion'].get('Иное условие окончания основного сценария')
    material = value['materials']
    if source['prompts']['ref']['version'] in {'2.3.0','2.4.0','2.5.0','2.6.0','2.7.0','2.7.1'}:
        for mid, text in material.items():
            raw = spec.get('material_requirements', {}).get(mid, {})
            slots = sorted({slot for slot in _TEMPLATE_SLOT.findall(json.dumps(raw, ensure_ascii=False))
                            if slot in text})
            if slots:
                raise UnfilledMaterial(mid, slots)
    if source['prompts']['ref']['version'] == '2.7.1':
        guard_initial_text(source, value)
    turns = [{'author': slot['actor'], 'recipients': ['participant'],
              'text': material[slot['material']], 'refs': [slot['material']]}
             for slot in structure['openings']]
    result = {'body': {'scene': value['scene'], 'assignment': value['assignment'], 'actors': actors,
                       'opening': {'items': opening, 'recipients': ['participant']},
                       'default_recipients': structure['default'], 'events': events,
                       'completion': {'intent_clarification': source['prompts']['texts']['requests.json']['clarify'],
                                      'alternative': {'condition': alternative, 'required_respondents': list(roles)}
                                      if alternative else None},
                       'initial_turns': turns}, 'items': material}
    return validate_generated(source, result)


def generation_spec(source):
    body = deepcopy(source['spec']['body'])
    body.pop('material_addressing', None)
    return {'demand': source['spec']['demand'], 'body': body}
