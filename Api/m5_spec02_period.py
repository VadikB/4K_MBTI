"""Calendar intervals attached to a cited quantity in a SPEC.02 source."""
from __future__ import annotations

from calendar import monthrange
from datetime import date
import re
from typing import NamedTuple


_MONTHS = (
    ("январь", "января", "январе"), ("февраль", "февраля", "феврале"), ("март", "марта", "марте"),
    ("апрель", "апреля", "апреле"), ("май", "мая", "мае"), ("июнь", "июня", "июне"),
    ("июль", "июля", "июле"), ("август", "августа", "августе"), ("сентябрь", "сентября", "сентябре"),
    ("октябрь", "октября", "октябре"), ("ноябрь", "ноября", "ноябре"), ("декабрь", "декабря", "декабре"),
)
_MONTH_BY_NAME = {name: number for number, names in enumerate(_MONTHS, 1) for name in names}
_MONTH = "|".join(_MONTH_BY_NAME)
_WHOLE_MONTH = "|".join(name for names in _MONTHS for name in (names[0], names[2]))
_QUARTERS = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "1": 1, "2": 2, "3": 3, "4": 4}
_YEAR = r"[12]\d{3}"
_YEAR_WORD = r"(?:\s+(?:год(?:а|у)?\b|г\.))?"
_NUMERIC_DATE = rf"(?:\d{{1,2}}\.\d{{1,2}}\.{_YEAR}|{_YEAR}-\d{{2}}-\d{{2}})"
_SHORT_DATE = r"\d{1,2}\.\d{1,2}"
_JOIN = r"\s*(?:[–—−-]|\bпо\b)\s*"
_PERIOD = re.compile(
    rf"(?<![\w.])(?:(?:с\s+)?(?P<date_a>{_NUMERIC_DATE}|{_SHORT_DATE}){_JOIN}(?P<date_b>{_NUMERIC_DATE}){_YEAR_WORD}"
    rf"|(?:с\s+)?(?P<day_a>\d{{1,2}})(?:\s+(?P<month_a>{_MONTH})(?:\s+(?P<year_a>{_YEAR}){_YEAR_WORD})?)?"
    rf"{_JOIN}(?P<day_b>\d{{1,2}})\s+(?P<month_b>{_MONTH})(?:\s+(?P<year_b>{_YEAR}){_YEAR_WORD})?"
    rf"|(?P<quarter>IV|III|II|I|[1-4])(?:-й)?\s+квартал(?:а|е)?\s+(?P<quarter_year>{_YEAR}){_YEAR_WORD}"
    rf"|(?P<whole_month>{_WHOLE_MONTH})\s+(?P<month_year>{_YEAR}){_YEAR_WORD}"
    rf"|(?P<whole_year>{_YEAR})\s+год\b)(?!\w)",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"\.(?=\s|$)|[!?]")
_PERIOD_FIELD = re.compile(r"\s*(?:период|горизонт|интервал|срок наблюдения)\b", re.IGNORECASE)
_VALUE_FIELD = re.compile(r"\s*(?:статус|предмет|замер охватывает|план рассчитан на)\b", re.IGNORECASE)
_CALCULATION_FIELD = re.compile(
    r"\s*(?:числитель|знаменатель|критерий|база|формула|единица|доля|число|"
    r"способ подсч[её]та|доля рассчитана)\b", re.IGNORECASE,
)
_PERIOD_FORMULA_FIELD = re.compile(
    r"\s*(?:(?:числитель|знаменатель|критерий)|(?:база|формула)(?:\s+(?:подсч[её]та|расч[её]та|доли))?|"
    r"способ подсч[её]та)\s*[:—–=-]",
    re.IGNORECASE,
)
_LIST_ITEM = re.compile(r"^(?:[-–—•]|\d+[.)])\s+")
_DOCUMENT_DATE = re.compile(
    rf"(?:\b(?P<label>дата(?:\s+(?:записи|документа))?)\s*[:—–-]\s*|\bот\s+)(?P<date>{_NUMERIC_DATE}|"
    rf"(?P<day>\d{{1,2}})\s+(?P<month>{_MONTH})\s+(?P<year>{_YEAR}){_YEAR_WORD})(?!\w|\.\d)",
    re.IGNORECASE,
)


