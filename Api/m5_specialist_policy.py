"""Pinned preparation policy for the new corporate Specialist assignments."""
from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEPENDENCY = "m5_specialist_preparation_policy"
POLICY_ID = "specialist-preparation"
POLICY_VERSION = "1.4"
RULES_PATHS = {version: f"assessment_definitions/planning/specialist_preparation/{version}/rules.json"
               for version in ("1.0", "1.1", "1.2", "1.3", "1.4")}
STRICT_SUPPLEMENT_PROTOCOL = "strict-envelope-v1"
SAME_CLAIM_SOURCE_BINDING = "same-claim-v1"
ERROR = "M5_SPECIALIST_PREPARATION_POLICY_INVALID"


def _read(root: Path, version: str) -> dict:
    if not isinstance(version, str) or version not in RULES_PATHS:
        raise ValueError(ERROR)
    path = RULES_PATHS[version]
    data = (root / path).read_bytes()
    rules = json.loads(data)
    if (rules.get("schema_version"), rules.get("id"), rules.get("version"), rules.get("status")) != (
        1, POLICY_ID, version, "draft",
    ):
        raise ValueError(ERROR)
    if rules.get("route") != {
        "unsatisfied_coverage": "continue_if_nonempty",
        "no_available_cases": "stop",
        "participant_clarification": False,
        **({"selection": "ranked_contribution"} if version != "1.0" else {}),
    }:
        raise ValueError(ERROR)
    if version in {"1.2", "1.3", "1.4"} and set(rules.get("work_task_protocol", {})) != {
        "selection_instruction", "repair_instruction", "verify_instruction", "criteria",
    }:
        raise ValueError(ERROR)
    if version in {"1.3", "1.4"}:
        supplements = rules.get("supplements")
        if (not isinstance(supplements, dict)
                or supplements.get("response_protocol") != STRICT_SUPPLEMENT_PROTOCOL
                or not isinstance(correction := supplements.get("technical_correction_instruction"), str)
                or not correction.strip()
                or not isinstance(markers := supplements.get("training_condition_markers"), list)
                or not markers or any(not isinstance(marker, str) or not marker.strip() for marker in markers)):
            raise ValueError(ERROR)
    if version == "1.4":
        hints = supplements.get("technical_correction_hints")
        profile_fit = rules.get("profile_fit")
        if (not isinstance(profile_fit, dict) or profile_fit.get("fragment_selection") != "zero_based_indices"
                or supplements.get("source_binding") != SAME_CLAIM_SOURCE_BINDING
                or not isinstance(hints, dict) or not hints
                or any(not isinstance(text, str) or not text.strip() for text in hints.values())
                or "default" not in hints):
            raise ValueError(ERROR)
    rules["ref"] = {"id": POLICY_ID, "version": version,
                    "path": path, "checksum": sha256(data).hexdigest()}
    return rules


def binding_ref(program_ref: dict, catalog_ref: dict, *, root: Path = ROOT,
                version: str = POLICY_VERSION) -> dict | None:
    if program_ref.get("code") != "specialist_pilot" or program_ref.get("version") != "2.2":
        return None
    rules = _read(root, version)
    for pinned, row in ((rules["binding"]["program"], program_ref), (rules["binding"]["catalog"], catalog_ref)):
        if any(row.get(key) != value for key, value in pinned.items()):
            raise ValueError(ERROR)
    return rules["ref"]


def load(ref: dict, *, root: Path = ROOT) -> dict:
    if not isinstance(ref, dict):
        raise ValueError(ERROR)
    rules = _read(root, ref.get("version"))
    if ref != rules["ref"]:
        raise ValueError(ERROR)
    return rules
