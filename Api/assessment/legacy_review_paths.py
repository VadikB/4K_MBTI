"""Разрешение адресов в сохранённых HTML обзорах. Генерации/допуска здесь нет."""
import re
from ast import literal_eval
from collections.abc import Iterable

PATH_STEP = re.compile(r"""\.([^.[\]]+)|\[("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|[^\[\]'"]+)\]""")
SERVER_BOUND_PROTOCOL = "3.1.0"
EXPLICIT_REVIEW_BATCH_PROTOCOL = "3.2.0"
BATTERY_V04_REVIEW_PROTOCOL = "3.3.0"
STUDENT_BATTERY_REVIEW_PROTOCOL = "3.4.0"
SPECIALIST_BATTERY_REVIEW_PROTOCOL = "3.5.0"
SERVER_BOUND_REVIEW_PACKAGES = {
    SERVER_BOUND_PROTOCOL: "5.0.0",
    EXPLICIT_REVIEW_BATCH_PROTOCOL: "6.0.0",
    BATTERY_V04_REVIEW_PROTOCOL: "7.0.0",
    STUDENT_BATTERY_REVIEW_PROTOCOL: "8.0.0",
    SPECIALIST_BATTERY_REVIEW_PROTOCOL: "9.0.0",
}
CANDIDATE_COLLECTION_IDS = {
    "Материалы": "MaterialID", "События": "EventID", "Активные персонажи": "CharacterID",
    "IndicatorObservability": "IndicatorID", "Закрытые фиксированные факты": "FactID",
}

def _candidate_path_parts(path: str, *, mixed_paths: bool = False) -> list[str] | None:
    """Accept slash pointers and the dotted/bracket addresses used by reviewers."""
    path = path.strip()
    if mixed_paths and path.startswith("candidate_as/") and "[" in path:
        parts = ["candidate_as"]
        for segment in path.removeprefix("candidate_as/").split("/"):
            key, bracket, selectors = segment.partition("[")
            decoded = _candidate_path_parts(f"[{selectors}") if bracket else []
            if not key or decoded is None:
                return None
            parts.extend((key, *decoded))
    elif path.startswith(("/", "candidate_as/")):
        if re.search(r"~(?![01])", path):
            return None
        parts = [part.replace("~1", "/").replace("~0", "~") for part in path.removeprefix("/").split("/")]
    else:
        remaining = path.removeprefix("$")
        if not remaining.startswith((".", "[")):
            remaining = "." + remaining
        parts = []
        offset = 0
        while offset < len(remaining):
            match = PATH_STEP.match(remaining, offset)
            if match is None:
                return None
            key, selector = match.groups()
            if selector is not None:
                key = selector.strip()
                if key.startswith(('"', "'")):
                    try:
                        key = literal_eval(key)
                    except (SyntaxError, ValueError):
                        return None
            parts.append(key)
            offset = match.end()
    return parts[1:] if parts[:1] == ["candidate_as"] else parts

def _locate_candidate_path(candidate: dict, path: str, *,
                           allow_missing_parent: bool = False,
                           mixed_paths: bool = False, fact_id_field: str = "FactID") -> tuple[tuple[str, ...], bool] | None:
    """Normalize ID selectors to indexes, reporting the first absent element when requested."""
    parts = _candidate_path_parts(path, mixed_paths=mixed_paths)
    if mixed_paths and path.strip().startswith("candidate_as/") and "[" in path:
        literal = _locate_candidate_path(candidate, path, fact_id_field=fact_id_field)
        if literal is not None and literal[1]:
            if parts != list(literal[0]):
                return None
            return literal
    if parts is None:
        return None
    node = candidate
    address = []
    for depth, part in enumerate(parts):
        if isinstance(node, dict):
            key = part
            exists = key in node
        elif isinstance(node, list):
            if part.isascii() and part.isdigit() and len(part) <= len(str(len(node))):
                key = int(part)
                exists = key < len(node)
            else:
                id_key = CANDIDATE_COLLECTION_IDS.get(address[-1]) if address else None
                if id_key == "FactID":
                    id_key = fact_id_field
                matches = [index for index, row in enumerate(node)
                           if id_key is not None and isinstance(row, dict) and row.get(id_key) == part]
                if len(matches) > 1:
                    return None
                key = matches[0] if matches else part
                exists = bool(matches)
        else:
            return None
        address.append(str(key))
        if not exists:
            return (tuple(address), False) if allow_missing_parent or depth == len(parts) - 1 else None
        node = node[key]
    return tuple(address), True

def candidate_path_value(candidate: dict, address: Iterable[str]) -> object:
    value = candidate
    for token in address:
        value = value[int(token)] if isinstance(value, list) else value[token]
    return value
