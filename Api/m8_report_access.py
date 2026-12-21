from __future__ import annotations

import re
from copy import deepcopy
from uuid import UUID


ACCESS_CONTRACT_VERSION = "m8-report-access/1.1.0"

def ensure_schema(connection) -> None:
    connection.execute("""CREATE TABLE IF NOT EXISTS m8_report_access_events (
        id BIGSERIAL PRIMARY KEY,
        report_id UUID NOT NULL REFERENCES m8_reports(id) ON DELETE RESTRICT,
        user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
        channel TEXT NOT NULL CHECK (channel IN ('api','pdf')),
        accessed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        contract_version TEXT NOT NULL)""")
    connection.execute("""CREATE OR REPLACE FUNCTION prevent_m8_report_access_history_change() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'M8 report access history is immutable'; END; $$ LANGUAGE plpgsql""")
    connection.execute("DROP TRIGGER IF EXISTS immutable_m8_report_access_events ON m8_report_access_events")
    connection.execute("""CREATE TRIGGER immutable_m8_report_access_events BEFORE UPDATE OR DELETE
        ON m8_report_access_events FOR EACH ROW EXECUTE FUNCTION prevent_m8_report_access_history_change()""")


def customer_can_read_report(connection, *, report_id: str, user_id: int) -> bool:
    from Api.assessment.results import report_scope

    scope = report_scope(connection, report_id)
    return bool(scope and scope["publishable"] and connection.execute("""SELECT 1
        FROM organization_memberships membership JOIN organizations organization
            ON organization.id=membership.organization_id AND organization.is_active=TRUE
        WHERE membership.organization_id=%s AND membership.user_id=%s AND membership.role='admin'""",
        (scope["organization_id"], user_id)).fetchone())


def record_access(connection, *, report_id: str, user_id: int, channel: str) -> None:
    if channel not in {"api", "pdf"}:
        raise ValueError("REPORT_ACCESS_CHANNEL_INVALID")
    connection.execute("""INSERT INTO m8_report_access_events(report_id,user_id,channel,contract_version)
        VALUES(%s,%s,%s,%s)""", (UUID(str(report_id)), user_id, channel, ACCESS_CONTRACT_VERSION))


def page_customer_reports(connection, *, user_id: int, organization_id: int | None = None,
                          query: str = "", program: str = "", program_definition_id: int | None = None,
                          status: str = "",
                          page: int = 1, page_size: int = 12) -> dict:
    """One completed Assessment per row in an authorized organization."""
    from Api.assessment import assignment, current, results

    if status not in {"", "preparing", "ready", "failed"}:
        raise ValueError("REPORT_STATUS_INVALID")
    organizations = [dict(row) for row in connection.execute("""SELECT organization.id,organization.name
        FROM organizations organization JOIN organization_memberships membership
          ON membership.organization_id=organization.id
        WHERE membership.user_id=%s AND membership.role='admin' AND organization.is_active=TRUE
        ORDER BY organization.name,organization.id""", (user_id,)).fetchall()]
    allowed = {int(item["id"]) for item in organizations}
    selected = organization_id if organization_id is not None else (organizations[0]["id"] if organizations else None)
    if selected is not None and selected not in allowed:
        raise PermissionError("REPORT_ORGANIZATION_FORBIDDEN")
    if selected is None or not assignment.schema_available(connection):
        return {"items": [], "total": 0, "page": page, "page_size": page_size,
                "organization_id": selected, "organizations": organizations, "programs": [], "program_versions": []}

    source = f"""SELECT cabinet.*,COALESCE(to_jsonb(u)->>'full_name','') AS full_name
        FROM ({current.completed_registry_source()}) cabinet
        JOIN users u ON u.id=cabinet.recipient_user_id
        JOIN organization_memberships membership ON membership.organization_id=cabinet.organization_id
            AND membership.user_id=%s AND membership.role='admin'"""
    scope_params = current.facts_parameters(selected, user_id)
    program_versions = [dict(row) for row in connection.execute(f"""SELECT DISTINCT program_definition_id,title,program_version
        FROM ({source}) assessments ORDER BY title,program_version,program_definition_id""", scope_params).fetchall()]
    programs = sorted({row["title"] for row in program_versions if row["title"]})
    conditions = []
    params = list(scope_params)
    if query.strip():
        conditions.append("full_name ILIKE %s")
        params.append("%" + query.strip() + "%")
    if program:
        conditions.append("title=%s")
        params.append(program)
    if program_definition_id is not None:
        conditions.append("program_definition_id=%s")
        params.append(program_definition_id)
    if status:
        conditions.append("outcome_state=%s")
        params.append(status)
    filtered = f"FROM ({source}) assessments" + (" WHERE " + " AND ".join(conditions) if conditions else "")
    total = int(connection.execute("SELECT COUNT(*) AS total " + filtered, tuple(params)).fetchone()["total"])
    rows = connection.execute("SELECT * " + filtered +
        " ORDER BY closed_at DESC,assessment_id DESC LIMIT %s OFFSET %s",
        (*params, page_size, (page - 1) * page_size)).fetchall()
    items = []
    for row in rows:
        identity = str(row["assessment_id"])
        outcome = results.cabinet_outcome(row)
        items.append({
            "assessment_id": identity, "cycle_id": identity, "assignment_id": int(row["assignment_id"]),
            "program_definition_id": row["program_definition_id"], "program_version": row["program_version"],
            "full_name": row["full_name"], "program_name": row["title"], "collection_closed_at": row["closed_at"],
            "status": row["outcome_state"], "report_id": outcome["report_id"],
            "results_revision_id": outcome["results_revision_id"], "result_summary": outcome["result_summary"],
            "processing_stage": outcome["pipeline_stage"], "failure_stage": outcome["failure_stage"],
        })
    return {"items": items, "total": total, "page": page, "page_size": page_size,
            "organization_id": selected, "organizations": organizations,
            "programs": programs, "program_versions": program_versions}


