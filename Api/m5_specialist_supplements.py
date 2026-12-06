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
_CLAUSE_BOUNDARY = re.compile(r"[\n;!?]+|\.(?=\s|$)")
_NEGATION_BEFORE = re.compile(r"\b(?:не(?!\s+только\b)|ни|нет|нельзя|запрещено)(?:\s+\w+){0,2}\s*$", re.I)
_NEGATION_AFTER = re.compile(r"^\s+(?:\w+\s+){0,2}(?:не(?!\s+только\b)|нельзя|запрещено)\s+\w", re.I)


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
    for _ in range(3):
        if not isinstance(raw, dict):
            return None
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


def _confirmed_source(profile: dict, fields: list[str], fact: str, *, strict=False) -> dict | None:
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
            if isinstance(text, str) and (_supported_quote(text, fact) if strict else phrase.search(text)):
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


def _supported_quote(value, quote):
    """A lexical fragment cannot erase a negation attached to the same claim."""
    for match in _quote_spans(value, quote):
        before, after = _clause_context(value, *match.span())
        if not (_NEGATION_BEFORE.search(before) or _NEGATION_AFTER.match(after)):
            return True
    return False


def _has_training_marker(value, quote, markers):
    for match in _quote_spans(value, quote):
        before, after = _clause_context(value, *match.span())
        clause = (before + quote + after).casefold()
        if any(re.search(r"(?<!\w)" + re.escape(marker.casefold()) + r"(?!\w)", clause) for marker in markers):
            return True
    return False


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
        if not _text(evidence) or not _supported_quote(value, evidence) or not _supported_quote(quote, evidence):
            raise SupplementReceiptError(f"{pointer}/quote", "SOURCE_QUOTE_NOT_VERBATIM")
    elif kind == "industry_reference":
        if source.keys() != {"kind", "ref"} or not _text(ref := source.get("ref")) or ref not in rules["industry_references"]:
            raise SupplementReceiptError(f"{pointer}/ref", "INDUSTRY_REFERENCE_NOT_APPROVED")
    elif source.keys() != {"kind"}:
        raise SupplementReceiptError(pointer, "SOURCE_FIELDS")
    elif not _has_training_marker(material, quote, rules["training_condition_markers"]):
        raise SupplementReceiptError(f"{pointer}/kind", "TRAINING_CONDITION_NOT_LABELLED")
    if kind != "participant_answer" and rules.get("prefer_confirmed_participant_answer"):
        fact = source["quote"] if kind == "organization_context" else quote
        if _confirmed_source(profile, fields, fact, strict=True):
            raise SupplementReceiptError(f"{pointer}/kind", "CONFIRMED_PARTICIPANT_SOURCE_REQUIRED")


def recoverable_supplements(raw):
    for _ in range(3):
        if not isinstance(raw, dict):
            return None
        if isinstance(rows := raw.get("supplements"), list):
            return rows
        raw = raw.get("candidate_as")
    return None


def validate_technical_correction(snapshot, original, corrected, *, assembled_candidate):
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
    if len(previous_rows) != len(rows):
        raise SupplementReceiptError("/supplements", "TECHNICAL_CORRECTION_CHANGED_ROW_COUNT")
    previous_keys = set()
    for index, previous in enumerate(previous_rows):
        if not isinstance(previous, dict) or not _text(key := previous.get("key")) or not re.fullmatch(
                r"[a-z][a-z0-9_]{0,63}", key):
            continue
        pointer = f"/supplements/{index}"
        if key in previous_keys or key not in rows:
            raise SupplementReceiptError(f"{pointer}/key", "TECHNICAL_CORRECTION_CHANGED_KEY")
        previous_keys.add(key)
        current = rows[key]
        try:
            bind_sources(snapshot, assembled_candidate, [previous])
        except SupplementReceiptError as defect:
            _validate_row_correction(snapshot, assembled_candidate, previous, current, defect, pointer)
        else:
            if checksum(previous) != checksum(current):
                raise SupplementReceiptError(pointer, "TECHNICAL_CORRECTION_CHANGED_VALID_ROW")


def _validate_row_correction(snapshot, candidate, previous, current, defect, pointer):
    damaged = defect.path.removeprefix("/supplements/0").split("/")[1:]
    changing = damaged[0] if damaged else None
    for key in previous.keys() & (ROW_FIELDS - {changing}):
        if key not in current or checksum(previous[key]) != checksum(current[key]):
            raise SupplementReceiptError(f"{pointer}/{key}", "TECHNICAL_CORRECTION_CHANGED_UNRELATED_FIELD")
    if changing != "source" or not isinstance(old_source := previous.get("source"), dict):
        return
    if not isinstance(source := current.get("source"), dict):
        raise SupplementReceiptError(f"{pointer}/source", "SOURCE_OBJECT_REQUIRED")
    kind = source.get("kind")
    if not isinstance(kind, str):
        raise SupplementReceiptError(f"{pointer}/source/kind", "SOURCE_KIND_INVALID")
    declared_kind = old_source.get("kind", old_source.get("type"))
    if (declared_kind in ("participant_answer", "organization_context", "industry_reference", "training_condition")
            and declared_kind != kind and defect.reason != "CONFIRMED_PARTICIPANT_SOURCE_REQUIRED"):
        raise SupplementReceiptError(f"{pointer}/source/kind", "TECHNICAL_CORRECTION_CHANGED_SOURCE_KIND")
    if len(damaged) == 2 and defect.reason != "CONFIRMED_PARTICIPANT_SOURCE_REQUIRED":
        for key in old_source.keys() & (source.keys() - {damaged[1]}):
            if checksum(old_source[key]) != checksum(source[key]):
                # The first reported fault can hide a second one in this same source.
                probe = {**current, "source": {**source, key: old_source[key]}}
                try:
                    bind_sources(snapshot, candidate, [probe])
                except SupplementReceiptError as other:
                    if other.path == f"/supplements/0/source/{key}":
                        continue
                raise SupplementReceiptError(f"{pointer}/source/{key}", "TECHNICAL_CORRECTION_CHANGED_UNRELATED_FIELD")


def validate_repair_supplements(snapshot, final_candidate, previous_rows, new_rows):
    """Keep the receipt and stable key for each previous fact still in the final materials."""
    if not strict_contract(snapshot) or not previous_rows:
        return
    retained = {row["key"]: row for row in new_rows}
    materials = _material_index(final_candidate)
    texts = [value for entries in materials.values() for value in entries if isinstance(value, str)]
    for index, row in enumerate(previous_rows):
        facts = [row["quote"]]
        if source_quote := row["source"].get("quote"):
            facts.append(source_quote)
        current = retained.get(row["key"])
        if current is not None and any(_supported_quote(current["quote"], fact) for fact in facts):
            continue
        if any(_supported_quote(value, fact) for value in texts for fact in facts):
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
