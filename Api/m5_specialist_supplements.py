"""Situation context additions attached to the exact candidate and its sources."""
from __future__ import annotations

import re

from Api import m5_specialist_fact_context as fact_context, m5_specialist_policy
from Api.m5_case_runtime import checksum


ERROR = "M5_SPECIALIST_SUPPLEMENT_RECEIPT_INVALID"
FRAME_FIELDS = ("candidate_as", "supplements")
ROW_FIELDS = {"key", "label", "material_id", "quote", "source"}
SOURCE_FIELDS = {"kind", "path", "quote"}
TEXT_FIELDS = {"AssessmentSituationID", "Version", "Название"}
ARRAY_FIELDS = {"Материалы", "Активные персонажи", "Закрытые фиксированные факты", "Применённые замены",
                "IndicatorObservability"}
_POINTER = re.compile(r"(?:/(?:[^~/]|~[01])+)+")
_INDEX = re.compile(r"0|[1-9][0-9]{0,5}")
_TERM = re.compile(r"[^\W\d_]{3,}")
_FUNCTION_WORDS = frozenset({"без", "для", "или", "как", "либо", "между", "над", "перед", "под", "после",
                             "при", "среди", "также", "через", "что", "чтобы"})


class SupplementReceiptError(ValueError):
    def __init__(self, path: str, reason: str):
        super().__init__(f"{ERROR}:{path}:{reason}")
        self.path = path
        self.reason = reason


def rules_for(snapshot: dict) -> dict | None:
    ref = snapshot.get("refs", {}).get(m5_specialist_policy.DEPENDENCY)
    return m5_specialist_policy.load(ref)["supplements"] if ref is not None else None


def _strict(rules: dict | None) -> bool:
    return bool(rules and rules.get("response_protocol") == m5_specialist_policy.STRICT_SUPPLEMENT_PROTOCOL)


def strict_contract(snapshot: dict) -> bool:
    return _strict(rules_for(snapshot))


def response_shape(required_as_fields) -> dict:
    return {"required_top_level_fields_exact": list(FRAME_FIELDS),
            "required_candidate_as_fields_exact": list(required_as_fields)}


