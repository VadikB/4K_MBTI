"""Verify exact participant excerpts and their applicability to one work example."""
from __future__ import annotations

import json

from Api.m5_case_runtime import checksum


CONTRADICTION = "contradiction"
REVIEW_ERROR = "M5_BATTERY_PROFILE_REVIEW_INVALID"
EVIDENCE_ERROR = "M5_BATTERY_PROFILE_REVIEW_EVIDENCE_INVALID"


def source_index(answers: dict) -> dict[str, dict]:
    sources = {}
    for field, answer in answers.items():
        path = f"user_context/{field}"
        if isinstance(answer, str):
            sources[path] = {"field": field, "text": answer}
        else:
            for index, excerpt in enumerate(answer):
                if excerpt.strip():
                    sources[f"{path}/{index}"] = {"field": field, "text": excerpt}
    return sources


def case_rules(subject: dict, policy: dict) -> dict:
    policy_fit = policy["profile_fit"]
    rules = policy_fit["cases"].get(subject["case_id"])
    if not isinstance(rules, dict) or rules.keys() != subject["criteria"].keys():
        raise ValueError(REVIEW_ERROR)
    return {
        key: {**rules[key], "fields": policy_fit["fields"],
              "passport_requirement": subject["criteria"][key]["requirement"],
              "contradiction_requirement": rules[key].get("contradiction_requirement",
                                                          subject["criteria"][key]["incompatibility"])}
        for key in rules
    }


def _component_keys(rule: dict) -> set[str]:
    return rule["components"].keys() | {CONTRADICTION}


def _matches(value: object, keys) -> bool:
    return isinstance(value, dict) and value.keys() == keys


def _check_candidates(rules: dict, sources: dict, candidates: object) -> None:
    if not _matches(candidates, rules.keys()):
        raise ValueError(REVIEW_ERROR)
    for criterion, groups in candidates.items():
        if not _matches(groups, _component_keys(rules[criterion])):
            raise ValueError(REVIEW_ERROR)
        for fragments in groups.values():
            if not isinstance(fragments, list):
                raise ValueError(REVIEW_ERROR)
            for proof in fragments:
                if not _matches(proof, {"field", "path", "quote"}):
                    raise ValueError(EVIDENCE_ERROR)
                field, path, quote = proof["field"], proof["path"], proof["quote"]
                if not (isinstance(field, str) and field in rules[criterion]["fields"]
                        and isinstance(path, str) and path in sources and sources[path]["field"] == field
                        and isinstance(quote, str) and quote.strip() and quote in sources[path]["text"]):
                    raise ValueError(EVIDENCE_ERROR)


def _verification_context(answers: dict, candidates: dict) -> dict:
    fields = {proof["field"] for groups in candidates.values()
              for fragments in groups.values() for proof in fragments}
    return {f"user_context/{field}": answers[field] for field in sorted(fields)}


def _empty_verdicts(rules: dict) -> dict:
    return {
        "same_example": False,
        "criteria": {key: dict.fromkeys(_component_keys(rule), False) for key, rule in rules.items()},
    }


def _check_verdicts(rules: dict, candidates: dict, verdicts: object) -> None:
    if (not _matches(verdicts, {"same_example", "criteria"})
            or type(verdicts["same_example"]) is not bool
            or not _matches(verdicts["criteria"], rules.keys())):
        raise ValueError(REVIEW_ERROR)
    for criterion, row in verdicts["criteria"].items():
        if not _matches(row, _component_keys(rules[criterion])):
            raise ValueError(REVIEW_ERROR)
        if any(type(value) is not bool or (value and not candidates[criterion][key])
               for key, value in row.items()):
            raise ValueError(REVIEW_ERROR)


