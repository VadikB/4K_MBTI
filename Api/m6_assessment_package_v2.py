from __future__ import annotations

import hashlib
import json
from pathlib import Path

from Api.llm.provider_contract import load_provider_contract
from Api.m6_assessment_contracts import AssessmentOutput

ROOT = Path(__file__).resolve().parents[1]
INTERIM_REF = "m6_indicator_assessment/1.0.1"
FINAL_REF = "m6_indicator_assessment/1.0.2"
SUPPORTED_REFS = frozenset({INTERIM_REF, FINAL_REF})


def load_mechanism(ref: str = INTERIM_REF, directory: Path | None = None,
                   source_set: Path | None = None, provider_contract: Path | None = None) -> dict:
    if ref not in SUPPORTED_REFS:
        raise ValueError("M6_ASSESSMENT_MECHANISM_UNSUPPORTED")
    version = ref.rsplit("/", 1)[1]
    directory = directory or ROOT / "assessment_definitions/prompts/m6_indicator_assessment" / f"v{version}"
    manifest = json.loads((directory / "manifest.json").read_bytes())
    expected = (1, "m6_indicator_assessment", version, "draft", "m6_indicator_assessment_qa", "PM-05")
    actual = tuple(manifest.get(key) for key in ("schema_version", "id", "version", "status", "scope", "owner"))
    previous = INTERIM_REF if ref == FINAL_REF else "m6_indicator_assessment/1.0.0"
    if actual != expected or manifest.get("supersedes") != previous:
        raise ValueError("M6_ASSESSMENT_PACKAGE_INVALID")
    names = ("prompt.md", "retry.md") if ref == FINAL_REF else ("prompt.md",)
    artifacts = {name: (directory / name).read_bytes() for name in names}
    checksums = {name: hashlib.sha256(content).hexdigest() for name, content in artifacts.items()}
    if manifest.get("artifacts") != [{"name": name, "sha256": checksums[name]} for name in names]:
        raise ValueError("CHECKSUM_MISMATCH")
    source = manifest.get("source") or {}
    entries = json.loads((source_set or ROOT / "docs/methodology/source-sets/2026-10-01/manifest.json").read_bytes())["entries"]
    registered = next((x for x in entries if x["id"] == source.get("id") and x["version"] == source.get("version")), None)
    if not registered or registered["sha256"] != source.get("sha256") or hashlib.sha256((ROOT / registered["path"]).read_bytes()).hexdigest() != source.get("sha256"):
        raise ValueError("SOURCE_UNRESOLVED")
    config = manifest.get("execution") or {}
    provider = load_provider_contract((provider_contract / "manifest.json") if provider_contract else None)
    for key in ("timeout_seconds", "max_tokens", "max_input_bytes", "lease_seconds", "validation_attempts"):
        if type(config.get(key)) is not int or config[key] <= 0:
            raise ValueError("M6_ASSESSMENT_PACKAGE_INVALID")
    if config["validation_attempts"] > 2 or config["lease_seconds"] <= config["timeout_seconds"]:
        raise ValueError("M6_ASSESSMENT_PACKAGE_INVALID")
    return {
        "ref": ref, "manifest": manifest, "prompt": artifacts["prompt.md"].decode(),
        **({"retry_instruction": artifacts["retry.md"].decode().strip()} if ref == FINAL_REF else {}),
        "schema": AssessmentOutput.model_json_schema(), "handler": "m6-indicator-assessment/1",
        "operation": {"provider": provider["provider"], "endpoint": provider["endpoint"],
            "model": provider["model"],
            "parameters": {key: config[key] for key in ("temperature", "timeout_seconds", "max_tokens")},
            "prompt_ref": {"id": manifest["id"], "version": version, "checksum": checksums["prompt.md"]},
            "response_format": "json_object", "thinking": provider["thinking"],
            "provider_contract": {"version": provider["version"], "checksum": provider["checksum"]}},
        "max_input_bytes": config["max_input_bytes"], "lease_seconds": config["lease_seconds"],
        "validation_attempts": config["validation_attempts"],
    }