def _filled_source_paths(value, path):
    if _text(value):
        yield path
    elif isinstance(value, dict):
        for field, child in value.items():
            if field:
                token = field.replace("~", "~0").replace("/", "~1")
                yield from _filled_source_paths(child, f"{path}/{token}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _filled_source_paths(child, f"{path}/{index}")


def _request_source_paths(profile, fields):
    user_context = profile.get("user_context", {})
    participant = []
    for field in fields:
        value = user_context.get(field)
        path = f"/user_context/{field}"
        if _text(value):
            participant.append(path)
        elif isinstance(value, list):
            participant.extend(f"{path}/{index}" for index, text in enumerate(value) if _text(text))
    organization = profile.get("organization_context", {})
    return {"participant_answer": participant,
            "organization_context": list(_filled_source_paths(organization, "/organization_context"))}


def supplement_array_contract(rules):
    schema = {"type": "array"}
    if "technical_correction_hints" in rules:
        kinds = ["participant_answer", *rules["allowed_sources"]]
        if not rules["industry_references"]:
            kinds.remove("industry_reference")
        schema["items"] = {"type": "object", "required_fields_exact": sorted(ROW_FIELDS), "source": {
            "type": "object", "required_fields_exact_by_kind": {
                kind: ["kind", *_CORRECTION_SOURCE_FIELDS[kind]] for kind in kinds
            },
        }}
    return schema


def add_request_basis(payload: dict, snapshot: dict) -> dict:
    ref = snapshot.get("refs", {}).get(m5_specialist_policy.DEPENDENCY)
    if ref is None:
        return payload
    policy = m5_specialist_policy.load(ref)
    rules = policy["supplements"]
    if _strict(rules):
        payload = {**payload, "requirements": {**payload.get("requirements", {}),
                   **response_shape(snapshot["as_contract"]["fields"])}}
    if "technical_correction_hints" in rules:
        payload["supplement_source_paths"] = _request_source_paths(snapshot["profile"], policy["profile_fit"]["fields"])
    return {**payload, "situation_supplement_contract": rules}


def split_response(raw, snapshot: dict):
    rules = rules_for(snapshot)
    if rules is None:
        return raw, None
    if _strict(rules):
        _check_frame(raw, snapshot["as_contract"]["fields"])
        return {"candidate_as": raw["candidate_as"]}, raw["supplements"]
    if (not isinstance(raw, dict) or set(raw) != {"candidate_as", "supplements"}
            or not isinstance(raw["candidate_as"], dict) or not isinstance(raw["supplements"], list)):
        raise ValueError(ERROR)
    return {"candidate_as": raw["candidate_as"]}, raw["supplements"]


def _check_frame(raw, fields):
    if not isinstance(raw, dict):
        raise SupplementReceiptError("/", "RESPONSE_OBJECT_REQUIRED")
    if not isinstance(candidate := raw.get("candidate_as"), dict):
        raise SupplementReceiptError("/candidate_as", "CANDIDATE_OBJECT_REQUIRED")
    if not isinstance(raw.get("supplements"), list):
        raise SupplementReceiptError("/supplements", "SUPPLEMENTS_ARRAY_REQUIRED")
    if raw.keys() != set(FRAME_FIELDS):
        raise SupplementReceiptError("/", "RESPONSE_ROOT_FIELDS")
    if candidate.keys() != set(fields):
        raise SupplementReceiptError("/candidate_as", "CANDIDATE_FIELDS")
    for field, value in candidate.items():
        if (value is None or (field in TEXT_FIELDS and not _text(value))
                or (field in ARRAY_FIELDS and not isinstance(value, list))):
            raise SupplementReceiptError(f"/candidate_as/{field}", "CANDIDATE_FIELD_TYPE")


def _technical_objects(raw):
    pending = [raw]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            yield value
            pending.extend(reversed(value.values()))
        elif isinstance(value, list):
            pending.extend(reversed(value))


def _candidate_options(snapshot, raw):
    fields = snapshot["as_contract"]["fields"]
    options = {}
    for item in _technical_objects(raw):
        if set(fields) <= item.keys():
            candidate = {field: item[field] for field in fields}
            options.setdefault(checksum(candidate), candidate)
            if len(options) > 1:
                break
    return list(options.values())


def recoverable_candidate_as(snapshot: dict, raw):
    """Find the single complete passport in a response with an invalid wrapper."""
    options = _candidate_options(snapshot, raw)
    return options[0] if len(options) == 1 else None


def _source_value(profile: dict, path: str, *, strict=False):
    if strict and not _POINTER.fullmatch(path):
        return None
    value = profile
    for token in path.split("/")[1:]:
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(value, list):
            valid_index = _INDEX.fullmatch(token) if strict else token.isdecimal() and len(token) < 6
            if not valid_index or int(token) >= len(value):
                return None
            value = value[int(token)]
        elif isinstance(value, dict):
            value = value.get(token)
        else:
            return None
    return value


def _confirmed_source(profile: dict, fields: list[str], fact: str, *, fact_scopes=None, same_claim=False) -> dict | None:
    # A standalone value can occur in an answer about an unrelated part of the work.
    if sum(any(character.isalpha() for character in word) for word in fact.split()) < 2:
        return None
    phrase = re.compile(r"(?<!\w)" + re.escape(fact) + r"(?!\w)")
    answers = profile.get("user_context") or {}
    for field in fields:
        value = answers.get(field)
        path = f"/user_context/{field}"
        fragments = ((f"{path}/{index}", text) for index, text in enumerate(value)) if isinstance(value, list) else (
            (path, value),
        )
        for fragment_path, text in fragments:
            if not isinstance(text, str):
                continue
            same_fact = (phrase.search(text) if fact_scopes is None else fact_context.compatible_fact_scopes(
                fact_context.fact_scopes(text, fact), fact_scopes, same_claim=same_claim,
            ))
            if same_fact:
                return {"kind": "participant_answer", "path": fragment_path, "quote": fact}
    return None


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _supported_quote(value, quote, *, marker=False):
    """A lexical fragment cannot erase a negation attached to the same claim."""
    return next(fact_context.supported_spans(value, quote, marker=marker), None) is not None


def _terms(text):
    return set(_TERM.findall(text.casefold().replace("ё", "е"))) - _FUNCTION_WORDS


def _quoted_clauses(value, quote):
    boundaries = [0, *(match.end() for match in fact_context.CLAUSE_BOUNDARY.finditer(value)), len(value)]
    for (start, end), _, _ in fact_context.supported_spans(value, quote):
        yield [value[lower:upper] for lower, upper in zip(boundaries, boundaries[1:])
               if lower < end and start < upper and re.search(r"\w", value[max(lower, start):min(upper, end)])]


def _has_training_marker(value, quote, markers):
    return any(clauses and all(any(_supported_quote(clause.casefold(), marker.casefold(), marker=True)
                                   for marker in markers) for clause in clauses)
               for clauses in _quoted_clauses(value, quote))


def _participant_position(profile):
    position = (profile.get("user_context") or {}).get("position_or_status")
    return position.strip() if _text(position) else None


def _assigns_authority(value, quote, position):
    return any(fact_context.assigns_participant_authority(clause, position=position)
               for clauses in _quoted_clauses(value, quote) for clause in clauses)


def _material_index(candidate):
    materials = candidate.get("Материалы") if isinstance(candidate, dict) else None
    if not isinstance(materials, list):
        raise SupplementReceiptError("/candidate_as/Материалы", "MATERIALS_ARRAY_REQUIRED")
    result = {}
    for material in materials:
        if isinstance(material, dict) and _text(identifier := material.get("MaterialID")):
            result.setdefault(identifier, []).append(material.get("Текст"))
    return result


def _bind_strict_sources(snapshot, candidate, rows, policy):
    if not isinstance(rows, list):
        raise SupplementReceiptError("/supplements", "SUPPLEMENTS_ARRAY_REQUIRED")
    materials = _material_index(candidate)
    rules = policy["supplements"]
    fields = policy["profile_fit"]["fields"]
    kinds = {"participant_answer", *rules["allowed_sources"]}
    seen = set()
    for index, row in enumerate(rows):
        pointer = f"/supplements/{index}"
        if not isinstance(row, dict) or row.keys() != ROW_FIELDS:
            raise SupplementReceiptError(pointer, "SUPPLEMENT_FIELDS")
        for field in ("key", "label", "material_id", "quote"):
            if not _text(row[field]):
                raise SupplementReceiptError(f"{pointer}/{field}", "SUPPLEMENT_TEXT_REQUIRED")
        key, label, material_id, quote, source = (row[name] for name in ("key", "label", "material_id", "quote", "source"))
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key) or key in seen:
            raise SupplementReceiptError(f"{pointer}/key", "SUPPLEMENT_KEY_INVALID_OR_DUPLICATED")
        if len(label) > 200 or len(quote) > 1500:
            raise SupplementReceiptError(f"{pointer}/{'label' if len(label) > 200 else 'quote'}", "SUPPLEMENT_TEXT_LIMIT")
        texts = materials.get(material_id, [])
        if len(texts) != 1 or not _text(texts[0]):
            raise SupplementReceiptError(f"{pointer}/material_id", "MATERIAL_MISSING_OR_AMBIGUOUS")
        if "{{participant_position}}" in quote or not _supported_quote(texts[0], quote):
            raise SupplementReceiptError(f"{pointer}/quote", "MATERIAL_QUOTE_NOT_VERBATIM")
        _check_strict_source(snapshot["profile"], rules, fields, kinds, source, pointer, texts[0], quote)
        seen.add(key)
    return rows