def receipt(subject: dict, answers: dict, candidates: dict, verdicts: dict, policy: dict,
            provider_ref: dict | None) -> dict:
    rules = case_rules(subject, policy)
    _check_candidates(rules, source_index(answers), candidates)
    _check_verdicts(rules, candidates, verdicts)
    checks = {}
    issues = []
    for criterion, rule in rules.items():
        opinions = verdicts["criteria"][criterion]
        if opinions[CONTRADICTION]:
            state = "contradicted"
        elif all(opinions[key] for key in rule["components"]):
            state = "supported"
        else:
            state = "unspecified"
        checks[criterion] = {"status": state, "components": opinions}
        if state == "contradicted":
            issues.append({"criterion": criterion, "status": state, "label": rule["label"]})
        elif state == "unspecified":
            issues.extend({"criterion": criterion, "component": key, "status": state, "label": label}
                          for key, label in rule["missing"].items() if not opinions[key])
    if not issues and not verdicts["same_example"]:
        issues.append({"criterion": "same_example", "status": "unspecified",
                       "label": policy["profile_fit"]["same_example_label"]})
    contradiction = next((issue for issue in issues if issue["status"] == "contradicted"), None)
    rejected = contradiction or (issues[0] if issues else None)
    return {
        "subject_checksum": checksum(subject),
        "profile_sources_checksum": checksum(answers),
        "policy_ref": policy["ref"],
        "provider_ref": provider_ref,
        "candidate_evidence": candidates,
        "semantic_review": verdicts,
        "evidence": checks,
        "issues": issues,
        "stage": "18/profile_fit",
        "status": "incompatible" if contradiction else "clarification_required" if issues else "applicable",
        **({"criterion": rejected["criterion"], "message": rejected["label"]} if rejected else {}),
    }


def annotate_error(exc: Exception, stage: str) -> None:
    # Preserve the type and code used by the queue for retryable provider failures.
    exc.m5_preparation_stage = stage


def _ask(gateway, instruction: str, payload: dict, *, routing_key: str) -> dict:
    from Api import cycle_review_capture

    raw = cycle_review_capture.invoke(gateway, [
        {"role": "system", "content": instruction},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ], role=routing_key.split(":", 1)[0], temperature=0.0, routing_key=routing_key, response_format={"type": "json_object"})
    try:
        response = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(REVIEW_ERROR) from exc
    if not _matches(response, {"cases"}) or not _matches(response["cases"], payload["cases"].keys()):
        raise ValueError(REVIEW_ERROR)
    return response["cases"]


def review(subjects: dict, answers: dict, gateway, *, policy: dict, provider_ref: dict | None,
           operation_id: str) -> dict:
    try:
        specs = {key: case_rules(subject, policy) for key, subject in subjects.items()}
        sources = source_index(answers)
        policy_fit = policy["profile_fit"]
        if sources:
            profile_input = [{"path": path, **source} for path, source in sources.items()]
            candidates = _ask(gateway, policy_fit["extract_instruction"], {"profile": profile_input, "cases": specs},
                              routing_key=f"m5-specialist-profile-evidence:{operation_id}")
        else:
            candidates = {key: {criterion: {part: [] for part in _component_keys(rule)}
                                for criterion, rule in rules.items()} for key, rules in specs.items()}
        for key, rules in specs.items():
            _check_candidates(rules, sources, candidates[key])
        verdicts = {}
        for key, case in candidates.items():
            if any(parts for groups in case.values() for parts in groups.values()):
                verification = {"evidence": {key: case}, "cases": {key: specs[key]}}
                if policy_fit.get("verification_source_context"):
                    verification["source_context"] = _verification_context(answers, case)
                verdicts[key] = _ask(
                    gateway, policy_fit["verify_instruction"], verification,
                    routing_key=f"m5-specialist-profile-verification:{operation_id}:{key}",
                )[key]
            else:
                verdicts[key] = _empty_verdicts(specs[key])
        return {key: receipt(subject, answers, candidates[key], verdicts[key], policy, provider_ref)
                for key, subject in subjects.items()}
    except Exception as exc:
        annotate_error(exc, "18/profile_fit")
        raise


def work_task_basis(fit: dict) -> dict:
    candidates = fit["candidate_evidence"]
    return {
        "object": candidates["work"]["object"],
        "authority": [part for key, fragments in candidates["authority"].items()
                      if key != CONTRADICTION for part in fragments],
    }
