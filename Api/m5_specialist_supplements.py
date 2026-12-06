"""Situation context additions attached to the exact candidate and its sources."""
from __future__ import annotations

import re

from Api import m5_specialist_policy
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
_COMPARATIVE = r"(?:реже|чаще|менее|более|меньше|больше|раньше|позже|дольше|короче)"
_CLAUSE_BOUNDARY = re.compile(rf"[\n;!?]+|\.(?=\s|$)|,\s*(?=(?:но|однако|зато)\b(?!\s+не\s+{_COMPARATIVE}\b))", re.I)
_NEGATION = rf"не(?!\s+(?:только|{_COMPARATIVE})\b)"
_NEGATION_BEFORE = re.compile(rf"\b(?:{_NEGATION}|ни|нет)(?:\s+\w+){{0,3}}\s*$", re.I)
_FOLLOWING_NEGATION = rf"(?:{_NEGATION}|нельзя|запрещ\w*)\s+\w"
_NEGATION_AFTER = re.compile(rf"^\s+(?:\w+\s+){{0,2}}{_FOLLOWING_NEGATION}", re.I)
_MARKER_NEGATION_AFTER = re.compile(rf"^\s+{_FOLLOWING_NEGATION}", re.I)
_PROHIBITION = re.compile(
    r"\b(?:нельзя|запрещ\w*|не\s+(?:\w+\s+){0,2}(?:вправе|могу|можете|можно|имею|имеете|разреш\w*|положено))\b", re.I,
)
_PARTICIPANT = re.compile(r"\b(?:вы|вам|вас|вами|ваш\w*|участник\w*|оцениваем\w*)\b", re.I)
_AUTHORITY = re.compile(
    r"\b(?:(?P<direct>(?:примите|принимаете)\s+(?:\w+\s+){0,2}решени\w*|утвердите|подпишите|утверждаете|подписываете)|"
    r"вправе|име\w+\s+право|уполномоч\w*|разрешено|полномочи\w*|"
    r"(?:приня\w+|принима\w+)\s+(?:\w+\s+){0,2}решени\w*|"
    r"(?:решени\w*|право)\s+(?:(?:оста\w+|закрепл\w+)\s+)?за\s+|"
    r"утвержда(?:ть|ет|ю)|подписыва(?:ть|ет|ю))\b", re.I,
)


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


def add_request_basis(payload: dict, snapshot: dict) -> dict:
    rules = rules_for(snapshot)
    if rules is None:
        return payload
    if _strict(rules):
        payload = {**payload, "requirements": {**payload.get("requirements", {}),
                   **response_shape(snapshot["as_contract"]["fields"])}}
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


def recoverable_candidate_as(snapshot: dict, raw):
    """Find complete passport fields even when the response used a wrong wrapper."""
    fields = snapshot["as_contract"]["fields"]
    while isinstance(raw, dict):
        if set(fields) <= raw.keys():
            return {field: raw[field] for field in fields}
        raw = raw.get("candidate_as")
    return None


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


def _confirmed_source(profile: dict, fields: list[str], fact: str, *, fact_scopes=None) -> dict | None:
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
            same_fact = (phrase.search(text) if fact_scopes is None else
                         _compatible_fact_scopes(fact_scopes, _fact_scopes(text, fact)))
            if same_fact:
                return {"kind": "participant_answer", "path": fragment_path, "quote": fact}
    return None


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _quote_spans(value, quote):
    opening = r"(?<!\w)" if re.match(r"\w", quote) else ""
    closing = r"(?!\w)" if re.search(r"\w$", quote) else ""
    return re.finditer(opening + re.escape(quote) + closing, value)


def _clause_context(value, start, end):
    before = _CLAUSE_BOUNDARY.split(value[:start])[-1]
    after = "" if value[start:end].rstrip().endswith((".", "!", "?", ";")) else _CLAUSE_BOUNDARY.split(
        value[end:], maxsplit=1)[0]
    return before, after


