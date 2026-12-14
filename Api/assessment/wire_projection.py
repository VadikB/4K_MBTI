"""Project untrusted JSON only when extra fields are proven echoes of schema fields."""

from copy import deepcopy
import json

from pydantic import ValidationError


class _Pairs(list):
    pass


def collapse_identical_json_keys(text):
    """Collapse exact scalar duplicates, preserving location and rejecting every conflict."""
    diagnostics = []

    def convert(value, path):
        if isinstance(value, _Pairs):
            data = {}
            for key, child in value:
                key_path = [*path,key]
                child = convert(child,key_path)
                if key in data:
                    prior = data[key]
                    if (type(prior) not in (str,int,float,bool,type(None))
                            or type(prior) is not type(child) or prior != child):
                        raise ValueError('AS_DUPLICATE_JSON_FIELD')
                    diagnostics.append({'path':key_path,'reason':'identical_json_key'})
                else:
                    data[key] = child
            return data
        if isinstance(value,list):
            return [convert(child,[*path,i]) for i,child in enumerate(value)]
        return value

    value = convert(json.loads(text,object_pairs_hook=_Pairs),[])
    return value, diagnostics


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
