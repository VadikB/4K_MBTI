"""Grounded descriptive projection for an immutable M8 Report revision."""
from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path

from Api.llm.contracts import LlmGatewayError, LlmRequestStopped
from Api import m8_input_policy
from Api.m5_case_runtime import checksum
from Api.one_reply_profile import decision_answer
from Api.w02_answers import normalize_newlines, utf16_length

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "assessment_definitions/prompts/m8_descriptive_report/v2"
WIRE_PACKAGE = ROOT / "assessment_definitions/prompts/m8_descriptive_wire/v1"
WIRE_FULL_W02_PACKAGE = WIRE_PACKAGE.with_name("v2")
SEMANTIC_PACKAGE = ROOT / "assessment_definitions/prompts/m8_semantic_grounding/v2"
GENERATION_EXECUTION = ROOT / "assessment_definitions/prompts/m8_description_generation_execution/v1/manifest.json"
CONTRACT_VERSION = "m8-descriptive-report/1.2.0"
LEGACY_SEMANTIC_CONTRACT = "M8.SemanticGroundingDecision/1"
SEMANTIC_CONTRACT = "M8.SemanticGroundingDecision/2"
logger = logging.getLogger(__name__)
FAILURE_CODE = re.compile(r"M8_DESCRIPTION_[A-Z0-9_]{1,64}")
FORBIDDEN = re.compile(
    r"\b(рекоменду(?:ем|ется|ю)|совету(?:ем|ю)|попробуйте|вам следует|"
    r"упражнени[ея]|план развития|диагноз|профпригодност)\b", re.IGNORECASE,
)
LIMITATIONS_INSTRUCTION = (
    "Каждый элемент limitations и поле text у утверждения вида limitation копируй дословно из "
    "global_limitations, skills[].limitations, bases[].limitations или из сообщения "
    "partial_result.limitation_reasons (message, а при его отсутствии text). "
    "Если подходящей строки нет, оставь массив limitations пустым и не добавляй утверждение вида limitation."
)
SUMMARY_INSTRUCTION = (
    "Если переданные основания позволяют сделать вывод, выбери от одного до четырёх проверяемых утверждений. "
    "Для описания проявления навыка предпочитай точные формулировки confirmed_features из выбранных bases "
    "того же skill_id и укажи их basis_refs. Числа, уровни и полный профиль уже формируются отдельно. "
    "Каждый элемент summary скопируй дословно из text уже включённого утверждения вида, отличного от quote. "
    "Сохрани слова и пунктуацию, не добавляй новых формулировок. Верни не более четырёх элементов summary."
)


def _checked_artifacts(package: Path, manifest: dict, names: tuple[str, ...]) -> tuple[dict, str]:
    files = {name: (package / name).read_bytes() for name in names}
    artifacts = [{"name": name, "sha256": hashlib.sha256(raw).hexdigest()} for name, raw in files.items()]
    if manifest.get("artifacts") != artifacts:
        raise ValueError("CHECKSUM_MISMATCH")
    return files, checksum({"manifest": manifest, "artifacts": artifacts})


def load_package(package: Path = PACKAGE) -> dict:
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    identity = tuple(manifest.get(k) for k in ("schema_version", "id", "status", "scope", "owner"))
    if identity != (1, "m8_descriptive_report", "draft", "m8_descriptive_report", "PM-06"):
        raise ValueError("M8_DESCRIPTION_PACKAGE_INVALID")
    version = manifest.get("version")
    artifact_names = {
        "1.1.0": ("prompt.md", "schema.json"),
        "1.2.0": ("prompt.md", "schema.json", "validator_prompt.md", "validator_schema.json"),
    }.get(version)
    if artifact_names is None:
        raise ValueError("M8_DESCRIPTION_PACKAGE_INVALID")
    files, package_checksum = _checked_artifacts(package, manifest, artifact_names)
    validator_prompt = files["validator_prompt.md"].decode("utf-8") if version == "1.2.0" else None
    validator_schema = json.loads(files["validator_schema.json"]) if version == "1.2.0" else None
    return {"manifest": manifest, "prompt": files["prompt.md"].decode("utf-8"),
            "validator_prompt": validator_prompt, "validator_schema": validator_schema,
            "schema": json.loads(files["schema.json"]), "package_checksum": package_checksum}


