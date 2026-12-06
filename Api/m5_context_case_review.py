"""PM-03 diagnostic review of a pinned Case and the selected version of its AS."""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from Api.m5_case_runtime import checksum
from Api.preparation_observation import reference

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = Path("assessment_definitions/prompts/m5_context_case_review")
CURRENT = "v1"
REQUEST_REF = "context_case_rule"
KINDS = {"contradiction", "insufficient_context", "passport_uncertainty"}
logger = logging.getLogger(__name__)


def rule_ref(version=CURRENT):
    path = PACKAGE / version / "prompt.md"
    manifest = json.loads((ROOT / path.parent / "manifest.json").read_bytes())
    return {"id": PACKAGE.name, "version": version, "path": str(path),
            "checksum": manifest["artifacts"][0]["sha256"]}


def load_rule(version=CURRENT):
    directory = ROOT / PACKAGE / version
    manifest = json.loads((directory / "manifest.json").read_bytes())
    raw = (directory / "prompt.md").read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    rule = {"id": PACKAGE.name, "version": version, "path": str(PACKAGE / version / "prompt.md"),
            "checksum": digest}
    if (manifest.get("schema_version"), manifest.get("id"), manifest.get("version"), manifest.get("status"),
            manifest.get("artifacts")) != (1, rule["id"], version, "draft", [{"name": "prompt.md", "sha256": digest}]):
        raise ValueError("M5_CONTEXT_CASE_RULE_INTEGRITY")
    return rule, raw.decode("utf-8")


def _value(sources, path):
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("invalid_source_path")
    value = sources
    for part in path.split("/")[1:]:
        key = part.replace("~1", "/").replace("~0", "~")
        value = value[int(key)] if isinstance(value, list) and key.isdecimal() else value[key]
    return value


def _text(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("invalid_review_text")
    return value.strip()


def _citation(sources, citation):
    path = citation["path"]
    quote = _text(citation["quote"], 1000)
    value = _value(sources, path)
    if not isinstance(value, str) or quote not in value:
        raise ValueError("unbound_review_quote")
    return {"path": path, "quote": quote}


def _findings(raw, sources, *, stage):
    if not isinstance(raw, dict) or set(raw) != {"findings"} or not isinstance(raw["findings"], list):
        raise ValueError("invalid_review_envelope")
    by_cause = {}
    for item in raw["findings"]:
        kind = item["kind"]
        requirement = _citation(sources, item["requirement"])
        if kind not in KINDS or not requirement["path"].startswith("/passport/"):
            raise ValueError("invalid_review_kind_or_requirement")
        premise = _text(item["premise"], 220)
        consequence = _text(item["consequence"], 1200)
        evidence = [_citation(sources, citation) for citation in item["evidence"]]
        checked = list(dict.fromkeys(item["checked"]))
        for path in checked:
            _value(sources, path)
        alternatives = [_text(value, 600) for value in item["alternatives"]]
        paths = {citation["path"].split("/")[1] for citation in evidence}
        if kind == "contradiction" and not paths & {"context", "candidate", "selection"}:
            raise ValueError("missing_contradiction_evidence")
        if kind == "insufficient_context" and (not checked or not alternatives):
            raise ValueError("missing_search_basis")
        if stage == "materials" and "candidate" not in paths:
            raise ValueError("missing_material_evidence")
        key = checksum([requirement["path"], " ".join(premise.casefold().split())])
        if key in by_cause:
            previous = by_cause[key]
            if previous["kind"] != kind:
                raise ValueError("ambiguous_review_conclusion")
            for citation in evidence:
                if citation not in previous["evidence"]:
                    previous["evidence"].append(citation)
            previous["checked"] = list(dict.fromkeys([*previous["checked"], *checked]))
            previous["alternatives"] = list(dict.fromkeys([*previous["alternatives"], *alternatives]))
            continue
        by_cause[key] = {"key": key, "kind": kind, "requirement": requirement, "premise": premise,
                         "consequence": consequence, "evidence": evidence, "checked": checked,
                         "alternatives": alternatives}
    return list(by_cause.values())


def assess(*, rule, operation_id, stage, sources, refs, gateway, candidate_checksum=None, previous=()):
    receipt = {"rule": rule, "stage": stage, "review_operation_id": operation_id, "input_checksum": checksum(sources),
               "sources": refs, "candidate_checksum": candidate_checksum}
    dispatch_id = f"{operation_id}:context-case:{stage}:{receipt['input_checksum'][:16]}"
    from Api import cycle_review_capture

    step = "rule"
    try:
        frozen, prompt = load_rule(rule["version"])
        if frozen != rule:
            raise ValueError("M5_CONTEXT_CASE_RULE_INTEGRITY")
        prior = [{"requirement": item["requirement"], "premise": item["premise"]} for item in previous]
        payload = {"stage": stage, "sources": sources, "previous_findings": prior}
        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]
        step = "provider"
        response = cycle_review_capture.invoke(
            gateway, messages, role="context_review", trace=True,
            capture_refs={"candidate_checksum": candidate_checksum, "stage": stage}, routing_key=dispatch_id, temperature=0, timeout_seconds=45, max_tokens=4500,
            response_format={"type": "json_object"},
        )
        step = "response"
        if response.sent.get("messages") != messages:
            raise ValueError("M5_CONTEXT_CASE_DISPATCH_MISMATCH")
        findings = _findings(json.loads(response.content), sources, stage=stage)
    except Exception as exc:
        # Keep transport/contract failures distinct from a substantive conclusion.
        logger.warning("Context case review failed preparation=%s stage=%s error=%s",
                       reference("cycle", operation_id), stage, type(exc).__name__)
        result = {**receipt, "status": "technical_error", "error_step": step, "error_category": type(exc).__name__}
    else:
        result = {**receipt, "status": "findings" if findings else "compatible", "findings": findings,
                  "model": response.sent.get("model"), "response_checksum": hashlib.sha256(response.content.encode()).hexdigest()}
    if step != "rule":
        cycle_review_capture.record_processing({"kind": "context_review", "receipt": result},
                                               attempt_id=cycle_review_capture.last_attempt_id())
    return result


def passport_source(case_version):
    for field in ("passport", "author_case_source"):
        if isinstance(case_version.get(field), dict) and case_version[field]:
            return case_version[field]
    return case_version


def materials_projection(candidate):
    if not isinstance(candidate, dict) or not isinstance(candidate.get("execution_payload"), dict):
        return {}
    execution = candidate["execution_payload"]
    return {"participant_payload": candidate.get("participant_payload") or {},
            "execution_payload": {key: execution[key] for key in ("materials", "scenario", "characters", "runtime_rules")
                                  if key in execution}}
