from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "assessment_definitions/reports/m8_basic_report/v1_5"
_ONE_REPLY = ROOT / "assessment_definitions/reports/one_reply_scope/v1/scope.json"
_ONE_REPLY_DIGEST = "fc6ff652d3b53258ff9bdd06814b27e0d9fceed4e7ba9aaaeff23b1bd967dbeb"


def one_reply_scope() -> dict:
    """Закрепить пояснения об области наблюдения при выборе программы."""
    data = _ONE_REPLY.read_bytes()
    if hashlib.sha256(data).hexdigest() != _ONE_REPLY_DIGEST:
        raise ValueError("M8_SCOPE_CHECKSUM_MISMATCH")
    return {**json.loads(data), "checksum": _ONE_REPLY_DIGEST}


def load_package(package: Path = PACKAGE, source_set: Path | None = None) -> dict:
    manifest = json.loads((package / "manifest.json").read_bytes())
    raw = (package / "template.json").read_bytes()
    expected = (1, "m8_basic_report", "draft", "m8_individual_report", "PM-06")
    if (tuple(manifest.get(k) for k in ("schema_version", "id", "status", "scope", "owner")) != expected
            or manifest.get("version") not in {"1.4.1", "1.5.0"}):
        raise ValueError("M8_REPORT_PACKAGE_INVALID")
    if manifest.get("artifacts") != [{"name": "template.json", "sha256": hashlib.sha256(raw).hexdigest()}]:
        raise ValueError("CHECKSUM_MISMATCH")
    source_manifest = json.loads((source_set or ROOT / "docs/methodology/source-sets/2026-10-01" / "manifest.json").read_bytes())
    source = next((x for x in source_manifest["entries"] if x["id"] == manifest["source"]["id"] and x["version"] == manifest["source"]["version"]), None)
    if not source or source["sha256"] != manifest["source"]["sha256"]:
        raise ValueError("SOURCE_CHECKSUM_MISMATCH")
    if hashlib.sha256((ROOT / source["path"]).read_bytes()).hexdigest() != source["sha256"]:
        raise ValueError("SOURCE_CHECKSUM_MISMATCH")
    template = json.loads(raw)
    if template.get("invariants") != {"show_recommendations": False, "derive_skill_level": False,
                                      "derive_competency_score": False, "preserve_exact_fraction": True}:
        raise ValueError("M8_REPORT_INVARIANTS_INVALID")
    return {"manifest": manifest, "template": template, "template_hash": hashlib.sha256(raw).hexdigest()}