def _supported_quote(value, quote, *, following_negation=_NEGATION_AFTER):
    """A lexical fragment cannot erase a negation attached to the same claim."""
    return next(_supported_spans(value, quote, following_negation=following_negation), None) is not None


def _supported_spans(value, quote, *, following_negation=_NEGATION_AFTER):
    for match in _quote_spans(value, quote):
        before, after = _clause_context(value, *match.span())
        if not (_NEGATION_BEFORE.search(before) or _PROHIBITION.search(before)
                or following_negation.match(after)):
            yield match.span(), before, after


def _terms(text):
    return set(_TERM.findall(text.casefold().replace("ё", "е"))) - _FUNCTION_WORDS


def _fact_scopes(value, evidence, *, cited_text=None):
    ranges = [(0, len(value))] if cited_text is None else [match.span() for match in _quote_spans(value, cited_text)]
    return [(_terms(before) | _terms(after)) - _terms(evidence)
            for (start, end), before, after in _supported_spans(value, evidence)
            if any(lower <= start and end <= upper for lower, upper in ranges)]


def _compatible_fact_scopes(left, right):
    # A standalone claim can be quoted in full. When both clauses carry a subject or purpose
    # outside the shared words, require corroboration from that context as well.
    return any(min(len(first), len(second)) < 3 or len(first & second) >= 2
               for first in left for second in right)


def _quoted_clauses(value, quote):
    boundaries = [0, *(match.end() for match in _CLAUSE_BOUNDARY.finditer(value)), len(value)]
    for (start, end), _, _ in _supported_spans(value, quote):
        yield [value[lower:upper] for lower, upper in zip(boundaries, boundaries[1:])
               if lower < end and start < upper and re.search(r"\w", value[max(lower, start):min(upper, end)])]


def _has_training_marker(value, quote, markers):
    return any(clauses and all(any(_supported_quote(clause.casefold(), marker.casefold(),
                                                   following_negation=_MARKER_NEGATION_AFTER)
                                   for marker in markers) for clause in clauses)
               for clauses in _quoted_clauses(value, quote))


def _assigns_authority(value, quote):
    return any((match.group("direct") or _PARTICIPANT.search(clause)) and _supported_quote(clause, match.group())
               for clauses in _quoted_clauses(value, quote) for outer_clause in clauses
               for clause in outer_clause.split(",") for match in _AUTHORITY.finditer(clause))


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
        source_scopes = _fact_scopes(value, evidence)
        material_scopes = _fact_scopes(material, evidence, cited_text=quote)
        if not _compatible_fact_scopes(source_scopes, material_scopes):
            raise SupplementReceiptError(f"{pointer}/quote", "SOURCE_QUOTE_NOT_VERBATIM")
    elif kind == "industry_reference":
        if source.keys() != {"kind", "ref"} or not _text(ref := source.get("ref")) or ref not in rules["industry_references"]:
            raise SupplementReceiptError(f"{pointer}/ref", "INDUSTRY_REFERENCE_NOT_APPROVED")
    elif source.keys() != {"kind"}:
        raise SupplementReceiptError(pointer, "SOURCE_FIELDS")
    elif not _has_training_marker(material, quote, rules["training_condition_markers"]):
        raise SupplementReceiptError(f"{pointer}/kind", "TRAINING_CONDITION_NOT_LABELLED")
    if kind == "participant_answer":
        return
    if not rules["may_establish_personal_function_or_authority"] and _assigns_authority(material, quote):
        raise SupplementReceiptError(f"{pointer}/kind", "SOURCE_CANNOT_ESTABLISH_PERSONAL_AUTHORITY")
    if rules.get("prefer_confirmed_participant_answer"):
        fact = source["quote"] if kind == "organization_context" else quote
        scopes = source_scopes if kind == "organization_context" else _fact_scopes(material, fact)
        if _confirmed_source(profile, fields, fact, fact_scopes=scopes):
            raise SupplementReceiptError(f"{pointer}/kind", "CONFIRMED_PARTICIPANT_SOURCE_REQUIRED")