def _check_strict_source(profile, rules, fields, kinds, source, row_pointer, material, quote):
    pointer = f"{row_pointer}/source"
    same_claim = rules.get("source_binding") == m5_specialist_policy.SAME_CLAIM_SOURCE_BINDING
    if not isinstance(source, dict):
        raise SupplementReceiptError(pointer, "SOURCE_OBJECT_REQUIRED")
    kind = source.get("kind")
    if not isinstance(kind, str) or kind not in kinds:
        raise SupplementReceiptError(f"{pointer}/kind", "SOURCE_KIND_INVALID")
    if kind in {"participant_answer", "organization_context"}:
        if source.keys() != SOURCE_FIELDS:
            raise SupplementReceiptError(pointer, "SOURCE_FIELDS")
        path, evidence = source["path"], source["quote"]
        if not _text(path) or not path.startswith(
                "/user_context/" if kind == "participant_answer" else "/organization_context/"):
            raise SupplementReceiptError(f"{pointer}/path", "SOURCE_PATH_INVALID")
        if kind == "participant_answer":
            tokens = path.split("/")[2:]
            if tokens[0] not in fields or (len(tokens) != 1 and (len(tokens) != 2 or not _INDEX.fullmatch(tokens[1]))):
                raise SupplementReceiptError(f"{pointer}/path", "SOURCE_PATH_INVALID")
        value = _source_value(profile, path, strict=True)
        if not _text(value):
            raise SupplementReceiptError(f"{pointer}/path", "SOURCE_PATH_NOT_IN_PROFILE")
        if not _text(evidence) or len(_terms(evidence)) < 2:
            raise SupplementReceiptError(f"{pointer}/quote", "SOURCE_QUOTE_NOT_VERBATIM")
        source_scopes = fact_context.fact_scopes(value, evidence)
        material_scopes = fact_context.fact_scopes(material, evidence, cited_text=quote)
        if not source_scopes or not material_scopes:
            raise SupplementReceiptError(f"{pointer}/quote", "SOURCE_QUOTE_NOT_VERBATIM")
        if not fact_context.compatible_fact_scopes(source_scopes, material_scopes):
            raise SupplementReceiptError(f"{pointer}/quote",
                                         "SOURCE_FACT_MISMATCH" if same_claim else "SOURCE_QUOTE_NOT_VERBATIM")
    elif kind == "industry_reference":
        if source.keys() != {"kind", "ref"} or not _text(ref := source.get("ref")) or ref not in rules["industry_references"]:
            raise SupplementReceiptError(f"{pointer}/ref", "INDUSTRY_REFERENCE_NOT_APPROVED")
    elif source.keys() != {"kind"}:
        raise SupplementReceiptError(pointer, "SOURCE_FIELDS")
    elif not _has_training_marker(material, quote, rules["training_condition_markers"]):
        raise SupplementReceiptError(f"{pointer}/kind", "TRAINING_CONDITION_NOT_LABELLED")
    position = _participant_position(profile)
    if not rules["may_establish_personal_function_or_authority"] and _assigns_authority(material, quote, position):
        if kind != "participant_answer":
            raise SupplementReceiptError(f"{pointer}/kind", "SOURCE_CANNOT_ESTABLISH_PERSONAL_AUTHORITY")
        confirmed = fact_context.fact_scopes(
            value, evidence, clause_matches=lambda clause: fact_context.assigns_participant_authority(clause, first_person=True),
        )
        assigned = fact_context.fact_scopes(
            material, evidence, cited_text=quote,
            clause_matches=lambda clause: fact_context.assigns_participant_authority(clause, position=position),
        )
        if not fact_context.compatible_fact_scopes(confirmed, assigned, same_claim=same_claim, preserve_conditions=True):
            raise SupplementReceiptError(f"{pointer}/quote", "SOURCE_CANNOT_ESTABLISH_PERSONAL_AUTHORITY")
    if same_claim and kind in {"participant_answer", "organization_context"} and not fact_context.compatible_fact_scopes(
            source_scopes, material_scopes, same_claim=True):
        raise SupplementReceiptError(f"{pointer}/quote", "SOURCE_FACT_MISMATCH")
    if kind == "participant_answer":
        return
    if rules.get("prefer_confirmed_participant_answer"):
        if kind == "organization_context":
            fact = source["quote"]
            scopes = material_scopes if same_claim else source_scopes
        else:
            fact = quote
            scopes = fact_context.fact_scopes(material, fact)
        if _confirmed_source(profile, fields, fact, fact_scopes=scopes, same_claim=same_claim):
            raise SupplementReceiptError(f"{pointer}/kind", "CONFIRMED_PARTICIPANT_SOURCE_REQUIRED")


