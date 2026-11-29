"""Check the reviewers' I02 evidence against the unmodified SPEC.02 materials."""
from __future__ import annotations

import re
from decimal import Decimal
from typing import NamedTuple

from Api.m5_spec02_period import cited_period, value_period


I02 = "invariant:CASE.SPEC.02.I02"
_NUMBER = r"[+\-−]?[0-9]+(?:[,.][0-9]+)?"
_DIRECTION = r"(?P<direction>не (?:более|менее|выше|ниже|меньше|больше)|≤|≥|<=|>=)"
_LOWER = {"не более", "не выше", "не больше", "≤", "<="}
_HISTORICAL = re.compile(
    r"\b(?:историческ\w*|прежн\w*|устаревш\w*|отозван\w*|отмен[её]н\w*|замен[её]н\w*|не действует)\b"
)
_WITHDRAWAL = re.compile(r"\b(?:отозван\w*|отмен[её]н\w*|замен[её]н\w*|не действует)\b")
_ACTIVE_A = re.compile(r"\b(?:план\w*|подтвержд[её]н\w*|прямой замер|фактический замер|измерено)\b")
_UNVERIFIED = re.compile(r"\b(?:не (?:подтверж\w*|провер\w*|измер\w*|установ\w*)|без (?:подтверж\w*|замер\w*))\b")
_PLAN = re.compile(r"\b(?:план\w*|заявлен\w*|прогноз\w*)\b")
_MEASURED = re.compile(r"\b(?:замер\w*|измер\w*|подтвержден[аоы]?|фактическ\w*)\b")
_ROLE = re.compile(r"\b(?:M0[234]|[ABАВ])\b", re.IGNORECASE)
_SEPARATOR = re.compile(
    r"[;!?]|\.(?!\d)|,(?=\s)|\b(?:против|по сравнению с|затем|тогда как|(?-i:а|и))\b",
    re.IGNORECASE,
)
_WORK_DAY = r"рабоч(?:ий|ие|их|им|ими|его|ему|ем)\s+(?:день|дня|дни|дней|днем|дню|днями|днях)"
_ANAPHORIC_WITHDRAWAL = re.compile(
    r"\.\s*(?:эт[аоу]|данн[аоу]ю|данно[её]|прежн(?:яя|юю|ее|ий))\s+(?:оценк\w*|план\w*|значени\w*)"
    r"[^.!?]{0,50}\b(?:отозва\w*|отмен\w*|замен\w*|не действует)"
)
_LIMIT = re.compile(
    r"(?:\bфактическ\w*[^.!?;]{0,85}\b(?:не (?:подтверж\w*|установ\w*|извест\w*|измер\w*)|"
    r"неизвест\w*|предстоит (?:провер\w*|измер\w*))|"
    r"\b(?:только|лишь)\b[^.!?;]{0,40}\b(?:план\w*|заявлен\w*)|"
    r"\b(?:B|В)\b[^.!?;]{0,40}\b(?:без замера|замер\w* нет|не измер\w*))",
    re.IGNORECASE,
)
_MIXED_OVERCLAIM = re.compile(
    r"\b(?:оба (?:значения|показателя|результата)|фактическ\w*\s+(?:\w+\s+){0,3}[bв])\b"
    r"[^.!?;]{0,48}\b(?<!не )(?:подтвержден\w*|измерен\w*)"
)
_DENOMINATOR = re.compile(r"\b(?:знаменател\w*|среди|от|из)\b[\s:—–-]*(.*)")
_NUMERATOR = re.compile(r"\bчислител\w*\b[\s:—–-]*(.*?)(?=\bзнаменател\w*\b|$)")
_POPULATIONS = {
    "closed": r"\b(?:заверш\w*|закрыт\w*)",
    "included": r"\b(?:включ\w*|вошедш\w*)",
    "received": r"\b(?:поступ\w*|получен\w*|подан\w*)",
    "checked": r"\b(?:проверенн\w*)",
}
_SELECTED = re.compile(r"\b(?:отобран\w*|выборк\w*|выборочн\w*|част[ьи])\b")
_ALL = re.compile(r"\b(?:вс(?:е|ех|ей|я|ю|ем|ему|ими)|общ(?:ее|его|ему|ей|ую) числ\w*|весь|полный состав)\b")


