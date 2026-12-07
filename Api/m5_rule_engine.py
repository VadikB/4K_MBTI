"""Ограниченный вычислитель правил M5; не исполняет код из артефактов."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from Api.config import settings
from Api.llm.contracts import LlmGatewayError
from Api.llm.deepseek_gateway import DeepSeekGateway
from Api.llm.provider_contract import load_provider_contract, operation_parameters


SAVED_DECISION_MISMATCH = "M5_SAVED_DECISION_MISMATCH"


class RuleOutcome(StrEnum):
    TRUE = "TRUE"
    FALSE = "FALSE"
    UNKNOWN = "UNKNOWN"
    ERROR = "ERROR"


@dataclass(frozen=True)
class Decision:
    outcome: RuleOutcome
    code: str
    basis: str
    turn_ids: tuple[str, ...] = ()
    handler_version: str = "m5-rule-engine/2"
    adapter: str = "server"
    model: str | None = None
    controlled_test: bool = False
    prompt_ref: dict | None = None
    ai_trace: dict | None = None
    details: dict | None = None
    source_attempt_no: int | None = None

    def as_dict(self) -> dict:
        return {
            "outcome": self.outcome.value, "code": self.code, "basis": self.basis,
            "turn_ids": list(self.turn_ids), "handler_version": self.handler_version,
            "adapter": self.adapter, "model": self.model, "controlled_test": self.controlled_test,
            "prompt_ref": self.prompt_ref,
            "ai_trace": self.ai_trace,
            **({"details": self.details} if self.details is not None else {}),
            **({"source_attempt_no": self.source_attempt_no} if self.source_attempt_no is not None else {}),
        }


class SemanticDecisionAdapter(Protocol):
    def decide(self, *, rule: dict, text: str, turn_id: str, context: dict) -> Decision: ...


@dataclass(frozen=True)
class CharacterReply:
    status: str
    content: str | None
    adapter: str
    model: str | None = None
    controlled_test: bool = False
    prompt_ref: dict | None = None
    ai_trace: dict | None = None


class CharacterResponseAdapter(Protocol):
    def respond(self, *, material: dict, character: dict, text: str, turn_id: str, context: dict) -> CharacterReply: ...


class ControlledCharacterAdapter:
    def __init__(self, responses: dict[str, str]): self.responses = responses
    def respond(self, *, material: dict, character: dict, text: str, turn_id: str, context: dict) -> CharacterReply:
        value = self.responses.get(material["material_id"])
        return CharacterReply("COMPLETED" if value else "UNKNOWN", value, "controlled", controlled_test=True)


def _prompt_bundle(name: str, version: str = "v1", package_path: Path | None = None) -> tuple[str, dict]:
    repository_root = Path(__file__).resolve().parents[1]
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


def build_m5_ai_operations_snapshot(*, prompt_packages: dict[str, Path] | None = None,
                                    provider_contract_path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Фиксирует исполнимые настройки; секреты в snapshot не входят."""
    operations = {}
    provider_contract = load_provider_contract(provider_contract_path)
    for code, bundle, version, parameters in (
        ("semantic_decision", "m5_semantic_decision", "v2", {"temperature": 0, "max_tokens": 300, "timeout_seconds": 60}),
        ("character_response", "m5_character_response", "v2", {"temperature": 0.2, "max_tokens": 500, "timeout_seconds": 60}),
        ("technical_c45", "m5_technical_c45", "v1", {"temperature": 0, "max_tokens": 300, "timeout_seconds": 30}),
    ):
        _, prompt_ref = _prompt_bundle(bundle, version, (prompt_packages or {}).get(code))
        operations[code] = {
            "schema_version": 1, "provider": "deepseek",
            "endpoint": provider_contract["endpoint"],
            "model": provider_contract["model"], "parameters": parameters,
            "thinking": provider_contract["thinking"],
            "provider_contract": {key: provider_contract[key] for key in (
                "version", "checksum", "provider", "endpoint", "model", "thinking", "supported_response_formats"
            )},
            "prompt_ref": prompt_ref, "response_format": "json_object",
            "limits": {"max_input_bytes": 200000},
            "identity_policy": {
                "sent_model_must_match_snapshot": True,
                "provider_reported_model": "observe",
                "provider_revision": "observe_if_available",
            },
        }
    return operations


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
        (Path(__file__).resolve().parents[1] / package_path) if package_path else None,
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


