"""Issue and resolve operation-bound profile fragments using reference schema №03."""

import re

from Api.m5_case_runtime import checksum


class ProfileReferenceError(ValueError):
    def __init__(self):
        super().__init__("M5_BATTERY_WORK_TASK_EVIDENCE_INVALID")


def preparation_scope(assignment_id: int, operation_id: str, profile_ref: dict) -> dict:
    source = {"kind": "profile", "id": profile_ref.get("id"), "version": profile_ref.get("version"),
              "sha256": profile_ref.get("checksum")}
    if (type(assignment_id) is not int or assignment_id < 1 or not isinstance(operation_id, str) or not operation_id
            or not all(isinstance(value, str) and value for value in source.values())
            or not re.fullmatch(r"[0-9a-f]{64}", source["sha256"])):
        raise ProfileReferenceError()
    return {"assignment_id": assignment_id, "operation_id": operation_id, "source": source}


def span(text: str, quote: str, occurrence: int | None = None) -> tuple[int, int]:
    if not isinstance(quote, str) or not quote.strip():
        raise ProfileReferenceError()
    if occurrence is not None and (type(occurrence) is not int or occurrence < 0):
        raise ProfileReferenceError()
    start = text.find(quote)
    if occurrence is None:
        if start >= 0 and text.find(quote, start + 1) >= 0:
            raise ProfileReferenceError()
    else:
        for _ in range(occurrence):
            if start < 0:
                break
            start = text.find(quote, start + 1)
    if start < 0:
        raise ProfileReferenceError()
    return start, start + len(quote)


def resolve(profile: dict, reference: dict, scope: dict) -> str:
    if (not isinstance(reference, dict) or reference.keys() != scope.keys() | {"schema_version", "kind", "fragment"}
            or type(reference["schema_version"]) is not int or reference["schema_version"] != 1
            or reference["kind"] != "preparation" or type(reference["assignment_id"]) is not int
            or any(reference[key] != value for key, value in scope.items())):
        raise ProfileReferenceError()
    fragment = reference["fragment"]
    if not isinstance(fragment, dict) or fragment.keys() != {"field", "start", "end"}:
        raise ProfileReferenceError()
    pointer = fragment["field"]
    if not isinstance(pointer, str) or not re.fullmatch(r"(?:/(?:[^~/]|~[01])*)+", pointer):
        raise ProfileReferenceError()
    text = profile
    for token in pointer[1:].split("/"):
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(text, list) and re.fullmatch(r"0|[1-9][0-9]{0,8}", token) and int(token) < len(text):
            text = text[int(token)]
        elif isinstance(text, dict) and token in text:
            text = text[token]
        else:
            raise ProfileReferenceError()
    start, end = fragment["start"], fragment["end"]
    if not isinstance(text, str) or type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text):
        raise ProfileReferenceError()
    return text[start:end]


def issue(subject: dict, sources: dict, candidates: dict, verdicts: dict, scope: dict) -> dict:
    result = {}
    for criterion, groups in candidates.items():
        for component, fragments in groups.items():
            for index, proof in enumerate(fragments):
                path, quote = proof["path"], proof["quote"]
                start, end = span(sources[path]["text"], quote, proof.get("occurrence"))
                reference = {"schema_version": 1, "kind": "preparation", **scope,
                             "fragment": {"field": "/" + path, "start": start, "end": end}}
                entry = {"reference": reference, "criterion": criterion, "component": component,
                         "verified": index in verdicts["criteria"][criterion][component]}
                fragment_id = checksum({"subject": checksum(subject), "reference": reference,
                                        "criterion": criterion, "component": component})
                if fragment_id not in result or entry["verified"]:
                    result[fragment_id] = entry
    return result