def _select(value, fields: tuple[str, ...]) -> dict:
    return {key: deepcopy(value[key]) for key in fields if isinstance(value, dict) and key in value}


def _cut(value) -> dict:
    return _select(value, ("numerator", "denominator", "ratio"))


def _strings(value) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


_W02_CONTEXT_REFS = frozenset({
    "user_context.regular_tasks",
    "user_context.decision_situations",
    "user_context.constraints_and_interactions",
})
_EMAIL_DOMAIN_LABEL = r"\w(?:[\w-]*\w)?"
_PHONE_SEPARATOR = r"[ .\u00a0-]"
_GROUPED_PHONE = (
    r"(?:\+?[0-9]{1,3}[ \u00a0-]?)?"
    rf"(?:\([0-9]{{3}}\)[ \u00a0-]?|[0-9]{{3}}{_PHONE_SEPARATOR})[0-9]{{3}}"
    rf"(?:{_PHONE_SEPARATOR}[0-9]{{2}}{_PHONE_SEPARATOR}[0-9]{{2}}|{_PHONE_SEPARATOR}?[0-9]{{4}})"
)
# Dots may separate digit groups. A dot followed by whitespace ends the number.
_INTERNATIONAL_PHONE = r"\+[0-9](?:(?:[ ()\u00a0-]*|\.)[0-9]){9,14}"
_CONTACT = re.compile(
    rf"(?<![\w.+%-])(?P<email>[\w%+~-]+(?:\.[\w%+~-]+)*@(?:{_EMAIL_DOMAIN_LABEL}\.)+{_EMAIL_DOMAIN_LABEL})(?!\w)"
    rf"|(?<![\w+])(?P<phone>{_GROUPED_PHONE}|{_INTERNATIONAL_PHONE})(?!\w)"
)
# Only compare a compact number against contacts already identified in W02.
# A bare sequence of digits in W02 alone does not establish a phone number.
_REPORT_CONTACT = re.compile(_CONTACT.pattern + r"|(?<![\w+])(?P<compact>[0-9]{10,15})(?!\w)")


def _contact_key(match: re.Match) -> str:
    if match.lastgroup == "email":
        return match.group().casefold()
    return re.sub(r"\D", "", match.group())


