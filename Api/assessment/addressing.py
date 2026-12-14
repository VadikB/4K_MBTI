"""Формальные ограничения доставки из закреплённого источника сценария."""

CODE = 'AS_MATERIAL_RECIPIENT_FORBIDDEN'


class AddressingError(ValueError):
    def __init__(self, event_id, material_id, recipient, expected, *, field):
        super().__init__(CODE)
        self.details = {'event_id': event_id, 'material_id': material_id, 'recipient': recipient,
                        'allowed_recipients': sorted(expected), 'field': field}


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
