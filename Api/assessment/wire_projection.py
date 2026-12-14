"""Project untrusted JSON only when extra fields are proven echoes of schema fields."""

from copy import deepcopy

from pydantic import ValidationError


def _at(value, path):
    for part in path:
        value = value[part]
    return value


def _named_children(value, name):
    if isinstance(value, dict):
        for key, child in value.items():
            if key == name:
                yield child
            if isinstance(child, dict):
                yield from _named_children(child, name)


def remove_redundant_fields(value, model):
    """Remove only unambiguous scalar echoes. Keep missing, conflicting and unknown fields strict."""
    try:
        model.model_validate(value)
    except ValidationError as error:
        issues = error.errors(include_url=False, include_context=False, include_input=False)
        if any(issue['type'] != 'extra_forbidden' for issue in issues):
            raise
        projected = deepcopy(value)
        candidates = [issue['loc'] for issue in issues]
        for *parent, key in candidates:
            del _at(projected, parent)[key]
        for *parent, key in candidates:
            extra = _at(value, parent)[key]
            if type(extra) not in (str, bool, int, float, type(None)):
                raise error
            echoes = list(_named_children(_at(projected, parent), key))
            if len(echoes) != 1 or type(echoes[0]) is not type(extra) or echoes[0] != extra:
                raise error
        model.model_validate(projected)
        return projected, [{'path':list(path),'reason':'redundant_schema_echo'} for path in candidates]
    return value, []