class DeepSeekCharacterAdapter:
    def __init__(self, gateway: DeepSeekGateway | None = None, *, operation: dict | None = None):
        self.operation = operation or build_m5_ai_operations_snapshot()["character_response"]
        self.gateway = _gateway_for(self.operation, gateway)
        prompt_version = str((self.operation.get("prompt_ref") or {}).get("version") or "v1")
        package_path = self.operation.get("prompt_ref", {}).get("path")
        self.prompt, self.prompt_ref = _prompt_bundle(
            "m5_character_response", prompt_version,
            (Path(__file__).resolve().parents[1] / package_path) if package_path else None,
        )
        if not _prompt_ref_matches(self.prompt_ref, self.operation["prompt_ref"]):
            raise RuntimeError("M5_AI_PROMPT_IDENTITY_MISMATCH")

    def respond(self, *, material: dict, character: dict, text: str, turn_id: str, context: dict) -> CharacterReply:
        if not self.gateway.enabled:
            return CharacterReply("UNKNOWN", None, "deepseek", self.operation["model"], prompt_ref=self.prompt_ref)
        request = {"character": character, "reaction_constraint": material["reaction_rule"],
                   "assessee_turn": {"turn_id": turn_id, "content": text}, "context": context}
        ai_trace = None
        try:
            raw, ai_trace = _call_with_trace(
                self.gateway, [{"role": "system", "content": self.prompt},
                               {"role": "user", "content": json.dumps(request, ensure_ascii=False)}],
                operation=self.operation,
                routing_key="m5-character:" + hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest())
            # Both character prompts require exactly one unambiguous text field.
            value = json.loads(raw, object_pairs_hook=_unique_response_fields)
            if not isinstance(value, dict) or value.keys() != {"response"}:
                raise ValueError("M5_CHARACTER_RESPONSE_INVALID")
            response = value["response"]
            if not isinstance(response, str) or "\x00" in response:
                raise ValueError("M5_CHARACTER_RESPONSE_INVALID")
            content = response.strip()
            # A malformed role must not abort persistence of the other replies.
            content.encode("utf-8", errors="strict")
            if not any(ch.isprintable() and not ch.isspace() for ch in content):
                raise ValueError("M5_CHARACTER_RESPONSE_INVALID")
            if ai_trace["identity_status"] == "sent_mismatch":
                return CharacterReply("ERROR", None, "deepseek", self.operation["model"], prompt_ref=self.prompt_ref, ai_trace=ai_trace)
            return CharacterReply("COMPLETED", content, "deepseek", self.operation["model"], prompt_ref=self.prompt_ref, ai_trace=ai_trace)
        except Exception as exc:
            return CharacterReply("ERROR", None, "deepseek", self.operation["model"], prompt_ref=self.prompt_ref,
                                  ai_trace=getattr(exc, "ai_trace", None) or ai_trace)


class ControlledSemanticAdapter:
    """Детерминированный адаптер только для проверок механизма."""

    def __init__(self, outcomes: dict[str, str]):
        self.outcomes = outcomes

    def decide(self, *, rule: dict, text: str, turn_id: str, context: dict) -> Decision:
        value = self.outcomes.get(rule["rule_id"], "UNKNOWN")
        if value in rule.get("allowed_codes", ()):
            code = value
            outcome = RuleOutcome.TRUE if value in rule.get("true_codes", (rule.get("true_code", "MATCH"),)) else (
                RuleOutcome.UNKNOWN if value == "UNKNOWN" else RuleOutcome.FALSE)
        else:
            code = rule.get("decision_code", "CONTROLLED")
            outcome = RuleOutcome(value)
        return Decision(outcome, code, "controlled fixture",
                        (turn_id,), adapter="controlled", controlled_test=True)


_DETAIL_FIELD_TYPES = {
    "text": "непустая строка",
    "recipient_ids": "непустой массив уникальных непустых строк",
    "speaker_ids": "непустой массив уникальных непустых строк",
    "fact_ids": "непустой массив уникальных непустых строк",
    "fragments": "массив объектов с полями text (непустая строка) и recipient_ids "
                 "(непустой массив уникальных непустых строк) и необязательным end_text (непустая строка)",
}