def load_wire_package(package: Path = WIRE_PACKAGE) -> tuple[dict, dict]:
    manifest = json.loads((package / "manifest.json").read_bytes())
    version = manifest.get("version")
    if manifest.get("id") != "m8-descriptive-wire" or version not in {"1.0.0", "1.1.0"}:
        raise ValueError("M8_DESCRIPTION_WIRE_PACKAGE_INVALID")
    names = ("prompt.md", "schema.json")
    if version == "1.1.0":
        names += ("context.json",)
    files, signature = _checked_artifacts(package, manifest, names)
    if "context.json" in files:
        _context_policy(files)
    return files, {"id": manifest["id"], "version": version, "checksum": signature}


def _context_policy(files: dict) -> dict:
    policy = json.loads(files["context.json"])
    if (policy.get("schema_version") != 1 or policy.get("answer_length_unit") != "utf16_code_units"
            or policy.get("newlines") != "lf" or type(policy.get("answer_limit")) is not int
            or policy["answer_limit"] <= 0 or type(policy.get("other_value_limit")) is not int
            or policy["other_value_limit"] <= 0 or policy.get("answers") != [
                "user_context.regular_tasks", "user_context.decision_situations",
                "user_context.constraints_and_interactions",
            ]):
        raise ValueError("M8_DESCRIPTION_CONTEXT_POLICY_INVALID")
    return policy


def w02_answer_limit() -> int:
    files, _ = load_wire_package(WIRE_FULL_W02_PACKAGE)
    return _context_policy(files)["answer_limit"]


def freeze_w02_wire(content: dict) -> dict:
    user = content.get("user_context") or {}
    if (user.get("acquaintance_answers") or {}).get("schema_variant") != "corporate":
        return {}
    files, ref = load_wire_package(WIRE_FULL_W02_PACKAGE)
    policy = _context_policy(files)
    # A historically accepted oversized answer keeps the historical selector.
    answers = (user.get("regular_tasks"), decision_answer(user), user.get("constraints_and_interactions"))
    if all(isinstance(value, str) and utf16_length(normalize_newlines(value)) <= policy["answer_limit"]
           for value in answers):
        return {"m8_descriptive_wire": ref}
    return {}


def load_semantic_package(package: Path = SEMANTIC_PACKAGE) -> dict:
    manifest = json.loads((package / "manifest.json").read_bytes())
    keys = ("schema_version", "id", "version", "status", "scope", "owner",
            "legacy_output_contract", "output_contract")
    expected = (1, "m8_semantic_grounding", "2.0.0", "draft", "m8_descriptive_report", "PM-06",
                LEGACY_SEMANTIC_CONTRACT, SEMANTIC_CONTRACT)
    if tuple(manifest.get(key) for key in keys) != expected:
        raise ValueError("M8_DESCRIPTION_VALIDATOR_PACKAGE_INVALID")
    files, package_checksum = _checked_artifacts(package, manifest, ("prompt.md", "schema.json"))
    return {"manifest": manifest, "prompt": files["prompt.md"].decode("utf-8"),
            "schema": json.loads(files["schema.json"]), "package_checksum": package_checksum}


def _load_generation_execution(contract_version: str) -> dict:
    raw = GENERATION_EXECUTION.read_bytes()
    manifest = json.loads(raw)
    keys = ("schema_version", "id", "version", "status", "scope", "owner", "description_contract", "stage")
    expected = (1, "m8_description_generation_execution", "1.0.0", "draft", "m8_descriptive_report", "PM-06",
                contract_version, "generation")
    max_tokens = manifest.get("max_tokens")
    if tuple(manifest.get(key) for key in keys) != expected or type(max_tokens) is not int or max_tokens <= 0:
        raise ValueError("M8_DESCRIPTION_GENERATION_EXECUTION_INVALID")
    return {"id": manifest["id"], "version": manifest["version"], "checksum": hashlib.sha256(raw).hexdigest(),
            "max_tokens": max_tokens}


