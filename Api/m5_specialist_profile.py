"""Verify exact participant excerpts and their applicability to one work example."""
from __future__ import annotations

import json

from Api.m5_case_runtime import checksum
from Api import m5_profile_references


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


def _check_candidates(rules: dict, sources: dict, candidates: object, *, addressed: bool = False) -> None:
    if not _matches(candidates, rules.keys()):
        raise ValueError(REVIEW_ERROR)
    for criterion, groups in candidates.items():
        if not _matches(groups, _component_keys(rules[criterion])):
            raise ValueError(REVIEW_ERROR)
        for fragments in groups.values():
            _check_fragments(sources, rules[criterion]["fields"], fragments, addressed=addressed)


def _check_fragments(sources, allowed_fields, fragments, *, addressed):
    if not isinstance(fragments, list):
        raise ValueError(REVIEW_ERROR)
    for proof in fragments:
        keys = {"field", "path", "quote"}
        if not (_matches(proof, keys) or (addressed and _matches(proof, keys | {"occurrence"}))):
            raise ValueError(EVIDENCE_ERROR)
        field, path, quote = proof["field"], proof["path"], proof["quote"]
        if not (isinstance(field, str) and field in allowed_fields
                and isinstance(path, str) and path in sources and sources[path]["field"] == field
                and isinstance(quote, str) and quote.strip() and quote in sources[path]["text"]):
            raise ValueError(EVIDENCE_ERROR)
        if addressed:
            try:
                m5_profile_references.span(sources[path]["text"], quote, proof.get("occurrence"))
            except m5_profile_references.ProfileReferenceError as exc:
                raise ValueError(EVIDENCE_ERROR) from exc


def _verification_context(answers: dict, candidates: dict, *, allowed_fields=None) -> dict:
    fields = (answers.keys() & set(allowed_fields) if allowed_fields is not None else
              {proof["field"] for groups in candidates.values() for fragments in groups.values() for proof in fragments})
    return {f"user_context/{field}": answers[field] for field in sorted(fields)}


def _empty_verdicts(rules: dict, *, addressed: bool = False) -> dict:
    return {
        "same_example": False,
        "criteria": {key: {component: [] if addressed else False for component in _component_keys(rule)}
                     for key, rule in rules.items()},
    }


def _check_verdicts(rules: dict, sources: dict, candidates: dict, verdicts: object, *, addressed: bool = False) -> dict:
    keys = {"same_example", "criteria"}
    if (not (_matches(verdicts, keys) or (addressed and _matches(verdicts, keys | {"context_contradictions"})))
            or type(verdicts["same_example"]) is not bool
            or not _matches(verdicts["criteria"], rules.keys())):
        raise ValueError(REVIEW_ERROR)
    for criterion, row in verdicts["criteria"].items():
        if not _matches(row, _component_keys(rules[criterion])):
            raise ValueError(REVIEW_ERROR)
        for key, value in row.items():
            proposed = candidates[criterion][key]
            if addressed:
                if (not isinstance(value, list) or any(type(index) is not int or not 0 <= index < len(proposed)
                                                      for index in value) or len(value) != len(set(value))):
                    raise ValueError(REVIEW_ERROR)
            elif type(value) is not bool or (value and not proposed):
                raise ValueError(REVIEW_ERROR)

    context_contradictions = verdicts.get("context_contradictions", {})
    if not isinstance(context_contradictions, dict) or not context_contradictions.keys() <= rules.keys():
        raise ValueError(REVIEW_ERROR)
    for criterion, fragments in context_contradictions.items():
        if not fragments:
            raise ValueError(REVIEW_ERROR)
        _check_fragments(sources, rules[criterion]["fields"], fragments, addressed=True)
    return context_contradictions


