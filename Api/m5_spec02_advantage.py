"""Check the reviewers' I02 evidence against the unmodified SPEC.02 materials."""
from __future__ import annotations

import re
from decimal import Decimal
from typing import NamedTuple

from Api.m5_spec02_period import DatedPeriod, PeriodConflict, cited_period, document_date, value_period, without_periods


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
_ROLE = re.compile(
    r"\b([Mm]0[234]|[AaBb])\b"
    r"|\b(?i:вариант(?:а|у|ом|е)?|у|для|по|план|замер|показател(?:ь|и)|сторон[аыуе])\s+([АВ])\b"
    r"|\b([АВ])(?=\s*[:=])"
)
_A_LABELS = {"A", "А", "M02", "M03"}
_SEPARATOR = re.compile(
    r"[;!?]|\.(?!\d)|,(?=\s)|\b(?:против|по сравнению с|затем|тогда как|(?-i:а|и))\b",
    re.IGNORECASE,
)
_WORK_DAY = r"рабоч(?:ий|ие|их|им|ими|его|ему|ем)\s+(?:день|дня|дни|дней|днем|дню|днями|днях)"
_PERCENT_UNIT = r"(?:%|процент(?:а|ов)?)"
_PERCENT = rf"{_PERCENT_UNIT}(?!\s+(?:пункт\w*|п\.\s*п\.))"
_COMPARISON_AMOUNT = re.compile(rf"(?<![\w,.+−-])({_NUMBER})\s*(?:{_PERCENT}|{_WORK_DAY})(?!\w)", re.IGNORECASE)
_CLAUSE_END = re.compile(r"[;!?]|\.(?!\d)")
_ARGUMENT_USE = re.compile(
    r"\b(?:по-прежнему|все еще|сохраня\w* преимуществ\w*|доказыва\w*|обосновыва\w*|"
    r"(?:подтвержда\w*|показыва\w*|дает) преимуществ\w*|основани\w* для|еще один довод|"
    r"выше|ниже|лучше|предпочтитель\w*|превосход\w*)\b"
)
_NEGATED_ARGUMENT = re.compile(r"\b(?:не (?:доказыва\w*|подтвержда\w*|обосновыва\w*)|"
                               r"не (?:основание|довод)|нельзя (?:учитывать|использовать)|больше не действует)\b")
