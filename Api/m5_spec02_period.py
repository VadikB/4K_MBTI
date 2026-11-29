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
_YEAR = r"[12]\d{3}"
_YEAR_WORD = r"(?:\s+(?:год(?:а|у)?\b|г\.))?"
_NUMERIC_DATE = rf"(?:\d{{1,2}}\.\d{{1,2}}\.{_YEAR}|{_YEAR}-\d{{2}}-\d{{2}})"
_SHORT_DATE = r"\d{1,2}\.\d{1,2}"
_JOIN = r"\s*(?:[–—−-]|\bпо\b)\s*"
_PERIOD = re.compile(
    rf"(?<![\w.])(?:(?:с\s+)?(?P<date_a>{_NUMERIC_DATE}|{_SHORT_DATE}){_JOIN}(?P<date_b>{_NUMERIC_DATE}){_YEAR_WORD}"
    rf"|(?:с\s+)?(?P<day_a>\d{{1,2}})(?:\s+(?P<month_a>{_MONTH})(?:\s+(?P<year_a>{_YEAR}){_YEAR_WORD})?)?"
    rf"{_JOIN}(?P<day_b>\d{{1,2}})\s+(?P<month_b>{_MONTH})(?:\s+(?P<year_b>{_YEAR}){_YEAR_WORD})?"
    rf"|(?P<whole_month>{_WHOLE_MONTH})\s+(?P<month_year>{_YEAR}){_YEAR_WORD}"
    rf"|(?P<whole_year>{_YEAR})\s+год\b)(?!\w)",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"\.(?=\s|$)|[!?]")
_PERIOD_FIELD = re.compile(r"\s*(?:период|горизонт|интервал|срок наблюдения)\b", re.IGNORECASE)
_VALUE_FIELD = re.compile(r"\s*(?:статус|предмет|замер охватывает|план рассчитан на)\b", re.IGNORECASE)
_LIST_ITEM = re.compile(r"^(?:[-–—•]|\d+[.)])\s+")


class DatedPeriod(NamedTuple):
    text: str
    bounds: tuple[tuple[int, int, int], tuple[int, int, int]]
    evidence: tuple[str, ...] = ()
    heading: str = ""


def _date_parts(text: str) -> tuple[int, int, int]:
    if "-" in text:
        year, month, day = map(int, text.split("-"))
        return year, month, day
    day, month, year = map(int, text.split("."))
    return year, month, day


def _bounds(match: re.Match) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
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
    end_month = _MONTH_BY_NAME[match["month_b"].casefold()]
    start_month = _MONTH_BY_NAME[(match["month_a"] or match["month_b"]).casefold()]
    end_year = int(match["year_b"] or match["year_a"] or 0)
    start_year = int(match["year_a"] or end_year)
    if start_month > end_month:
        if end_year and not match["year_a"]:
            start_year -= 1
        elif start_year and not match["year_b"]:
            end_year += 1
    return (start_year, start_month, int(match["day_a"])), (end_year, end_month, int(match["day_b"]))


def _periods(text: str):
    for match in _PERIOD.finditer(text):
        start, end = _bounds(match)
        try:
            for year, month, day in (start, end):
                date(year or 2000, month, day)
        except ValueError:
            continue
        if start <= end:
            yield DatedPeriod(match[0], (start, end))


def cited_period(text: str) -> DatedPeriod | None:
    periods = list(_periods(text))
    return periods[0] if len({period.bounds for period in periods}) == 1 else None


def _list_scope(source_text: str, offset: int) -> tuple[int, int, str] | None:
    lines = []
    position = 0
    for raw_line in source_text.splitlines():
        line = " ".join(raw_line.split())
        if position <= offset < position + len(line) and _LIST_ITEM.match(line):
            while lines and _LIST_ITEM.match(lines[-1]):
                lines.pop()
            heading = lines[-1] if lines and lines[-1].endswith(":") and cited_period(lines[-1]) else ""
            return position, position + len(line), heading
        lines.append(line)
        if line:
            position += len(line) + 1
    return None


def value_period(document: str, quote_start: int, quote_end: int, amounts: re.Pattern, *,
                 source_text: str = "") -> DatedPeriod | None:
    """Use the dated interval next to the cited amount and in its contiguous fields."""
    matches = list(amounts.finditer(document))
    periods = []
    for index, match in enumerate(matches):
        if match.start() < quote_start or match.end() > quote_end:
            continue
        left = matches[index - 1].end() if index else 0
        right = matches[index + 1].start() if index + 1 < len(matches) else len(document)
        before = []
        if scope := _list_scope(source_text, match.start()):
            row_start, row_end, heading = scope
            fields = [document[max(left, row_start):min(right, row_end)]]
            continuation = _SENTENCE.split(document[row_end:right])
        else:
            heading = ""
            before = _SENTENCE.split(document[left:match.start()])
            after = _SENTENCE.split(document[match.end():right])
            fields = [before[-1] + match[0] + after[0]]
            continuation = after[1:]
        for field in continuation:
            if not (_PERIOD_FIELD.match(field) or _VALUE_FIELD.match(field)):
                break
            fields.append(field)
        if not any(_PERIOD.search(field) for field in fields) and len(before) > 1 and _PERIOD_FIELD.match(before[-2]):
            fields.insert(0, before[-2])
        if not any(_PERIOD.search(field) for field in fields) and heading:
            fields.append(heading)
        if period := cited_period(". ".join(fields)):
            periods.append(period._replace(evidence=tuple(fields), heading=heading))
    if len({period.bounds for period in periods}) != 1:
        return None
    return periods[0]._replace(evidence=tuple(field for period in periods for field in period.evidence))