class DatedPeriod(NamedTuple):
    text: str
    bounds: tuple[tuple[int, int, int], tuple[int, int, int]]
    evidence: tuple[str, ...] = ()
    heading: str = ""
    record: tuple[str, ...] = ()
    formula_evidence: tuple[str, ...] = ()


class PeriodConflict(NamedTuple):
    quarter: str
    dates: str


def _date_parts(text: str) -> tuple[int, int, int]:
    if "-" in text:
        year, month, day = map(int, text.split("-"))
        return year, month, day
    day, month, year = map(int, text.split("."))
    return year, month, day


def _bounds(match: re.Match, quarter_year: int = 0) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    if match["date_a"]:
        beginning, end = match["date_a"], _date_parts(match["date_b"])
        if beginning.count(".") == 1:
            day, month = map(int, beginning.split("."))
            return (end[0] - (month > end[1]), month, day), end
        return _date_parts(beginning), end
    if year := match["whole_year"]:
        return (int(year), 1, 1), (int(year), 12, 31)
    if month := match["whole_month"]:
        year, number = int(match["month_year"]), _MONTH_BY_NAME[month.casefold()]
        return (year, number, 1), (year, number, monthrange(year, number)[1])
    if quarter := match["quarter"]:
        year, end_month = int(match["quarter_year"]), 3 * _QUARTERS[quarter.casefold()]
        return (year, end_month - 2, 1), (year, end_month, monthrange(year, end_month)[1])
    end_month = _MONTH_BY_NAME[match["month_b"].casefold()]
    start_month = _MONTH_BY_NAME[(match["month_a"] or match["month_b"]).casefold()]
    end_year = int(match["year_b"] or match["year_a"] or quarter_year)
    start_year = int(match["year_a"] or end_year)
    if start_month > end_month:
        if end_year and not match["year_a"]:
            start_year -= 1
        elif start_year and not match["year_b"]:
            end_year += 1
    return (start_year, start_month, int(match["day_a"])), (end_year, end_month, int(match["day_b"]))


def _resolve_period(text: str) -> DatedPeriod | PeriodConflict | None:
    matches = list(_PERIOD.finditer(text))
    quarter_years = {int(match["quarter_year"]) for match in matches if match["quarter"]}
    quarter_year = quarter_years.pop() if len(quarter_years) == 1 else 0
    periods = []
    quarters = []
    explicit_dates = []
    for match in matches:
        start, end = _bounds(match, quarter_year)
        period = DatedPeriod(match[0], (start, end))
        if match["date_a"] or match["day_a"]:
            explicit_dates.append(period)
        try:
            for year, month, day in (start, end):
                date(year or 2000, month, day)
        except ValueError:
            continue
        if start <= end:
            periods.append(period)
            if match["quarter"]:
                quarters.append(period)
    for quarter in quarters:
        for explicit in explicit_dates:
            if quarter.bounds != explicit.bounds:
                return PeriodConflict(quarter.text, explicit.text)
    return periods[0] if len({period.bounds for period in periods}) == 1 else None


def cited_period(text: str) -> DatedPeriod | None:
    period = _resolve_period(text)
    return period if isinstance(period, DatedPeriod) else None


def document_date(text: str) -> tuple[str, tuple[int, int, int]] | None:
    """Use a named document date in the header, not dates mentioned in its evidence."""
    heading = re.split(r"\n\s*\n", text.lstrip(), maxsplit=1)[0]
    candidates = list(_DOCUMENT_DATE.finditer(heading))
    match = next((item for item in candidates if item["label"]), candidates[0] if candidates else None)
    if match is None:
        return None
    if match["day"]:
        parts = (int(match["year"]), _MONTH_BY_NAME[match["month"].casefold()], int(match["day"]))
    else:
        parts = _date_parts(match["date"])
    try:
        date(*parts)
    except ValueError:
        return None
    return match["date"], parts


def without_periods(text: str) -> str:
    return _PERIOD.sub(" ", text)


