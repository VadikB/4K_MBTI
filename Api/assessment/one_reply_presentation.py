"""Pinned participant presentation of the existing written case materials."""
from Api import m5_one_reply_catalog as catalog
from Api.assessment.text_span import extract
from Api.assessment.validation import decode_json, require


FIELD = "material_presentation"
REF = {
    "id": "specialist-one-reply-presentation",
    "version": "1.0.0",
    "checksum": "aa4985649f9f4912094c372519d1f73ef74d8622f8eb69a49ce2b2f8a095965d",
}
PATH = (catalog.ROOT / catalog.CATALOG_PATH).parent / "presentation" / REF["version"] / "presentation.json"
INVALID = "ONE_REPLY_PRESENTATION_INVALID"
_METADATA = {"intro": set(), "assignment": set(), "document": {"title"}, "message": {"author", "time"}}


def _read(ref):
    require(ref == REF, "ONE_REPLY_PRESENTATION_REFERENCE_INVALID")
    try:
        raw = PATH.read_bytes()
    except OSError as exc:
        raise ValueError("ONE_REPLY_PRESENTATION_UNAVAILABLE") from exc
    require(catalog.digest(raw) == ref["checksum"], "ONE_REPLY_PRESENTATION_CHECKSUM_MISMATCH")
    return decode_json(raw)


def _validate_fragments(raw, fragments, kinds):
    require(isinstance(fragments, list) and bool(fragments), INVALID)
    ends_before = 0
    slots = list(catalog.SLOT.finditer(raw))
    for fragment in fragments:
        require(isinstance(fragment, dict) and {"kind", "start", "end"} <= fragment.keys(), INVALID)
        kind, start, end = fragment["kind"], fragment["start"], fragment["end"]
        require(isinstance(kind, str) and kind in kinds, INVALID)
        require(start == ends_before and bool(extract(raw, start, end)), INVALID)
        metadata = fragment.keys() - {"kind", "start", "end"}
        require(metadata <= _METADATA[kind] and (kind != "message" or "author" in metadata), INVALID)
        boundaries = [start, end]
        for field in metadata:
            span = fragment[field]
            require(isinstance(span, list) and len(span) == 2, INVALID)
            lo, hi = span
            text = extract(raw, lo, hi)
            require(bool(text and text.strip()) and start <= lo < hi <= end, INVALID)
            boundaries.extend(span)
        require(not any(slot.start() < point < slot.end() for slot in slots for point in boundaries), INVALID)
        ends_before = end
    require(ends_before == len(raw), INVALID)


def _validate_case(case, descriptor, scenario):
    require(isinstance(case, dict) and case.keys() == {"id", "version", "passport_sha256", "materials"}, INVALID)
    require((case["id"], case["version"], case["passport_sha256"]) ==
            (descriptor["case_id"], descriptor["case_version"], descriptor["sha256"]), INVALID)
    source = {material["ID"]: material["Содержание"] for material in scenario["Материалы"]}
    order = scenario["Старт"]["Последовательность предъявления"]
    materials = case["materials"]
    require(isinstance(materials, list) and len(materials) == len(order), INVALID)
    for material, expected in zip(materials, order):
        require(isinstance(material, dict) and material.keys() == {"id", "fragments"}
                and material["id"] == expected, INVALID)
        fragments = material["fragments"]
        raw = source[expected]
        if expected == "P00":
            _validate_fragments(raw, fragments, {"intro", "assignment"})
            require([item["kind"] for item in fragments] == ["intro", "assignment"]
                    and raw.startswith(scenario["Старт"]["Задание"], fragments[1]["start"]), INVALID)
        else:
            _validate_fragments(raw, fragments, {"message", "document"})
    require(materials[-1]["id"] == descriptor["reply"]["material_id"]
            and [part["kind"] for part in materials[-1]["fragments"]] == ["message"], INVALID)


def validate_package(package, bank):
    """Verify coverage and the exact trusted passport for every position."""
    require(isinstance(package, dict) and package.keys() == {"id", "version", "cases"}
            and (package["id"], package["version"]) == (REF["id"], REF["version"]), INVALID)
    cases = package["cases"]
    entries = bank["manifest"]["cases"]
    require(isinstance(cases, list) and len(cases) == len(entries), INVALID)
    for case, descriptor in zip(cases, entries):
        key = descriptor["case_id"], descriptor["case_version"]
        _validate_case(case, descriptor, bank["cases"][key]["passport"]["Сценарий"])


def validate_reference(ref, bank):
    validate_package(_read(ref), bank)


def snapshot(ref, descriptor, source, position):
    case = _read(ref)["cases"][position]
    require(case["passport_sha256"] == source["ref"]["checksum"], INVALID)
    _validate_case(case, descriptor, source["passport"]["Сценарий"])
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


def _utf16_length(text):
    return len(text.encode("utf-16-le")) // 2


def project(frozen, scenario, values, cards, visible, reply_material_id):
    """Only ranges into the authorized text plus explicit display metadata."""
    source = {material["ID"]: material["Содержание"] for material in scenario["Материалы"]}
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
                        "material_id": material_id, "range": [_utf16_length(rendered[:start]),
                                                               _utf16_length(rendered[:end])]}
            if kind == "document":
                fragment["title"] = card["title"]
            if kind == "message" and material_id == reply_material_id:
                fragment["first_reply"] = True
            for key in _METADATA[kind] & part.keys():
                lo, hi = part[key]
                fragment[key] = rendered[offsets[lo]:offsets[hi]]
            fragments.append(fragment)
    return {"version": frozen["ref"]["version"], "fragments": fragments}