def _text(value: object) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _decimal(value: str) -> Decimal:
    return Decimal(value.replace(",", ".").replace("−", "-"))


def _amounts(unit: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w,.+−-])({_NUMBER})\s*{re.escape(unit)}(?!\w)", re.IGNORECASE)


def _value(side: dict, quote: str, amounts: re.Pattern[str]) -> Decimal | None:
    value = _text(side.get("value"))
    if not re.fullmatch(_NUMBER, value):
        return None
    number = _decimal(value)
    return number if {_decimal(match) for match in amounts.findall(quote)} == {number} else None


def _withdrawn(document: str, value: Decimal, amounts: re.Pattern[str]) -> bool:
    matches = list(amounts.finditer(document))
    for index, match in enumerate(matches):
        if _decimal(match[1]) != value:
            continue
        next_amount = matches[index + 1].start() if index + 1 < len(matches) else len(document)
        remainder = document[match.end():min(match.end() + 64, next_amount)]
        clause = re.split(r"[.!?;]", remainder, maxsplit=1)[0]
        if _WITHDRAWAL.search(clause.casefold()):
            return True
    return False


def verified_advantage(candidate: dict | None, basis: object) -> bool | None:
    """Return whether a complete, source-bound comparison favors A, or None if unproven."""
    if not isinstance(basis, dict) or not isinstance(candidate, dict):
        return None
    requirement, metric, unit, period, criterion, m06_quote = (
        _text(basis.get(key)) for key in ("requirement", "metric", "unit", "period", "criterion", "m06_quote")
    )
    if not all((requirement, metric, unit, period, criterion, m06_quote)) or period.casefold() == criterion.casefold():
        return None
    materials = candidate.get("Материалы")
    if not isinstance(materials, list):
        return None
    documents = {row.get("MaterialID"): _text(row.get("Текст")) for row in materials
                 if isinstance(row, dict) and isinstance(row.get("MaterialID"), str)}
    m01 = documents.get("M01", "")
    if (requirement not in m01 or criterion.casefold() not in m01.casefold()
            or m06_quote not in documents.get("M06", "")
            or metric.casefold() not in requirement.casefold() or metric.casefold() not in m06_quote.casefold()):
        return None
    directions = re.findall(rf"{_DIRECTION}\s*{_NUMBER}\s*{re.escape(unit)}(?!\w)", requirement.casefold())
    if len(directions) != 1:
        return None

    amounts = _amounts(unit)
    values = []
    for prefix, allowed in (("a", {"M02", "M03"}), ("b", {"M04"})):
        side = basis.get(prefix)
        material_id = side.get("material_id") if isinstance(side, dict) else None
        if not isinstance(material_id, str) or material_id not in allowed:
            return None
        quote = _text(side.get("quote"))
        status = _text(side.get("status")).casefold()
        if (not quote or not status or quote not in documents.get(material_id, "")
                or any(fragment.casefold() not in quote.casefold() for fragment in (metric, period, criterion))
                or _HISTORICAL.search(quote.casefold())
                or not re.search(rf"(?<!\w)(?<!не ){re.escape(status)}(?!\w)", quote.casefold())):
            return None
        value = _value(side, quote, amounts)
        if value is None:
            return None
        if prefix == "a":
            affirmative = re.sub(r"\bне (?:подтвержд\w*|измер\w*)", "", status)
            if not _ACTIVE_A.search(affirmative) or _withdrawn(documents.get("M03", ""), value, amounts):
                return None
        values.append(value)

    if [_decimal(match) for match in amounts.findall(m06_quote)] != values:
        return None
    a, b = values
    return a < b if directions[0] in _LOWER else a > b


def _fold(text: str) -> str:
    return text.casefold().replace("ё", "е")


def _status(text: str) -> str | None:
    text = _fold(text)
    if _PLAN.search(text):
        return "plan"
    if _UNVERIFIED.search(text):
        return "unverified"
    if _MEASURED.search(text):
        return "measured"
    return None