def public_descriptive(source: dict) -> dict:
    """Expose the ready text without copying contacts from frozen W02 input."""
    evidence = source.get("input") or {}
    contacts = {_contact_key(match)
                for item in evidence.get("context") or []
                if item.get("ref") in _W02_CONTEXT_REFS
                for match in _CONTACT.finditer(item.get("text") or "")}
    quotes = set()
    if contacts and any(claim.get("kind") == "quote" for claim in source.get("claims") or []):
        quotes = {(basis.get("ref"), basis.get("skill_id"), fragment.get("quote"))
                  for basis in evidence.get("bases") or [] for fragment in basis.get("fragments") or []}

    def mask(value: str) -> str:
        if not contacts:
            return value
        return _REPORT_CONTACT.sub(
            lambda match: "[контакт скрыт]" if _contact_key(match) in contacts else match.group(), value
        )

    result = _select(source, ("status",))
    result["summary"] = [mask(text) for text in _strings(source.get("summary"))]
    result["claims"] = []
    for value in source.get("claims") or []:
        claim = _select(value, ("kind", "text"))
        skills = _strings(value.get("skill_ids"))
        claim["skill_ids"] = skills
        claim["limitations"] = [mask(text) for text in _strings(value.get("limitations"))]
        if contacts and isinstance(claim.get("text"), str):
            text = claim["text"]
            basis_refs = _strings(value.get("basis_refs"))
            exact_as_quote = claim.get("kind") == "quote" and skills and all(
                any((ref, skill, text.strip()) in quotes for ref in basis_refs) for skill in skills)
            if not exact_as_quote:
                claim["text"] = mask(text)
        result["claims"].append(claim)
    return result


_REPORT_TEXT_FIELDS = {"summary", "text", "limitations", "message", "title",
                       "confirmed", "not_inferred", "interpretation_notes"}


def _quote_matchers(descriptive: dict) -> list[re.Pattern]:
    evidence = descriptive.get("input") or {}
    texts = [
        claim.get("text") for claim in descriptive.get("claims") or [] if claim.get("kind") == "quote"
    ] + [
        fragment.get("quote")
        for basis in evidence.get("bases") or [] for fragment in basis.get("fragments") or []
    ]
    phrases = {
        " ".join(text.split()) for text in texts
        if isinstance(text, str) and any(char.isalpha() for char in text)
    }
    matchers = []
    for phrase in sorted(phrases, key=lambda value: (-len(value), value)):
        body = r"\s+".join(re.escape(word) for word in phrase.split())
        if re.fullmatch(r"\w+[.!?…]?", phrase):
            # A lone word in a longer explanation does not establish a repeated quotation.
            body = rf"^\s*{body}\s*$"
        else:
            if re.match(r"\w", phrase[0]):
                body = r"(?<!\w)" + body
            if re.match(r"\w", phrase[-1]):
                body += r"(?!\w)"
        matchers.append(re.compile(body))
    return matchers


def _hide_report_quote_copies(section, matchers: list[re.Pattern]) -> None:
    def redact(text: str) -> str:
        # Match against the original text so overlapping fragments can both be hidden.
        spans = sorted(match.span() for pattern in matchers for match in pattern.finditer(text))
        if not spans:
            return text
        pieces = []
        end = 0
        for start, stop in spans:
            if start >= end:
                pieces.extend((text[end:start], "[цитата скрыта]"))
            end = max(end, stop)
        pieces.append(text[end:])
        return "".join(pieces)

    def visit(value):
        if isinstance(value, dict):
            for field, item in value.items():
                if field in _REPORT_TEXT_FIELDS and isinstance(item, str):
                    value[field] = redact(item)
                elif field in _REPORT_TEXT_FIELDS and isinstance(item, list):
                    value[field] = [redact(text) if isinstance(text, str) else text for text in item]
                elif field != "input":
                    visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(section)


def apply_report_disclosure(c67: dict, *, audience: str) -> None:
    """Project the delivery copy. The authorized route supplies the recipient."""
    descriptive = c67.get("descriptive") or {}
    if audience == "customer":
        matchers = _quote_matchers(descriptive)
        descriptive["claims"] = [claim for claim in descriptive.get("claims") or []
                                 if claim.get("kind") != "quote"]
        if matchers:
            _hide_report_quote_copies(c67, matchers)
    c67["descriptive"] = public_descriptive(descriptive)