def _profile_context(snapshot: dict | None, policy: dict | None = None) -> list[dict]:
    content = (snapshot or {}).get("content") or {}
    user = content.get("user_context") or {}
    values = []
    paths = {
        "user_context.regular_tasks": user.get("regular_tasks"),
        "user_context.decision_situations": decision_answer(user),
        "user_context.constraints_and_interactions": user.get("constraints_and_interactions"),
        "role_profile.card.typical_tasks": ((content.get("role_profile") or {}).get("card") or {}).get("typical_tasks"),
        "organization_context.activity_description": (content.get("organization_context") or {}).get("activity_description"),
    }
    for path, raw in paths.items():
        if policy and path in policy["answers"]:
            if isinstance(raw, str):
                text = normalize_newlines(raw).strip()
                if utf16_length(normalize_newlines(raw)) > policy["answer_limit"]:
                    raise ValueError("M8_DESCRIPTION_CONTEXT_ANSWER_TOO_LONG")
                if text:
                    values.append({"ref": path, "text": text})
            continue
        for value in raw if isinstance(raw, list) else [raw]:
            text = str(value or "").strip()
            if text:
                values.append({"ref": path, "text": text[:policy["other_value_limit"] if policy else 1000]})
    return values


def build_input(results: dict, resolved: dict, *, contract_version: str = CONTRACT_VERSION,
                context_policy: dict | None = None) -> tuple[dict, dict]:
    payload = results["results"]
    if resolved.get("cycle_id") != results["cycle_id"] or resolved.get("results_revision_id") != results["revision_id"]:
        raise ValueError("M8_DESCRIPTION_SCOPE_MISMATCH")
    skills = {item["skill_id"]: item for item in payload["assessed_skill_profile"]}
    bases = []
    allowed = {"skills": set(skills), "basis": set(), "basis_skills": {}, "quotes": {},
               "context": set(), "limitations": set()}
    for projection in resolved.get("projections", []):
        skill_id = (projection.get("criterion") or {}).get("skill_id")
        if skill_id not in skills:
            raise ValueError("M8_DESCRIPTION_SKILL_MISMATCH")
        ref = str(projection["revision_id"])
        allowed["basis"].add(ref)
        allowed["basis_skills"][ref] = skill_id
        fragments = []
        for trace in projection.get("traces", []):
            for fragment in trace.get("fragments", []):
                quote = str(fragment.get("quote") or "").strip()
                if quote:
                    fragments.append({"ref": str(fragment["id"]), "quote": quote})
                    allowed["quotes"].setdefault(quote, set()).add((ref, skill_id))
        target = projection["target"]
        limitations = list(dict.fromkeys((target.get("confidence") or {}).get("limitations", [])
                                          + (projection.get("bundle") or {}).get("limitations", [])))
        allowed["limitations"].update(str(item).strip() for item in limitations if str(item).strip())
        bases.append({"ref": ref, "skill_id": skill_id, "indicator_id": target["indicator_id"],
                      "outcome": target.get("outcome"), "rationale": target.get("rationale"),
                      "confirmed_features": (target.get("confidence") or {}).get("confirmed_features", []),
                      "limitations": limitations,
                      "fragments": fragments})
    context = _profile_context(payload.get("personalized_profile_snapshot"), context_policy)
    allowed["context"] = {item["ref"] for item in context}
    allowed["limitations"].update(str(item).strip() for item in payload.get("limitations", []) if str(item).strip())
    for skill in skills.values():
        allowed["limitations"].update(str(item).strip() for item in skill.get("limitations", []) if str(item).strip())
    for reason in (payload.get("partial_result") or {}).get("limitation_reasons", []):
        text = str(reason.get("message") or reason.get("text") or "").strip()
        if text:
            allowed["limitations"].add(text)
    model_input = {"contract_version": contract_version, "cycle_id": results["cycle_id"],
                   "results_revision_id": results["revision_id"],
                   "skills": [{k: item.get(k) for k in ("skill_id", "skill_name", "skill_description", "competency_id", "competency_name",
                                                         "outcome", "score", "completeness", "limitations")}
                              for item in skills.values()],
                   "bases": bases, "context": context,
                   "global_limitations": payload.get("limitations", []),
                   "partial_result": payload.get("partial_result")}
    return model_input, allowed


