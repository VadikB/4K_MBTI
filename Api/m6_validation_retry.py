from __future__ import annotations

import json
import re
from collections.abc import Callable

from pydantic import ValidationError

from Api.llm.frozen_transport import _call_with_trace
from Api.m6_contracts import ValidationIssues, candidate_records, check_fragment_span, fragment_turn, quote_position


def _validation_failure(exc: Exception, candidate: object, messages: list[dict]) -> dict:
    if isinstance(exc, ValidationError):
        issues = []
        for item in exc.errors(include_input=False, include_context=False, include_url=False)[:20]:
            path = list(item["loc"])
            if item["type"] == "extra_forbidden":
                path[-1] = "<extra>"
            issues.append({"path": path, "rule": item["type"]})
        return {"error_code": "M6_SCHEMA_VALIDATION", "stage": "schema",
                "issue_count": exc.error_count(), "issues": issues}
    if isinstance(exc, json.JSONDecodeError):
        return {"error_code": "M6_INVALID_JSON", "stage": "json"}
    code = str(exc) if isinstance(exc, ValueError) else ""
    if not re.fullmatch(r"[A-Z][A-Z0-9_:-]{2,199}", code):
        code = type(exc).__name__
    failure = {"error_code": code, "stage": "identity" if code == "M6_AI_IDENTITY_MISMATCH" else "contract"}
    if code == "M6_FRAGMENT_SPAN":
        issue = _fragment_span_issue(candidate, messages)
        if issue:
            failure["issues"] = [issue]
    return failure


def _is_fragment_span_failure(failure: dict) -> bool:
    return failure["error_code"] == "M6_FRAGMENT_SPAN" or (
        failure["stage"] == "schema" and any(
            len(path) == 3 and path[0] == "fragments" and isinstance(path[1], int) and path[2] in {"start", "end"}
            for path in (issue["path"] for issue in failure["issues"])
        )
    )


def _referenced_fragments(candidate: object, messages: list[dict]):
    if not isinstance(candidate, dict) or not isinstance(candidate.get("fragments"), list):
        return
    material = json.loads(messages[-1]["content"])
    turns = {
        turn["turn_id"]: turn["content"]
        for turn in material.get("turns", [])
        if turn["speaker_type"] == "assessee"
    }
    for index, fragment in candidate_records(candidate, "fragments"):
        turn_id, quote = fragment.get("turn_id"), fragment.get("quote")
        if isinstance(turn_id, str) and isinstance(quote, str) and quote and turn_id in turns:
            yield index, fragment, turns[turn_id], quote


def _fragment_span_issue(candidate: object, messages: list[dict]) -> dict | None:
    """Explain an existing validator rejection without changing the frozen contract."""
    for index, fragment, content, quote in _referenced_fragments(candidate, messages):
        start, end = fragment.get("start"), fragment.get("end")
        if type(start) is not int or type(end) is not int:
            continue
        if start >= end:
            return {"path": ["fragments", index, "end"], "rule": "span_end_not_after_start"}
        if end > len(content):
            return {"path": ["fragments", index, "end"], "rule": "span_end_exceeds_turn"}
        if content[start:end] != quote:
            return {"path": ["fragments", index, "quote"], "rule": "span_quote_mismatch"}
    return None


def _fragment_span_hints(candidate: object, messages: list[dict], indices: set[int] | None = None) -> str:
    """Find a unique exact quote in the referenced assessee turn."""
    hints = []
    for index, _, content, quote in _referenced_fragments(candidate, messages):
        if indices is not None and index not in indices:
            continue
        start, reason = quote_position(content, quote)
        if reason is None:
            hints.append(f"fragments[{index}]: start={start}, end={start + len(quote)}")
    return (" Проверенные позиции однозначных дословных цитат: " + "; ".join(hints) + ".") if hints else ""


def _attribution_hints(messages: list[dict]) -> str:
    """Repeat immutable criterion fields that the provider must copy verbatim."""
    try:
        material = json.loads(messages[-1]["content"])
        expected = {item["id"]: {
            "function": item["function"], "product": item["product"],
            "evidence_pattern": item["evidence_pattern"], "boundaries": item["boundary"],
        } for item in material["criteria"]}
        return (" Поле attribution для каждого evidence должно быть дословной копией соответствующего "
                "критерия без пересказа: " + json.dumps(expected, ensure_ascii=False, separators=(",", ":")) + ".")
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return ""