_STATUS_FIELD = re.compile(r"\bстатус(?:\s+значения)?\s*[:—–-]", re.IGNORECASE)
_ROW_STATUS = re.compile(r"\(([^()]+)\)|\bстатус(?:\s+значения)?\s*[:—–-]\s*([^;.!?]+)", re.IGNORECASE)
_DECLARED_M06_STATUS = re.compile(
    r"\bу\s+([ABАВ])\s+(подтвержд[её]нный\s+(?:прямой\s+)?замер|"
    r"фактический\s+замер|плановое\s+значение|заявленный\s+план)(?=\s*(?:[,;.!?]|$))",
    re.IGNORECASE,
)
_CONFIRMED_MEASUREMENT = re.compile(
    r"(?<!не )(?<!без )\b(?:подтвержденн\w*\s+(?:прямой\s+)?(?:замер\w*|измерени\w*)|"
    r"фактический замер|(?:статус:\s*|проведен\s+)прямой замер)\b"
)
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
_DENOMINATOR = re.compile(r"\bзнаменател\w*\b[\s:—–=-]+([^;!?()]+)", re.IGNORECASE)
_NUMERATOR = re.compile(r"\bчислител\w*\b[\s:—–=-]+([^;!?()]+)", re.IGNORECASE)
_INCOMPLETE_SET = re.compile(r"\b(?:неполн\w*|не полн\w*|без полн\w*)\s+комплект\w*")
_COMPLETENESS_SHORTHAND = re.compile(r"(?:заявк\w*\s+)?с\s+(?:не\s*)?полн\w*\s+комплект\w*")
_DIVISION = re.compile(r"\s+(?:/|делится на|под[её]лен\w* на)\s+", re.IGNORECASE)
_GROUP = re.compile(r"\b(?:среди|от|из)\s+([^;!?()]+)", re.IGNORECASE)
_APPLICATION = r"\b(?:заявк\w*|заявок)\b"
_POPULATIONS = {
    "closed": r"\b(?:заверш\w*|закрыт\w*)",
    "included": r"\b(?:включ\w*|вошедш\w*)",
    "received": r"\b(?:поступ\w*|получен\w*|подан\w*)",
    "checked": r"\b(?:проверенн\w*|прошедш\w*\s+проверк\w*)",
    "accepted": r"\bпринят\w*\s+(?:(?:все\w*|заявк\w*|заявок)\s+)?(?:в|к)\s+проверк\w*",
}
_SELECTED = re.compile(r"\b(?:отобран\w*|выборк\w*|выборочн\w*|част[ьи])\b")
_GROUP_WORDS = re.compile(
    rf"{_APPLICATION}|\b(?:за (?:указанн\w* |тот же |этот )?период\w*|для сверк\w*|для проверк\w*|"
    r"проверк\w*|вс(?:е|ех|ей|я|ю|ем|ему|ими)|весь|общ\w*|числ\w*|количеств\w*|"
    r"отобран\w*|выборк\w*|выборочн\w*|част[ьи]|поток\w*|сери[яиюе]|в|во|на|за|по|из)\b"
)
_GEOGRAPHY = {
    "branch": r"\bфилиал\w*\b",
    "organization": r"\bорганизаци\w*\b",
}
_HEADING_GEOGRAPHY = re.compile(r"\b(?:филиал\w*|организаци\w*)(?:\s+(?:№\s*\d+|«[^»]+»))?")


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


def same_percentage_values(previous: dict, current: dict) -> bool:
    """Recognize the same proposed pair across percent spelling and decimal formatting."""
    return (all(re.fullmatch(_PERCENT_UNIT, _fold(_text(proof.get("unit")))) for proof in (previous, current))
            and _fold(previous["metric"]) == _fold(current["metric"])
            and all(_decimal(previous[side]["value"]) == _decimal(current[side]["value"]) for side in ("a", "b")))


def has_confirmed_measurement(text: object) -> bool:
    return bool(_CONFIRMED_MEASUREMENT.search(_fold(_text(text))))


def _metric_label(text: str) -> str:
    first, _, rest = _fold(text).partition(" ")
    inflections = {"доля": r"дол[яиею]", "полнота": r"полнот[аыуе]"}
    if rest and first in inflections:
        return rf"\b{inflections[first]}\s+{re.escape(rest)}\b"
    return rf"\b{re.escape(_fold(text))}\b"


def _status(text: str) -> str | None:
    text = re.split(r"[;,]\s*(?:заменяет|вместо|прежн\w*\b)", _fold(text), maxsplit=1)[0]
    if _PLAN.search(text):
        return "plan"
    if _UNVERIFIED.search(text):
        return "unverified"
    if _MEASURED.search(text):
        return "measured"
    return None


class FormulaTerm(NamedTuple):
    text: str
    meaning: str | tuple


class Denominator(NamedTuple):
    scope: str
    events: frozenset[str]
    geography: frozenset[str]
    qualifiers: tuple[str, ...]


def _denominator(text: str) -> Denominator | None:
    text = _fold(text)
    if not re.search(_APPLICATION, text):
        return None
    scope = "selected" if _SELECTED.search(text) else "whole"
    population = frozenset(kind for kind, pattern in _POPULATIONS.items() if re.search(pattern, text))
    geography = frozenset(kind for kind, pattern in _GEOGRAPHY.items() if re.search(pattern, text))
    remainder = re.split(r",?\s+(?:умноженн\w*|умножить) на\b", without_periods(text), maxsplit=1)[0]
    for pattern in (*_POPULATIONS.values(), *_GEOGRAPHY.values()):
        remainder = re.sub(pattern, " ", remainder)
    qualifiers = tuple(re.findall(r"\w+", _GROUP_WORDS.sub(" ", remainder)))
    return Denominator(scope, population, geography, qualifiers)


