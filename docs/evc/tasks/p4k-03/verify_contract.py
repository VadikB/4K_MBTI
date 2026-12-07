"""Verify the examples and resolve a reference in a trusted, frozen scope."""

import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError


HERE = Path(__file__).resolve().parent
SCOPE_FIELDS = ("cycle_id", "as_id")


def canonical_bytes(document):
    return (json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def digest(document):
    return sha256(canonical_bytes(document)).hexdigest()


def resolve_pointer(document, pointer):
    for token in pointer[1:].split("/"):
        key = token.replace("~1", "/").replace("~0", "~")
        if isinstance(document, list):
            if not key.isascii() or not key.isdecimal() or key != str(int(key)):
                raise KeyError(pointer)
            document = document[int(key)]
        elif isinstance(document, dict):
            document = document[key]
        else:
            raise KeyError(pointer)
    return document


def fragment_text(document, fragment):
    if not isinstance(fragment, dict) or not {"field", "start", "end"} <= fragment.keys():
        raise ValueError("UNRESOLVED_REFERENCE")
    pointer = fragment["field"]
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        raise ValueError("UNRESOLVED_REFERENCE")
    try:
        text = resolve_pointer(document, pointer)
    except (KeyError, IndexError) as error:
        raise ValueError("UNRESOLVED_REFERENCE") from error
    start, end = fragment["start"], fragment["end"]
    if (not isinstance(text, str) or type(start) is not int or type(end) is not int
            or not 0 <= start < end <= len(text)):
        raise ValueError("INVALID_FRAGMENT")
    return text[start:end]


def resolve(reference, *, preparation=None, assessment=None):
    """Apply after schema validation. Context comes from the requested operation or AS."""
    if reference["kind"] == "preparation":
        if preparation is None or any(reference.get(key) != preparation.get(key)
                                      for key in ("assignment_id", "operation_id", "cycle_id", "source")):
            raise ValueError("PREPARATION_SCOPE_MISMATCH")
        source_bytes = preparation["source_bytes"]
        if sha256(source_bytes).hexdigest() != preparation["source"]["sha256"]:
            raise ValueError("SOURCE_CHECKSUM_MISMATCH")
        return fragment_text(json.loads(source_bytes), reference["fragment"])

    if assessment is None or any(reference[key] != assessment["saved"][key] for key in SCOPE_FIELDS):
        raise ValueError("AS_SCOPE_MISMATCH")
    if reference["as_version"] != assessment["as_version"] or digest(assessment["saved"]) != assessment["as_version"]:
        raise ValueError("AS_VERSION_MISMATCH")
    material = reference["material"]
    if material is None:
        return None
    saved_material = assessment["saved"]["materials"].get(material["id"])
    if saved_material is None:
        raise ValueError("MATERIAL_NOT_FOUND")
    return fragment_text(saved_material, material.get("fragment"))


def check_rejected(reference, validator, expected, **scope):
    try:
        if validator is not None:
            validator.validate(reference)
        resolve(reference, **scope)
    except ValidationError:
        actual = "INVALID_REFERENCE_SHAPE"
    except ValueError as error:
        actual = str(error)
    else:
        raise AssertionError(f"Accepted a reference expected to fail with {expected}")
    if actual != expected:
        raise AssertionError(f"Expected {expected}, received {actual}")


def main():
    schema = json.loads((HERE / "references.schema.json").read_bytes())
    data = json.loads((HERE / "references.examples.json").read_bytes())
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    assessments = data["assessments"]
    examples = data["references"]
    preparation = {**data["preparation"], "source_bytes": canonical_bytes(data["preparation"]["document"])}
    for key, reference in examples.items():
        validator.validate(reference)
        scope = assessments[key.split("_", 1)[0]]
        resolve(reference, preparation=preparation, assessment=scope)

    m04 = examples["spec02_source_m04"]
    check_rejected(m04, validator, "AS_SCOPE_MISMATCH", assessment=assessments["stud03"])
    new_revision = deepcopy(assessments["spec02"])
    new_revision["saved"]["revision"] = 2
    new_revision["as_version"] = digest(new_revision["saved"])
    check_rejected(m04, validator, "AS_VERSION_MISMATCH", assessment=new_revision)
    check_rejected(examples["spec02_profile"], validator, "PREPARATION_SCOPE_MISMATCH",
                   assessment=assessments["spec01"])
    fact = examples["spec01_private_fact"]
    check_rejected(fact, validator, "AS_SCOPE_MISMATCH", assessment=assessments["spec02"])
    check_rejected({**fact, "material": {**fact["material"], "kind": "profile"}}, validator,
                   "INVALID_REFERENCE_SHAPE", assessment=assessments["spec01"])
    invalid_range = deepcopy(m04)
    invalid_range["material"]["fragment"]["start"] = invalid_range["material"]["fragment"]["end"]
    check_rejected(invalid_range, validator, "INVALID_FRAGMENT", assessment=assessments["spec02"])
    float_range = deepcopy(m04)
    float_range["material"]["fragment"]["start"] = 0.0
    check_rejected(float_range, validator, "INVALID_FRAGMENT", assessment=assessments["spec02"])
    legacy = deepcopy(m04)
    del legacy["material"]["fragment"]["start"]
    original = deepcopy(legacy)
    check_rejected(legacy, None, "UNRESOLVED_REFERENCE", assessment=assessments["spec02"])
    assert legacy == original
    print(f"JSON Schema PASS. Examples {len(examples)}. Rejected controls 8.")


if __name__ == "__main__":
    main()