def _context_reference_hints(messages: list[dict]) -> str:
    """Expose only the closed reference namespaces already present in M6 input."""
    try:
        material = json.loads(messages[-1]["content"])
        allowed = {
            "turn": [str(item["turn_id"]) for item in material["turns"]],
            "event": [str(item["event_id"]) for item in material["events"]],
            "material": [str(item["material_id"]) for item in material["materials"]],
        }
        return (
            " Допустимые context_refs образуют закрытый список "
            "{kind,id} из входа: "
            + json.dumps(allowed, ensure_ascii=False, separators=(",", ":"))
            + ". Не используй speaker_id, fragment/BS/evidence ID, ID из initial_presentation "
              "или непредъявленного материала. Сохраняй только содержательно нужные refs; "
              "не заменяй ошибочную ссылку произвольной допустимой."
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return ""


def _with_future_context_sequences(issues: list[dict], candidate: dict, material: dict) -> list[dict]:
    """Resolve the strict validator's future-reference paths against the candidate and pinned input."""
    if not any(issue["code"] == "M6_CONTEXT_FUTURE" for issue in issues):
        return issues

    context_sequences = {
        "turn": {row["turn_id"]: row["sequence_no"] for row in material["turns"]},
        "event": {row["event_id"]: row["sequence_no"] for row in material["events"]},
        "material": {row["material_id"]: row["available_sequence"] for row in material["materials"]},
    }
    fragment_sequences = {}
    for fragment in candidate["fragments"]:
        # Match the validator's choice of the first Fragment when an ID is duplicated.
        fragment_sequences.setdefault(fragment["id"], context_sequences["turn"][fragment["turn_id"]])

    detailed = []
    for issue in issues:
        if issue["code"] == "M6_CONTEXT_FUTURE":
            field, index, _, ref_index, _ = issue["path"].split(".")
            record = candidate[field][int(index)]
            reference = record["context_refs"][int(ref_index)]
            fragment_ids = [record["fragment_id"]] if field == "signals" else record["fragment_ids"]
            issue = {
                **issue, "source_sequence": max(fragment_sequences[identifier] for identifier in fragment_ids),
                "context_sequence": context_sequences[reference["kind"]][reference["id"]],
                "context_kind": reference["kind"], "context_id": reference["id"],
            }
        detailed.append(issue)
    return detailed


def validation_failure(exc: Exception) -> tuple[str, list[dict]]:
    if isinstance(exc, ValidationError):
        issues = []
        for error in exc.errors(include_url=False, include_input=False, include_context=False):
            location = error["loc"]
            if error["type"] == "extra_forbidden" and location[-1] not in {"start", "end"}:
                # The provider controls the unknown property name.
                location = (*location[:-1], "<extra>")
            path = ".".join(map(str, location)) or "$"
            issues.append({"code": error["type"], "path": path})
        return "M6_SCHEMA_VALIDATION", issues + getattr(exc, "validation_issues", [])
    if isinstance(exc, json.JSONDecodeError):
        return "M6_INVALID_JSON", [{"code": "INVALID_JSON", "path": "$"}]
    message = str(exc) if isinstance(exc, ValueError) else ""
    code = message if re.fullmatch(r"[A-Z][A-Z0-9_:-]{2,199}", message) else type(exc).__name__
    return code, getattr(exc, "validation_issues", [{"code": code, "path": "$"}])


def _legacy_quote_issues(candidate: object, material: dict) -> list[dict]:
    """Recover citation issues hidden by schema errors elsewhere in the answer."""
    turns = {turn["turn_id"]: turn for turn in material["turns"]}
    issues = ValidationIssues()
    for index, fragment in candidate_records(candidate, "fragments"):
        turn_id = fragment.get("turn_id")
        if not isinstance(turn_id, str):
            continue
        path = f"fragments.{index}"
        turn = fragment_turn(turns, turn_id, path, issues)
        if turn is not None:
            start, end, quote = fragment.get("start"), fragment.get("end"), fragment.get("quote")
            check_fragment_span(
                turn["content"],
                start if type(start) is int and start >= 0 else None,
                end if type(end) is int and end > 0 else None,
                quote if isinstance(quote, str) and quote else None,
                path, issues,
            )
    return issues.items


def _missing_indicator_ids(candidate: object, material: dict) -> list[str]:
    if not isinstance(candidate, dict) or not isinstance(candidate.get("bundles"), list):
        return []
    returned_ids = {record["indicator_id"] for _, record in candidate_records(candidate, "bundles")
                    if isinstance(record.get("indicator_id"), str)}
    return [target["indicator_id"] for target in material["indicator_targets"]
            if target["indicator_id"] not in returned_ids]


def _bundle_feedback(missing_ids: list[str]) -> str:
    if not missing_ids:
        return ""
    return (" Недостающие indicator_id в bundles: " + ", ".join(missing_ids) + ". "
            "Добавь ровно одну запись на каждый недостающий индикатор. "
            "Для индикатора без подтверждённого свидетельства укажи evidence_ids=[] и конкретное "
            "opportunity_basis по исходному ходу и условиям ситуации.")


def _quote_issue_indices(issues: list[dict]) -> set[int]:
    return {int(match[1]) for issue in issues
            if (match := re.fullmatch(r"fragments\.(\d+)\.(start|end|quote|turn_id)", issue["path"]))}


def _quote_turn_feedback(candidate: object, material: dict, indices: set[int]) -> str:
    turn_ids = {turn["turn_id"] for turn in material["turns"] if turn["speaker_type"] == "assessee"}
    sources = {}
    for index, fragment in candidate_records(candidate, "fragments"):
        turn_id = fragment.get("turn_id")
        if index in indices and isinstance(turn_id, str) and turn_id in turn_ids:
            sources[f"fragments[{index}]"] = turn_id
    return (" Исходные turn_id цитат участника: " + json.dumps(sources, ensure_ascii=False) + ".") if sources else ""


def _quote_feedback(issues: list[dict], *, addressed_repair: bool = False) -> str:
    codes = {issue["code"] for issue in issues}
    feedback = []
    if "M6_FRAGMENT_QUOTE_AMBIGUOUS" in codes:
        feedback.append("Удлини дословную цитату из того же хода вокруг выбранного места, "
                        "чтобы расширенная цитата встретилась в этом ходе ровно один раз. Сохрани id фрагмента.")
    if "M6_FRAGMENT_QUOTE_NOT_FOUND" in codes:
        feedback.append("Цитата отсутствует в указанном ходе. Проверь точный turn_id и дословно "
                        "скопируй выбранный участок из этого хода без нормализации и пересказа. Сохрани id фрагмента.")
    if "M6_FRAGMENT_AUTHOR" in codes and addressed_repair:
        feedback.append("Только реплики оцениваемого участника могут быть фрагментами свидетельства. "
                        "Реплики других авторов допустимы в context_refs при соблюдении ограничений контекста.")
    if "M6_FRAGMENT_TURN_UNKNOWN" in codes or ("M6_FRAGMENT_AUTHOR" in codes and not addressed_repair):
        feedback.append("Укажи точный turn_id хода участника из предоставленного ввода и сохрани id фрагмента.")
    if any(issue["code"] == "string_too_short" and issue["path"].endswith(".quote") for issue in issues):
        feedback.append("Для пустой цитаты выбери подтверждающий дословный фрагмент из исходного хода.")
    if not addressed_repair:
        feedback.append("При правке сохрани наблюдение и основание для того же индикатора. "
                        "Если исходный ход не подтверждает наблюдение, пересмотри зависимые записи. "
                        "При пересмотре атрибуции заполни attribution_notes по правилам исходного запроса.")
    return " ".join(feedback)


def _fragment_author_feedback(candidate: object, material: dict, issues: list[dict]) -> str:
    turns = {turn["turn_id"]: turn for turn in material["turns"]}
    indices = _quote_issue_indices([issue for issue in issues if issue["code"] == "M6_FRAGMENT_AUTHOR"])
    sources = []
    for index, fragment in candidate_records(candidate, "fragments"):
        turn_id = fragment.get("turn_id")
        turn = turns.get(turn_id) if isinstance(turn_id, str) else None
        if index in indices and turn is not None:
            sources.append({"path": f"fragments.{index}.turn_id", "fragment_id": fragment.get("id"),
                            "turn_id": turn["turn_id"], "speaker_type": turn["speaker_type"],
                            "speaker_id": turn.get("speaker_id")})
    if not sources:
        return ""
    return (
        " Недопустимые источники Fragment: " + json.dumps(sources, ensure_ascii=False) +
        ". Эти реплики принадлежат другим авторам. Используй их только как контекст. "
        "Не переноси прежнюю цитату на ID участника. Замена требует дословной цитаты из хода "
        "в fragment_source_turn_ids и самостоятельного основания того же наблюдения. "
        "Иначе для каждой затронутой связи укажи repair_notes с исходным turn_id и reason=irrelevant, "
        "исключи это основание из связи и сохрани остальные подтверждённые записи."
    )


def call_and_validate(*, gateway, messages: list[dict], operation: dict, routing_key: str,
                      validate: Callable[[dict], dict], max_attempts: int,
                      response_contract: dict | None = None,
                      evidence_material: dict | None = None, addressed_repair: bool = False,
                      fragment_author_feedback: bool = False,
                      link_review_instruction: str = "",
                      retry_instruction: str = "", retry_instruction_code: str | None = None,
                      retry_feedback: Callable[[list[dict]], str] | None = None) -> tuple[dict, dict]:
    """Retry only rejected provider output; never partially accept it."""
    from Api import cycle_review_capture

    attempts: list[dict] = []
    provider_attempts: list[dict] = []
    quote_contract = response_contract is not None
    current_messages = list(messages)
    previous_attempt = None
    for attempt_no in range(1, max_attempts + 1):
        try:
            raw, trace = _call_with_trace(
                gateway, current_messages, operation=operation,
                routing_key=f"{routing_key}:validation:{attempt_no}",
                response_contract=response_contract,
                capture_refs={"call_attempt": attempt_no, "retry_of_attempt_id": previous_attempt},
            )
        except Exception as exc:
            trace = getattr(exc, "ai_trace", {})
            provider_attempts.append({"attempt_no": attempt_no, "trace": trace})
            attempts.append({"attempt_no": attempt_no, "status": "technical_failure",
                             "error_code": type(exc).__name__})
            cycle_review_capture.record_processing(attempts[-1], attempt_id=cycle_review_capture.last_attempt_id())
            exc.ai_trace = {**trace, "provider_attempts": provider_attempts, "validation_attempts": attempts}
            raise
        previous_attempt = cycle_review_capture.last_attempt_id()
        provider_attempts.append({"attempt_no": attempt_no, "trace": trace})
        candidate = None
        try:
            if trace["identity_status"] != "sent_matches_snapshot":
                raise ValueError("M6_AI_IDENTITY_MISMATCH")
            candidate = json.loads(raw)
            output = validate(candidate)
        except Exception as exc:
            validation_code, issues = validation_failure(exc)
            issues = getattr(exc, "addressed_validation_issues", issues)
            failure = {"error_code": validation_code} if quote_contract else _validation_failure(exc, candidate, messages)
            missing_ids = []
            if evidence_material is not None:
                missing_ids = _missing_indicator_ids(candidate, evidence_material)
                if missing_ids:
                    failure["missing_indicator_ids"] = missing_ids
                if not quote_contract and isinstance(exc, ValidationError):
                    issues = issues + _legacy_quote_issues(candidate, evidence_material)
                if addressed_repair:
                    issues = _with_future_context_sequences(issues, candidate, evidence_material)
            attempts.append({"attempt_no": attempt_no, "status": "rejected", **failure,
                             "validation_errors": issues})
            cycle_review_capture.record_processing(attempts[-1], attempt_id=previous_attempt)
            if attempt_no == max_attempts:
                exc.ai_trace = {**trace, "provider_attempts": provider_attempts, "validation_attempts": attempts}
                raise
            quote_indices = _quote_issue_indices(issues) if evidence_material is not None else set()
            span_failure = not quote_contract and (bool(quote_indices) or _is_fragment_span_failure(failure))
            span_hints = _fragment_span_hints(candidate, messages, quote_indices or None) if span_failure else ""
            quote_turns = _quote_turn_feedback(candidate, evidence_material, quote_indices) if quote_indices else ""
            schema_hints = (
                " Ошибки схемы (путь и правило): " + json.dumps(failure["issues"], ensure_ascii=False) + "."
                if failure.get("stage") == "schema" else ""
            )
            attribution_hints = "" if addressed_repair else _attribution_hints(messages)
            context_hints = (_context_reference_hints(messages)
                             if any(issue["code"] == "M6_CONTEXT_REFERENCE" for issue in issues) else "")
            preservation_hints = (
                " Сохрани корректные bundles, fragments, signals, evidence, их ID и связи. "
                "Исправь только ошибочные записи и затронутые зависимости."
                if not addressed_repair and evidence_material is not None and isinstance(candidate, dict) else ""
            )
            repair_feedback = getattr(exc, "repair_feedback", None)
            if repair_feedback is not None:
                preservation_hints = (
                    " Сохрани проверенные основания и сводки. После исправления сверь каждую связь "
                    "из verified_links и readable_links. Для сохраняемой связи оставь прежние "
                    "fragment_id и signal_id и их исходный ход. В записи evidence того же indicator_id "
                    "включи signal_id в bs_ids, а fragment_id в fragment_ids. Сохрани ссылку на это "
                    "Evidence в Bundle данного индикатора. "
                    "Заполняй repair_notes только для действительно снятой связи с обоснованием по "
                    "исходному ходу и критерию. Связь с теми же indicator_id, fragment_id и signal_id "
                    "считается сохранённой и при смене evidence_id или типа Evidence. "
                    "Для неё записи в repair_notes быть не должно. Если ни одна связь из списков "
                    "не снята, верни пустой список repair_notes. Адреса и нарушения: "
                    + json.dumps(repair_feedback, ensure_ascii=False, separators=(",", ":")) + "."
                )
                if repair_feedback.get("excluded_author_fragment_ids"):
                    preservation_hints += (
                        " Удали из fragments записи с excluded_author_fragment_ids и убери зависящие от них "
                        "сигналы и ссылки на них в evidence. В смешанном Evidence убери только эти основания "
                        "и сверь ordered_turn_ids. Сохрани связи оставшихся обоснованных фрагментов участника "
                        "с их indicator_id, в том числе если нужный Evidence указан в readable_links. "
                        "Если остаётся один локальный BS, проверь оформление Simple. "
                        "Не возвращай эти цитаты под авторством оцениваемого и не добавляй для них repair_notes."
                    )
            include_retry_instruction = retry_instruction and (
                retry_instruction_code is None or any(issue["code"] == retry_instruction_code for issue in issues)
            )
            # The frozen Simple/Composite instruction already includes the common rule.
            link_review = link_review_instruction if not include_retry_instruction else ""
            sequence_feedback = (
                " В ordered_turn_ids перечисли ходы фрагментов именно этого Evidence "
                "в порядке диалога без повторов. Ход, нужный только для понимания контекста, "
                "не является источником Fragment и остаётся в context_refs, если он был доступен."
                if link_review_instruction and any(issue["code"] in {"M6_SEQUENCE_REFERENCE", "M6_SEQUENCE_ORDER"}
                                                   for issue in issues) else ""
            )
            future_context_feedback = (
                " В M6_CONTEXT_FUTURE source_sequence — номер хода Fragment для Signal или "
                "самого позднего хода фрагментов этого Evidence. context_sequence — момент доступности "
                "ссылки. Удали указанную будущую ссылку и скорректируй зависящие от неё observation, "
                "interpretation или composite_basis по сведениям, доступным к source_sequence. "
                "Сохрани обоснованные Fragment, BS и их связи. Для разбора более позднего действия "
                "нужен относящийся к нему дословный Fragment из хода участника. "
                "Не добавляй ход собеседника в ordered_turn_ids и не подменяй ссылку случайной."
                if any("source_sequence" in issue for issue in issues) else ""
            )
            author_feedback = (_fragment_author_feedback(candidate, evidence_material, issues)
                               if fragment_author_feedback and evidence_material is not None else "")
            current_messages = [
                *messages,
                {"role": "assistant", "content": raw},
                {"role": "user", "content": (
                    "Предыдущий JSON отклонён строгой проверкой контракта "
                    f"({validation_code}). Нарушения по путям полей: "
                    + json.dumps(issues, ensure_ascii=False, separators=(",", ":"))
                    + ". Верни заново только полный JSON по исходной схеме и данным. "
                    "Проверь все ссылки и поля."
                    + (" Для каждого fragment используй индексы Unicode code points с нуля: "
                       "end-start должен быть равен len(quote), а content[start:end] — в точности quote; "
                       "не включай в quote пропущенный текст и многоточия." + span_hints
                       if span_failure else "")
                    + schema_hints
                    + quote_turns
                    + (" " + _quote_feedback(issues, addressed_repair=addressed_repair)
                       if quote_contract or quote_indices else "")
                    + _bundle_feedback(missing_ids)
                    + preservation_hints
                    + sequence_feedback
                    + future_context_feedback
                    + ("\n" + link_review if link_review else "")
                    + author_feedback
                    + context_hints
                    + attribution_hints
                    + ("\n" + retry_instruction if include_retry_instruction else "")
                    + (retry_feedback(issues) if retry_feedback is not None else "")
                )},
            ]
            continue
        attempts.append({"attempt_no": attempt_no, "status": "accepted"})
        cycle_review_capture.record_processing(attempts[-1], attempt_id=previous_attempt)
        return output, {**trace, "provider_attempts": provider_attempts, "validation_attempts": attempts}
    raise ValueError("M6_VALIDATION_BUDGET_INVALID")