def _numerator(text: str, metric: str = "") -> str | None:
    text = _fold(text)
    confirmed_conclusions = "подтвержд" in text and "заключен" in text
    if (confirmed_conclusions or (_COMPLETENESS_SHORTHAND.fullmatch(text.strip(" .")) and metric
                                  and _numerator(metric) == "complete_conclusions")):
        if _INCOMPLETE_SET.search(text):
            return "incomplete_conclusions"
        return "complete_conclusions" if "комплект" in text else "confirmed_conclusion"
    if "полн" in text and "след" in text:
        return "complete_trace"
    if "повтор" in text and "независим" in text:
        return "independent_recheck"
    return None


def _unique_term(phrases, interpretation) -> FormulaTerm | None:
    terms = [FormulaTerm(phrase, meaning) for phrase in phrases if (meaning := interpretation(phrase)) is not None]
    return terms[0] if len({term.meaning for term in terms}) == 1 else None


def _formula(fields: tuple[str, ...], metric: str, heading: str = "") -> tuple[FormulaTerm | None, FormulaTerm | None]:
    clauses = [clause.strip() for field in fields
               for clause in re.split(r"[;!?()]|\.(?!\d)|,\s*(?=знаменатель\b)", field, flags=re.IGNORECASE)
               if clause.strip()]
    explicit_n = [match[1].strip() for clause in clauses for match in _NUMERATOR.finditer(clause)]
    explicit_d = [match[1].strip() for clause in clauses for match in _DENOMINATOR.finditer(clause)]
    ratios = [parts for clause in clauses if len(parts := _DIVISION.split(clause, maxsplit=1)) == 2]
    groups = [m[1].strip() for clause in clauses for m in _GROUP.finditer(clause)]
    denominator = _unique_term(explicit_d or [parts[1] for parts in ratios] or groups, _denominator)
    if denominator and not denominator.meaning.geography and (coverage := _HEADING_GEOGRAPHY.search(_fold(heading))):
        suffix = heading[coverage.start():coverage.end()]
        text = f"{denominator.text} ({suffix})"
        denominator = FormulaTerm(text, _denominator(text))
    if explicit_n:
        numerator = _unique_term(explicit_n, lambda phrase: _numerator(phrase, metric) or _fold(phrase).strip())
    else:
        numerator = _unique_term([parts[0] for parts in ratios] or [metric], _numerator)
    return numerator, denominator


class PeriodMismatch(NamedTuple):
    a: str
    b: str


class SourcePeriodConflict(NamedTuple):
    material_id: str
    period: PeriodConflict


class SourceBasisMissing(NamedTuple):
    side: str
    material_id: str
    parts: tuple[str, ...]


class SourceBasisMismatch(NamedTuple):
    component: str
    sources: dict[str, str]
    missing_period_event: tuple[str, ...] = ()


class ReviewBasisIssue(NamedTuple):
    field: str
    reason: str


class AdditionalArgument(NamedTuple):
    quote: str
    superseded: bool


class QuantityRecord(NamedTuple):
    period: DatedPeriod
    quote: str
    status: str


SourceAdvantage = (bool | str | PeriodMismatch | SourcePeriodConflict | SourceBasisMissing | SourceBasisMismatch
                   | ReviewBasisIssue | AdditionalArgument | None)


def _role_anchors(text: str):
    for anchor in _ROLE.finditer(text):
        group = anchor.lastindex
        yield anchor.start(group), anchor.end(group), "a" if anchor[group].upper() in _A_LABELS else "b"