def _validate(output: dict, allowed: dict, *, source_quotes=False) -> dict:
    if not isinstance(output, dict) or set(output) != {"summary", "claims"}:
        raise ValueError("M8_DESCRIPTION_OUTPUT_INVALID")
    if not isinstance(output["summary"], list) or len(output["summary"]) > 4:
        raise ValueError("M8_DESCRIPTION_SUMMARY_INVALID")
    for text in output["summary"]:
        if not isinstance(text, str) or not text.strip() or FORBIDDEN.search(text):
            raise ValueError("M8_DESCRIPTION_TEXT_FORBIDDEN")
    claims = output["claims"]
    if not isinstance(claims, list):
        raise ValueError("M8_DESCRIPTION_CLAIMS_INVALID")
    validated_claims = []
    for claim in claims:
        required = {"kind", "skill_ids", "basis_refs", "text", "limitations", "context_refs"}
        if not isinstance(claim, dict) or set(claim) != required:
            raise ValueError("M8_DESCRIPTION_CLAIM_INVALID")
        if claim["kind"] not in {"observation", "explanation", "context", "limitation", "quote"}:
            raise ValueError("M8_DESCRIPTION_KIND_INVALID")
        if not claim["skill_ids"] or not set(claim["skill_ids"]).issubset(allowed["skills"]):
            raise ValueError("M8_DESCRIPTION_SKILL_MISMATCH")
        if not set(claim["basis_refs"]).issubset(allowed["basis"]):
            raise ValueError("M8_DESCRIPTION_BASIS_MISMATCH")
        if claim["kind"] in {"observation", "explanation", "quote"}:
            if not claim["basis_refs"]:
                raise ValueError("M8_DESCRIPTION_BASIS_REQUIRED")
            if any(allowed["basis_skills"].get(ref) not in claim["skill_ids"] for ref in claim["basis_refs"]):
                raise ValueError("M8_DESCRIPTION_BASIS_MISMATCH")
            grounded_skills = {allowed["basis_skills"].get(ref) for ref in claim["basis_refs"]}
            if not set(claim["skill_ids"]).issubset(grounded_skills):
                raise ValueError("M8_DESCRIPTION_SKILL_BASIS_REQUIRED")
        if not set(claim["context_refs"]).issubset(allowed["context"]):
            raise ValueError("M8_DESCRIPTION_CONTEXT_MISMATCH")
        if claim["kind"] == "context" and not claim["context_refs"]:
            raise ValueError("M8_DESCRIPTION_CONTEXT_MISMATCH")
        text = str(claim["text"]).strip()
        if not text or (FORBIDDEN.search(text) and not (source_quotes and claim["kind"] == "quote")):
            raise ValueError("M8_DESCRIPTION_TEXT_FORBIDDEN")
        if claim["kind"] == "quote":
            owners = allowed["quotes"].get(text) or set()
            if any(not any((ref, skill_id) in owners for ref in claim["basis_refs"])
                   for skill_id in claim["skill_ids"]):
                raise ValueError("M8_DESCRIPTION_QUOTE_MISMATCH")
        if not isinstance(claim["limitations"], list):
            raise ValueError("M8_DESCRIPTION_LIMITATIONS_INVALID")
        limitations = []
        for item in claim["limitations"]:
            if not isinstance(item, str):
                raise ValueError("M8_DESCRIPTION_LIMITATIONS_INVALID")
            limit = item.strip()
            if limit not in allowed["limitations"]:
                # Restore a dropped full stop only when the stored source is exact.
                limit += "."
                if limit not in allowed["limitations"]:
                    raise ValueError("M8_DESCRIPTION_LIMITATIONS_INVALID")
            limitations.append(limit)
        if claim["kind"] == "limitation" and text not in allowed["limitations"]:
            raise ValueError("M8_DESCRIPTION_LIMITATIONS_INVALID")
        validated_claims.append({**claim, "limitations": limitations})
    grounded_summary = {claim["text"].strip() for claim in claims if claim["kind"] != "quote"}
    if any(text.strip() not in grounded_summary for text in output["summary"]):
        raise ValueError("M8_DESCRIPTION_SUMMARY_INVALID")
    return {"summary": output["summary"], "claims": validated_claims}


