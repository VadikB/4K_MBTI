"""Bind an M06 comparison to exact, favorable source values in a generated AS."""

import re
from decimal import Decimal

from Api.m5_passport_generation import _indexed, _text


_NUMBER = re.compile(r"-?[0-9]+(?:[,.][0-9]+)?")
_DIRECTION = re.compile(r"\bне\s+(более|менее)\b", re.IGNORECASE)
_HISTORICAL = re.compile(r"\b(?:замен[её]н\w*|отмен\w*|устаревш\w*|историческ\w*|не действует)\b", re.IGNORECASE)


def _source_value(source, text: str, metric: str, unit: str, period: str) -> Decimal | None:
    if not isinstance(source, dict) or not all(_text(source.get(key)) for key in ("quote", "value", "status")):
        return None
    quote, value, status = (source[key].strip() for key in ("quote", "value", "status"))
    if (quote not in text or period not in quote or _HISTORICAL.search(quote) or metric.casefold() not in quote.casefold()
            or status.casefold() not in quote.casefold() or not _NUMBER.fullmatch(value)):
        return None
    amount = re.escape(value) + r"\s*" + re.escape(unit)
    if not re.search(r"(?<![0-9,.])" + amount + r"(?!\w)", quote, re.IGNORECASE):
        return None
    return Decimal(value.replace(",", "."))


def _comparison(row, documents: dict[str, str]) -> dict[str, str] | None:
    if not isinstance(row, dict) or not all(_text(row.get(key)) for key in ("requirement", "metric", "period", "unit")):
        return None
    requirement, metric, period, unit = (row[key].strip() for key in ("requirement", "metric", "period", "unit"))
    directions = _DIRECTION.findall(requirement)
    if requirement not in documents["M01"] or metric.casefold() not in requirement.casefold() or len(directions) != 1:
        return None
    a = _source_value(row.get("a"), documents["M03"], metric, unit, period)
    b = _source_value(row.get("b"), documents["M04"], metric, unit, period)
    if a is None or b is None:
        return None
    favorable = a < b if directions[0].casefold() == "более" else a > b
    if not favorable:
        return None
    return {"metric": metric, "period": period, "unit": unit,
            "a_value": row["a"]["value"].strip(), "a_status": row["a"]["status"].strip(),
            "b_value": row["b"]["value"].strip(), "b_status": row["b"]["status"].strip()}


def bind(candidate: dict, basis, template: str) -> dict:
    """Render one improving comparison; preserve the provider text if none can be bound."""
    if not isinstance(basis, list):
        return candidate
    materials = candidate.get("Материалы")
    indexed = _indexed(materials, "MaterialID") or {}
    documents = {mid: indexed.get(mid, {}).get("Текст") for mid in ("M01", "M03", "M04", "M06")}
    if not all(_text(text) for text in documents.values()):
        return candidate
    for row in basis:
        if comparison := _comparison(row, documents):
            updated = {**indexed["M06"], "Текст": template.format(**comparison)}
            return {**candidate, "Материалы": [updated if row is indexed["M06"] else row for row in materials]}
    return candidate