def _attribution(before: str, after: str) -> str | None:
    anchors = [(len(before) - end, role) for _, end, role in _role_anchors(before)]
    anchors.extend((start, role) for start, _, role in _role_anchors(after))
    if not anchors:
        return None
    distance = min(gap for gap, _ in anchors)
    roles = {role for gap, role in anchors if gap == distance}
    return roles.pop() if len(roles) == 1 else None


def _status_fragment(status: str) -> re.Pattern:
    return re.compile(rf"(?<!\w)(?<!не )(?<!без ){re.escape(_fold(status))}(?!\w)")


def _status_supports_value(document: str, status_quote: str, status: str, role: str,
                           quote_start: int, quote: str, amounts: re.Pattern) -> bool:
    status_in_quote = _status_fragment(status).search(_fold(status_quote))
    if not status_quote or status_in_quote is None:
        return False
    for source in re.finditer(re.escape(status_quote), document):
        status_start = source.start() + status_in_quote.start()
        status_end = source.start() + status_in_quote.end()
        before = _SEPARATOR.split(document[:status_start])[-1]
        after = _SEPARATOR.split(document[status_end:])[0]
        if _attribution(before, after) not in {None, role}:
            continue
        for amount in amounts.finditer(quote):
            value_start, value_end = quote_start + amount.start(), quote_start + amount.end()
            between = (document[status_end:value_start] if status_end <= value_start
                       else document[value_end:status_start])
            if amounts.search(status_quote) and not (source.start() <= value_start < source.end()):
                continue
            other_status = any(between[marker.end():].strip() for marker in _STATUS_FIELD.finditer(between))
            if not amounts.search(between) and not other_status:
                return True
    return False


def _scoped_plan_quote(source: DatedPeriod | None, cited_status: str, status: str) -> str | None:
    if (not source or not source.heading or cited_status != source.heading
            or _status(source.heading) != "plan" or _status(status) != "plan"):
        return None
    for field in source.record[:-1]:
        if exact := _status_fragment(status).search(_fold(field)):
            return field[exact.start():exact.end()]
    return None


def _conflicting_status_scope(source: DatedPeriod, kind: str | None) -> bool:
    text = _fold(source.heading)
    if _HISTORICAL.search(text):
        return True
    if _CONFIRMED_MEASUREMENT.search(text):
        if kind != "measured" or _PLAN.search(text):
            return True
    if _PLAN.search(text) and kind != "plan":
        return True
    return bool(source.heading) and any(
        _status(fragment[1] or fragment[2]) not in {None, kind}
        for field in source.record[:-1]
        for fragment in _ROW_STATUS.finditer(field)
    )


def _repeated_plan_denominator(document: str, original: str, quote: str, metric: str,
                               amounts: re.Pattern, bounds: tuple) -> FormulaTerm | None:
    preceding, match, following = document.partition(quote)
    if not match or quote in following:
        return None
    record = value_period(document, len(preceding), len(preceding) + len(quote), amounts, source_text=original)
    if isinstance(record, DatedPeriod) and record.bounds == bounds:
        return _formula(record.record, metric, record.heading)[1]
    return None


def _no_longer_current(document: str, value: Decimal, amounts: re.Pattern[str], *, explicit_history: bool = False) -> bool:
    if _withdrawn(document, value, amounts):
        return True
    if explicit_history and any(
        _decimal(match[1]) == value
        and _HISTORICAL.search(_fold(_SEPARATOR.split(document[:match.start()])[-1]))
        for match in amounts.finditer(document)
    ):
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


def _quantity_records(source: str) -> list[QuantityRecord]:
    text = _text(source)
    records = []
    for amount in _COMPARISON_AMOUNT.finditer(text):
        period = value_period(text, amount.start(), amount.end(), _COMPARISON_AMOUNT, source_text=source)
        if not isinstance(period, DatedPeriod):
            continue
        record = ". ".join(part.strip() for part in period.record)
        status = _status(record)
        if status in {"measured", "plan"} and not _HISTORICAL.search(_fold(period.record[0])):
            records.append(QuantityRecord(period, record, status))
    return records