def _structured_semantic_prompt(prompt: str) -> str:
    # v1/v2 pinned the short envelope; structured rules supply their own shape.
    preamble, _, old_format = prompt.partition("Верни только JSON с")
    _, _, guidance = old_format.partition(". Если ")
    if not guidance:
        raise ValueError("M5_SEMANTIC_PROMPT_FORMAT_UNSUPPORTED")
    return preamble + "Верни только JSON по response_contract. Если " + guidance


def _nonempty_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _nonempty_ids(value: object) -> bool:
    return (isinstance(value, list) and bool(value)
            and all(_nonempty_text(item) for item in value)
            and len(set(value)) == len(value))


def _fragment_details(value: object) -> bool:
    return isinstance(value, list) and all(
        isinstance(fragment, dict) and {"text", "recipient_ids"} <= fragment.keys() <= {"text", "recipient_ids", "end_text"}
        and _nonempty_text(fragment["text"]) and _nonempty_ids(fragment["recipient_ids"])
        and ("end_text" not in fragment or _nonempty_text(fragment["end_text"]))
        for fragment in value
    )


def _semantic_details(value: dict, schema: dict) -> dict | None:
    required = set(schema.get("required", ()))
    if "details" not in value and not required:
        return None
    details = value.get("details")
    if not isinstance(details, dict) or not required <= details.keys() <= required | set(schema.get("optional", ())):
        raise ValueError("details fields do not match the response contract")
    for key, field_value in details.items():
        if key == "text":
            valid = _nonempty_text(field_value)
        elif key == "fragments":
            valid = _fragment_details(field_value)
        else:
            valid = _nonempty_ids(field_value)
        if not valid:
            raise ValueError(f"invalid details.{key}")
    return details


