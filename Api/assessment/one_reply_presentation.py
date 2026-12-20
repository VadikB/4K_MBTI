"""Pinned participant presentation of the existing written case materials."""
from Api import m5_one_reply_catalog as catalog
from Api.assessment.text_span import extract
from Api.assessment.validation import decode_json, require


FIELD = "material_presentation"
_MESSAGE_LABELS_VERSION = "1.2.0"
_BODY_RANGE_VERSIONS = {"1.1.0", _MESSAGE_LABELS_VERSION}
_CHECKSUMS = {
    "1.0.0": "aa4985649f9f4912094c372519d1f73ef74d8622f8eb69a49ce2b2f8a095965d",
    "1.1.0": "dc2498768f41e9dd17e7f73784f662cacd9a4fb54cf13e299d17464771a74e5a",
    _MESSAGE_LABELS_VERSION: "e4fc1dcbb609d75f4460bbda1fd512b871069e468d64541d11309f0d97360f69",
}
REF = {
    "id": "specialist-one-reply-presentation",
    "version": _MESSAGE_LABELS_VERSION,
    "checksum": _CHECKSUMS[_MESSAGE_LABELS_VERSION],
}
DIRECTORY = (catalog.ROOT / catalog.CATALOG_PATH).parent / "presentation"
INVALID = "ONE_REPLY_PRESENTATION_INVALID"
_METADATA = {
    "intro": set(), "assignment": set(), "document": {"title"},
    "message": {"author", "time", "heading", "body"},
}


def _read(ref):
    require(isinstance(ref, dict) and ref.keys() == REF.keys() and ref["id"] == REF["id"]
            and isinstance(ref["version"], str) and ref["version"] in _CHECKSUMS
            and ref["checksum"] == _CHECKSUMS[ref["version"]], "ONE_REPLY_PRESENTATION_REFERENCE_INVALID")
    try:
        raw = (DIRECTORY / ref["version"] / "presentation.json").read_bytes()
    except OSError as exc:
        raise ValueError("ONE_REPLY_PRESENTATION_UNAVAILABLE") from exc
    require(catalog.digest(raw) == ref["checksum"], "ONE_REPLY_PRESENTATION_CHECKSUM_MISMATCH")
    return decode_json(raw)


def _heading_includes_author(part):
    heading = part.get("heading")
    author = part["author"]
    return heading is not None and heading != author and heading[0] <= author[0] < author[1] <= heading[1]


def _validate_message_body(raw, part, *, version):
    start, end = part["body"]
    header_end = raw.find("\n", part["start"], part["end"])
    includes_author = version == _MESSAGE_LABELS_VERSION and _heading_includes_author(part)
    fields = ("time", "heading") if includes_author else ("author", "time", "heading")
    labels = sorted(part[key] for key in fields if key in part)
    require(0 <= header_end < start and end == part["end"] and not raw[header_end + 1:start].strip()
            and labels[-1][1] <= header_end
            and all(left[1] <= right[0] for left, right in zip(labels, labels[1:])), INVALID)


def _validate_fragments(raw, fragments, kinds, *, version):
    require(isinstance(fragments, list) and bool(fragments), INVALID)
    display_body = version in _BODY_RANGE_VERSIONS
    ends_before = 0
    slots = list(catalog.SLOT.finditer(raw))
    for fragment in fragments:
        require(isinstance(fragment, dict) and {"kind", "start", "end"} <= fragment.keys(), INVALID)
        kind, start, end = fragment["kind"], fragment["start"], fragment["end"]
        require(isinstance(kind, str) and kind in kinds, INVALID)
        require(start == ends_before and bool(extract(raw, start, end)), INVALID)
        metadata = fragment.keys() - {"kind", "start", "end"}
        require(metadata <= _METADATA[kind] and (kind != "message" or "author" in metadata), INVALID)
        if kind == "message":
            require(("body" in metadata) == display_body and (display_body or "heading" not in metadata), INVALID)
        boundaries = [start, end]
        for field in metadata:
            span = fragment[field]
            require(isinstance(span, list) and len(span) == 2, INVALID)
            lo, hi = span
            text = extract(raw, lo, hi)
            require(bool(text and text.strip()) and start <= lo < hi <= end, INVALID)
            boundaries.extend(span)
        require(not any(slot.start() < point < slot.end() for slot in slots for point in boundaries), INVALID)
        if "body" in metadata:
            _validate_message_body(raw, fragment, version=version)
        ends_before = end
    require(ends_before == len(raw), INVALID)


