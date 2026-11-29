"""Check the reviewers' I02 evidence against the unmodified SPEC.02 materials."""
from __future__ import annotations

import re
from decimal import Decimal


I02 = "invariant:CASE.SPEC.02.I02"
_NUMBER = r"[+\-−]?[0-9]+(?:[,.][0-9]+)?"
_DIRECTION = r"(?P<direction>не (?:более|менее|выше|ниже|меньше|больше)|≤|≥|<=|>=)"
_LOWER = {"не более", "не выше", "не больше", "≤", "<="}
_HISTORICAL = re.compile(
    r"\b(?:историческ\w*|прежн\w*|устаревш\w*|отозван\w*|отмен[её]н\w*|замен[её]н\w*|не действует)\b"
)
_WITHDRAWAL = re.compile(r"\b(?:отозван\w*|отмен[её]н\w*|замен[её]н\w*|не действует)\b")
_ACTIVE_A = re.compile(r"\b(?:план\w*|подтвержд[её]н\w*|прямой замер|фактический замер|измерено)\b")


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
