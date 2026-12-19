"""Формальные ограничения доставки из закреплённого источника сценария."""

CODE = 'AS_MATERIAL_RECIPIENT_FORBIDDEN'
COMMAND_CODE = 'ASSESSMENT_AUDIENCE_INVALID'
ONE_REPLY = 'one_reply_v1'


def one_reply(snapshot):
    return snapshot.get('execution', {}).get('contract') == ONE_REPLY


def fixed_recipient(body):
    author = body.get('reply', {}).get('author')
    if body.get('contract') != ONE_REPLY or not isinstance(author, str) or not author.strip() or author == 'participant':
        raise ValueError(COMMAND_CODE)
    return [author]


class AddressingError(ValueError):
    def __init__(self, event_id, material_id, recipient, expected, *, field):
        super().__init__(CODE)
        self.details = {'event_id': event_id, 'material_id': material_id, 'recipient': recipient,
                        'allowed_recipients': sorted(expected), 'field': field}


def participant_actors(source, body):
    structure = source.get('as_structure')
    if structure is not None:
        return [{'id': key, 'name': role['name'], 'active': True} for key, role in structure['roles'].items()]
    return [{key: actor[key] for key in ('id', 'name', 'active')} for actor in body.get('actors', [])]


def _participant_addressing(source, body):
    structure = source.get('as_structure')
    if structure is not None:
        return [*structure['roles'], 'participant'], structure['default']
    # В прежнем допуске письменные адресаты сохранялись в теле отдельно от их права отвечать.
    actors = [actor['id'] for actor in body['actors']]
    return [*actors, 'participant'], body['default_recipients']


def _within(recipients, allowed):
    return isinstance(recipients, list) and all(isinstance(item, str) and item in allowed for item in recipients)


def recipient_options(source, body):
    allowed, default = _participant_addressing(source, body) if body else ([], [])
    if not _within(default, allowed) or len(default) != len(set(default)):
        default = []
    return {kind: {'allowed': list(allowed), 'default': list(default)} for kind in ('turn', 'submit')}


def command_recipients(source, body, request):
    if one_reply(source):
        if request['kind'] != 'submit':
            raise ValueError('ASSESSMENT_TURN_UNAVAILABLE')
        fixed = fixed_recipient(body)
        if request.get('recipients', fixed) != fixed:
            raise ValueError(COMMAND_CODE)
        return fixed
    allowed, default = _participant_addressing(source, body)
    recipients = request.get('recipients', default)
    if not _within(recipients, allowed) or len(recipients) != len(set(recipients)):
        raise ValueError(COMMAND_CODE)
    return recipients


def accepted_recipients(source, body, request, recipients):
    if one_reply(source):
        try:
            return command_recipients(source, body, request) == recipients
        except ValueError:
            return False
    allowed, default = _participant_addressing(source, body)
    if not _within(recipients, allowed):
        return False
    if 'recipients' in request:
        return recipients == request['recipients']
    # Older accepted commands used the default in the immutable admitted body.
    return recipients in (default, body.get('default_recipients'))


def event_actors(source, rule, recipients):
    roles = source['as_structure']['roles']
    fixed_delivery = rule['mode'] == 'delivery' and not rule.get('addressed')
    return [actor for actor in rule['actors'] if actor == 'participant' or
            (actor in roles and (actor in recipients or (fixed_delivery and actor == 'FACILITATOR')))]


def legacy_responders(body, recipients):
    return [actor['id'] for actor in body['actors'] if actor['active'] and actor['id'] in recipients]


def compile_policy(scenario):
    roles = scenario['roles']
    opening = set(scenario['start_ids'])
    holders = {
        item: sorted(key.casefold() for key, role in roles.items() if item in role['known_material_ids'])
        for item in scenario['material_ids']
    }
    events = {rule['id']: {key: rule[key] for key in ('audience', 'delivery_id') if key in rule}
              | {'kind': rule['kind']}
              for rule in scenario['events']}
    event_materials = {event['delivery_id'] for event in events.values() if event.get('delivery_id')}
    private = set(scenario.get('private_material_ids', ()))
    protected = {item: sorted(set(known) | ({'participant'} if item in opening or item not in private else set()))
                 for item, known in holders.items()
                 if item in private | event_materials or 0 < len(known) < len(roles)}
    return {'source': scenario['ref'], 'protected_material_recipients': protected,
            'protected_material_sources': {item: holders[item] for item in protected},
            'events': events}


def policy(source):
    return source.get('spec', {}).get('body', {}).get('material_addressing')


def check(source, event, materials, recipients, *, actual=None, opening_field='opening.recipients'):
    rules = policy(source)
    if rules is None:
        return
    event_id = event['id'] if event else 'opening'
    event_rule = rules['events'].get(event_id, {})
    for item in materials:
        allowed = rules['protected_material_recipients'].get(item)
        if event and event['kind'] == 'reveal' and allowed is not None and not event_rule.get('delivery_id') == item:
            expected = rules['protected_material_sources'][item]
            actors = event['actor'] if isinstance(event['actor'], list) else [event['actor']]
            for actor in actors:
                if actor.casefold() not in expected:
                    raise AddressingError(event_id, item, actor, expected, field='events.actor')
        if event and allowed is not None:
            allowed = set(allowed) | {'participant'}
        if event_rule.get('delivery_id') == item and event_rule.get('audience') == 'addressed':
            allowed = None
        if event_rule.get('audience') == 'assessee':
            allowed = {'participant'}
        if event and event_rule.get('kind') == 'transfer_reply' and event['kind'] == 'transfer':
            # Расширение возможно только фактической авторской передачей, проверяемой в director.
            allowed = None
        if event and actual is not None and (event['audience'] == 'actual' or event_rule.get('audience') == 'addressed'):
            addressed = {'participant', *(recipient.casefold() for recipient in actual)}
            allowed = addressed if allowed is None else addressed.intersection(allowed)
        if allowed is not None:
            for recipient in recipients:
                if recipient.casefold() not in allowed:
                    raise AddressingError(event_id, item, recipient, allowed,
                                          field='events.recipients' if event else opening_field)


def validate_candidate(source, body):
    check(source, None, body['opening']['items'], body['opening']['recipients'])
    for actor in body['actors']:
        check(source, None, actor['initial_items'], [actor['id']], opening_field='actors.initial_items')
    for event in body['events']:
        check(source, event, event['items'], event['recipients'])