def _supplement_rows_at(value, *, infer):
    def row_shaped(item):
        if not isinstance(item, dict):
            return False
        # A noncanonical field needs row structure as evidence that it carries receipts.
        fields = ROW_FIELDS & item.keys()
        if not infer:
            return bool(fields)
        return len(fields) >= len(ROW_FIELDS) - 1 or {"material_id", "quote", "source"} <= fields

    if isinstance(value, list) and all(row_shaped(row) for row in value):
        return value
    if isinstance(value, dict) and value and all(row_shaped(row) for row in value.values()):
        return [row if "key" in row or not _stable_key(key) else {**row, "key": key}
                for key, row in value.items()]
    if row_shaped(value):
        return [value]
    return None


def recover_supplement_rows(value):
    """Recover rows from an explicit carrier, or return None for an unreadable carrier."""
    pending = [value]
    rows = []
    while pending:
        item = pending.pop()
        found = _supplement_rows_at(item, infer=False)
        if found is not None:
            rows.extend(found)
        elif isinstance(item, list):
            pending.extend(reversed(item))
        elif isinstance(item, dict) and item:
            pending.extend(reversed(item.values()))
        else:
            return None
    return rows


def combine_recoverable_rows(earlier, later):
    checksums = {checksum(row) for row in earlier}
    return [*earlier, *(row for row in later if checksum(row) not in checksums)]


def recoverable_supplements(raw):
    return _recover_supplement_frame(raw)[0]


def _recover_supplement_frame(raw):
    result = None
    unidentified = False
    pending = [(None, raw)]
    while pending:
        key, value = pending.pop()
        if key == "supplements":
            rows = recover_supplement_rows(value)
            if rows is None:
                unidentified = True
                continue
        elif not (rows := _supplement_rows_at(value, infer=True)):
            if isinstance(value, dict):
                pending.extend(reversed(value.items()))
            elif isinstance(value, list):
                pending.extend((None, item) for item in reversed(value))
            continue
        result = rows if result is None else combine_recoverable_rows(result, rows)
    return result, unidentified