def premature_measurement(source: str) -> tuple[str, QuantityRecord] | None:
    authored = document_date(source)
    if authored:
        return next(((authored[0], record) for record in _quantity_records(source)
                     if record.status == "measured" and record.period.bounds[1][0]
                     and record.period.bounds[1] > authored[1]), None)
    return None


def unsupported_calendar_repair(original: str, replacement: str, initial_proposal: str) -> str | None:
    """A date correction may reuse a grounded record; changing the label cannot create one."""
    original_date = document_date(original)
    if original == replacement or original_date is None or not premature_measurement(original):
        return None
    replacement_date = document_date(replacement)
    proposal_date = document_date(initial_proposal)
    grounded = {
        record.quote for record in _quantity_records(initial_proposal)
        if record.status == "plan" or proposal_date and record.period.bounds[1] <= proposal_date[1]
    }
    grounded.update(
        record.quote for record in _quantity_records(original)
        if record.status == "plan" or record.period.bounds[1] <= original_date[1]
        or replacement_date == original_date
    )
    return next((record.quote for record in _quantity_records(replacement) if record.quote not in grounded), None)


def _additional_argument(m06: str, quote: str, amounts: re.Pattern[str], m03: str) -> AdditionalArgument | None:
    start = m06.index(quote)
    proof_amounts = {(start + match.start(), start + match.end()) for match in amounts.finditer(quote)
                     if not _HISTORICAL.search(_fold(_SEPARATOR.split(quote[:match.start()])[-1]
                                                     + _SEPARATOR.split(quote[match.end():])[0]))}
    boundaries = [0, *(match.end() for match in _CLAUSE_END.finditer(m06)), len(m06)]
    for left, right in zip(boundaries, boundaries[1:]):
        clause = m06[left:right]
        matches = {match.span(): match for pattern in (_COMPARISON_AMOUNT, amounts) for match in pattern.finditer(clause)}
        for match in matches.values():
            if (left + match.start(), left + match.end()) in proof_amounts:
                continue
            before = _SEPARATOR.split(clause[:match.start()])[-1]
            after = _SEPARATOR.split(clause[match.end():])[0]
            historical = _HISTORICAL.search(_fold(before + after))
            if historical and (not _ARGUMENT_USE.search(_fold(clause)) or _NEGATED_ARGUMENT.search(_fold(clause))):
                continue
            role = _attribution(before, after)
            superseded = role != "b" and _no_longer_current(m03, _decimal(match[1]), amounts, explicit_history=True)
            return AdditionalArgument(clause.strip(), superseded)
    return None