def _validate_case(case, descriptor, scenario, *, version):
    require(isinstance(case, dict) and case.keys() == {"id", "version", "passport_sha256", "materials"}, INVALID)
    require((case["id"], case["version"], case["passport_sha256"]) ==
            (descriptor["case_id"], descriptor["case_version"], descriptor["sha256"]), INVALID)
    source = {material["ID"]: material["Содержание"] for material in scenario["Материалы"]}
    order = scenario["Старт"]["Последовательность предъявления"]
    materials = case["materials"]
    require(isinstance(materials, list) and len(materials) == len(order), INVALID)
    required = {"id", "fragments"}
    allowed = set(required)
    if version in _BODY_RANGE_VERSIONS:
        allowed.add("group_title")
    if version == _MESSAGE_LABELS_VERSION:
        allowed.add("message_title")
    for material, expected in zip(materials, order):
        require(isinstance(material, dict) and required <= material.keys() <= allowed
                and material["id"] == expected, INVALID)
        fragments = material["fragments"]
        raw = source[expected]
        kinds = {"intro", "assignment"} if expected == "P00" else {"message", "document"}
        _validate_fragments(raw, fragments, kinds, version=version)
        if expected == "P00":
            require([item["kind"] for item in fragments] == ["intro", "assignment"]
                    and raw.startswith(scenario["Старт"]["Задание"], fragments[1]["start"]), INVALID)
        if "group_title" in material:
            require(material["group_title"] is True and len(fragments) > 1
                    and all(part["kind"] == "message" for part in fragments), INVALID)
        if "message_title" in material:
            require(material["message_title"] is True and len(fragments) == 1
                    and fragments[0]["kind"] == "message", INVALID)
    require(materials[-1]["id"] == descriptor["reply"]["material_id"]
            and [part["kind"] for part in materials[-1]["fragments"]] == ["message"], INVALID)


def validate_package(package, bank):
    """Verify coverage and the exact trusted passport for every position."""
    require(isinstance(package, dict) and package.keys() == {"id", "version", "cases"}
            and package["id"] == REF["id"] and isinstance(package["version"], str)
            and package["version"] in _CHECKSUMS, INVALID)
    cases = package["cases"]
    entries = bank["manifest"]["cases"]
    require(isinstance(cases, list) and len(cases) == len(entries), INVALID)
    for case, descriptor in zip(cases, entries):
        key = descriptor["case_id"], descriptor["case_version"]
        _validate_case(case, descriptor, bank["cases"][key]["passport"]["Сценарий"], version=package["version"])


def validate_reference(ref, bank):
    validate_package(_read(ref), bank)


def snapshot(ref, descriptor, source, position):
    case = _read(ref)["cases"][position]
    require(case["passport_sha256"] == source["ref"]["checksum"], INVALID)
    _validate_case(case, descriptor, source["passport"]["Сценарий"], version=ref["version"])
    return {"ref": ref, "materials": case["materials"]}


def _rendered_offsets(raw, values, fragments):
    cuts = {part[key] for part in fragments for key in ("start", "end")}
    cuts.update(point for part in fragments for key in _METADATA[part["kind"]] & part.keys() for point in part[key])
    slots = iter(catalog.SLOT.finditer(raw))
    slot = next(slots, None)
    offsets = {}
    delta = 0
    for cut in sorted(cuts):
        while slot and slot.end() <= cut:
            delta += len(values[slot[1]]) - len(slot[0])
            slot = next(slots, None)
        offsets[cut] = cut + delta
    return offsets


def _utf16_range(text, start, end):
    return [len(text[:point].encode("utf-16-le")) // 2 for point in (start, end)]


def project(frozen, scenario, values, cards, visible, reply_material_id):
    """Only ranges into the authorized text plus explicit display metadata."""
    source = {material["ID"]: material["Содержание"] for material in scenario["Материалы"]}
    version = frozen["ref"]["version"]
    fragments = []
    for index, (material, card) in enumerate(zip(frozen["materials"], cards, strict=True)):
        material_id = card["id"]
        require(material["id"] == material_id, INVALID)
        rendered = visible[material_id]
        parts = material["fragments"]
        offsets = _rendered_offsets(source[material_id], values, parts)
        require(offsets[parts[-1]["end"]] == len(rendered), INVALID)
        for ordinal, part in enumerate(parts, 1):
            kind = part["kind"]
            start, end = offsets[part["start"]], offsets[part["end"]]
            fragment = {"id": f"{material_id}.{ordinal}", "kind": kind, "material_index": index,
                        "material_id": material_id, "range": _utf16_range(rendered, start, end)}
            if kind == "document" or material.get("message_title"):
                fragment["title"] = card["title"]
            if ordinal == 1 and material.get("group_title"):
                fragment["group_title"] = card["title"]
            if kind == "message" and material_id == reply_material_id:
                fragment["first_reply"] = True
            for key in _METADATA[kind] & part.keys():
                if key == "author" and version == _MESSAGE_LABELS_VERSION and _heading_includes_author(part):
                    continue
                lo, hi = part[key]
                if key == "body":
                    fragment["body_range"] = _utf16_range(rendered, offsets[lo], offsets[hi])
                else:
                    fragment[key] = rendered[offsets[lo]:offsets[hi]]
            fragments.append(fragment)
    return {"version": version, "fragments": fragments}