def recover_supplement_rows(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        if value and all(isinstance(row, dict) and key == row.get("key") and ROW_FIELDS & row.keys()
                         for key, row in value.items()):
            return list(value.values())
        if ROW_FIELDS & value.keys():
            return [value]
    return None


def combine_recoverable_rows(earlier, later):
    checksums = {checksum(row) for row in earlier}
    return [*earlier, *(row for row in later if checksum(row) not in checksums)]


def recoverable_supplements(raw):
    result = None
    while isinstance(raw, dict):
        if (rows := recover_supplement_rows(raw.get("supplements"))) is not None:
            result = rows if result is None else combine_recoverable_rows(result, rows)
        raw = raw.get("candidate_as")
    return result


def _stable_key(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value) is not None


def validate_technical_correction(snapshot, original, corrected, *, assembled_candidate, previous_supplements=None):
    """One correction can repair a locator while leaving the already received AS and facts fixed."""
    previous_as = recoverable_candidate_as(snapshot, original)
    if previous_as is not None and checksum(previous_as) != checksum(corrected["candidate_as"]):
        raise SupplementReceiptError("/candidate_as", "TECHNICAL_CORRECTION_CHANGED_AS")
    previous_rows = recoverable_supplements(original)
    if previous_rows is None:
        return
    rows = {}
    for index, row in enumerate(corrected["supplements"]):
        if not isinstance(row, dict) or not _text(key := row.get("key")) or key in rows:
            raise SupplementReceiptError(f"/supplements/{index}/key", "SUPPLEMENT_KEY_INVALID_OR_DUPLICATED")
        rows[key] = row
    recoverable_keys = (required_repair_supplement_keys(assembled_candidate, previous_supplements, previous_rows)
                        if previous_supplements and len(rows) > len(previous_rows) else set())
    if not 0 <= len(rows) - len(previous_rows) <= len(recoverable_keys & rows.keys()):
        raise SupplementReceiptError("/supplements", "TECHNICAL_CORRECTION_CHANGED_ROW_COUNT")
    previous_keys = set()
    malformed_rows = []
    for index, previous in enumerate(previous_rows):
        pointer = f"/supplements/{index}"
        if not isinstance(previous, dict) or not _stable_key(key := previous.get("key")) or key in previous_keys:
            malformed_rows.append((previous, pointer))
            continue
        if key not in rows:
            raise SupplementReceiptError(f"{pointer}/key", "TECHNICAL_CORRECTION_CHANGED_KEY")
        previous_keys.add(key)
        _validate_row_correction(snapshot, assembled_candidate, previous, rows[key], pointer)
    unmatched = {key: row for key, row in rows.items() if key not in previous_keys}
    for previous, pointer in malformed_rows:
        if not isinstance(previous, dict):
            raise SupplementReceiptError(pointer, "TECHNICAL_CORRECTION_UNIDENTIFIED_ROW")
        matches = []
        cause = None
        for key, current in unmatched.items():
            try:
                _validate_row_correction(snapshot, assembled_candidate, previous, current, pointer, repair_key=True)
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


def _validate_row_correction(snapshot, candidate, previous, current, pointer, *, repair_key=False):
    if not repair_key:
        try:
            bind_sources(snapshot, candidate, [previous])
        except SupplementReceiptError:
            pass
        else:
            if previous != current:
                raise SupplementReceiptError(pointer, "TECHNICAL_CORRECTION_CHANGED_VALID_ROW")
            return
    materials = _material_index(candidate)
    material_id, quote, label = (previous.get(key) for key in ("material_id", "quote", "label"))
    texts = materials.get(material_id, []) if isinstance(material_id, str) else []
    stable = {
        "label": _text(label) and len(label) <= 200,
        "material_id": len(texts) == 1 and _text(texts[0]),
        "quote": _text(quote) and len(quote) <= 1500 and "{{participant_position}}" not in quote
        and len(texts) == 1 and _text(texts[0]) and _supported_quote(texts[0], quote),
    }
    for field, valid in stable.items():
        if valid and previous[field] != current.get(field):
            raise SupplementReceiptError(f"{pointer}/{field}", "TECHNICAL_CORRECTION_CHANGED_UNRELATED_FIELD")
    if not isinstance(old_source := previous.get("source"), dict):
        return
    _validate_source_correction(snapshot, candidate, old_source, current, pointer)


def _validate_source_correction(snapshot, candidate, previous, current, pointer):
    if not isinstance(source := current.get("source"), dict):
        raise SupplementReceiptError(f"{pointer}/source", "SOURCE_OBJECT_REQUIRED")
    kind = source.get("kind")
    if not isinstance(kind, str):
        raise SupplementReceiptError(f"{pointer}/source/kind", "SOURCE_KIND_INVALID")
    source_fields = {"participant_answer": ("path", "quote"), "organization_context": ("path", "quote"),
                     "industry_reference": ("ref",), "training_condition": ()}
    declared_kind = previous.get("kind")
    if not isinstance(declared_kind, str) or declared_kind not in source_fields:
        declared_kind = previous.get("type")
    if not isinstance(declared_kind, str) or declared_kind not in source_fields:
        return
    old_binding = {field: previous[field] for field in source_fields[declared_kind] if field in previous}
    if kind != declared_kind:
        try:
            bind_sources(snapshot, candidate, [{**current, "source": {"kind": declared_kind, **old_binding}}])
        except SupplementReceiptError as error:
            if error.reason == "CONFIRMED_PARTICIPANT_SOURCE_REQUIRED":
                return
        raise SupplementReceiptError(f"{pointer}/source/kind", "TECHNICAL_CORRECTION_CHANGED_SOURCE_KIND")
    changed = {field for field, value in old_binding.items() if source.get(field) != value}
    if not changed:
        return
    probes = [{**source, **old_binding}, *({**source, field: old_binding[field]} for field in sorted(changed))]
    for probe in probes:
        try:
            bind_sources(snapshot, candidate, [{**current, "source": probe}])
        except SupplementReceiptError:
            continue
        field = min(field for field in changed if probe.get(field) != source.get(field))
        raise SupplementReceiptError(f"{pointer}/source/{field}", "TECHNICAL_CORRECTION_CHANGED_UNRELATED_FIELD")


_FACT_TOKENS = re.compile(r"[+-]?\d+(?:[.,]\d+)*|[^\W\d_]+|[%‰°№+=<>≤≥±/]")


def _fact_words(text):
    # This comparison is solely for detecting a retained fact, including when
    # typography changed. Binding the submitted receipt always uses literal text.
    return " " + " ".join(_FACT_TOKENS.findall(text.casefold().replace("−", "-"))) + " "


def _receipt_facts(row):
    quotes = (row["quote"], row["source"].get("quote", ""))
    return tuple(words for quote in quotes if (words := _fact_words(quote)).strip())


def _facts_retained(candidate, previous_rows):
    texts = [_fact_words(value) for entries in _material_index(candidate).values()
             for value in entries if isinstance(value, str)]
    for index, row in enumerate(previous_rows):
        facts = _receipt_facts(row)
        if any(fact in text for text in texts for fact in facts):
            yield index, row["key"], facts


def required_repair_supplement_keys(final_candidate, previous_rows, new_rows):
    """Identify the missing stable keys the technical correction may restore."""
    present = {row.get("key") for row in new_rows if isinstance(row, dict) and isinstance(row.get("key"), str)}
    return {key for _, key, _ in _facts_retained(final_candidate, previous_rows) if key not in present}


def validate_repair_supplements(snapshot, final_candidate, previous_rows, new_rows):
    """Keep a literally bound receipt and stable key for each retained fact."""
    if not strict_contract(snapshot) or not previous_rows:
        return
    retained = {row["key"]: row for row in new_rows}
    for index, key, facts in _facts_retained(final_candidate, previous_rows):
        current = retained.get(key)
        cited = _fact_words(current["quote"]) if current is not None else ""
        if any(fact in cited for fact in facts):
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