def _stable_key(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value) is not None


def validate_technical_correction(snapshot, original, corrected, *, assembled_candidate, previous_supplements=None,
                                  previous_candidate=None):
    """One correction can repair a locator while leaving the already received AS and facts fixed."""
    options = _candidate_options(snapshot, original)
    if len(options) > 1:
        raise SupplementReceiptError("/candidate_as", "TECHNICAL_CORRECTION_AMBIGUOUS_AS")
    if options and checksum(options[0]) != checksum(corrected["candidate_as"]):
        raise SupplementReceiptError("/candidate_as", "TECHNICAL_CORRECTION_CHANGED_AS")
    previous_rows, unidentified = _recover_supplement_frame(original)
    if unidentified:
        raise SupplementReceiptError("/supplements", "TECHNICAL_CORRECTION_UNIDENTIFIED_SUPPLEMENTS")
    if previous_rows is None:
        return
    rows = {}
    for index, row in enumerate(corrected["supplements"]):
        if not isinstance(row, dict) or not _text(key := row.get("key")) or key in rows:
            raise SupplementReceiptError(f"/supplements/{index}/key", "SUPPLEMENT_KEY_INVALID_OR_DUPLICATED")
        rows[key] = row
    recoverable_keys = (required_repair_supplement_keys(assembled_candidate, previous_supplements, previous_rows,
                                                        previous_candidate=previous_candidate)
                        if previous_supplements and len(rows) > len(previous_rows) else set())
    if not 0 <= len(rows) - len(previous_rows) <= len(recoverable_keys & rows.keys()):
        raise SupplementReceiptError("/supplements", "TECHNICAL_CORRECTION_CHANGED_ROW_COUNT")
    previous_keys = set()
    malformed_rows = []
    admitted_rows = {row["key"]: row for row in previous_supplements or ()}
    for index, previous in enumerate(previous_rows):
        pointer = f"/supplements/{index}"
        if not isinstance(previous, dict) or not _stable_key(key := previous.get("key")) or key in previous_keys:
            malformed_rows.append((previous, pointer))
            continue
        if key not in rows:
            raise SupplementReceiptError(f"{pointer}/key", "TECHNICAL_CORRECTION_CHANGED_KEY")
        previous_keys.add(key)
        _validate_row_correction(snapshot, assembled_candidate, previous, rows[key], pointer,
                                 admitted=admitted_rows.get(key))
    unmatched = {key: row for key, row in rows.items() if key not in previous_keys}
    for previous, pointer in malformed_rows:
        if not isinstance(previous, dict):
            raise SupplementReceiptError(pointer, "TECHNICAL_CORRECTION_UNIDENTIFIED_ROW")
        matches = []
        cause = None
        for key, current in unmatched.items():
            try:
                _validate_row_correction(snapshot, assembled_candidate, previous, current, pointer,
                                         repair_key=True, admitted=admitted_rows.get(key))
            except SupplementReceiptError as error:
                cause = error
            else:
                matches.append(key)
        if len(matches) != 1:
            if not matches and cause is not None:
                raise cause
            raise SupplementReceiptError(f"{pointer}/key", "TECHNICAL_CORRECTION_UNIDENTIFIED_ROW")
        del unmatched[matches[0]]
    if unmatched.keys() - recoverable_keys:
        raise SupplementReceiptError("/supplements", "TECHNICAL_CORRECTION_CHANGED_ROW_COUNT")


def _technical_material_anchor(candidate, row):
    materials = {identifier: texts[0] for identifier, texts in _material_index(candidate).items()
                 if len(texts) == 1 and _text(texts[0])}
    material_id, quote = row.get("material_id"), row.get("quote")
    identifiers = [identifier for identifier in materials if _text(material_id)
                   and identifier.casefold() == material_id.casefold()]
    addressed = material_id if isinstance(material_id, str) and material_id in materials else (
        identifiers[0] if len(identifiers) == 1 else None
    )
    if not _text(quote) or len(quote) > 1500:
        return addressed, None, None
    marker = "{{participant_position}}"
    literal = {identifier for identifier, text in materials.items()
               if marker not in quote and next(fact_context.literal_spans(text, quote), None) is not None}
    if addressed in literal:
        return addressed, quote, "verbatim"
    anchor = quote.replace(marker, "").strip()
    matches = literal | {identifier for identifier, text in materials.items() if identifier not in literal
                         and anchor and fact_context.fact_scopes(text, anchor, orthographic=True)}
    if not matches:
        return addressed, None, None
    if addressed not in matches and len(matches) != 1:
        return None, None, "ambiguous"
    target = addressed if addressed in matches else next(iter(matches))
    return (target, quote, "verbatim") if target in literal else (target, anchor, "orthographic")