def present_public_copy(source: dict) -> dict:
    """Compatible display copy; never changes a saved outcome, score or C-67."""
    level_explanation = "Числовой показатель не определяет общий уровень владения навыком"
    replacements = {
        "Skill Level is not derived from numeric Score": level_explanation,
        "Полный результат со Score": "Результат по полному составу навыка",
        "Частный результат со Score": "Результат по части навыка",
        "Результат без общего Score": "Есть наблюдения без общего балла по навыку",
        "Нет Skill Result": "Недостаточно оснований для результата",
        "Results готовы, базовый Report и экспорт ещё готовятся.": "Оценка завершена. Готовим ваш отчёт",
    }

    def copy(value):
        if isinstance(value, str):
            return replacements.get(value, value)
        if isinstance(value, list):
            return [copy(item) for item in value]
        if isinstance(value, dict):
            result = {key: copy(item) for key, item in value.items()}
            if isinstance(result.get("limitations"), list):
                result["limitations"] = [item for index, item in enumerate(result["limitations"])
                                          if item not in result["limitations"][:index]]
            return result
        return deepcopy(value)

    result = copy(source)
    labels = {
        "full_score": "Результат по полному составу навыка",
        "partial_score": "Результат по части навыка",
        "result_without_score": "Есть наблюдения без общего балла по навыку",
        "no_result": "Недостаточно оснований для результата",
    }
    label_outcomes = {label: outcome for outcome, label in labels.items()}
    label_outcomes.update({
        "Полный показатель по навыку": "full_score",
        "Показатель по части состава навыка": "partial_score",
        "Есть наблюдения без общего показателя": "result_without_score",
        "По навыку пока нет обоснованного результата": "no_result",
    })
    for skill in result.get("skills") or []:
        if not isinstance(skill, dict):
            continue
        outcome = skill.get("outcome")
        presentation = skill.get("presentation") or {}
        conflicts = []
        if presentation.get("outcome") not in (None, outcome):
            conflicts.append("presentation.outcome")
        if presentation.get("label") in label_outcomes and label_outcomes[presentation["label"]] != outcome:
            conflicts.append("presentation.label")
        completeness = skill.get("completeness")
        if completeness is not None and completeness != {"full_score": "full", "partial_score": "partial"}.get(outcome):
            conflicts.append("completeness")
        numeric = (skill.get("score") or {}).get("value") is not None
        if outcome in labels and numeric != (outcome in {"full_score", "partial_score"}):
            conflicts.append("score")
        if conflicts:
            presentation["consistency"] = {"status": "conflict", "fields": conflicts}
            presentation["label"] = "Сведения о результате требуют проверки. Показаны сохранённые данные."
        elif not presentation.get("label") or presentation["label"] in {*labels, "full", "partial", "null"}:
            presentation["label"] = labels.get(outcome, "Результат требует проверки")
        skill["presentation"] = presentation
    return result


