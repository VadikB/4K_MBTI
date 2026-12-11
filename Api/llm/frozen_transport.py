"""Общий транспорт закреплённых provider/prompt операций; без сценарного rule engine."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
from typing import Any
from Api.config import settings
from Api.llm.contracts import LlmGatewayError
from Api.llm.deepseek_gateway import DeepSeekGateway
from Api.llm.provider_contract import load_provider_contract,operation_parameters

def _prompt_bundle(name: str, version: str = "v1", package_path: Path | None = None) -> tuple[str, dict]:
    repository_root = Path(__file__).resolve().parents[2]
    package_root = repository_root / f"assessment_definitions/prompts/{name}"
    root = package_path or (package_root / version)
    if not root.is_dir():
        matches = [candidate for candidate in package_root.iterdir() if candidate.is_dir()
                   and json.loads((candidate / "manifest.json").read_text()).get("version") == version]
        if len(matches) != 1:
            raise RuntimeError(f"{name.upper()}_PROMPT_VERSION_UNAVAILABLE:{version}")
        root = matches[0]
    manifest = json.loads((root / "manifest.json").read_text())
    prompt_bytes = (root / "prompt.md").read_bytes()
    prompt_checksum = hashlib.sha256(prompt_bytes).hexdigest()
    if prompt_checksum != manifest["artifacts"][0]["sha256"]:
        raise RuntimeError(f"{name.upper()}_PROMPT_CHECKSUM_MISMATCH")
    return prompt_bytes.decode(), {
        "id": manifest["id"], "version": manifest["version"], "checksum": prompt_checksum,
        "path": root.relative_to(repository_root).as_posix(),
    }

def _prompt_ref_matches(actual: dict, expected: dict) -> bool:
    required = ("id", "version", "checksum")
    return all(actual.get(key) == expected.get(key) for key in required) and (
        not expected.get("path") or actual.get("path") == expected.get("path")
    )

def _gateway_for(operation: dict | None, gateway: Any | None) -> Any:
    if not operation:
        return gateway or DeepSeekGateway()
    expected_endpoint = str(operation["endpoint"])
    base_url = expected_endpoint.removesuffix("/chat/completions")
    resolved = gateway or DeepSeekGateway(base_url=base_url, model=str(operation["model"]))
    actual_endpoint = f"{str(getattr(resolved, 'base_url', base_url)).rstrip('/')}/chat/completions"
    actual_model = str(getattr(resolved, "model", operation["model"]))
    if getattr(resolved, "enabled", True) and (
        actual_endpoint != expected_endpoint or actual_model != str(operation["model"])
    ):
        raise RuntimeError("M5_AI_CONFIG_IDENTITY_MISMATCH")
    return resolved

def _call_with_trace(gateway: Any, messages: list[dict], *, operation: dict, routing_key: str,
                     response_contract: dict | None = None, capture_refs: dict | None = None) -> tuple[str, dict]:
    params = operation_parameters(operation)
    intended = {key: operation.get(key) for key in ("provider", "endpoint", "model", "parameters", "prompt_ref", "response_format", "thinking", "provider_contract")}
    if response_contract is not None:
        intended["response_contract"] = response_contract
    from Api import cycle_review_capture

    role = routing_key.split(":", 1)[0]
    try:
        if hasattr(gateway, "chat_with_trace"):
            response = cycle_review_capture.invoke(gateway, messages, role=role, trace=True,
                routing_key=routing_key, capture_refs=capture_refs, **params)
            sent = dict(response.sent)
            provider = dict(response.provider)
            content = response.content
        else:
            content = cycle_review_capture.invoke(gateway, messages, role=role, routing_key=routing_key,
                                                   capture_refs=capture_refs, **params)
            sent = {"provider": operation["provider"], "endpoint": operation["endpoint"],
                    "model": operation["model"], "parameters": params, "messages": messages}
            provider = {"request_id": None, "model": None, "revision": None, "finish_reason": None, "usage": None}
        sent_matches_snapshot = (
            sent.get("provider") == operation["provider"]
            and sent.get("endpoint") == operation["endpoint"]
            and sent.get("model") == operation["model"]
            and sent.get("parameters") == params
        )
        provider_model = provider.get("model")
        provider_model_status = (
            "unreported" if provider_model in (None, "") else
            "same_as_requested" if provider_model == operation["model"] else
            "provider_resolved_alias"
        )
        content = str(content)
        return content, {"intended": intended, "sent": sent, "provider": provider,
                              "response": {"content": content,
                                           "checksum": hashlib.sha256(content.encode("utf-8")).hexdigest()},
                              "identity_status": "sent_matches_snapshot" if sent_matches_snapshot else "sent_mismatch",
                              "provider_model_status": provider_model_status}
    except LlmGatewayError as exc:
        exc.ai_trace = {"intended": intended, "sent": exc.sent, "provider": exc.provider,
                        "identity_status": "technical_failure"}
        raise

def execute_frozen_ai_json(*, operation: dict, prompt_bundle: str, input_value: dict,
                           gateway: Any | None = None, routing_key: str) -> tuple[dict, dict]:
    resolved = _gateway_for(operation, gateway)
    if not resolved.enabled:
        raise RuntimeError("M5_AI_GATEWAY_UNAVAILABLE")
    prompt_version = str((operation.get("prompt_ref") or {}).get("version") or "v1")
    package_path = operation.get("prompt_ref", {}).get("path")
    prompt, prompt_ref = _prompt_bundle(
        prompt_bundle, prompt_version,
        (Path(__file__).resolve().parents[2] / package_path) if package_path else None,
    )
    if not _prompt_ref_matches(prompt_ref, operation["prompt_ref"]):
        raise RuntimeError("M5_AI_PROMPT_IDENTITY_MISMATCH")
    input_bytes = json.dumps(input_value, ensure_ascii=False, sort_keys=True).encode("utf-8")
    max_input_bytes = int((operation.get("limits") or {}).get("max_input_bytes") or 0)
    if max_input_bytes and len(input_bytes) > max_input_bytes:
        exc = ValueError("M5_AI_CONTEXT_LIMIT_EXCEEDED")
        exc.ai_trace = {
            "intended": {key: operation.get(key) for key in
                         ("provider", "endpoint", "model", "parameters", "prompt_ref", "response_format")},
            "sent": {}, "provider": {}, "response": {}, "identity_status": "technical_failure",
        }
        raise exc
    raw, ai_trace = _call_with_trace(
        resolved,
        [{"role": "system", "content": prompt},
         {"role": "user", "content": json.dumps(input_value, ensure_ascii=False)}],
        operation=operation, routing_key=routing_key,
    )
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        exc.ai_trace = ai_trace
        raise
    if not isinstance(value, dict):
        exc = ValueError("M5_AI_RESPONSE_NOT_OBJECT")
        exc.ai_trace = ai_trace
        raise exc
    return value, ai_trace
