"""Operation-bound facts and participant-visible records for corporate SPEC.02."""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import json
import re

from Api.m5_case_runtime import checksum
from Api.m5_source_calculations import CLOCK, duration_quote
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
P00_CHECK = "common.professional_consistency"
P00_UNSOURCED = "SPEC02_P00_UNSOURCED_TEXT"
MATERIAL_FAILURES = {"SPEC02_RECORD_MISMATCH", "SPEC02_EXTRA_CLAIM", "INCOMPARABLE_ADVANTAGE", P00_UNSOURCED}
_UNNUMBERED = re.compile(r"\b(?:P00|M0[1-6])\b|\bверсия\s*[:№]?\s*(?:\d+\.)+\d+\b", re.IGNORECASE)
_CLOCK_TIME = re.compile(rf"(?<![\w:]){CLOCK}(?![\w:])")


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


def p00_sources(rules: dict, profile: dict, grounding: dict) -> dict:
    """Use the already-bound M4 evidence, with separate sources for case conditions."""
    allowed_refs = rules["p00_record_refs"]
    if (not isinstance(allowed_refs, list) or not all(isinstance(ref, str) for ref in allowed_refs)
            or len(set(allowed_refs)) != len(allowed_refs)
            or not set(allowed_refs) <= rules["facts"]["records"].keys() - {"P00.task"}):
        raise ValueError("M5_SPEC02_P00_RECORD_REFS_INVALID")
    paths = grounding["sources"]["function"] + grounding["sources"]["subject"]
    work_sources = {}
    for path in dict.fromkeys(paths):
        value = profile
        for component in path.removeprefix("profile/").split("/"):
            value = value[component]
        values = [value] if isinstance(value, str) else value if isinstance(value, (tuple, list)) else []
        quotes = [item for item in values if isinstance(item, str) and item.strip()]
        if quotes:
            work_sources[path] = quotes
    return {"opening": grounding["p00"]["task_opening"], "profile_sources": work_sources,
            "record_refs": allowed_refs,
            **({"sentence_ends": rules["p00_sentence_ends"]} if "p00_sentence_ends" in rules else {})}


def bind_m02(candidate: dict, records: list[dict], slot: str) -> tuple[dict, bool]:
    """Fill the reserved M02 text before checks. A submitted body still faces admission unchanged."""
    materials = candidate.get("Материалы")
    if not isinstance(materials, list):
        return candidate, False
    for index, row in enumerate(materials):
        if isinstance(row, dict) and row.get("MaterialID") == "M02" and row.get("Текст") == slot:
            text = "\n\n".join(record["text"] for record in records if record["material_id"] == "M02")
            return {**candidate, "Материалы": [*materials[:index], {**row, "Текст": text}, *materials[index + 1:]]}, True
    return candidate, False


def _materials(candidate: dict) -> dict[str, str]:
    rows = candidate.get("Материалы")
    return {row["MaterialID"]: row["Текст"]
            for row in rows if isinstance(row, dict) and isinstance(row.get("MaterialID"), str)
            and isinstance(row.get("Текст"), str)} if isinstance(rows, list) else {}


def _paragraphs(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"\n[^\S\n]*\n", text.strip()) if part.strip()]


def review_rule(checks: list[dict], field: str) -> str | None:
    requirement = next((item.get("requirement") for item in checks if item["check_id"] == P00_CHECK), None)
    return requirement.get(field) if isinstance(requirement, dict) else None


def review_profile_evidence(sources: dict | None, checks: list[dict]) -> list[dict] | None:
    if sources is None or not review_rule(checks, "p00_profile_evidence"):
        return None
    return [{"profile_ref": ref, "profile_quote": quote}
            for ref, quotes in sources["profile_sources"].items() for quote in quotes]


def review_paragraphs(candidate: dict | None, records: list[dict] | None, sources: dict | None,
                      checks: list[dict]) -> list[dict] | None:
    """Locate sources in the candidate; the reviewer still assesses the whole text."""
    if not (isinstance(candidate, dict) and records and sources and review_rule(checks, "p00_review_sources")):
        return None

    allowed = {record["text"]: record for record in records if record["ref"] in sources["record_refs"]}
    task = next(record for record in records if record["ref"] == "P00.task")
    result = []
    for number, text in enumerate(_paragraphs(_materials(candidate).get("P00", "")), start=1):
        basis = {"kind": "unbound"}
        if number == 1 and text == sources["opening"]:
            basis = {"kind": "opening", "field": "spec02_p00.opening"}
        elif number == 2:
            basis = {"kind": "professional_context", "field": "spec02_p00.profile_sources"}
        elif number == 3 and text == task["text"]:
            basis = {"kind": "case_record", "record": task}
        elif number > 3 and (record := allowed.pop(text, None)) is not None:
            basis = {"kind": "case_record", "record": record}
        result.append({"paragraph_no": number, "candidate_text": text, "basis": basis})
    return result