def public_projection(report: dict, *, audience: str = "assessee") -> dict:
    """Project saved C-67 for HTTP without leaking its nested provenance or prompts."""
    source = present_public_copy(report["c67"])
    apply_report_disclosure(source, audience=audience)
    c67 = _select(source, ("schema_version", "contract", "message_version", "results_id",
                           "results_revision_id", "cycle_id",
                           "report_id", "report_revision_no", "results_revision_no",
                           "template_version"))
    c67["audience"] = audience
    c67["disclosure"] = "summary_with_coverage" if audience == "customer" else "personal"
    c67["report_mechanism"] = _select(source.get("report_mechanism"), ("id", "version"))
    c67["limitations"] = _strings(source.get("limitations"))
    if "test_result" in source:
        c67["test_result"] = _select(source["test_result"], ("synthetic", "usage_scope"))
    c67["skills"] = []
    for value in source.get("skills") or []:
        skill = _select(value, ("skill_id", "skill_code", "skill_name", "skill_description",
                                "competency_id", "competency_name", "outcome", "completeness"))
        skill["score"] = _select(value.get("score"), ("value", "numerator", "denominator")) if value.get("score") is not None else None
        skill["comparison"] = (_select(value.get("comparison"), ("status", "reason"))
                               if value.get("comparison") is not None else None)
        skill["limitations"] = _strings(value.get("limitations"))
        presentation = value.get("presentation")
        if isinstance(presentation, dict):
            skill["presentation"] = _select(presentation, ("outcome", "label", "remaining_plan_relevant"))
            skill["presentation"]["reasons"] = [_select(item, ("code", "message"))
                for item in presentation.get("reasons") or []]
            if presentation.get("consistency"):
                skill["presentation"]["consistency"] = _select(presentation["consistency"], ("status", "fields"))
        c67["skills"].append(skill)
    c67["competencies"] = []
    for value in source.get("competencies") or []:
        competency = _select(value, ("competency_id", "competency_name"))
        competency["skill_ids"] = _strings(value.get("skill_ids"))
        competency["score"] = (_select(value.get("score"), ("value", "numerator", "denominator"))
                               if value.get("score") is not None else None)
        c67["competencies"].append(competency)
    context = source.get("coverage_context") or {}
    plan = context.get("assessment_plan")
    scoped = isinstance(plan, dict) and "complete_components" in plan
    visible_scopes = {"cycle_plan"} if scoped else {"full_m2", "cycle_plan"}
    c67["coverage"] = {scope: {name: _cut(cut) for name, cut in cuts.items() if isinstance(cut, dict)}
                       for scope, cuts in (source.get("coverage") or {}).items()
                       if scope in visible_scopes and isinstance(cuts, dict)}
    c67["coverage_context"] = _select(context, ("contract_version", "not_a_score"))
    if not scoped:
        for key in ("catalog_possibility", "cycle_plan"):
            if key in context:
                c67["coverage_context"][key] = _cut(context[key])
    if isinstance(context.get("program_plan"), dict):
        program = context["program_plan"]
        c67["coverage_context"]["program_plan"] = _select(program, (
            "numerator", "denominator", "ratio", "minimum_target_count", "minimum_target_count_met",
            "required_target_count", "available_required_target_count", "required_target_ids_met",
            "missing_required_target_ids"))
    if scoped:
        c67["coverage_context"]["assessment_plan"] = {
            **_select(plan, ("planned_pairs", "expected_pairs", "accepted_pairs")),
            **{key: _select(plan[key], ("numerator", "denominator")) for key in (
                "indicator_assessments", "components_with_score", "complete_components", "skills_with_score",
                "skills_complete", "competencies_with_data") if key in plan},
            "interpretation_notes": _strings(plan.get("interpretation_notes")),
        }
    c67["reliability"] = _select(source.get("reliability"), ("status",))
    c67["confidence"] = _select(source.get("confidence"), ("kind",))
    c67["time"] = _select(source.get("time"), ("started_at", "budget_seconds", "calendar_window_seconds", "calendar_deadline"))
    c67["collection"] = _select(source.get("collection"), ("closed_at", "reason"))
    c67["sessions"] = [_select(value, ("started_at", "ended_at")) for value in source.get("sessions") or []]
    partial = source.get("partial_result")
    if isinstance(partial, dict):
        c67["partial_result"] = _select(partial, ("contract_version", "is_incomplete", "plan_completed", "plan_scope_limited",
            "observation_limited", "context_limited", "source_limited", "technical_failure", "close_reason"))
        c67["partial_result"]["progress"] = _select(partial.get("progress"),
            ("completed", "planned", "presented", "interrupted", "not_presented",
             "answers_submitted", "empty_submissions", "skipped"))
        c67["partial_result"]["messages"] = _select(partial.get("messages"), ("title", "confirmed", "not_inferred"))
        c67["partial_result"]["limitation_reasons"] = [_select(value, ("code", "message"))
            for value in partial.get("limitation_reasons") or []]
    c67["processing"] = _select(source.get("processing"), ("status", "message"))
    c67["descriptive"] = source["descriptive"]
    if source.get("recommendation_presentation"):
        c67["recommendation_presentation"] = _select(source["recommendation_presentation"], ("status", "message"))
    return {**_select(report, ("id", "revision_no", "status", "cycle_id", "assessment_id", "owner_user_id", "created_at",
                               "results_revision_id", "program_name", "collection_closed_at")),
            "audience": audience, "c67": c67}


def customer_projection(report: dict) -> dict:
    projected = public_projection(report, audience="customer")
    projected["participant_name"] = report.get("participant_name")
    return projected