def _list_scope(source_text: str, offset: int) -> tuple[int, int, str, str] | None:
    lines = []
    position = 0
    for raw_line in source_text.splitlines():
        line = " ".join(raw_line.split())
        if position <= offset < position + len(line) and _LIST_ITEM.match(line):
            while lines and _LIST_ITEM.match(lines[-1]):
                lines.pop()
            heading = lines[-1] if lines and lines[-1].endswith(":") else ""
            context = next((line for line in reversed(lines[:-1]) if line), "") if heading else ""
            return position, position + len(line), heading, context
        lines.append(line)
        if line:
            position += len(line) + 1
    return None


def _following_record_end(source_text: str, offset: int, limit: int) -> int:
    """Find the first paragraph or list boundary following the selected line."""
    position = 0
    for raw_line in source_text.splitlines():
        line = " ".join(raw_line.split())
        if position > offset and (not line or _LIST_ITEM.match(line)):
            return min(position, limit)
        if line:
            position += len(line) + 1
    return limit


def value_period(document: str, quote_start: int, quote_end: int, amounts: re.Pattern, *,
                 source_text: str = "") -> DatedPeriod | PeriodConflict | None:
    """Use the dated interval next to the cited amount and in its contiguous fields."""
    matches = list(amounts.finditer(document))
    periods = []
    for index, match in enumerate(matches):
        if match.start() < quote_start or match.end() > quote_end:
            continue
        left = matches[index - 1].end() if index else 0
        right = matches[index + 1].start() if index + 1 < len(matches) else len(document)
        before = []
        context = ""
        if scope := _list_scope(source_text, match.start()):
            row_start, row_end, heading, context = scope
            fields = [document[max(left, row_start):min(right, row_end)]]
            continuation = _SENTENCE.split(document[row_end:right])
            following_start = row_end
        else:
            heading = ""
            before = _SENTENCE.split(document[left:match.start()])
            after = _SENTENCE.split(document[match.end():right])
            fields = [before[-1] + match[0] + after[0]]
            continuation = after[1:]
            following_start = match.end()
        # Follow named fields of the same quantity, stopping before the next record.
        record = fields[:]
        for field in continuation:
            if not (_PERIOD_FIELD.match(field) or _VALUE_FIELD.match(field) or _CALCULATION_FIELD.match(field)):
                break
            record.append(field)
        for field in continuation:
            if not (_PERIOD_FIELD.match(field) or _VALUE_FIELD.match(field)):
                break
            fields.append(field)
        formula_fields = []
        end = _following_record_end(source_text, match.start(), right)
        first_field = 0 if scope else 1
        for field in _SENTENCE.split(document[following_start:end])[first_field:]:
            if not (_PERIOD_FIELD.match(field) or _VALUE_FIELD.match(field) or _CALCULATION_FIELD.match(field)):
                break
            if _PERIOD_FORMULA_FIELD.match(field):
                formula_fields.append(field)
        if not any(_PERIOD.search(field) for field in fields) and len(before) > 1 and _PERIOD_FIELD.match(before[-2]):
            fields.insert(0, before[-2])
        # An explicit date in a quarter's own record must agree with the quarter.
        named = next((match for match in _PERIOD.finditer(heading) if match["quarter"]), None)
        if heading and (named or not any(_PERIOD.search(field) for field in fields)):
            fields.append(heading)
        if named and any(other["quarter"] and _bounds(other) == _bounds(named)
                         for other in _PERIOD.finditer(context)):
            # The immediately preceding scope may spell out the same quarter's dates.
            fields.append(context)
        period = _resolve_period(". ".join(fields if any(_PERIOD.search(field) for field in fields) else formula_fields))
        if isinstance(period, PeriodConflict):
            return period
        if period:
            periods.append(period._replace(evidence=tuple(fields), heading=heading,
                                           record=tuple(record + ([heading] if heading else [])),
                                           formula_evidence=tuple(formula_fields)))
    if len({period.bounds for period in periods}) != 1:
        return None
    return periods[0]._replace(
        evidence=tuple(field for period in periods for field in period.evidence),
        formula_evidence=tuple(field for period in periods for field in period.formula_evidence),
    )
