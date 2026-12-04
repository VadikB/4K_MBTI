"""Situation context additions attached to the exact candidate and its sources."""
from __future__ import annotations

import re

from Api import m5_specialist_policy


ERROR = "M5_SPECIALIST_SUPPLEMENT_RECEIPT_INVALID"


def rules_for(snapshot: dict) -> dict | None:
    ref = snapshot.get("refs", {}).get(m5_specialist_policy.DEPENDENCY)
    return m5_specialist_policy.load(ref)["supplements"] if ref is not None else None


def add_request_basis(payload: dict, snapshot: dict) -> dict:
    rules = rules_for(snapshot)
    if rules is None:
        return payload
    return {**payload, "situation_supplement_contract": rules}


def split_response(raw, snapshot: dict):
    rules = rules_for(snapshot)
    if rules is None:
        return raw, None
    if (not isinstance(raw, dict) or set(raw) != {"candidate_as", "supplements"}
            or not isinstance(raw["candidate_as"], dict) or not isinstance(raw["supplements"], list)):
        raise ValueError(ERROR)
    return {"candidate_as": raw["candidate_as"]}, raw["supplements"]


def _source_value(profile: dict, path: str):
    value = profile
    for token in path.split("/")[1:]:
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(value, list) and token.isdecimal() and len(token) < 6 and int(token) < len(value):
            value = value[int(token)]
        elif isinstance(value, dict):
            value = value.get(token)
        else:
            return None
    return value


def bind_sources(snapshot: dict, candidate: dict, rows: list) -> list:
    rules = rules_for(snapshot)
    materials = {row["MaterialID"]: row["Текст"] for row in candidate.get("Материалы", [])
                 if isinstance(row, dict) and "MaterialID" in row and "Текст" in row}
    result = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"key", "label", "material_id", "quote", "source"}:
            raise ValueError(ERROR)
        key, label, material_id, quote, source = (row[name] for name in ("key", "label", "material_id", "quote", "source"))
        if (not all(isinstance(item, str) and item.strip() for item in (key, label, material_id, quote))
                or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key) or len(label) > 200 or len(quote) > 1500
                or key in result or quote not in materials.get(material_id, "") or not isinstance(source, dict)):
            raise ValueError(ERROR)
        kind = source.get("kind")
        if kind != "participant_answer" and kind not in rules["allowed_sources"]:
            raise ValueError(ERROR)
        if kind in {"participant_answer", "organization_context"}:
            path, evidence = source.get("path"), source.get("quote")
            prefix = "/user_context/" if kind == "participant_answer" else "/organization_context/"
            if (set(source) != {"kind", "path", "quote"} or not isinstance(path, str) or not path.startswith(prefix)
                    or not isinstance(evidence, str) or not evidence.strip()):
                raise ValueError(ERROR)
            if kind == "participant_answer" and path.split("/")[2] not in (
                    "regular_tasks", "decision_situations", "constraints_and_interactions"):
                raise ValueError(ERROR)
            value = _source_value(snapshot["profile"], path)
            if not isinstance(value, str) or evidence not in value or evidence not in quote:
                raise ValueError(ERROR)
        elif kind == "industry_reference":
            ref = source.get("ref")
            if set(source) != {"kind", "ref"} or not isinstance(ref, str) or ref not in rules["industry_references"]:
                raise ValueError(ERROR)
        elif set(source) != {"kind"}:
            raise ValueError(ERROR)
        result[key] = row
    return list(result.values())


def alarm_gaps(rows: list, *, snapshot: dict, accepted: bool) -> list:
    ref = snapshot["refs"][m5_specialist_policy.DEPENDENCY]
    provider = snapshot["refs"].get("provider_contract") or {}
    gaps = []
    for row in rows:
        source = row["source"]
        if source["kind"] == "participant_answer":
            continue
        applied = accepted and not row.get("removed")
        gaps.append({
            "key": row["key"], "label": row["label"], "material_id": row["material_id"],
            "supplement": row["quote"], "applied": applied,
            "source": {"kind": source["kind"], "ref": source.get("ref") or source.get("path") or row["material_id"]},
            "basis": {"stage": "functional_materials", "rule": ref, "model": provider.get("model"),
                      "outcome": "applied" if applied else "unapplied"},
        })
    return gaps