def technical_material_id(candidate, row):
    """The intended document, when it can be identified without a model guess."""
    return _technical_material_anchor(candidate, row)[0]


def _validate_row_correction(snapshot, candidate, previous, current, pointer, *, repair_key=False, admitted=None):
    if not repair_key:
        try:
            bind_sources(snapshot, candidate, [previous])
        except SupplementReceiptError:
            pass
        else:
            if previous != current:
                raise SupplementReceiptError(pointer, "TECHNICAL_CORRECTION_CHANGED_VALID_ROW")
            return
    target, quote, mode = _technical_material_anchor(candidate, previous)
    if mode == "ambiguous":
        raise SupplementReceiptError(f"{pointer}/material_id", "TECHNICAL_CORRECTION_AMBIGUOUS_MATERIAL")
    if mode == "orthographic":
        new_quote = current.get("quote")
        if not _text(new_quote) or not fact_context.fact_scopes(new_quote, quote, orthographic=True):
            raise SupplementReceiptError(f"{pointer}/quote", "TECHNICAL_CORRECTION_CHANGED_UNRELATED_FIELD")
    label = previous.get("label")
    stable = [("label", label if _text(label) and len(label) <= 200 else None),
              ("quote", quote if mode == "verbatim" else None), ("material_id", target)]
    for field, value in stable:
        if value is not None and value != current.get(field):
            raise SupplementReceiptError(f"{pointer}/{field}", "TECHNICAL_CORRECTION_CHANGED_UNRELATED_FIELD")
    old_source = previous.get("source")
    if "technical_correction_hints" in rules_for(snapshot):
        if current.keys() != ROW_FIELDS:
            raise SupplementReceiptError(pointer, "SUPPLEMENT_FIELDS")
        if isinstance(current.get("source"), dict):
            old_source = _recover_correction_source(previous, f"{pointer}/source")
    if mode is None and previous.get("quote") != current.get("quote") and not (
            _independent_source_anchor(snapshot, candidate, old_source, current)
            or _stale_quantitative_receipt(previous, current, admitted)):
        raise SupplementReceiptError(f"{pointer}/quote", "TECHNICAL_CORRECTION_UNIDENTIFIED_FACT")
    if not isinstance(old_source, dict):
        return
    _validate_source_correction(snapshot, candidate, old_source, current, pointer)


_CORRECTION_SOURCE_FIELDS = {"participant_answer": ("path", "quote"), "organization_context": ("path", "quote"),
                             "industry_reference": ("ref",), "training_condition": ()}


def _recover_correction_source(row, pointer):
    """Recover supplied source fields for the comparison, never for admission."""
    raw_source = row.get("source")
    inner = raw_source if isinstance(raw_source, dict) else {"quote": raw_source}
    recovered = {"quote": inner["quote"]} if "quote" in inner else {}
    for fields in (("kind", "type"), ("path",), ("ref",)):
        field = fields[0]
        values = [container[key] for container in (inner, row) for key in fields if key in container]
        if values:
            if any(value != values[0] for value in values[1:]):
                raise SupplementReceiptError(f"{pointer}/{field}", "TECHNICAL_CORRECTION_AMBIGUOUS_SOURCE")
            recovered[field] = values[0]
    if _text(recovered.get("path")) and _text(recovered.get("ref")):
        raise SupplementReceiptError(pointer, "TECHNICAL_CORRECTION_AMBIGUOUS_SOURCE")
    inferred = _source_locator_kind(recovered)
    kind = recovered.get("kind")
    if isinstance(kind, str) and kind in _CORRECTION_SOURCE_FIELDS:
        if inferred is not None and kind != inferred:
            raise SupplementReceiptError(f"{pointer}/kind", "TECHNICAL_CORRECTION_AMBIGUOUS_SOURCE")
    else:
        kind = inferred
    if kind is None:
        raise SupplementReceiptError(f"{pointer}/kind", "TECHNICAL_CORRECTION_UNIDENTIFIED_SOURCE")
    for field in _CORRECTION_SOURCE_FIELDS[kind]:
        if not _text(recovered.get(field)):
            raise SupplementReceiptError(f"{pointer}/{field}", "TECHNICAL_CORRECTION_UNIDENTIFIED_SOURCE")
    return recovered