def _unique_response_fields(pairs: list[tuple[str, Any]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate response fields")
    return fields


class DeepSeekSemanticAdapter:
    def __init__(self, gateway: DeepSeekGateway | None = None, *, operation: dict | None = None):
        self.operation = operation or build_m5_ai_operations_snapshot()["semantic_decision"]
        self.gateway = _gateway_for(self.operation, gateway)
        prompt_version = str((self.operation.get("prompt_ref") or {}).get("version") or "v1")
        package_path = self.operation.get("prompt_ref", {}).get("path")
        self.prompt, self.prompt_ref = _prompt_bundle(
            "m5_semantic_decision", prompt_version,
            (Path(__file__).resolve().parents[1] / package_path) if package_path else None,
        )
        if not _prompt_ref_matches(self.prompt_ref, self.operation["prompt_ref"]):
            raise RuntimeError("M5_AI_PROMPT_IDENTITY_MISMATCH")

    def _request(self, rule: dict, text: str, context: dict) -> tuple[list[dict], dict]:
        allowed = rule.get("allowed_codes", ["MATCH", "NO_MATCH", "UNKNOWN"])
        prompt = {
            "condition": rule.get("condition"), "allowed_codes": allowed,
            "message": text, "factual_context": context,
        }
        system_prompt = self.prompt
        details_by_code = rule.get("details_by_code")
        allow_format_marker = details_by_code is not None and self.operation.get("response_format") == "json_object"
        if details_by_code is not None:
            system_prompt = _structured_semantic_prompt(self.prompt)
            fields = {name for shape in details_by_code.values() for names in shape.values() for name in names}
            prompt["response_contract"] = {
                "required": {"code": "значение из allowed_codes", "basis": "строка"},
                "allowed_codes": allowed,
                "details_by_code": details_by_code,
                "detail_field_types": {name: _DETAIL_FIELD_TYPES[name] for name in sorted(fields)},
                "instruction": "Соблюдай обязательные и необязательные поля details для выбранного code. "
                               "Если поля для кода не заданы, опусти details или оставь пустой объект.",
            }
            if allow_format_marker:
                prompt["response_contract"]["optional"] = {
                    "details": "объект по details_by_code",
                    "type": {"const": "json_object"},
                }
                prompt["response_contract"]["instruction"] += (
                    " На верхнем уровне верни code, basis и details по схеме выбранного code. "
                    "Поле type опусти. Если формат JSON продублирован в type, допустима только строка json_object."
                )
        return [{"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)}], prompt

    def _read_decision(self, rule: dict, turn_id: str, raw: str, ai_trace: dict | None = None) -> Decision:
        allowed = rule.get("allowed_codes", ["MATCH", "NO_MATCH", "UNKNOWN"])
        details_by_code = rule.get("details_by_code")
        allow_format_marker = details_by_code is not None and self.operation.get("response_format") == "json_object"
        response_fields = {"code", "basis", "details"}
        if allow_format_marker:
            response_fields.add("type")
        try:
            value = json.loads(raw, object_pairs_hook=_unique_response_fields if allow_format_marker else None)
            if not isinstance(value, dict):
                raise ValueError("response must be an object")
            code = value.get("code", "UNKNOWN") if details_by_code is None else value.get("code")
            if not isinstance(code, str) or code not in allowed:
                raise ValueError("code outside enum")
            details = None
            if details_by_code is not None:
                if (not isinstance(value.get("basis"), str) or value.keys() - response_fields
                        or ("type" in value and value["type"] != "json_object")):
                    raise ValueError("response fields do not match the response contract")
                details = _semantic_details(value, details_by_code.get(code, {}))
        except ValueError as exc:
            return Decision(RuleOutcome.ERROR, "SEMANTIC_OUTPUT_INVALID", str(exc),
                            (turn_id,), adapter="deepseek", model=self.operation["model"],
                            prompt_ref=self.prompt_ref, ai_trace=ai_trace)
        outcome = RuleOutcome.TRUE if code in rule.get("true_codes", (rule.get("true_code", "MATCH"),)) else (
            RuleOutcome.UNKNOWN if code == "UNKNOWN" else RuleOutcome.FALSE)
        return Decision(outcome, code, str(value.get("basis") or ""), (turn_id,),
                        adapter="deepseek", model=self.operation["model"], prompt_ref=self.prompt_ref,
                        ai_trace=ai_trace, details=details)

    def restore_decision(self, *, rule: dict, text: str, turn_id: str, context: dict, checkpoint: dict) -> Decision:
        messages, prompt = self._request(rule, text, context)
        sent = checkpoint["sent_json"]
        response = checkpoint["response_json"]
        content = response.get("content")
        try:
            system, user = sent["messages"]
            original = json.loads(user["content"], object_pairs_hook=_unique_response_fields)
            same_request = (system == messages[0] and user["role"] == "user"
                            and json.dumps(original, sort_keys=True) == json.dumps(prompt, sort_keys=True))
        except (KeyError, TypeError, ValueError):
            same_request = False
        if (not same_request or sent.get("provider") != self.operation["provider"]
                or sent.get("endpoint") != self.operation["endpoint"] or sent.get("model") != self.operation["model"]
                or sent.get("parameters") != operation_parameters(self.operation) or not isinstance(content, str)
                or response.get("checksum") != hashlib.sha256(content.encode("utf-8")).hexdigest()):
            raise ValueError(SAVED_DECISION_MISMATCH)
        decision = self._read_decision(rule, turn_id, content)
        if decision.outcome != RuleOutcome.TRUE or checkpoint["validation_json"]["result"] != {
            "outcome": decision.outcome.value, "code": decision.code, "basis": decision.basis,
            "handler_version": decision.handler_version,
        }:
            raise ValueError(SAVED_DECISION_MISMATCH)
        return replace(decision, source_attempt_no=checkpoint["attempt_no"])

    def decide(self, *, rule: dict, text: str, turn_id: str, context: dict) -> Decision:
        if not self.gateway.enabled:
            return Decision(RuleOutcome.UNKNOWN, "SEMANTIC_ADAPTER_UNAVAILABLE", "AI gateway unavailable",
                            (turn_id,), adapter="deepseek", model=self.operation["model"], prompt_ref=self.prompt_ref)
        messages, prompt = self._request(rule, text, context)
        from Api import cycle_review_capture

        ai_trace = None
        rule_id = rule.get("rule_id")
        with cycle_review_capture.scoped(rule_id=rule_id, call_attempt=1):
            try:
                raw, ai_trace = _call_with_trace(
                    self.gateway, messages,
                    operation=self.operation, response_contract=prompt.get("response_contract"),
                    routing_key="m5-semantic:" + hashlib.sha256(json.dumps(prompt, sort_keys=True).encode()).hexdigest(),
                )
                if ai_trace["identity_status"] == "sent_mismatch":
                    decision = Decision(RuleOutcome.ERROR, "M5_AI_SENT_CONFIG_MISMATCH", "sent config differs from snapshot",
                                        (turn_id,), adapter="deepseek", model=self.operation["model"],
                                        prompt_ref=self.prompt_ref, ai_trace=ai_trace)
                else:
                    decision = self._read_decision(rule, turn_id, raw, ai_trace)
            except Exception as exc:
                decision = Decision(RuleOutcome.ERROR, "SEMANTIC_ADAPTER_ERROR", type(exc).__name__,
                                    (turn_id,), adapter="deepseek", model=self.operation["model"], prompt_ref=self.prompt_ref,
                                    ai_trace=getattr(exc, "ai_trace", None) or ai_trace)
            cycle_review_capture.record_processing({
                "kind": "dialogue_decision", "status": "rejected" if decision.outcome == RuleOutcome.ERROR else "accepted",
                "code": decision.code, "basis": decision.basis, "outcome": decision.outcome.value,
                "rule_id": rule_id, "handler_version": decision.handler_version,
            }, attempt_id=cycle_review_capture.last_attempt_id())
        return decision


def _combine(kind: str, children: list[Decision]) -> Decision:
    outcomes = [x.outcome for x in children]
    if kind == "not":
        if len(children) != 1:
            raise ValueError("RULE_NOT_ARITY")
        value = children[0].outcome
        mapped = RuleOutcome.FALSE if value == RuleOutcome.TRUE else RuleOutcome.TRUE if value == RuleOutcome.FALSE else value
        return Decision(mapped, "NOT", f"not {value.value}", children[0].turn_ids)
    if RuleOutcome.ERROR in outcomes:
        return Decision(RuleOutcome.ERROR, kind.upper(), "child error")
    if kind == "all":
        if RuleOutcome.FALSE in outcomes:
            return Decision(RuleOutcome.FALSE, "ALL", "at least one false")
        return Decision(RuleOutcome.UNKNOWN if RuleOutcome.UNKNOWN in outcomes else RuleOutcome.TRUE, "ALL", "all children")
    if kind == "any":
        if RuleOutcome.TRUE in outcomes:
            return Decision(RuleOutcome.TRUE, "ANY", "at least one true")
        return Decision(RuleOutcome.UNKNOWN if RuleOutcome.UNKNOWN in outcomes else RuleOutcome.FALSE, "ANY", "all children")
    raise ValueError("RULE_OPERATOR_UNSUPPORTED")


def evaluate_rule(rule: dict, *, state: dict, data: dict, text: str, turn_id: str,
                  semantic_adapter: SemanticDecisionAdapter) -> Decision:
    kind = rule.get("type")
    if kind in {"all", "any", "not"}:
        return _combine(kind, [evaluate_rule(x, state=state, data=data, text=text, turn_id=turn_id,
                                             semantic_adapter=semantic_adapter) for x in rule.get("rules", [])])
    if kind == "state_predicate":
        actual = state.get(rule.get("field"))
        expected = rule.get("equals")
        return Decision(RuleOutcome.TRUE if actual == expected else RuleOutcome.FALSE,
                        "STATE_EQUALS", f"{rule.get('field')}={actual!r}")
    if kind == "data_predicate":
        actual = data.get(rule.get("field"))
        if actual is None:
            return Decision(RuleOutcome.UNKNOWN, "DATA_MISSING", str(rule.get("field")))
        expected = rule.get("equals")
        return Decision(RuleOutcome.TRUE if actual == expected else RuleOutcome.FALSE,
                        "DATA_EQUALS", f"{rule.get('field')}={actual!r}")
    if kind == "semantic_decision":
        return semantic_adapter.decide(rule=rule, text=text, turn_id=turn_id, context={"state": state, "data": data})
    raise ValueError("RULE_OPERATOR_UNSUPPORTED")