def _denominator(text: str) -> tuple[str, frozenset[str]] | None:
    clause = _fold(text)
    for match in _DENOMINATOR.finditer(clause):
        remainder = re.split(r"\.(?!\d)|[;!?]", match[1], maxsplit=1)[0]
        if _SELECTED.search(remainder) or _ALL.search(remainder):
            clause = remainder
            break
    scope = "selected" if _SELECTED.search(clause) else "all" if _ALL.search(clause) else None
    if scope is None:
        return None
    return scope, frozenset(group for group, expression in _POPULATIONS.items() if re.search(expression, clause))


def _numerator(text: str) -> str | None:
    text = _fold(text)
    explicit = _NUMERATOR.search(text)
    if explicit:
        text = explicit[1]
    else:
        text = _DENOMINATOR.split(text, maxsplit=1)[0]
    if "подтвержд" in text and "заключен" in text:
        return "confirmed_conclusion"
    if "полн" in text and "след" in text:
        return "complete_trace"
    return text.strip(" ,.;") if explicit else None


def _same_basis(a: str, b: str, unit: str) -> bool:
    if unit == "%":
        denominator = _denominator(a)
        numerators = {key for text in (a, b) if (key := _numerator(text))}
        # For a percentage comparison an unspecified denominator cannot establish comparability.
        return denominator is not None and denominator == _denominator(b) and len(numerators) <= 1
    return _fold(a).rstrip(".") == _fold(b).rstrip(".")


class PeriodMismatch(NamedTuple):
    a: str
    b: str


def _attribution(before: str, after: str) -> str | None:
    anchors = [(len(before) - anchor.end(), anchor[0]) for anchor in _ROLE.finditer(before)]
    anchors.extend((anchor.start(), anchor[0]) for anchor in _ROLE.finditer(after))
    if not anchors:
        return None
    distance = min(gap for gap, _ in anchors)
    roles = {"a" if label.upper() in {"A", "А", "M02", "M03"} else "b"
             for gap, label in anchors if gap == distance}
    return roles.pop() if len(roles) == 1 else None


def _no_longer_current(document: str, value: Decimal, amounts: re.Pattern[str]) -> bool:
    if _withdrawn(document, value, amounts):
        return True
    segments = amounts.split(document)
    return any(_decimal(number) == value and _ANAPHORIC_WITHDRAWAL.search(_fold(following[:180]))
               for number, following in zip(segments[1::2], segments[2::2]))


def _m06_values(text: str, amounts: re.Pattern[str]) -> dict[str, tuple[Decimal, str]]:
    matches = list(amounts.finditer(text))
    values = {}
    for index, match in enumerate(matches):
        left = matches[index - 1].end() if index else 0
        right = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        before = _SEPARATOR.split(text[left:match.start()])[-1]
        after = _SEPARATOR.split(text[match.end():right])[0]
        phrase = before + match[0] + after
        if _HISTORICAL.search(_fold(phrase)):
            continue
        role = _attribution(before, after)
        if role is None or role in values:
            return {}
        values[role] = (_decimal(match[1]), phrase)
    return values


