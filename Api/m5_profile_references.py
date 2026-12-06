"""Issue and resolve operation-bound profile fragments using reference schema №03."""

import re

from Api.m5_case_runtime import checksum


class ProfileReferenceError(ValueError):
    def __init__(self):
        super().__init__("M5_BATTERY_WORK_TASK_EVIDENCE_INVALID")


def preparation_scope(assignment_id: int, operation_id: str, profile_ref: dict) -> dict:
    source = {"kind": "profile", "id": profile_ref.get("id"), "version": profile_ref.get("version"),
              "sha256": profile_ref.get("checksum")}
    scope = {"assignment_id": assignment_id, "operation_id": operation_id, "source": source}
    validate_scope(scope)
    return scope


def validate_scope(scope, *, operation_id: str | None = None) -> None:
    if not isinstance(scope, dict) or scope.keys() != {"assignment_id", "operation_id", "source"}:
        raise ProfileReferenceError()
    assignment_id, origin, source = scope["assignment_id"], scope["operation_id"], scope["source"]
    if (type(assignment_id) is not int or assignment_id < 1 or not isinstance(origin, str) or not origin
            or (operation_id is not None and origin != operation_id)
            or not isinstance(source, dict) or source.keys() != {"kind", "id", "version", "sha256"}
            or source["kind"] != "profile" or not all(isinstance(value, str) and value for value in source.values())
            or not re.fullmatch(r"[0-9a-f]{64}", source["sha256"])):
        raise ProfileReferenceError()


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
    validate_scope(scope)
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


def validate_receipt_references(profile: dict, receipt: dict, scope: dict) -> None:
    validate_scope(scope)
    stored_scope = receipt.get("profile_evidence_scope")
    validate_scope(stored_scope)
    if stored_scope != scope:
        raise ProfileReferenceError()
    registered = receipt.get("profile_evidence")
    if not isinstance(registered, dict):
        raise ProfileReferenceError()
    for entry in registered.values():
        resolve(profile, entry.get("reference") if isinstance(entry, dict) else None, scope)
    work_review = receipt.get("work_task_review")
    if isinstance(work_review, dict) and isinstance(task := work_review.get("task"), dict):
        evidence = task.get("evidence")
        if not isinstance(evidence, dict):
            raise ProfileReferenceError()
        for proof in evidence.values():
            resolve(profile, proof.get("reference") if isinstance(proof, dict) else None, scope)


def issue(subject: dict, sources: dict, candidates: dict, verdicts: dict, scope: dict) -> dict:
    validate_scope(scope)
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