def _issue_evidence(subject, sources, candidates, verdicts, context_contradictions, scope):
    evidence = m5_profile_references.issue(subject, sources, candidates, verdicts, scope)
    # Context can establish an explicit contradiction. It cannot supply any positive ID.
    contextual_candidates = {key: {CONTRADICTION: fragments} for key, fragments in context_contradictions.items()}
    contextual_verdicts = {"criteria": {key: {CONTRADICTION: range(len(fragments))}
                       for key, fragments in context_contradictions.items()}}
    evidence.update(m5_profile_references.issue(subject, sources, contextual_candidates, contextual_verdicts, scope))
    return evidence


def receipt(subject: dict, answers: dict, candidates: dict, verdicts: dict, policy: dict,
            provider_ref: dict | None, evidence_scope: dict | None = None) -> dict:
    rules = case_rules(subject, policy)
    sources = source_index(answers)
    addressed = "work_task_protocol" in policy
    if addressed and evidence_scope is None:
        raise m5_profile_references.ProfileReferenceError()
    _check_candidates(rules, sources, candidates, addressed=addressed)
    context_contradictions = _check_verdicts(rules, sources, candidates, verdicts, addressed=addressed)
    checks = {}
    issues = []
    for criterion, rule in rules.items():
        opinions = {key: bool(value) for key, value in verdicts["criteria"][criterion].items()}
        if criterion in context_contradictions:
            opinions[CONTRADICTION] = True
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
        **({"profile_evidence_scope": evidence_scope,
            "profile_evidence": _issue_evidence(subject, sources, candidates, verdicts, context_contradictions,
                                                evidence_scope)}
           if addressed else {}),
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
    ], role=routing_key.split(":", 1)[0], temperature=0.0, routing_key=routing_key,
        response_format={"type": "json_object"})
    try:
        response = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(REVIEW_ERROR) from exc
    if not _matches(response, {"cases"}) or not _matches(response["cases"], payload["cases"].keys()):
        raise ValueError(REVIEW_ERROR)
    return response["cases"]


def review(subjects: dict, answers: dict, gateway, *, policy: dict, provider_ref: dict | None,
           operation_id: str, evidence_scope: dict | None = None) -> dict:
    try:
        from Api import cycle_review_capture as capture

        addressed = "work_task_protocol" in policy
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
            _check_candidates(rules, sources, candidates[key], addressed=addressed)
        receipts = {}
        for key, case in candidates.items():
            if (addressed and sources) or any(parts for groups in case.values() for parts in groups.values()):
                evidence = case
                if policy_fit.get("fragment_selection") == "zero_based_indices":
                    evidence = {
                        criterion: {
                            component: [{**fragment, "fragment_index": index}
                                        for index, fragment in enumerate(fragments)]
                            for component, fragments in groups.items()
                        }
                        for criterion, groups in case.items()
                    }
                verification = {"evidence": {key: evidence}, "cases": {key: specs[key]}}
                if addressed:
                    verification["fragment_selection"] = "zero_based_indices"
                if policy_fit.get("verification_source_context"):
                    verification["source_context"] = _verification_context(
                        answers, case, allowed_fields=policy_fit["fields"] if addressed else None,
                    )
                verdicts = _ask(
                    gateway, policy_fit["verify_instruction"], verification,
                    routing_key=f"m5-specialist-profile-verification:{operation_id}:{key}",
                )[key]
                attempt_id = capture.last_attempt_id()
            else:
                verdicts = _empty_verdicts(specs[key], addressed=addressed)
                attempt_id = None
            reviewed = receipt(subjects[key], answers, case, verdicts, policy, provider_ref, evidence_scope)
            receipts[key] = reviewed
            if addressed:
                capture.record_processing({"kind": "profile_fit", "status": "accepted", "case_id": key,
                                           "result": reviewed["status"]}, attempt_id=attempt_id)
                for entry in reviewed["profile_evidence"].values():
                    capture.record_processing({"kind": "profile_evidence", "status": "accepted", "case_id": key,
                        **{field: entry[field] for field in ("criterion", "component", "verified")}},
                        attempt_id=attempt_id, reference=entry["reference"])
        return receipts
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