def _semantic_json(raw: str) -> dict:
    def unique_fields(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("M8_DESCRIPTION_SEMANTIC_OUTPUT_INVALID")
        return value

    return json.loads(raw, object_pairs_hook=unique_fields)


def _validate_semantic_decision(decision: dict, output: dict) -> dict:
    groups = {"claim_decisions", "summary_decisions"}
    if not isinstance(decision, dict) or set(decision) not in (groups, groups | {"status"}):
        raise ValueError("M8_DESCRIPTION_SEMANTIC_OUTPUT_INVALID")
    # Earlier responses carry a redundant aggregate. Its shape is still checked.
    if "status" in decision and decision["status"] not in ("accepted", "rejected"):
        raise ValueError("M8_DESCRIPTION_SEMANTIC_STATUS_INVALID")
    claims = decision["claim_decisions"]
    summaries = decision["summary_decisions"]
    if not isinstance(claims, list) or not isinstance(summaries, list):
        raise ValueError("M8_DESCRIPTION_SEMANTIC_DECISIONS_INVALID")
    allowed_decisions = {"supported", "contradicted", "insufficient"}
    required = {"index", "decision", "reason_code"}
    for items, expected_count in ((claims, len(output["claims"])), (summaries, len(output["summary"]))):
        if len(items) != expected_count:
            raise ValueError("M8_DESCRIPTION_SEMANTIC_COVERAGE_INVALID")
        seen = set()
        for item in items:
            if not isinstance(item, dict) or set(item) != required:
                raise ValueError("M8_DESCRIPTION_SEMANTIC_DECISION_INVALID")
            index = item["index"]
            if type(index) is not int or not 0 <= index < expected_count or index in seen:
                raise ValueError("M8_DESCRIPTION_SEMANTIC_COVERAGE_INVALID")
            if (not isinstance(item["decision"], str) or item["decision"] not in allowed_decisions
                    or not isinstance(item["reason_code"], str) or not item["reason_code"].strip()):
                raise ValueError("M8_DESCRIPTION_SEMANTIC_DECISION_INVALID")
            seen.add(index)
    all_supported = all(item["decision"] == "supported" for item in claims + summaries)
    return {"status": "accepted" if all_supported else "rejected",
            "claim_decisions": claims, "summary_decisions": summaries}


def _semantic_output_schema(schema: dict, output: dict) -> dict:
    properties = {}
    for group, candidates in (("claim_decisions", output["claims"]), ("summary_decisions", output["summary"])):
        count = len(candidates)
        rules = schema["properties"][group]
        properties[group] = {**rules, "minItems": count, "maxItems": count, "items": False,
                             "description": "Верни пустой массив."}
        if count:
            properties[group].update(
                items={**rules["items"], "properties": {"index": {"maximum": count - 1}}},
                description=f"Верни ровно {count} решений. Индексы от 0 до {count - 1} включительно.",
            )
    return {**schema, "properties": properties}


def _with_output_schema(prompt: str, schema: dict) -> str:
    return (prompt + "\nВерни только экземпляр JSON по схеме ответа. "
            "Ключи схемы и настройки формата запроса не входят в ответ.\nJSON Schema:\n"
            + json.dumps(schema, ensure_ascii=False))


def _gateway_output_failure(error: LlmGatewayError) -> str | None:
    if isinstance(error, LlmRequestStopped):
        return None
    if error.provider.get("finish_reason") == "length":
        return "M8_DESCRIPTION_PROVIDER_LENGTH"
    attempts = error.provider.get("transport_attempts")
    if isinstance(attempts, list) and attempts and isinstance(attempts[-1], dict):
        if attempts[-1].get("outcome") == "empty_response":
            return "M8_DESCRIPTION_PROVIDER_EMPTY_RESPONSE"
    return None


def _validated_response(gateway, *, prompt, body, schema, execution, routing_key, stage, validate,
                        corrections: dict[str, str], receipts: list) -> dict:
    from Api.llm.deepseek_gateway import DeepSeekGateway

    def receive(instruction, route, attempt):
        system = _with_output_schema(instruction, schema) if schema is not None else instruction
        messages = [{"role": "system", "content": system}, {"role": "user", "content": body}]
        transport = {}
        options = {}
        if isinstance(gateway, DeepSeekGateway):
            transport["dispatched"] = 0
            options = {"compact_json": True, "transport_trace": transport,
                       "classify_input_rejection": m8_input_policy.provider_input_error}
        traced = hasattr(gateway, "chat_with_trace")
        call = gateway.chat_with_trace if traced else gateway.chat
        result = "unknown"
        try:
            response = call(
                messages, temperature=0, timeout_seconds=execution["timeout_seconds"],
                max_tokens=execution["max_tokens"], routing_key=route, response_format={"type": "json_object"}, **options,
            )
            output = validate(response.content if traced else response)
            result = "validated"
            return output
        except Exception as exc:
            result = _failure_code(exc)
            raise
        finally:
            receipts.append(m8_input_policy.receipt(stage=stage, attempt=attempt, transport=transport, result=result))

    try:
        return receive(prompt, routing_key, 1)
    except LlmGatewayError as error:
        code = _gateway_output_failure(error)
        if code is None or schema is None or execution["max_attempts"] < 2:
            raise
        instruction = "Верни компактный, полный JSON-объект по приложенной схеме без лишнего текста."
    except ValueError as error:
        code = str(error)
        instruction = corrections.get(code)
        if instruction is None or execution["max_attempts"] < 2:
            raise
    logger.info("M8 descriptive response technical correction code=%s", code)
    retry_prompt = f"{prompt.rstrip()}\n\nТехническое уточнение формата ответа\n{instruction}"
    return receive(retry_prompt, routing_key + ":technical-correction", 2)



def _failure_code(exc):
    if isinstance(exc, LlmGatewayError):
        if isinstance(exc, LlmRequestStopped) and str(exc) in m8_input_policy.TERMINAL_ERRORS:
            return str(exc)
        return _gateway_output_failure(exc) or "LlmGatewayError"
    code = str(exc) if type(exc) is ValueError else ""
    return code if FAILURE_CODE.fullmatch(code) else type(exc).__name__


def _wire_sources(model_input, allowed):
    quotes = {}
    for basis in model_input["bases"]:
        for fragment in basis["fragments"]:
            ref, text = fragment["ref"], fragment["quote"]
            if quotes.setdefault(ref, text) != text:
                raise ValueError("M8_DESCRIPTION_QUOTE_REF_CONFLICT")
    limits = {f"L{n}": text for n, text in enumerate(sorted(allowed["limitations"]),1)}
    return quotes, limits


def _expand_wire(output, quotes, limits, allowed):
    if (not isinstance(output, dict) or set(output) != {"summary_claim_indexes", "claims"}
            or not isinstance(output["claims"], list) or not isinstance(output["summary_claim_indexes"], list)):
        raise ValueError("M8_DESCRIPTION_OUTPUT_INVALID")
    claims = []
    seen = set()
    for wire in output["claims"]:
        base = {"kind", "skill_ids", "basis_refs", "limitation_refs", "context_refs"}
        if not isinstance(wire, dict) or not base <= set(wire):
            raise ValueError("M8_DESCRIPTION_CLAIM_INVALID")
        kind = wire["kind"]
        source = quotes if kind == "quote" else limits if kind == "limitation" else None
        field = "source_ref" if source is not None else "text"
        if set(wire) != base | {field} or not isinstance(wire[field], str):
            raise ValueError("M8_DESCRIPTION_CLAIM_INVALID")
        if source is not None and wire[field] not in source:
            raise ValueError("M8_DESCRIPTION_SOURCE_REF_INVALID")
        refs = wire["limitation_refs"]
        if not isinstance(refs, list) or any(not isinstance(ref, str) or ref not in limits for ref in refs):
            raise ValueError("M8_DESCRIPTION_LIMITATIONS_INVALID")
        if any(not isinstance(wire[key], list) or any(not isinstance(item, str) for item in wire[key])
               for key in ("skill_ids", "basis_refs", "context_refs")):
            raise ValueError("M8_DESCRIPTION_CLAIM_INVALID")
        ref_fields = ("skill_ids", "basis_refs", "context_refs", "limitation_refs")
        # Exact duplicates share validity. Keep each distinct ID for _validate,
        # and compare whole claims independently of reference order or repetition.
        references = {key: list(dict.fromkeys(wire[key])) for key in ref_fields}
        signature = (kind, wire[field], *(tuple(sorted(references[key])) for key in ref_fields))
        if signature in seen:
            raise ValueError("M8_DESCRIPTION_CLAIM_INVALID")
        seen.add(signature)
        claims.append({"kind": kind, "skill_ids": references["skill_ids"],
                       "basis_refs": references["basis_refs"], "context_refs": references["context_refs"],
                       "text": source[wire[field]] if source is not None else wire[field],
                       "limitations": [limits[ref] for ref in references["limitation_refs"]]})
    indexes = output["summary_claim_indexes"]
    if (len(indexes) > 4 or any(type(i) is not int or not 0 <= i < len(claims) or claims[i]["kind"] == "quote"
                               for i in indexes) or len(set(indexes)) != len(indexes)):
        raise ValueError("M8_DESCRIPTION_SUMMARY_INVALID")
    return _validate({"summary": [claims[i]["text"] for i in indexes], "claims": claims},
                     allowed, source_quotes=True)


def generate(results: dict, resolved: dict, *, gateway=None, package_path: Path = PACKAGE,
             wire_package: tuple[dict, dict] | None = None, receipts: list | None = None) -> dict:
    if receipts is None:
        receipts = []
    try:
        package = load_package(package_path)
        contract_version = f"m8-descriptive-report/{package['manifest']['version']}"
        policy = _context_policy(wire_package[0]) if wire_package and "context.json" in wire_package[0] else None
        model_input, allowed = build_input(results, resolved, contract_version=contract_version, context_policy=policy)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        receipts.append(m8_input_policy.receipt(stage="generation", attempt=1, transport={"dispatched": 0},
                                               result=_failure_code(exc)))
        raise
    metadata = {"contract_version": contract_version, "mechanism": {"id": package["manifest"]["id"],
                "version": package["manifest"]["version"], "checksum": package["package_checksum"]},
                "input": model_input, "input_checksum": checksum(model_input)}
    if not model_input["bases"]:
        partial = model_input.get("partial_result") or {}
        summary = [item["message"] for item in partial.get("limitation_reasons", []) if item.get("message")]
        if not summary and partial.get("messages", {}).get("not_inferred"):
            summary = [partial["messages"]["not_inferred"]]
        return {**metadata, "status": "ready" if summary else "failed",
                "failure_reason": None if summary else "DESCRIPTION_BASIS_MISSING",
                "summary": summary[:4], "claims": []}
    failure_stage = "generation"
    semantic_trace = None
    try:
        if gateway is None:
            from Api.llm.deepseek_gateway import DeepSeekGateway
            gateway = DeepSeekGateway()
        if not getattr(gateway, "enabled", True):
            raise RuntimeError("provider unavailable")
        prompt = package["prompt"]
        execution = package["manifest"]["execution"]
        generation_execution = execution
        corrections = {}
        independent_validation = package["validator_prompt"] is not None
        if independent_validation:
            generation_policy = _load_generation_execution(contract_version)
            metadata["generation_execution"] = generation_policy
            generation_execution = {**execution, "max_tokens": generation_policy["max_tokens"]}
            prompt = (f"{prompt.rstrip()}\n\n{LIMITATIONS_INSTRUCTION}\n\n{SUMMARY_INSTRUCTION} "
                      "В JSON сначала сформируй claims, затем summary.")
            corrections = {
                "M8_DESCRIPTION_LIMITATIONS_INVALID": LIMITATIONS_INSTRUCTION,
                "M8_DESCRIPTION_SUMMARY_INVALID": SUMMARY_INSTRUCTION,
                "M8_DESCRIPTION_OUTPUT_INVALID": (
                    "Верни ровно один JSON-объект с ключами summary и claims. "
                    "Оба значения являются массивами. Соблюдай приложенную JSON Schema."
                ),
            }
        request_input = model_input
        schema = package["schema"] if independent_validation else None
        def validate_generation(raw):
            return _validate(json.loads(raw), allowed)
        if wire_package is not None:
            files, metadata["wire"] = wire_package
            quotes, limits = _wire_sources(model_input, allowed)
            request_input = {**model_input, "limitation_catalog": limits}
            prompt = files["prompt.md"].decode()
            schema = json.loads(files["schema.json"])
            def validate_generation(raw):
                return _expand_wire(json.loads(raw), quotes, limits, allowed)
            corrections = {code: "Проверь ссылки, типы утверждений и схему. Наблюдения излагай нейтрально. "
                                 "Рекомендации участника передавай только точной ссылкой вида quote, "
                                 "а summary_claim_indexes выбирай среди остальных утверждений."
                           for code in (*corrections, "M8_DESCRIPTION_TEXT_FORBIDDEN",
                                        "M8_DESCRIPTION_SOURCE_REF_INVALID", "M8_DESCRIPTION_CLAIM_INVALID")}
        output = _validated_response(
            gateway, prompt=prompt, body=json.dumps(request_input, ensure_ascii=False),
            schema=schema, execution=generation_execution,
            routing_key=f"m8-description:{results['revision_id']}", stage=failure_stage,
            validate=validate_generation, corrections=corrections, receipts=receipts,
        )
        if not (output["summary"] or output["claims"]):
            logger.warning("M8 descriptive report has no publishable content code=M8_DESCRIPTION_OUTPUT_EMPTY")
        if not independent_validation:
            return {**metadata, "status": "ready", "failure_reason": None, **output}
        failure_stage = "semantic_validation"
        validator = load_semantic_package()
        if validator["manifest"]["legacy_output_contract"] != package["manifest"].get("semantic_validation_contract"):
            raise ValueError("M8_DESCRIPTION_VALIDATOR_PACKAGE_INVALID")
        semantic_input = {"contract_version": contract_version, "evidence": model_input, "candidate": output}
        semantic_schema = _semantic_output_schema(validator["schema"], output)
        semantic_trace = {"request_contract": SEMANTIC_CONTRACT, "package_checksum": validator["package_checksum"],
                          "request_schema_checksum": checksum(semantic_schema)}

        def validate_semantic(raw):
            semantic_trace["raw_response"] = raw
            decision = _semantic_json(raw)
            value = _validate_semantic_decision(decision, output)
            semantic_trace["response_contract"] = LEGACY_SEMANTIC_CONTRACT if "status" in decision else SEMANTIC_CONTRACT
            return value

        semantic = _validated_response(
            gateway, prompt=validator["prompt"], body=json.dumps(semantic_input, ensure_ascii=False, separators=(",", ":")),
            schema=semantic_schema, execution=execution,
            routing_key=f"m8-description-validation:{results['revision_id']}", stage=failure_stage,
            validate=validate_semantic,
            receipts=receipts,
            corrections={"M8_DESCRIPTION_SEMANTIC_COVERAGE_INVALID": (
                "Повтори независимую проверку того же кандидата и верни полную квитанцию. "
                "Используй каждый допустимый индекс ровно один раз и не добавляй другие индексы."
            )},
        )
        if semantic["status"] != "accepted":
            rejected_claims = sum(item["decision"] != "supported" for item in semantic["claim_decisions"])
            rejected_summaries = sum(item["decision"] != "supported" for item in semantic["summary_decisions"])
            logger.warning("M8 descriptive report semantic status=%s rejected_claims=%d rejected_summaries=%d",
                           semantic["status"], rejected_claims, rejected_summaries)
            return {**metadata, "status": "failed", "failure_reason": "DESCRIPTION_SEMANTIC_REJECTED",
                    "semantic_validation": semantic, "semantic_validation_trace": semantic_trace, "summary": [], "claims": []}
        return {**metadata, "status": "ready", "failure_reason": None,
                "semantic_validation": semantic, "semantic_validation_trace": semantic_trace, **output}
    except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
        code = _failure_code(exc)
        if not receipts or receipts[-1]["stage"] != failure_stage:
            receipts.append(m8_input_policy.receipt(stage=failure_stage, attempt=1, transport={"dispatched": 0},
                                                   result=code))
        logger.warning("M8 descriptive report failed code=%s", code)
        failed = {"status": "failed", "failure_stage": failure_stage,
                  "failure_reason": ("DESCRIPTION_GENERATION_FAILED" if failure_stage == "generation"
                                     else "DESCRIPTION_SEMANTIC_VALIDATION_FAILED"),
                  "failure_code": code, "summary": [], "claims": []}
        if semantic_trace is not None:
            failed["semantic_validation_trace"] = semantic_trace
        return {**metadata, **failed}
