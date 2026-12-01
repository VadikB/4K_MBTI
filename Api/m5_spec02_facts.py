"""Operation-bound facts and participant-visible records for corporate SPEC.02."""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import json
import re

from Api.m5_case_runtime import checksum
from Api.m5_spec02_period import cited_period


SNAPSHOT_KEY = "spec02_fact_snapshot"
MATERIAL_IDS = ("P00", "M01", "M02", "M03", "M04", "M05", "M06")
PROOF_REFS = {
    "requirement_ref": "M01.completeness",
    "a_ref": "M02.completeness",
    "b_ref": "M04.completeness",
    "argument_ref": "M06.completeness",
}
I02_MATERIALS = {"M01", "M02", "M03", "M04", "M06"}
MATERIAL_FAILURES = {"SPEC02_RECORD_MISMATCH", "SPEC02_EXTRA_CLAIM", "INCOMPARABLE_ADVANTAGE"}
_UNNUMBERED = re.compile(r"\b(?:P00|M0[1-6])\b|\bверсия\s*[:№]?\s*(?:\d+\.)+\d+\b", re.IGNORECASE)


def select(rules: dict, *, source: dict, preparation_key: str, cycle_id: str) -> dict:
    config = rules["facts"]
    if not preparation_key or not cycle_id or config["version"] != "1":
        raise ValueError("M5_SPEC02_FACT_SCOPE_INVALID")

    def pick(values, field):
        digest = sha256(f"{config['version']}:{preparation_key}:{field}".encode()).digest()
        return values[int.from_bytes(digest, "big") % len(values)]

    scheme = pick(tuple(config["schemes"]), "scheme")
    ranges = config["schemes"][scheme]
    b = pick(config["b_completeness"], "b_completeness")
    values = {
        "a_duration_plan": pick(ranges["a_duration_plan"], "a_duration_plan"),
        "a_duration_measurement": pick(ranges["a_duration_measurement"], "a_duration_measurement"),
        "b_duration_measurement": pick(config["b_duration_measurement"], "b_duration_measurement"),
        "b_completeness": b,
        "a_completeness": b + pick(config["a_completeness_advantage"], "a_completeness_advantage"),
        **{name: config[name] for name in ("intake", "sample_a", "sample_b", "min_completeness", "max_duration")},
        **config["calendar"],
    }
    _require_two_routes(scheme, values)
    binding = {
        "version": config["version"], "source": source, "preparation_key": preparation_key,
        "cycle_id": cycle_id, "scope": config["scope"], "scheme": scheme, "values": values,
    }
    return {**binding, "checksum": checksum(binding)}


def _require_two_routes(scheme: str, values: dict) -> None:
    plan, actual, limit = (values[key] for key in ("a_duration_plan", "a_duration_measurement", "max_duration"))
    crossed = (plan <= limit < actual if scheme == "weakens" else actual <= limit < plan)
    response, result, further_check = (
        datetime.strptime(values[key], "%d.%m.%Y") for key in ("response_date", "result_date", "follow_up_date")
    )
    if not (scheme in {"weakens", "strengthens"} and crossed
            and values["b_duration_measurement"] < min(actual, limit)
            and values["min_completeness"] <= values["b_completeness"] < values["a_completeness"] <= 100
            and response < further_check < result):
        raise ValueError("M5_SPEC02_FACTS_DO_NOT_SUPPORT_CASE")


