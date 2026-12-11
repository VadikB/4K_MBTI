"""Повторная tester-only проверка сохранённых PERS AS по protocol v2, без регенерации."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from Api.llm.deepseek_gateway import DeepSeekGateway
from scripts.run_evidence import matrix_input, matrix_output, write_json
from scripts.run_functional_personalization_matrix import (
    DEFAULT_OUTPUT, SOURCE, _case_source, _provider_record, digest, read_json,
)





def old_status(stem: str, inputs: Path) -> str:
    path = inputs / "tester" / f"{stem}.json"
    return str(read_json(path)["conclusion"].get("status", "INDETERMINATE")) if path.exists() else "NOT_RUN"


def blocker_report(results: list[dict]) -> dict:
    groups: dict[str, dict] = {}
    for result in results:
        aggregation = result["aggregation"]
        for bucket in ("deterministic_failures", "blocking_failures", "incomplete_checks", "review_required"):
            for item in aggregation.get(bucket, []):
                findings = item.get("findings") or [{"code": item.get("code") or item.get("check_id"),
                                                       "paths": [], "reason": item.get("reason") or ""}]
                for finding in findings:
                    code = str(finding.get("code") or item.get("check_id") or "UNCLASSIFIED")
                    key = f"{bucket}:{code}"
                    group = groups.setdefault(key, {"bucket": bucket, "code": code, "count": 0, "examples": []})
                    group["count"] += 1
                    if len(group["examples"]) < 5:
                        group["examples"].append({
                            "test_id": result["test_id"], "case_id": result["case_id"],
                            "check_id": item.get("check_id") or item.get("code"),
                            "requirement": item.get("requirement"), "source_ref": item.get("source_ref"),
                            "paths": finding.get("paths") or item.get("evidence_paths") or [],
                            "reason": finding.get("reason") or item.get("reason"),
                        })
    return {"schema_version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
            "groups": sorted(groups.values(), key=lambda x: (-x["count"], x["code"]))}