def _source_locator_kind(source):
    path = source.get("path")
    if isinstance(path, str) and path.startswith("/user_context/"):
        return "participant_answer"
    if isinstance(path, str) and path.startswith("/organization_context/"):
        return "organization_context"
    if _text(source.get("ref")):
        return "industry_reference"
    return None


def _source_fields(source, kind):
    return {field: source[field] for field in _CORRECTION_SOURCE_FIELDS[kind] if field in source}


def _source_probe_error(snapshot, candidate, row, source):
    try:
        bind_sources(snapshot, candidate, [{**row, "source": source}])
    except SupplementReceiptError as error:
        return error.reason
    return None


def _independent_source_anchor(snapshot, candidate, previous_source, current):
    if not isinstance(previous_source, dict) or not _text(previous_source.get("quote")):
        return False
    origin = _source_locator_kind(previous_source)
    return origin in {"participant_answer", "organization_context"} and _source_probe_error(
        snapshot, candidate, current, {"kind": origin, **_source_fields(previous_source, origin)},
    ) is None


def _stale_quantitative_receipt(previous, current, admitted):
    prior_quote, new_quote = previous.get("quote"), current.get("quote")
    return (isinstance(admitted, dict) and _text(prior_quote) and _text(new_quote)
            and fact_context.fact_tokens(prior_quote) == fact_context.fact_tokens(admitted["quote"])
            and all(current.get(field) == admitted[field] for field in ("material_id", "label", "source"))
            and fact_context.same_quantified_subject(admitted["quote"], new_quote))


def _validate_source_correction(snapshot, candidate, previous, current, pointer):
    if not isinstance(source := current.get("source"), dict):
        raise SupplementReceiptError(f"{pointer}/source", "SOURCE_OBJECT_REQUIRED")
    kind = source.get("kind")
    if not isinstance(kind, str):
        raise SupplementReceiptError(f"{pointer}/source/kind", "SOURCE_KIND_INVALID")
    inferred = _source_locator_kind(previous)
    declared_kind = next((name for name in (previous.get("kind"), previous.get("type"))
                          if isinstance(name, str) and name in _CORRECTION_SOURCE_FIELDS), inferred)
    if declared_kind is None:
        return
    old_binding = _source_fields(previous, declared_kind)
    if kind != declared_kind:
        reason = _source_probe_error(snapshot, candidate, current, {"kind": declared_kind, **old_binding})
        inferred_binding = _source_fields(previous, inferred) if inferred else {}
        repaired_kind = reason is not None and kind == inferred and _source_probe_error(
            snapshot, candidate, current, {"kind": kind, **inferred_binding},
        ) is None
        if repaired_kind:
            old_binding = inferred_binding
        elif kind == "participant_answer" and reason == "CONFIRMED_PARTICIPANT_SOURCE_REQUIRED":
            return
        else:
            raise SupplementReceiptError(f"{pointer}/source/kind", "TECHNICAL_CORRECTION_CHANGED_SOURCE_KIND")
    changed = {field for field, value in old_binding.items() if source.get(field) != value}
    if not changed:
        return
    probes = [{**source, **old_binding}, *({**source, field: old_binding[field]} for field in sorted(changed))]
    for probe in probes:
        if _source_probe_error(snapshot, candidate, current, probe) is None:
            field = min(field for field in changed if probe.get(field) != source.get(field))
            raise SupplementReceiptError(f"{pointer}/source/{field}", "TECHNICAL_CORRECTION_CHANGED_UNRELATED_FIELD")


def _receipt_facts(text, row):
    # Keep the original material around the literal quotation. A term or amount
    # cited from a source does not identify a complete fact on its own.
    material_quote = row["quote"]
    for evidence in dict.fromkeys((material_quote, row["source"].get("quote"))):
        if evidence and (scopes := fact_context.fact_scopes(text, evidence, cited_text=material_quote, orthographic=True)):
            yield evidence, scopes


def _matches_receipt_fact(facts, text, *, cited_text=None):
    return any(fact_context.compatible_fact_scopes(
        scopes, fact_context.fact_scopes(text, evidence, cited_text=cited_text, orthographic=True),
        allow_unmarked_referent=True,
    ) for evidence, scopes in facts)


def _facts_retained(previous_candidate, final_materials, previous_rows):
    original_materials = _material_index(previous_candidate)
    final_texts = [text for entries in final_materials.values() for text in entries if _text(text)]
    for index, row in enumerate(previous_rows):
        original_text, = original_materials[row["material_id"]]
        facts = tuple(_receipt_facts(original_text, row))
        if any(_matches_receipt_fact(facts, text) for text in final_texts):
            yield index, row["key"], facts