def validated_records(rules: dict, binding: dict, *, source: dict, case_version: str,
                      cycle_id: str | None = None) -> list[dict]:
    config = rules["facts"]
    if (not isinstance(binding, dict) or not isinstance(binding.get("preparation_key"), str)
            or not isinstance(binding.get("cycle_id"), str)
            or (cycle_id is not None and binding["cycle_id"] != cycle_id)
            or case_version != config["scope"]["case_version"] or binding.get("scope") != config["scope"]
            or binding.get("version") != config["version"] or binding.get("source") != source
            or binding.get("checksum") != checksum({key: value for key, value in binding.items() if key != "checksum"})):
        raise ValueError("M5_SPEC02_FACT_SNAPSHOT_MISMATCH")

    def tenths(value):
        return f"{value // 10},{value % 10}"

    values = {**binding["values"], **{key: config[key] for key in ("completeness_basis", "duration_basis")}}
    for side in ("a", "b"):
        values[f"{side}_duration_total"] = f"{values[f'{side}_duration_measurement'] * values[f'sample_{side}'] // 10}"
        values[f"{side}_duration_measurement"] = tenths(values[f"{side}_duration_measurement"])
    values["a_duration_plan"] = tenths(values["a_duration_plan"])
    values["max_duration"] = tenths(values["max_duration"])
    records = [
        {"ref": ref, "material_id": ref.split(".", 1)[0], "text": template.format_map(values)}
        for ref, template in config["records"].items()
    ]
    if {record["material_id"] for record in records} != set(MATERIAL_IDS) or not (
        set(PROOF_REFS.values()) <= {record["ref"] for record in records}
    ):
        raise ValueError("M5_SPEC02_FACT_RECORDS_INVALID")
    return records


def matching_review_basis(basis: dict) -> str | None:
    """Return the first field that does not select the designated source record."""
    for field, expected in PROOF_REFS.items():
        if basis.get(field) != expected:
            return field
    return None


def sent_with_records(messages: list[dict], records: list[dict], *, candidate: dict | None = None) -> bool:
    for message in messages:
        if message.get("role") != "user":
            continue
        try:
            data = json.loads(message["content"])
        except (KeyError, ValueError, TypeError):
            continue
        if (isinstance(data, dict) and data.get("spec02_records") == records
                and (candidate is None or data.get("candidate_as") == candidate)):
            return True
    return False


def presentation_matches(candidate: dict, presentation: dict) -> bool:
    docs = {row["MaterialID"]: row["Текст"] for row in candidate["Материалы"]}
    shown = [(row["material_id"], row["text"]) for row in presentation.get("initial_materials", [])]
    return (presentation.get("introduction") == docs["P00"]
            and shown == [(material, docs[material]) for material in MATERIAL_IDS[1:]])


def material_findings(candidate: dict, records: list[dict]) -> list[dict]:
    """Verify the actual public text; private facts alone cannot admit a document."""
    materials = candidate.get("Материалы")
    docs = {row["MaterialID"]: " ".join(row["Текст"].split())
            for row in materials if isinstance(row, dict) and isinstance(row.get("MaterialID"), str)
            and isinstance(row.get("Текст"), str)} if isinstance(materials, list) else {}
    findings = []
    for material_id in MATERIAL_IDS:
        remaining = docs.get(material_id, "")
        for record in (item for item in records if item["material_id"] == material_id):
            expected = record["text"]
            if remaining.count(expected) == 1:
                remaining = remaining.replace(expected, " ", 1)
                continue
            code = "SPEC02_RECORD_MISMATCH"
            reason = f"В {material_id} должна дословно присутствовать закреплённая запись {record['ref']}."
            actual = docs.get(material_id, "")
            if record["ref"] == PROOF_REFS["b_ref"]:
                prefix, _, period_and_basis = expected.partition("Период: ")
                after = actual.partition(prefix + "Период: ")[2]
                found = cited_period(after.partition(". ")[0])
                scheduled = cited_period(period_and_basis.partition(". ")[0])
                if found and scheduled and found.bounds != scheduled.bounds:
                    code = "INCOMPARABLE_ADVANTAGE"
                    reason = f"В M04 указан период «{found.text}» вместо общего периода планов A и B «{scheduled.text}»."
            findings.append({"code": code, "material_id": material_id, "record_ref": record["ref"],
                             "actual": actual, "expected": expected, "reason": reason})
        if any(finding["material_id"] == material_id for finding in findings):
            continue
        if (material_id == "M06" and remaining.strip()) or re.search(r"\d", _UNNUMBERED.sub("", remaining)):
            findings.append({"code": "SPEC02_EXTRA_CLAIM", "material_id": material_id,
                             "actual": remaining.strip(), "expected": "Только закреплённые условия и величины.",
                             "reason": f"В {material_id} добавлено утверждение вне закреплённых записей."})
    return findings