def _p00_parts(text: str, records: list[dict], sources: dict) -> tuple[str | None, str | None]:
    paragraphs = _paragraphs(text)
    source_text = {record["ref"]: record["text"] for record in records}
    opening, task = sources["opening"], source_text["P00.task"]
    approved = {source_text[ref] for ref in sources["record_refs"]}
    if len(paragraphs) < 3 or paragraphs[0] != opening or paragraphs[2] != task:
        return None, "\n\n".join(part for part in paragraphs if part not in {opening, task}) or text
    context = paragraphs[1]
    sentence_ends = re.escape(sources.get("sentence_ends", ".!?;"))
    if context in {opening, task} or context in approved or re.search(rf"[{sentence_ends}]\s+\S", context):
        return None, context
    # Outside the one M4 paragraph, every additional block is a whole case record.
    for paragraph in paragraphs[3:]:
        if paragraph not in approved:
            return None, paragraph
        approved.remove(paragraph)
    return context, None


def check_p00_basis(basis: object, candidate: dict, records: list[dict], sources: dict) -> str | None:
    context, material_error = _p00_parts(_materials(candidate).get("P00", ""), records, sources)
    if material_error is not None:
        # A defect in the material is handled by the deterministic check and its repair.
        return None
    if not isinstance(basis, dict):
        return "p00_basis"
    if basis.get("context_quote") != context:
        return "p00_basis.context_quote"
    evidence = basis.get("profile_evidence")
    if not isinstance(evidence, list) or not evidence:
        return "p00_basis.profile_evidence"
    for index, item in enumerate(evidence):
        path = f"p00_basis.profile_evidence.{index}"
        ref = item.get("profile_ref") if isinstance(item, dict) else None
        if not isinstance(ref, str) or ref not in sources["profile_sources"]:
            return f"{path}.profile_ref"
        quote = item.get("profile_quote")
        if (not isinstance(quote, str) or not quote.strip()
                or not any(quote in source for source in sources["profile_sources"][ref])):
            return f"{path}.profile_quote"
    return None


def sent_with_records(messages: list[dict], records: list[dict], *, candidate: dict | None = None,
                      p00: dict | None = None, p00_paragraph_sources: list[dict] | None = None,
                      p00_profile_evidence_options: list[dict] | None = None) -> bool:
    for message in messages:
        if message.get("role") != "user":
            continue
        try:
            data = json.loads(message["content"])
        except (KeyError, ValueError, TypeError):
            continue
        if (isinstance(data, dict) and data.get("spec02_records") == records and data.get("spec02_p00") == p00
                and data.get("p00_paragraph_sources") == p00_paragraph_sources
                and data.get("p00_profile_evidence_options") == p00_profile_evidence_options
                and (candidate is None or data.get("candidate_as") == candidate)):
            return True
    return False


def presentation_matches(candidate: dict, presentation: dict, *, numbered: bool = False) -> bool:
    docs = {row["MaterialID"]: row for row in candidate["Материалы"]}
    shown = presentation.get("initial_materials", [])
    if (presentation.get("introduction") != docs["P00"]["Текст"]
            or [(row["material_id"], row["text"]) for row in shown]
            != [(material, docs[material]["Текст"]) for material in MATERIAL_IDS[1:]]):
        return False
    return not numbered or (presentation.get("number_initial_materials") is True
                            and all(row.get("title") == docs[row["material_id"]]["Название"].strip() for row in shown))


def material_findings(candidate: dict, records: list[dict], *, p00: dict | None = None) -> list[dict]:
    """Verify the actual public text; private facts alone cannot admit a document."""
    texts = _materials(candidate)
    docs = {key: " ".join(value.split()) for key, value in texts.items()}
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
        if material_id == "P00" and p00 is not None:
            context, unbound = _p00_parts(texts[material_id], records, p00)
            reason = "Свяжи профессиональный контекст P00 с профилем M4. Условия и сроки бери из закреплённых записей ситуации."
            if context is not None:
                clock = _CLOCK_TIME.search(context)
                deadline = clock[0] if clock else duration_quote(context)
            else:
                deadline = None
            if deadline is not None:
                # The profile paragraph can only describe work. Case deadlines use the record blocks checked above.
                unbound = context
                reason = (f"В профессиональном абзаце P00 указан срок «{deadline}». "
                          "Обещание требует закреплённой записи ситуации, подтверждающей, кто, что и к какому моменту предоставит. "
                          "Убери обещание из абзаца M4. Если его подтверждает разрешённая запись, используй её целиком после P00.task.")
            if unbound is not None:
                findings.append({
                    "code": P00_UNSOURCED, "material_id": material_id, "record_ref": "P00.task",
                    "actual": unbound, "expected": {"profile_paragraph": "M4", "case_records": ["P00.task", *p00["record_refs"]]},
                    "reason": reason,
                })
            continue
        if (material_id == "M06" and remaining.strip()) or re.search(r"\d", _UNNUMBERED.sub("", remaining)):
            findings.append({"code": "SPEC02_EXTRA_CLAIM", "material_id": material_id,
                             "actual": remaining.strip(), "expected": "Только закреплённые условия и величины.",
                             "reason": f"В {material_id} добавлено утверждение вне закреплённых записей."})
    return findings
