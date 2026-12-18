"""Сравнение представленных значений C67 по стабильным идентификаторам навыков."""


def diff(before: dict, after: dict) -> list[dict]:
    """Only participant-facing facts; stable skill IDs prevent positional drift."""
    items = []
    def add(skill_id, name, field, old, new):
        if field in {"summary", "explanation"}:
            def normalized(value):
                if field == "summary":
                    return [" ".join(str(text).split()) for text in value or []]
                return [(" ".join(str(item.get("text") or "").split()),
                         tuple(" ".join(str(limit).split()) for limit in item.get("limitations") or []))
                        for item in value or []]
            if normalized(old) == normalized(new):
                return
        if old != new:
            items.append({"skill_id": skill_id, "skill_name": name, "field": field,
                          "before": old, "after": new})
    left = {s["skill_id"]: s for s in before.get("skills") or []}
    right = {s["skill_id"]: s for s in after.get("skills") or []}
    for skill_id in sorted(left.keys() | right.keys()):
        old, new = left.get(skill_id, {}), right.get(skill_id, {})
        name = new.get("skill_name") or old.get("skill_name") or skill_id
        for field in ("score", "outcome", "presentation", "comparison", "limitations"):
            add(skill_id, name, field, old.get(field), new.get(field))
    add(None, None, "limitations", before.get("limitations"), after.get("limitations"))
    old_coverage, new_coverage = before.get("coverage") or {}, after.get("coverage") or {}
    for scope in sorted(old_coverage.keys() | new_coverage.keys()):
        old_cuts, new_cuts = old_coverage.get(scope) or {}, new_coverage.get(scope) or {}
        for name in sorted(old_cuts.keys() | new_cuts.keys()):
            add(None, None, f"coverage:{scope}:{name}", old_cuts.get(name), new_cuts.get(name))
    old_partial, new_partial = before.get("partial_result") or {}, after.get("partial_result") or {}
    add(None, None, "progress", old_partial.get("progress"), new_partial.get("progress"))
    add(None, None, "partial_limitations", old_partial.get("limitation_reasons"),
        new_partial.get("limitation_reasons"))
    old_desc, new_desc = before.get("descriptive") or {}, after.get("descriptive") or {}
    add(None, None, "summary", old_desc.get("summary") or [], new_desc.get("summary") or [])
    for skill_id in sorted(left.keys() | right.keys()):
        def claims(desc):
            return [dict(text=c.get("text"), limitations=c.get("limitations") or [])
                    for c in desc.get("claims") or [] if skill_id in c.get("skill_ids", [])]
        add(skill_id, right.get(skill_id, left.get(skill_id, {})).get("skill_name") or skill_id,
            "explanation", claims(old_desc), claims(new_desc))
    return items