def verified_source_advantage(candidate: dict | None, basis: object, *, separate_status: bool = False,
                              entire_argument: bool = False,
                              scoped_status_quotes: dict[str, str] | None = None) -> SourceAdvantage:
    """Verify separately cited material evidence without changing the authored comparison."""
    if not isinstance(basis, dict) or not isinstance(candidate, dict):
        return None

    def proof_error(field: str, reason: str) -> ReviewBasisIssue | None:
        return ReviewBasisIssue(field, reason) if entire_argument else None

    requirement, metric, unit, m06_quote = (
        _text(basis.get(key)) for key in ("requirement", "metric", "unit", "m06_quote")
    )
    materials = candidate.get("Материалы")
    if not all((requirement, metric, unit, m06_quote)) or not isinstance(materials, list):
        return None
    originals = {row["MaterialID"]: row["Текст"] for row in materials if isinstance(row, dict)
                 and isinstance(row.get("MaterialID"), str) and isinstance(row.get("Текст"), str)}
    documents = {key: _text(text) for key, text in originals.items()}
    m06 = documents.get("M06", "")
    m01 = documents.get("M01", "")
    metric_label = _metric_label(metric)
    if m06_quote not in m06:
        return proof_error("m06_quote", "Цитата довода должна быть дословным фрагментом M06.")
    if requirement not in m01 or not re.search(metric_label, _fold(requirement)):
        return proof_error("requirement", "Основание должно дословно указывать требование M01 для выбранного показателя.")
    unit = _fold(unit)
    if re.fullmatch(_PERCENT_UNIT, unit):
        unit, unit_token = "%", _PERCENT
    else:
        unit_token = _WORK_DAY if re.fullmatch(_WORK_DAY, unit) else re.escape(unit)
    directions = re.findall(rf"{_DIRECTION}\s*{_NUMBER}\s*{unit_token}(?!\w)", _fold(requirement))
    if len(directions) != 1:
        return None

    amounts = re.compile(rf"(?<![\w,.+−-])({_NUMBER})\s*{unit_token}(?!\w)", re.IGNORECASE)
    displayed = _m06_values(m06_quote, amounts)
    if displayed.keys() != {"a", "b"}:
        return proof_error("m06_quote", "Цитата должна выделять одну пару действующих величин A и B из M06.")
    sources = {}
    for role, allowed in (("a", ("M02", "M03")), ("b", ("M04",))):
        side = basis.get(role)
        if not isinstance(side, dict) or side.get("material_id") not in allowed:
            return None
        document = documents.get(side["material_id"], "")
        quote, status, period, criterion = (_text(side.get(key)) for key in ("quote", "status", "period", "basis"))
        before_quote, matched, after_quote = document.partition(quote) if quote else ("", "", "")
        if not matched:
            return proof_error(f"{role}.quote", f"Запись показателя должна быть дословной цитатой {side['material_id']}.")
        if not status or not period:
            return proof_error(f"{role}.{'status' if not status else 'period'}", "Укажи статус и период этой величины.")
        if unit == "%" and quote in after_quote:
            return SourceBasisMissing(role.upper(), side["material_id"], ("запись с величиной и её базой",))
        preceding_label = re.search(rf"{metric_label}[\s.:;—–-]*$", _fold(before_quote))
        if not re.search(metric_label, _fold(quote)) and not preceding_label:
            return proof_error(f"{role}.quote", "Цитата должна относиться к указанному показателю.")
        value = _value(side, quote, amounts)
        if value is None or value != displayed[role][0]:
            return proof_error(f"{role}.value", "Величина должна совпадать в источнике и в доводе M06.")
        for match in amounts.finditer(quote):
            before = _SEPARATOR.split(quote[:match.start()])[-1]
            after = _SEPARATOR.split(quote[match.end():])[0]
            owner = _attribution(before, after)
            owners = {owner} if owner else {label for _, _, label in _role_anchors(quote)}
            if owners and role not in owners:
                return "STATUS_INCONSISTENCY"
        if role == "a" and (_HISTORICAL.search(_fold(quote)) or _no_longer_current(
            documents.get("M03", ""), value, amounts, explicit_history=entire_argument,
        )):
            return "SUPERSEDED_ADVANTAGE"
        kind = _status(status)
        source_period = value_period(document, len(before_quote), len(before_quote) + len(quote), amounts,
                                     source_text=originals[side["material_id"]])
        if isinstance(source_period, PeriodConflict):
            return SourcePeriodConflict(side["material_id"], source_period)
        if source_period:
            owners = {owner for _, _, owner in _role_anchors(source_period.heading)}
            if (owners and role not in owners) or _conflicting_status_scope(source_period, kind):
                return "STATUS_INCONSISTENCY"
        status_quote = _text(side.get("status_quote")) if separate_status else quote
        local_quote = _scoped_plan_quote(source_period, status_quote, status) if separate_status else None
        if separate_status:
            in_record = (not source_period or not source_period.heading or status_quote == source_period.heading
                         or any(status_quote.rstrip(".") in field for field in source_period.record))
            supported = in_record and _status_supports_value(
                document, local_quote or status_quote, status, role, len(before_quote), quote, amounts,
            )
        else:
            supported = _status_fragment(status).search(_fold(quote))
        if not supported:
            if kind == "measured" and _UNVERIFIED.search(_fold(status_quote)):
                return "STATUS_INCONSISTENCY"
            return proof_error(f"{role}.status_quote", "Цитата должна устанавливать статус именно этой величины.")
        if kind not in {"plan", "measured"}:
            return "UNSUPPORTED_ADVANTAGE" if kind == "unverified" else None
        if local_quote and scoped_status_quotes is not None:
            scoped_status_quotes[role] = local_quote
        period_is_local = source_period and all(owner == role for _, _, owner in _role_anchors(period)) and (
            any(period in field for field in source_period.evidence)
            or any(period in field and all(owner == role for _, _, owner in _role_anchors(field))
                   for field in source_period.formula_evidence)
        )
        proof_period = cited_period(period) if period_is_local else None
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
        invalid = "a" if a_proof is None or a_proof.bounds != a_period.bounds else "b"
        return proof_error(f"{invalid}.period", "Цитата должна подтверждать полный период в записи этой величины.")
    if unit == "%":
        requirement_section = requirement + re.split(r"\s+(?=\d+\.\s+[А-ЯЁ])", m01.partition(requirement)[2], 1)[0]
        formulas = {role: _formula(source_period.record, metric, source_period.heading)
                    for role, source_period in (("a", a_period), ("b", b_period))}
        expected = _formula((requirement_section,), metric)
        components = ("числитель", "знаменатель")
        for role, formula in formulas.items():
            if missing := tuple(component for component, term in zip(components, formula) if term is None):
                return SourceBasisMissing(role.upper(), basis[role]["material_id"], missing)
        for index, component in enumerate(components):
            left, right = formulas["a"][index], formulas["b"][index]
            m01_term = expected[index]
            evidence = {basis["a"]["material_id"]: left.text, "M04": right.text}
            if left.meaning != right.meaning:
                return SourceBasisMismatch(component, evidence)
            if m01_term is not None and left.meaning != m01_term.meaning:
                missing_event = ()
                if component == "знаменатель" and m01_term.meaning.events and not left.meaning.events:
                    if "M03" in evidence:
                        original_plan = _repeated_plan_denominator(
                            documents.get("M02", ""), originals.get("M02", ""), _text(basis["a"]["quote"]),
                            metric, amounts, a_period.bounds,
                        )
                        if original_plan and original_plan.meaning == left.meaning:
                            evidence = {"M02": original_plan.text, **evidence}
                    missing_event = tuple(evidence)
                return SourceBasisMismatch(component, {"M01": m01_term.text, **evidence}, missing_event)
    else:
        if not a_scope or not b_scope:
            return None
        if _fold(a_scope).rstrip(".") != _fold(b_scope).rstrip("."):
            return "INCOMPARABLE_ADVANTAGE"
    if a_status != b_status:
        if (any(_status(displayed[role][1]) != sources[role][1] for role in sources)
                or not _LIMIT.search(_fold(m06)) or _MIXED_OVERCLAIM.search(_fold(m06))):
            return "COMPARISON_LIMITS_MISSING"
    elif any(_status(phrase) not in {None, a_status} for _, phrase in displayed.values()):
        return "STATUS_INCONSISTENCY"
    for declared in _DECLARED_M06_STATUS.finditer(m06):
        role = "a" if declared[1].upper() in _A_LABELS else "b"
        if _status(declared[2]) != sources[role][1]:
            return "STATUS_INCONSISTENCY"
    if entire_argument and (extra := _additional_argument(m06, m06_quote, amounts, documents.get("M03", ""))):
        return extra
    return a < b if directions[0] in _LOWER else a > b