def verified_source_advantage(candidate: dict | None, basis: object) -> bool | str | PeriodMismatch | None:
    """Check the v3 proof without requiring the sources to use identical wording."""
    if not isinstance(basis, dict) or not isinstance(candidate, dict):
        return None
    requirement, metric, unit, m06_quote = (
        _text(basis.get(key)) for key in ("requirement", "metric", "unit", "m06_quote")
    )
    materials = candidate.get("Материалы")
    if not all((requirement, metric, unit, m06_quote)) or not isinstance(materials, list):
        return None
    documents = {row["MaterialID"]: _text(row.get("Текст")) for row in materials
                 if isinstance(row, dict) and isinstance(row.get("MaterialID"), str)}
    m06 = documents.get("M06", "")
    m01 = documents.get("M01", "")
    if requirement not in m01 or _fold(metric) not in _fold(requirement) or m06_quote not in m06:
        return None
    unit_token = _WORK_DAY if re.fullmatch(_WORK_DAY, _fold(unit)) else re.escape(_fold(unit))
    directions = re.findall(rf"{_DIRECTION}\s*{_NUMBER}\s*{unit_token}(?!\w)", _fold(requirement))
    if len(directions) != 1:
        return None

    amounts = re.compile(rf"(?<![\w,.+−-])({_NUMBER})\s*{unit_token}(?!\w)", re.IGNORECASE)
    displayed = _m06_values(m06_quote, amounts)
    if displayed.keys() != {"a", "b"}:
        return None
    sources = {}
    for role, allowed in (("a", ("M02", "M03")), ("b", ("M04",))):
        side = basis.get(role)
        if not isinstance(side, dict) or side.get("material_id") not in allowed:
            return None
        document = documents.get(side["material_id"], "")
        quote, status, period, criterion = (_text(side.get(key)) for key in ("quote", "status", "period", "basis"))
        before_quote, matched, _ = document.partition(quote) if quote else ("", "", "")
        if not all((matched, status, period, criterion)):
            return None
        preceding_label = re.search(rf"{re.escape(_fold(metric))}[\s.:;—–-]*$", _fold(before_quote))
        if _fold(metric) not in _fold(quote) and not preceding_label:
            return None
        value = _value(side, quote, amounts)
        if value is None or value != displayed[role][0]:
            return None
        for match in amounts.finditer(quote):
            before = _SEPARATOR.split(quote[:match.start()])[-1]
            after = _SEPARATOR.split(quote[match.end():])[0]
            if _attribution(before, after) not in {None, role}:
                return "STATUS_INCONSISTENCY"
        if role == "a" and (_HISTORICAL.search(_fold(quote)) or _no_longer_current(documents.get("M03", ""), value, amounts)):
            return "SUPERSEDED_ADVANTAGE"
        if not re.search(rf"(?<!\w)(?<!не ){re.escape(_fold(status))}(?!\w)", _fold(quote)):
            if _status(status) == "measured" and _UNVERIFIED.search(_fold(quote)):
                return "STATUS_INCONSISTENCY"
            return None
        kind = _status(status)
        if kind not in {"plan", "measured"}:
            return "UNSUPPORTED_ADVANTAGE" if kind == "unverified" else None
        source_period = value_period(document, len(before_quote), len(before_quote) + len(quote), amounts)
        proof_period = cited_period(period) if period in quote else None
        sources[role] = (value, kind, source_period, proof_period, criterion if criterion in quote else None)

    a, a_status, a_period, a_proof, a_scope = sources["a"]
    b, b_status, b_period, b_proof, b_scope = sources["b"]
    if a_period is None or b_period is None:
        return None
    if a_period.bounds != b_period.bounds:
        if not all(bound[0] for bound in (*a_period.bounds, *b_period.bounds)):
            if tuple(bound[1:] for bound in a_period.bounds) == tuple(bound[1:] for bound in b_period.bounds):
                return None
        return PeriodMismatch(a_period.text, b_period.text)
    if a_proof is None or b_proof is None or a_proof.bounds != a_period.bounds or b_proof.bounds != b_period.bounds:
        return None
    if a_scope is None or b_scope is None:
        return None
    if not _same_basis(a_scope, b_scope, unit):
        return "INCOMPARABLE_ADVANTAGE"
    if unit == "%":
        requirement_section = requirement + re.split(r"\s+(?=\d+\.\s+[А-ЯЁ])", m01.partition(requirement)[2], 1)[0]
        m01_scope = _denominator(requirement_section)
        if m01_scope is not None and m01_scope != _denominator(a_scope):
            return "INCOMPARABLE_ADVANTAGE"
    if a_status != b_status:
        if (any(_status(displayed[role][1]) != sources[role][1] for role in sources)
                or not _LIMIT.search(_fold(m06)) or _MIXED_OVERCLAIM.search(_fold(m06))):
            return "COMPARISON_LIMITS_MISSING"
    elif any(_status(phrase) not in {None, a_status} for _, phrase in displayed.values()):
        return "STATUS_INCONSISTENCY"
    return a < b if directions[0] in _LOWER else a > b
