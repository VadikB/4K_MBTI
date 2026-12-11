"""Только проверяемое чтение прежнего Specialist release для истории/fixtures.

Старый publication/planning executor удалён в №07. Текущая публикация:
python -m scripts.release_specialist_test (guard общего TEST, lifecycle №03).
"""
from pathlib import Path
import json
from Api.assessment_programs import publish_catalog_configuration as release_configuration
from Api.m5_case_runtime import canonical_bytes
from Api.m5_package import digest
from Api.pilot_plan_admission import _require
ROOT=Path(__file__).resolve().parents[1]
RELEASE_DIR=ROOT/'assessment_definitions/planning/specialist_pilot_release/2.0'


def load_release(directory: Path) -> tuple[dict, dict]:
    manifest_bytes = (directory / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    proposal_bytes = (directory / "m7-proposal.json").read_bytes()
    _require(manifest["contract"] == "specialist_pilot_release/1"
             and digest(proposal_bytes) == manifest["proposal_sha256"], "RELEASE_SOURCE_CHECKSUM_MISMATCH")
    proposal = json.loads(proposal_bytes)
    content = {key: value for key, value in proposal.items() if key not in ("decisions", "proposal_content_sha")}
    _require(digest(canonical_bytes(content).removesuffix(b"\n"))
             == proposal["proposal_content_sha"] == manifest["proposal_content_sha"],
             "RELEASE_PROPOSAL_CHECKSUM_MISMATCH")
    manifest["manifest_sha256"] = digest(manifest_bytes)
    return manifest, proposal