def required_repair_supplement_keys(final_candidate, previous_rows, new_rows, *, previous_candidate):
    """Identify the missing stable keys the technical correction may restore."""
    present = {row.get("key") for row in new_rows if isinstance(row, dict) and isinstance(row.get("key"), str)}
    materials = _material_index(final_candidate)
    return {key for _, key, _ in _facts_retained(previous_candidate, materials, previous_rows) if key not in present}


def validate_repair_supplements(snapshot, final_candidate, previous_rows, new_rows, *, previous_candidate):
    """Keep a literally bound receipt and stable key for each retained fact."""
    if not strict_contract(snapshot) or not previous_rows:
        return
    retained = {row["key"]: row for row in new_rows}
    materials = _material_index(final_candidate)
    for index, key, facts in _facts_retained(previous_candidate, materials, previous_rows):
        current = retained.get(key)
        if current is not None and _matches_receipt_fact(facts, materials[current["material_id"]][0],
                                                        cited_text=current["quote"]):
            continue
        reason = "REPAIR_REMOVED_PRESENT_FACT" if current is None else "REPAIR_REASSIGNED_PRESENT_FACT"
        raise SupplementReceiptError(f"/previous_supplements/{index}/key", reason)


def bind_sources(snapshot: dict, candidate: dict, rows: list) -> list:
    policy = m5_specialist_policy.load(snapshot["refs"][m5_specialist_policy.DEPENDENCY])
    rules = policy["supplements"]
    if _strict(rules):
        return _bind_strict_sources(snapshot, candidate, rows, policy)
    materials = {row["MaterialID"]: row["Текст"] for row in candidate.get("Материалы", [])
                 if isinstance(row, dict) and "MaterialID" in row and "Текст" in row}
    result = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != ROW_FIELDS:
            raise ValueError(ERROR)
        key, label, material_id, quote, source = (row[name] for name in ("key", "label", "material_id", "quote", "source"))
        if (not all(isinstance(item, str) and item.strip() for item in (key, label, material_id, quote))
                or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key) or len(label) > 200 or len(quote) > 1500
                or key in result or quote not in materials.get(material_id, "") or not isinstance(source, dict)):
            raise ValueError(ERROR)
        kind = source.get("kind")
        if kind != "participant_answer" and kind not in rules["allowed_sources"]:
            raise ValueError(ERROR)
        if kind in {"participant_answer", "organization_context"}:
            path, evidence = source.get("path"), source.get("quote")
            prefix = "/user_context/" if kind == "participant_answer" else "/organization_context/"
            if (set(source) != SOURCE_FIELDS or not isinstance(path, str) or not path.startswith(prefix)
                    or not isinstance(evidence, str) or not evidence.strip()):
                raise ValueError(ERROR)
            if kind == "participant_answer" and path.split("/")[2] not in (
                    "regular_tasks", "decision_situations", "constraints_and_interactions"):
                raise ValueError(ERROR)
            value = _source_value(snapshot["profile"], path)
            if not isinstance(value, str) or evidence not in value or evidence not in quote:
                raise ValueError(ERROR)
        elif kind == "industry_reference":
            ref = source.get("ref")
            if set(source) != {"kind", "ref"} or not isinstance(ref, str) or ref not in rules["industry_references"]:
                raise ValueError(ERROR)
        elif set(source) != {"kind"}:
            raise ValueError(ERROR)
        if kind != "participant_answer" and rules.get("prefer_confirmed_participant_answer"):
            confirmed = _confirmed_source(snapshot["profile"], policy["profile_fit"]["fields"],
                                          source["quote"] if kind == "organization_context" else quote)
            if confirmed:
                row = {**row, "source": confirmed}
        result[key] = row
    return list(result.values())


def alarm_gaps(rows: list, *, snapshot: dict, accepted: bool) -> list:
    ref = snapshot["refs"][m5_specialist_policy.DEPENDENCY]
    provider = snapshot["refs"].get("provider_contract") or {}
    gaps = []
    for row in rows:
        source = row["source"]
        if source["kind"] == "participant_answer":
            continue
        applied = accepted and not row.get("removed")
        gaps.append({
            "key": row["key"], "label": row["label"], "material_id": row["material_id"],
            "supplement": row["quote"], "applied": applied,
            "source": {"kind": source["kind"], "ref": source.get("ref") or source.get("path") or row["material_id"]},
            "basis": {"stage": "functional_materials", "rule": ref, "model": provider.get("model"),
                      "outcome": "applied" if applied else "unapplied"},
        })
    return gaps
