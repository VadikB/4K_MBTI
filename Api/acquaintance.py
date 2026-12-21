"""Server-owned W02 acquaintance readiness and participant answer persistence."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from Api import participant_profile
from Api import assessment_assignment_sources as assignment_sources
from Api import acquaintance_state_store as state_store
from Api.assessment import one_reply_confirmation
from Api.assessment.one_reply_templates import valid_value
from Api.m7_parameter_resolution import resolve as resolve_parameters
from Api.one_reply_profile import read_mandate
from Api.w02_answers import normalize_newlines, utf16_length
from Api.questionnaire_sources import (
    PARTICIPANT_QUESTION_SCHEMA, STUDENT_QUESTIONNAIRE_REF, assignment_readiness,
    student_context_fields, student_organization_kind, student_participant_context_ref,
    student_question_schema,
)


REQUIRED_BRIEFING_FIELDS = ("purpose", "results_usage")


def _participant_fields(connection, *, user_id: int, organization_id: int,
                        assignment_ref: str, questionnaire_revision_id: int | None,
                        student: bool = False) -> list[dict]:
    row = participant_profile.read_participant_record(connection, user_id)
    binding = assignment_sources.current_binding(connection, user_id=user_id,
        organization_id=organization_id, assignment_ref=assignment_ref,
        questionnaire_revision_id=questionnaire_revision_id)
    role_name = None
    if binding:
        from Api.assessment_role_profiles import load_published_role_profile
        role = load_published_role_profile(connection, binding['role_profile_version_id'])
        role_name = role['definition']['description']['name']
    elif questionnaire_revision_id is None:
        from Api.assessment_role_profiles import get_selected_role_profile
        role = get_selected_role_profile(connection, user_id=user_id)
        if role:
            role_name = role['definition']['description']['name']
    return [{'key': key, 'label': label, 'value': str(value).strip() if value else None,
             'source': source, 'readonly': True} for key, label, value, source in (
        ('full_name', 'ФИО', row.get('full_name'), 'organization_participant_record'),
        ('email', 'Email', row.get('email'), 'organization_participant_record'),
        ('position', 'Должность', participant_profile.professional_position(row), 'organization_participant_record'),
        ('role', 'Роль в оценке', role_name, 'assessment_assignment'),
    ) if not student or key != 'position']


def _checksum(value: dict) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _confirmation_scope(connection, readiness: dict) -> tuple[str, tuple]:
    if readiness.get('assignment_id') is None:
        return '', ()
    return (''' AND EXISTS (SELECT 1 FROM organization_assessment_assignments assignment
        JOIN LATERAL (SELECT b.* FROM organization_assessment_source_bindings b
            WHERE b.assignment_id=assignment.id ORDER BY b.id DESC LIMIT 1) binding ON TRUE
        WHERE assignment.id=%s AND assignment.recipient_user_id=confirmation.user_id
          AND assignment.organization_id=confirmation.organization_id
          AND assignment.assignment_ref=confirmation.assignment_ref
          AND binding.questionnaire_revision_id=confirmation.questionnaire_revision_id AND ''' +
        assignment_sources.confirmation_assignment_scope_sql(connection) + ')', (readiness['assignment_id'],))


def early_readiness(connection, *, user_id: int) -> dict:
    memberships = connection.execute(
        """SELECT o.id,o.name,m.role FROM organization_memberships m
           JOIN organizations o ON o.id=m.organization_id
           WHERE m.user_id=%s AND o.is_active=TRUE ORDER BY o.id""",
        (user_id,),
    ).fetchall()
    if len(memberships) != 1:
        return _waiting("active_membership", university=False)
    organization = dict(memberships[0])
    assignment_rows = connection.execute(
        """SELECT DISTINCT assignment_ref FROM (
             SELECT oa.assignment_ref
             FROM organization_assessment_assignments oa
             WHERE oa.recipient_user_id=%s AND oa.organization_id=%s
               AND oa.status='active' AND oa.revoked_at IS NULL
               AND oa.assignment_ref<>'specialist-23-research-06'
             UNION
             SELECT oi.assignment_ref
             FROM organization_invitations oi
             JOIN users u ON LOWER(u.email)=LOWER(oi.recipient_email)
             WHERE u.id=%s AND oi.organization_id=%s AND oi.purpose='personal_registration'
               AND oi.assignment_ref IS NOT NULL AND oi.revoked_at IS NULL
               AND oi.created_by_user_id IS DISTINCT FROM u.id
           ) assignments ORDER BY assignment_ref""",
        (user_id, organization["id"], user_id, organization["id"]),
    ).fetchall()
    managed = assignment_sources.schema_available(connection)
    if managed and assignment_rows:
        from Api.assessment.assignment import schema_available as assessment_schema

        if assessment_schema(connection):
            from Api.assessment import retirement

            active = connection.execute(f"""SELECT oa.assignment_ref, a.assessment_id,
                    {retirement.retired_sql('a')} AS withdrawn
                FROM organization_assessment_assignments oa
                LEFT JOIN assessments a ON a.assignment_id=oa.id AND a.owner_user_id=oa.recipient_user_id
                WHERE oa.recipient_user_id=%s AND oa.organization_id=%s
                  AND oa.status='active' AND oa.revoked_at IS NULL
                  AND oa.assignment_ref<>'specialist-23-research-06'""", (user_id, organization["id"])).fetchall()
            current_refs = {row["assignment_ref"] for row in active
                            if row["assessment_id"] is not None and not row.get("withdrawn")}
            if current_refs:
                assignment_rows = [row for row in assignment_rows if row["assignment_ref"] in current_refs]
            elif active and all(row.get("withdrawn") for row in active):
                return _waiting_assignment(organization)
            elif active:
                return _waiting('assessment_execution_unavailable', university=False, organization=organization)
    if managed and len(assignment_rows) > 1:
        from Api.assessment.current import completed_assignment_refs

        completed = completed_assignment_refs(connection, organization_id=organization["id"], user_id=user_id)
        remaining = [row for row in assignment_rows if row["assignment_ref"] not in completed]
        if remaining:
            assignment_rows = remaining
    if not assignment_rows:
        if managed or str(organization.get("role") or "") == "admin":
            return _waiting_assignment(organization)
        assignment_rows = connection.execute(
            """SELECT DISTINCT assignment_ref FROM questionnaire_response_revisions
               WHERE organization_id=%s AND status='confirmed' ORDER BY assignment_ref""",
            (organization["id"],),
        ).fetchall()
        if assignment_rows and assignment_sources.schema_available(connection):
            return _waiting_assignment(organization)
    if len(assignment_rows) == 1:
        assignment_ref = str(assignment_rows[0]["assignment_ref"])
        binding = assignment_sources.participant_binding(connection, user_id=user_id,
            organization_id=int(organization['id']), assignment_ref=assignment_ref) if managed else None
        if managed and binding is None:
            waiting = _waiting('assignment_sources', university=False, organization=organization)
            waiting['assignment_ref'] = assignment_ref
            return waiting
        assignment = assignment_readiness(
            connection, organization_id=int(organization["id"]), assignment_ref=assignment_ref,
            **({'questionnaire_revision_id': int(binding['questionnaire_revision_id'])} if binding else {}),
        )
        if assignment["status"] == "ready":
            briefing = assignment["briefing"]
            schema_ref = briefing.get(STUDENT_QUESTIONNAIRE_REF)
            student = schema_ref is not None and schema_ref == student_participant_context_ref()
            organization_kind = student_organization_kind(briefing.get('organization_type')) if student else 'organization'
            provided = _participant_fields(connection, user_id=user_id,
                organization_id=int(organization['id']), assignment_ref=assignment['assignment_ref'],
                questionnaire_revision_id=assignment.get('questionnaire_revision_id'), student=student)
            missing = [item['key'] for item in provided if item['key'] == 'full_name' and not item['value']]
            if missing and (student or briefing.get('participant_question_schema') == PARTICIPANT_QUESTION_SCHEMA):
                waiting = _waiting('participant_fields:' + ','.join(missing),
                                   university=organization_kind == 'university', organization=organization)
                return waiting
            organization_name = organization["name"]
            if binding and not student:
                # Тот же опубликованный контекст, из которого будет собран профиль назначения.
                context = connection.execute("""SELECT v.definition_json->>'name' AS name
                    FROM assessment_organization_context_versions v
                    JOIN assessment_organization_contexts c ON c.id=v.organization_context_id
                    WHERE v.id=%s AND c.organization_id=%s AND v.status='published'""",
                    (assignment["organization_context_version_id"], organization["id"])).fetchone()
                if not context or not (context["name"] or "").strip():
                    return _waiting("organization_context_version", university=False, organization=organization)
                organization_name = context["name"]
            safe_briefing = {key: briefing[key] for key in REQUIRED_BRIEFING_FIELDS}
            if briefing.get("organizer"):
                safe_briefing["organizer"] = briefing["organizer"]
            safe_briefing.update({
                "provided_participant_fields": provided,
                "questions": briefing["participant_questions"],
                "question_schema": briefing.get("participant_question_schema"),
                "consent_version": int(briefing.get("consent_version") or 1),
                "consent_text": str(briefing.get("consent_text") or ""),
            })
            return {
                "status": "ready", "reason": None, "message": "",
                "organization_id": int(organization["id"]),
                "organization_name": str(organization_name),
                "organization_context_version_id": assignment["organization_context_version_id"],
                "assignment_ref": assignment["assignment_ref"],
                "assignment_id": int(binding["assignment_id"]) if binding else None,
                "questionnaire_revision_id": assignment.get("questionnaire_revision_id"),
                "organization_kind": organization_kind,
                "responsible_contact": None,
                "briefing": safe_briefing, "briefing_checksum": _checksum(safe_briefing),
            }
        # An exact assignment's known blocker must not be replaced by an
        # organization-wide legacy context (which may belong to another scope).
        waiting = _waiting(str(assignment['reason']), university=False, organization=organization)
        waiting.update(assignment_ref=str(assignment_rows[0]['assignment_ref']),
                       missing=assignment.get('missing') or [])
        return waiting
    elif len(assignment_rows) > 1:
        return _waiting("assessment_assignment", university=False, organization=organization)
    row = connection.execute(
        """SELECT v.id,v.definition_json FROM assessment_organization_context_versions v
           JOIN assessment_organization_contexts c ON c.id=v.organization_context_id
           WHERE c.organization_id=%s AND v.status='published'
           ORDER BY v.version DESC,v.id DESC LIMIT 1""",
        (organization["id"],),
    ).fetchone()
    if row is None:
        return _waiting("published_organization_context", university=False, organization=organization)
    definition = dict(row["definition_json"] or {})
    university = str(definition.get("organization_type") or "").strip().lower() in {
        "университет", "вуз", "university",
    }
    briefing = dict(definition.get("participant_briefing") or {})
    missing = [field for field in REQUIRED_BRIEFING_FIELDS if not str(briefing.get(field) or "").strip()]
    questions = briefing.get("student_questions" if university else "participant_questions")
    if not isinstance(questions, list) or len([q for q in questions if str(q).strip()]) != 3:
        missing.append("participant_questions")
    provided = briefing.get("provided_participant_fields")
    if not isinstance(provided, list) or not provided:
        missing.append("provided_participant_fields")
    if missing:
        return _waiting(
            "participant_briefing:" + ",".join(sorted(set(missing))),
            university=university,
            organization=organization,
        )
    if any(not isinstance(item, dict) for item in provided):
        provided = _participant_fields(connection, user_id=user_id, organization_id=organization['id'],
            assignment_ref=f"legacy-organization-context:{int(row['id'])}", questionnaire_revision_id=None)
    safe_briefing = {
        key: briefing[key]
        for key in REQUIRED_BRIEFING_FIELDS
    }
    if briefing.get("organizer"):
        safe_briefing["organizer"] = briefing["organizer"]
    safe_briefing.update({
        "provided_participant_fields": provided,
        "questions": [str(q).strip() for q in questions],
        "question_schema": briefing.get("participant_question_schema"),
        "consent_version": int(briefing.get("consent_version") or 1),
        "consent_text": str(briefing.get("consent_text") or "").strip(),
    })
    return {
        "status": "ready",
        "reason": None,
        "message": "",
        "organization_id": int(organization["id"]),
        "organization_name": str(organization["name"]),
        "organization_context_version_id": int(row["id"]),
        "assignment_ref": f"legacy-organization-context:{int(row['id'])}",
        "questionnaire_revision_id": None,
        "organization_kind": "university" if university else "organization",
        "responsible_contact": None,
        "briefing": safe_briefing,
        "briefing_checksum": _checksum(safe_briefing),
    }


def _waiting(reason: str, *, university: bool, organization: dict | None = None) -> dict:
    subject = "Университет" if university else "Организация"
    title = 'Данные для оценки готовятся'
    message = (f"{subject} ещё готовит данные для вашей оценки. "
               "Когда подготовка будет завершена, здесь можно будет начать знакомство")
    if reason.startswith('participant_fields:'):
        labels = {'position': 'должность', 'full_name': 'ФИО', 'email': 'email'}
        missing = [labels.get(key, key) for key in reason.split(':', 1)[1].split(',')]
        title = 'Нужно уточнить сведения участника'
        message = ('В карточке участника не заполнены: ' + ', '.join(missing) +
                   '. Обратитесь к администратору организации. Подтверждённая анкета и ваши ответы сохраняются.')
    elif reason == 'confirmed_questionnaire':
        title = 'Анкета назначения пока не подтверждена'
        message = ('Для назначенной оценки не найдена подтверждённая анкета. '
                   'Обратитесь к администратору организации; повторно отвечать на вопросы не нужно.')
    elif reason == 'early_minimum':
        title = 'Нужно дополнить анкету назначения'
        message = ('В анкете назначенной оценки отсутствуют обязательные сведения. '
                   'Обратитесь к администратору организации.')
    elif reason == 'assessment_execution_unavailable':
        title = 'Прохождение оценки недоступно'
        message = ('Сохранено прежнее назначение без действующей оценки. '
                   'Обратитесь к администратору организации.')
    elif reason == 'assessment_assignment':
        title = 'Нужно уточнить назначение оценки'
        message = ('Найдено несколько назначений: нельзя безопасно выбрать одно автоматически. '
                   'Обратитесь к уполномоченному назначающему.')
    return {
        "status": "waiting_for_organization",
        "reason": reason,
        "title": title,
        "message": message,
        "organization_id": int(organization["id"]) if organization else None,
        "organization_name": str(organization["name"]) if organization else None,
        "organization_kind": "university" if university else "organization",
        "responsible_contact": None,
        "briefing": None,
        "briefing_checksum": None,
        "organization_context_version_id": None,
    }


def _waiting_assignment(organization: dict) -> dict:
    return {
        "status": "waiting_for_assignment",
        "reason": "assessment_assignment",
        "message": "Оценка пока не назначена. Обратитесь к уполномоченному назначающему.",
        "organization_id": int(organization["id"]),
        "organization_name": str(organization["name"]),
        "organization_kind": "organization",
        "responsible_contact": None,
        "briefing": None,
        "briefing_checksum": None,
        "organization_context_version_id": None,
    }


def read_state(connection, *, user_id: int) -> dict:
    readiness = early_readiness(connection, user_id=user_id)
    late = late_readiness(connection, user_id=user_id, readiness=readiness)
    row = state_store.read(connection, user_id=user_id, readiness=readiness) if readiness['status'] == 'ready' else None
    state = dict(row) if row else {
        "status": "not_started", "current_step": 0, "answers_json": {},
        "answers_confirmed_at": None, "consent_accepted_at": None,
    }
    if (readiness.get('assignment_id') is not None and state.get('answers_confirmed_at')
            and late.get('reason') == 'W02_ANSWERS_NOT_BOUND'):
        scope_sql, scope_params = _confirmation_scope(connection, readiness)
        confirmed = connection.execute('''SELECT 1 FROM participant_acquaintance_confirmations confirmation
            WHERE user_id=%s AND organization_id=%s AND assignment_ref=%s
              AND questionnaire_revision_id IS NOT DISTINCT FROM %s''' + scope_sql + ' LIMIT 1',
            (user_id, readiness['organization_id'], readiness['assignment_ref'],
             readiness.get('questionnaire_revision_id'), *scope_params)).fetchone()
        if confirmed is None:
            # Reused source answers can be a draft for a new assessment. The
            # former projection's timestamp must not make its form read-only.
            state.update(status='in_progress', answers_confirmed_at=None)
    if readiness['status'] == 'ready' and not mandatory_complete(readiness, state):
        late = {'status': 'waiting_for_assessment_data', 'reason': 'W02_MANDATORY_STEPS_REQUIRED',
                'personalized_profile_id': None}
    profile_id = late.get("personalized_profile_id")
    binding = assignment_sources.current_binding(connection, user_id=user_id,
        organization_id=readiness.get('organization_id'), assignment_ref=readiness.get('assignment_ref'),
        questionnaire_revision_id=readiness.get('questionnaire_revision_id')) if profile_id is not None else None
    assignment_id = readiness.get("assignment_id")
    from Api.assessment.assignment import read_assignment

    assigned = read_assignment(connection, assignment_id=assignment_id, owner_user_id=user_id) if assignment_id else None
    scope = None
    if assigned and assigned.get("status") == "awaiting_profile":
        scope = one_reply_confirmation.scope(connection, user_id, readiness)
        # Повторное назначение сохраняет тексты, но требует подтверждения новой сводки.
        if scope and scope["profile_id"] is None and state.get("answers_confirmed_at"):
            state.update(status="in_progress", answers_confirmed_at=None)
    assignment_id = int(binding["assignment_id"]) if binding else assignment_id if assigned else None
    assessment = connection.execute('SELECT name FROM assessment_configurations WHERE id=%s',
        (binding['assessment_configuration_id'],)).fetchone() if binding else None
    if assigned:
        timing = {"status": "resolved", **assigned["timing"]} if "timing" in assigned else None
    else:
        timing = resolve_display_timing(connection, personalized_profile_id=profile_id)
    return {
        "readiness": readiness,
        "assignment_id": assignment_id,
        "assessment_name": assessment["name"] if assessment else None,
        **({"assigned_assessment": assigned} if assigned else {}),
        "state": _with_answers_revision(state, readiness, scope) if readiness["status"] == "ready" else state,
        "mandatory_complete": mandatory_complete(readiness, state),
        "late_readiness": late,
        "assigned_timing": timing,
        "prepared_plan": None,
        "preparation_operation": None,
        "competency_explanation": _competency_explanation(connection, user_id=user_id, readiness=readiness,
            profile_id=profile_id),
        "onboarding": _onboarding_progress(connection, user_id=user_id),
    }


def _onboarding_progress(connection, *, user_id: int) -> dict:
    available = connection.execute("SELECT to_regclass(current_schema()||'.user_onboarding_state') AS relation").fetchone()
    row = connection.execute('SELECT status,current_step FROM user_onboarding_state WHERE user_id=%s',
        (user_id,)).fetchone() if available and available.get('relation') else None
    return dict(row) if row else {'status': 'not_started', 'current_step': 0}


def _competency_explanation(connection, *, user_id: int, readiness: dict, profile_id: int | None) -> dict:
    binding = assignment_sources.current_binding(connection, user_id=user_id,
        organization_id=readiness.get('organization_id'), assignment_ref=readiness.get('assignment_ref'),
        questionnaire_revision_id=readiness.get('questionnaire_revision_id'))
    if not binding:
        return {'status': 'unavailable', 'items': []}
    row = connection.execute('''SELECT m.id,m.version,m.checksum,m.definition_json
        FROM assessment_configurations c JOIN assessment_methodology_versions m ON m.id=c.methodology_version_id
        WHERE c.id=%s AND c.status='published' AND m.status='published' ''',
        (binding['assessment_configuration_id'],)).fetchone()
    if not row:
        return {'status': 'unavailable', 'items': []}
    from Api.assessment_configuration import definition_checksum
    if definition_checksum(row['definition_json']) != row['checksum']:
        raise ValueError('METHODOLOGY_CHECKSUM_MISMATCH')
    return {'status': 'ready', 'source': {'version_id': row['id'], 'version': row['version'], 'checksum': row['checksum']},
            'items': [{'name': item['name'], 'definition': item['definition']}
                      for item in row['definition_json'].get('competencies', [])]}


def mandatory_complete(readiness: dict, state: dict) -> bool:
    answers = state.get('answers_json') or {}
    return bool(readiness.get('status') == 'ready' and state.get('consent_accepted_at')
        and state.get('consent_version') == (readiness.get('briefing') or {}).get('consent_version')
        and state.get('answers_confirmed_at')
        and (_optional_answers(readiness) or all(str(answers.get(f'answer_{index}') or '').strip() for index in (1, 2, 3))))


def resolve_display_timing(connection, *, personalized_profile_id: int | None) -> dict:
    """Participant-safe projection of the assignment-level resolved timing."""
    if personalized_profile_id is None:
        return {"status": "unavailable"}
    resolved = resolve_parameters(
        connection,
        personalized_profile_id=int(personalized_profile_id),
        usage_scope="assessment",
    )
    return {
        "status": "resolved",
        "time_budget_seconds": resolved["values"]["time_budget_seconds"],
        "calendar_window_seconds": resolved["values"]["calendar_window_seconds"],
        "sources": resolved["sources"],
        "resolved_checksum": resolved["resolved_checksum"],
    }


_W02_LENGTH_ERRORS = {
    "answer_1": ("W02_ANSWER_TOO_LONG_1", "Рабочие задачи"),
    "answer_2": ("W02_ANSWER_TOO_LONG_2", "Ситуации принятия решений"),
    "answer_3": ("W02_ANSWER_TOO_LONG_3", "Ограничения и взаимодействия"),
}


def _with_answers_revision(state: dict, readiness: dict, scope: dict | None = None) -> dict:
    if _optional_answers(readiness):
        return state
    from Api.m8_descriptive_report import w02_answer_limit

    updated_at = state.get("updated_at")
    # В W02 «Специалиста» одна ревизия защищает ответы и показанные сведения.
    # Изменение должности, назначения или источника роли аннулирует старую сводку.
    participant = {}
    if scope:
        participant = {"briefing": readiness["briefing_checksum"], "organization_name": readiness["organization_name"],
                       "binding": scope["binding_id"],
                       "program": scope["program_checksum"], "owner": scope["owner_user_id"]}
    revision = _checksum({
        **participant,
        "assignment_id": readiness.get("assignment_id"),
        "assignment_ref": readiness.get("assignment_ref"),
        "organization_id": readiness.get("organization_id"),
        "questionnaire_revision_id": readiness.get("questionnaire_revision_id"),
        "updated_at": updated_at.isoformat() if isinstance(updated_at, datetime) else updated_at,
        "answers": state.get("answers_json") or {},
    })
    return {**state, "answers_revision": revision, "answers_max_utf16": w02_answer_limit(),
            **({"assignment_id": scope["assignment_id"], "profile_revision": _checksum(participant)} if scope else {})}


def _validate_answer_lengths(answers: dict, maximum: int) -> None:
    for key, (code, label) in _W02_LENGTH_ERRORS.items():
        try:
            length = utf16_length(normalize_newlines(answers.get(key, "")))
        except UnicodeEncodeError:
            raise ValueError(f"W02_ANSWER_INVALID_TEXT: Исправьте текст ответа «{label}».") from None
        if length > maximum:
            raise ValueError(f"{code}: Сократите ответ «{label}» до {maximum} единиц UTF-16.")


def save_answers(connection, *, user_id: int, answers: dict, confirm: bool = False,
                 one_reply_mandate: dict | None = None, expected_answers_revision: str | None = None) -> dict:
    readiness = early_readiness(connection, user_id=user_id)
    if one_reply_mandate is not None and (
            not confirm or one_reply_mandate["assignment_id"] != readiness.get("assignment_id")):
        raise ValueError(one_reply_confirmation.STALE)
    if readiness["status"] != "ready":
        raise ValueError("W02_ACQUAINTANCE_NOT_READY")
    optional = _optional_answers(readiness)
    count = len(student_question_schema()['questions']) if optional else 3
    allowed = {f"answer_{index}" for index in range(1, count + 1)}
    normalized = {key: str(value) for key, value in answers.items() if key in allowed}
    if (not normalized and not (optional and confirm)) or (not optional and any(not value.strip() for value in normalized.values())):
        raise ValueError("W02_ANSWER_REQUIRED")
    scope = one_reply_confirmation.scope(connection, user_id, readiness, lock=True)
    if one_reply_mandate is not None and (not scope or scope["profile_id"] is None):
        raise ValueError(one_reply_confirmation.STALE)
    existing = state_store.activate(connection, user_id=user_id, readiness=readiness)
    if existing and (existing['organization_id'] != readiness['organization_id']
            or str(existing.get("assignment_ref") or "") not in {"", str(readiness["assignment_ref"])}
            or existing.get('questionnaire_revision_id') != readiness.get('questionnaire_revision_id')):
        raise ValueError("W02_ASSIGNMENT_SCOPE_MISMATCH")
    if (not existing or not existing.get('consent_accepted_at')
            or existing.get('consent_version') != readiness['briefing']['consent_version']):
        raise ValueError('W02_CONSENT_REQUIRED')
    if one_reply_mandate is not None:
        # Только точный повтор ранее принятого запроса. Новая запись с отметками запрещена.
        one_reply_confirmation.confirmed(scope, None, one_reply_mandate)
    stored = dict(existing["answers_json"] or {})
    merged = {**stored, **normalized}
    scope_sql, scope_params = _confirmation_scope(connection, readiness)
    confirmation = connection.execute('''SELECT personalized_profile_id FROM participant_acquaintance_confirmations confirmation
        WHERE user_id=%s AND organization_id=%s AND assignment_ref=%s
          AND questionnaire_revision_id IS NOT DISTINCT FROM %s''' + scope_sql +
        (' AND personalized_profile_id IS NOT NULL' if not scope_sql else '') +
        (' ORDER BY confirmed_at DESC,id DESC' if scope_sql else '') + ' LIMIT 1',
        (user_id, readiness['organization_id'], readiness['assignment_ref'],
         readiness.get('questionnaire_revision_id'), *scope_params)).fetchone()
    frozen = (confirmation and confirmation.get('personalized_profile_id') is not None) or (
        existing.get('answers_confirmed_at') and (confirmation is not None or readiness.get('assignment_id') is None))
    if scope:
        frozen = scope["profile_id"] is not None
    if frozen:
        same = merged == stored if optional else (
            {key: normalize_newlines(value) for key, value in merged.items()}
            == {key: normalize_newlines(value) for key, value in stored.items()})
        if not same:
            raise ValueError('W02_ANSWERS_FROZEN: Ответы уже подтверждены; для изменения нужно новое назначение.')
        return _with_answers_revision(existing, readiness, scope)
    if not optional:
        state = _with_answers_revision(existing, readiness, scope)
        changed = {key: normalize_newlines(value) for key, value in normalized.items()}
        merged = {**stored, **changed}
        _validate_answer_lengths(merged if confirm else changed, state["answers_max_utf16"])
        edits_saved_answer = any(key in stored and normalize_newlines(stored[key]) != value
                                 for key, value in changed.items())
        if not confirm and not edits_saved_answer and changed.keys() <= stored.keys():
            return state  # A retry after a lost response must not advance the revision.
        stale = expected_answers_revision is not None and expected_answers_revision != state["answers_revision"]
        if stale or (expected_answers_revision is None and (edits_saved_answer or (scope and confirm))):
            raise ValueError("W02_ANSWERS_STALE: Ответы изменились. Проверьте последнюю сохранённую версию.")
        if confirm:
            merged = {key: normalize_newlines(value) for key, value in merged.items()}
    if confirm and not optional and (set(merged) != allowed or any(not merged[key] for key in allowed)):
        raise ValueError("W02_THREE_ANSWERS_REQUIRED")
    row = state_store.write(connection, user_id=user_id, readiness=readiness, state={
        **existing, 'status': 'answers_confirmed' if confirm else 'in_progress',
        'current_step': max(int(existing.get('current_step') or 0), 4), 'answers_json': merged,
        'answers_confirmed_at': datetime.now(timezone.utc).replace(tzinfo=None) if confirm else None,
    })
    if confirm:
        result = _bind_confirmed_answers(connection, user_id=user_id, readiness=readiness,
                                         answers=merged, bind_profile=scope is not None, one_reply_scope=scope)
        if scope and not result.get("personalized_profile_id"):
            raise ValueError(one_reply_confirmation.PROFILE_REQUIRED)
    return _with_answers_revision(row, readiness, scope)


def _question_schema(readiness: dict) -> dict | None:
    schema = (readiness.get("briefing") or {}).get("question_schema")
    if schema == PARTICIPANT_QUESTION_SCHEMA:
        return schema
    if _optional_answers(readiness):
        return schema
    questions = (readiness.get("briefing") or {}).get("questions")
    if questions == [item["text"] for item in PARTICIPANT_QUESTION_SCHEMA["questions"]]:
        return PARTICIPANT_QUESTION_SCHEMA
    return None


def _optional_answers(readiness: dict) -> bool:
    schema = (readiness.get("briefing") or {}).get("question_schema")
    return bool(schema and schema.get('variant') == 'student' and schema == student_question_schema())


def _bind_confirmed_answers(connection, *, user_id: int, readiness: dict, answers: dict,
                            bind_profile: bool = True, one_reply_scope: dict | None = None) -> dict:
    """Persist provenance and, when M3/M4 inputs are unambiguous, freeze a profile."""
    schema = _question_schema(readiness)
    student = _optional_answers(readiness)
    if schema is None or (not student and readiness.get("organization_kind") != "organization"):
        return {"status": "waiting_for_supported_question_schema"}
    items = []
    for index, question in enumerate(schema["questions"], 1):
        raw = str(answers.get(f"answer_{index}", ""))
        if student and not raw.strip():
            continue
        items.append({"key": question["key"], "question_version": schema["version"],
                      "question_text": question["text"], "raw_answer": raw,
                      "normalized": raw, "normalization_source": "identity/1.0"})
    answer_set = {"schema_variant": schema["variant"], "schema_version": schema["version"],
                  "assignment_ref": readiness["assignment_ref"],
                  "questionnaire_revision_id": readiness.get('questionnaire_revision_id'), "items": items}
    if student:
        answer_set[STUDENT_QUESTIONNAIRE_REF] = student_participant_context_ref()
    legacy_checksum = _checksum(answer_set)
    binding = assignment_sources.current_binding(connection, user_id=user_id,
        organization_id=readiness['organization_id'], assignment_ref=readiness['assignment_ref'],
        questionnaire_revision_id=readiness.get('questionnaire_revision_id'))
    if binding and readiness.get('assignment_id') is not None and binding['assignment_id'] != readiness['assignment_id']:
        raise ValueError('W02_ASSIGNMENT_SCOPE_MISMATCH')
    if binding and bind_profile:
        connection.execute('SELECT id FROM organization_assessment_assignments WHERE id=%s FOR UPDATE',
                           (binding['assignment_id'],))
        binding = assignment_sources.current_binding(connection, user_id=user_id,
            organization_id=readiness['organization_id'], assignment_ref=readiness['assignment_ref'],
            questionnaire_revision_id=readiness.get('questionnaire_revision_id'))
        if binding is None or (readiness.get('assignment_id') is not None and binding['assignment_id'] != readiness['assignment_id']):
            raise ValueError('W02_ASSIGNMENT_SCOPE_MISMATCH')
    if binding:
        # A later assessment gets its own confirmation/profile even when answers
        # and questionnaire revision are reused. Historical checksums stay intact.
        answer_set['assignment_id'] = int(binding['assignment_id'])
    checksum = _checksum(answer_set)
    if not bind_profile:
        binding = None
    connection.execute("SELECT id FROM users WHERE id=%s FOR UPDATE", (user_id,))
    # Re-read after the common user lock: two resolves must not create two M4s,
    # and an answer edit that won the lock invalidates a stale resolve request.
    prior = connection.execute('''SELECT * FROM participant_acquaintance_confirmations
        WHERE user_id=%s AND organization_id=%s AND assignment_ref=%s AND answers_checksum=%s''',
        (user_id, readiness['organization_id'], readiness['assignment_ref'], checksum)).fetchone()
    if prior and prior.get('personalized_profile_id'):
        if one_reply_scope:
            # A matching replay for a frozen assessment returned in save_answers.
            # A different profile on this confirmation cannot replace the binding.
            raise ValueError(one_reply_confirmation.STALE)
        return dict(prior)
    if binding and not one_reply_scope:
        # Preserve a pre-upgrade frozen profile only when its full source scope
        # and chronology or an exact Assessment link prove this assignment. A later
        # generation must form its own profile instead of reusing that receipt.
        legacy = connection.execute('''SELECT confirmation.*
            FROM participant_acquaintance_confirmations confirmation
            JOIN organization_assessment_assignments assignment ON assignment.id=%s
            JOIN organization_assessment_source_bindings binding ON binding.id=%s AND binding.assignment_id=assignment.id
            JOIN assessment_personalized_profiles profile ON profile.id=confirmation.personalized_profile_id
              AND profile.user_id=confirmation.user_id AND profile.organization_id=confirmation.organization_id
            WHERE confirmation.user_id=%s AND confirmation.organization_id=%s
              AND confirmation.assignment_ref=%s AND confirmation.answers_checksum=%s
              AND confirmation.questionnaire_revision_id=%s
              AND profile.assessment_configuration_id=%s AND profile.role_profile_version_id=%s
              AND profile.organization_context_version_id=%s
              AND ''' + assignment_sources.confirmation_assignment_scope_sql(connection) + '''
            ORDER BY confirmation.confirmed_at DESC,confirmation.id DESC LIMIT 1''',
            (binding['assignment_id'], binding['id'], user_id, readiness['organization_id'], readiness['assignment_ref'],
             legacy_checksum, readiness.get('questionnaire_revision_id'), binding['assessment_configuration_id'],
             binding['role_profile_version_id'], readiness['organization_context_version_id'])).fetchone()
        if legacy:
            return dict(legacy)
    if bind_profile:
        state = state_store.read(connection, user_id=user_id, readiness=readiness) or {}
        if not mandatory_complete(readiness, state) or state.get('answers_json') != answers:
            raise ValueError('W02_CONFIRMATION_REQUIRED')
    user = participant_profile.read_participant_record(connection, user_id)
    position = None if student else participant_profile.professional_position(user)
    professional = {"acquaintance_answers": answer_set, **student_context_fields(items)} if student else {
        "position_or_status": position or "",
        **participant_profile.corporate_answers(items),
        "acquaintance_answers": answer_set,
    }
    user_context_version_id = None
    profile_id = None
    if binding is not None and str(user.get("full_name") or "").strip():
        if one_reply_scope:
            if (student or one_reply_scope["assignment_id"] != binding["assignment_id"]
                    or one_reply_scope["binding_id"] != binding["id"]):
                raise ValueError(one_reply_confirmation.STALE)
            displayed = next((f["value"] for f in readiness["briefing"]["provided_participant_fields"]
                              if f["key"] == "position"), None)
            if displayed != position:
                raise ValueError("W02_ANSWERS_STALE: Должность изменилась. Проверьте сведения.")
            if not valid_value(position):
                raise ValueError(one_reply_confirmation.PROFILE_REQUIRED)
            position_source = ("user_role_profiles.raw_position" if str(user.get("raw_position") or "").strip()
                               else "users.job_description")
            sources = {"position_or_status": position_source}
            if user.get("raw_duties"):
                professional["admin_duties"] = user["raw_duties"]
                sources["admin_duties"] = "user_role_profiles.raw_duties"
            professional["participant_record_sources"] = sources
        elif not student:
            from Api.assessment.one_reply import confirmed_context
            professional = confirmed_context(connection, binding["assignment_id"], user_id, professional)
        previous = connection.execute('''SELECT conflicts_json FROM assessment_personalized_profiles
            WHERE user_id=%s AND organization_id=%s AND assessment_configuration_id=%s
            ORDER BY frozen_at DESC,id DESC LIMIT 1''',
            (user_id, readiness['organization_id'], binding['assessment_configuration_id'])).fetchone()
        conflicts = previous['conflicts_json'] if previous else []
        if any(item.get('type') in participant_profile.contexts.BLOCKING_CONFLICTS and not item.get('resolved')
               for item in conflicts):
            raise ValueError('W02_PROFILE_CONFLICT_REQUIRES_RESPONSIBLE')
        identity = {"full_name": str(user["full_name"]).strip()}
        expected = participant_profile.contexts.context_checksum({"identity": identity, "professional": professional})
        found = connection.execute(
            """SELECT v.id FROM assessment_user_context_versions v
               JOIN assessment_user_contexts u ON u.id=v.user_context_id
               WHERE u.user_id=%s AND u.organization_id=%s AND v.status='confirmed' AND v.checksum=%s
               ORDER BY v.id DESC LIMIT 1""",
            (user_id, readiness["organization_id"], expected),
        ).fetchone()
        user_context_version_id = int(found["id"]) if found else participant_profile.contexts.create_user_context_draft(
            connection, user_id=user_id, identity=identity, professional=professional)
        if not found:
            participant_profile.contexts.confirm_user_context(connection, version_id=user_context_version_id, user_id=user_id)
        profile = participant_profile.contexts.create_personalized_profile(
            connection, user_id=user_id, assessment_configuration_id=int(binding['assessment_configuration_id']),
            organization_context_version_id=int(readiness["organization_context_version_id"]),
            role_profile_version_id=int(binding['role_profile_version_id']), user_context_version_id=user_context_version_id, conflicts=conflicts)
        profile_id = int(profile["id"])
    row = connection.execute(
        """INSERT INTO participant_acquaintance_confirmations(
           user_id,organization_id,assignment_ref,questionnaire_revision_id,question_schema_json,
           answers_json,answers_checksum,user_context_version_id,personalized_profile_id)
           VALUES(%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s,%s)
           ON CONFLICT(user_id,organization_id,assignment_ref,answers_checksum) DO UPDATE SET
             user_context_version_id=COALESCE(participant_acquaintance_confirmations.user_context_version_id,EXCLUDED.user_context_version_id),
             personalized_profile_id=COALESCE(participant_acquaintance_confirmations.personalized_profile_id,EXCLUDED.personalized_profile_id)
           RETURNING *""",
        (user_id, readiness["organization_id"], readiness["assignment_ref"],
         readiness.get("questionnaire_revision_id"), json.dumps(schema, ensure_ascii=False),
         json.dumps(answer_set, ensure_ascii=False), checksum, user_context_version_id, profile_id),
    ).fetchone()
    if profile_id is not None:
        from Api.assessment import assignment as assessment, incidents

        assignment_id = readiness.get("assignment_id")
        if assignment_id is not None:
            try:
                assessment.freeze_confirmed(
                    connection, assignment_id=assignment_id, owner_user_id=user_id, profile_id=profile_id,
                    w02_assigned_role=one_reply_scope is not None and read_mandate(professional)[0] is None,
                )
            except (ValueError, KeyError, OSError) as exc:
                raise assessment.PlanningFailure(str(exc), assignment_id) from exc
            scope = incidents.profile_scope(connection, assignment_id, user_id)
            incidents.transition(connection, scope, 'profile', 'prepare', 'resolved')

    return dict(row)


def resolve_confirmed_profile(connection, *, user_id: int) -> dict:
    """Explicit idempotent command; never infer consent or rewrite confirmed answers."""
    readiness = early_readiness(connection, user_id=user_id)
    if readiness['status'] != 'ready':
        raise ValueError('W02_ACQUAINTANCE_NOT_READY')
    scope = one_reply_confirmation.scope(connection, user_id, readiness)
    if scope and scope["profile_id"] is None:
        raise ValueError(one_reply_confirmation.PROFILE_REQUIRED)
    state = state_store.read(connection, user_id=user_id, readiness=readiness)
    if (not state or state['organization_id'] != readiness['organization_id']
            or state.get('assignment_ref') != readiness['assignment_ref']
            or state.get('questionnaire_revision_id') != readiness.get('questionnaire_revision_id')
            or not state.get('consent_accepted_at') or not state.get('answers_confirmed_at')
            or state.get('consent_version') != readiness['briefing']['consent_version']):
        raise ValueError('W02_CONFIRMATION_REQUIRED')
    scope_sql, scope_params = _confirmation_scope(connection, readiness)
    confirmation = connection.execute('''SELECT answers_json FROM participant_acquaintance_confirmations confirmation
        WHERE user_id=%s AND organization_id=%s AND assignment_ref=%s
          AND questionnaire_revision_id IS NOT DISTINCT FROM %s''' + scope_sql +
        ' ORDER BY confirmed_at DESC,id DESC LIMIT 1',
        (user_id, readiness['organization_id'], readiness['assignment_ref'],
         readiness.get('questionnaire_revision_id'), *scope_params)).fetchone()
    if not confirmation:
        raise ValueError('W02_CONFIRMATION_REQUIRED')
    items = confirmation['answers_json']['items']
    if _optional_answers(readiness):
        answers = dict(state['answers_json'] or {})
        # A skipped question has no confirmation item. Read by the immutable
        # question key so a later voluntary answer keeps its original position.
        stored = {item['key']: item['raw_answer'] for item in items}
        provided = {question['key']: answers[f'answer_{index}']
                    for index, question in enumerate(student_question_schema()['questions'], 1)
                    if str(answers.get(f'answer_{index}') or '').strip()}
        if stored != provided:
            raise ValueError('W02_CONFIRMATION_REQUIRED')
    else:
        answers = {f'answer_{index}': item['raw_answer'] for index, item in enumerate(items, 1)}
    return _bind_confirmed_answers(connection, user_id=user_id, readiness=readiness, answers=answers)


def preparation_scope(connection, *, user_id: int, profile_id: int | None = None) -> dict | None:
    """Gate the canonical assignment, preserving genuinely historical legacy callers."""
    readiness = early_readiness(connection, user_id=user_id)
    managed = assignment_sources.has_managed_assignment(connection, user_id=user_id)
    if readiness.get('questionnaire_revision_id') is None and not managed:
        return None
    if readiness['status'] != 'ready':
        raise ValueError('W02_ORGANIZATION_DATA_REQUIRED')
    state = state_store.read(connection, user_id=user_id, readiness=readiness) or {}
    if not mandatory_complete(readiness, state):
        raise ValueError('W02_MANDATORY_STEPS_REQUIRED')
    late = late_readiness(connection, user_id=user_id, readiness=readiness)
    if late['status'] != 'ready_to_prepare':
        raise ValueError('W02_ASSIGNMENT_SOURCES_REQUIRED')
    effective_id = int(late['personalized_profile_id'])
    if profile_id is not None and profile_id != effective_id:
        raise ValueError('W02_PROFILE_ASSIGNMENT_SCOPE_MISMATCH')
    profile = participant_profile.profile_for_start(connection, user_id=user_id, profile_id=effective_id)
    binding = assignment_sources.current_binding(connection, user_id=user_id,
        organization_id=readiness['organization_id'], assignment_ref=readiness['assignment_ref'],
        questionnaire_revision_id=readiness.get('questionnaire_revision_id'))
    if managed and binding is None:
        raise ValueError('W02_ASSIGNMENT_SOURCES_REQUIRED')
    return {'personalized_profile_id': effective_id, 'profile_checksum': profile['checksum'],
            'organization_id': readiness['organization_id'], 'assignment_ref': readiness['assignment_ref'],
            'questionnaire_revision_id': readiness['questionnaire_revision_id'],
            **({'assignment_id': int(binding['assignment_id'])} if binding else {})}


def accept_consent(connection, *, user_id: int, version: int) -> dict:
    readiness = early_readiness(connection, user_id=user_id)
    expected = int((readiness.get("briefing") or {}).get("consent_version") or 0)
    if readiness["status"] != "ready" or version != expected:
        raise ValueError("W02_CONSENT_VERSION_MISMATCH")
    prior = state_store.activate(connection, user_id=user_id, readiness=readiness) or {}
    accepted = prior.get('consent_accepted_at') if prior.get('consent_version') == version else None
    state = state_store.write(connection, user_id=user_id, readiness=readiness, state={
        **prior, 'status': prior.get('status') or 'in_progress',
        'current_step': max(int(prior.get('current_step') or 0), 1), 'consent_version': version,
        'consent_accepted_at': accepted or datetime.now(timezone.utc).replace(tzinfo=None),
    })
    scope = one_reply_confirmation.scope(connection, user_id, readiness)
    return _with_answers_revision(state, readiness, scope)


def report_issue(connection, *, user_id: int, message: str, operation_id=None,
                 assignment_id: int | None = None, questionnaire_revision_id: int | None = None) -> dict:
    from Api import appeals
    normalized = str(message or "").strip()
    if not normalized or len(normalized) > 2000:
        raise ValueError("W02_ISSUE_MESSAGE_REQUIRED")
    if operation_id is not None:
        operation_id = str(operation_id)
        # The transaction lock also covers the not-yet-existing receipt. Concurrent
        # repeats wait for commit and then read the original result, never today's scope.
        connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                           (f'appeal:{user_id}:{operation_id}',))
        saved = appeals.read_operation(connection, user_id=user_id, operation_id=operation_id,
            assignment_id=assignment_id, questionnaire_revision_id=questionnaire_revision_id, message=normalized)
        if saved is not None:
            return saved
    if assignment_id is not None:
        assigned = connection.execute("""SELECT id FROM organization_assessment_assignments
            WHERE id=%s AND recipient_user_id=%s AND status='active' AND revoked_at IS NULL
            FOR SHARE""", (assignment_id, user_id)).fetchone()
        if assigned is None:
            raise ValueError('W02_ASSIGNMENT_SCOPE_MISMATCH')
    readiness = early_readiness(connection, user_id=user_id)
    if readiness.get('assignment_id') is not None or readiness.get('questionnaire_revision_id') is not None:
        if (operation_id is None or assignment_id != readiness.get('assignment_id')
                or questionnaire_revision_id != readiness.get('questionnaire_revision_id')):
            raise ValueError('W02_ASSIGNMENT_SCOPE_MISMATCH')
    elif assignment_id is not None or questionnaire_revision_id is not None:
        raise ValueError('W02_ASSIGNMENT_SCOPE_MISMATCH')
    if readiness["status"] != "ready":
        raise ValueError("W02_ACQUAINTANCE_NOT_READY")
    admin = connection.execute(
        "SELECT 1 FROM organization_memberships WHERE organization_id=%s AND role='admin' LIMIT 1",
        (readiness["organization_id"],),
    ).fetchone()
    if admin is None:
        raise ValueError("W02_RESPONSIBLE_NOT_CONFIGURED")
    assignment_ref = readiness.get("assignment_ref")
    revision_id = readiness.get("questionnaire_revision_id")
    assignment_id = readiness.get("assignment_id")
    scope_key = json.dumps([assignment_ref, revision_id, assignment_id], separators=(",", ":")) if assignment_ref else "legacy"
    row = connection.execute(
        """INSERT INTO participant_data_issue_reports
               (user_id, organization_id, scope_key, assignment_ref, questionnaire_revision_id, assignment_id, message)
           VALUES(%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT(user_id,organization_id,scope_key,message)
           DO UPDATE SET message=EXCLUDED.message
           RETURNING id,status,created_at""",
        (user_id, readiness["organization_id"], scope_key, assignment_ref, revision_id, assignment_id, normalized),
    ).fetchone()
    receipt = {**dict(row), 'created_at': row['created_at'].isoformat(),
               'operation_id': operation_id, 'assignment_ref': assignment_ref,
               'assignment_id': assignment_id, 'questionnaire_revision_id': revision_id}
    if operation_id is not None:
        appeals.save_operation(connection, user_id=user_id, operation_id=operation_id,
            request={'assignment_id': assignment_id, 'questionnaire_revision_id': revision_id,
                     'message': normalized}, receipt=receipt)
    return receipt


def late_readiness(connection, *, user_id: int, readiness: dict | None = None) -> dict:
    readiness = readiness or early_readiness(connection, user_id=user_id)
    if readiness["status"] != "ready":
        return {"status": "waiting_for_assessment_data", "reason": readiness["reason"],
                "personalized_profile_id": None}
    scope_sql, scope_params = _confirmation_scope(connection, readiness)
    confirmation = connection.execute(
        """SELECT personalized_profile_id FROM participant_acquaintance_confirmations confirmation
           WHERE user_id=%s AND organization_id=%s AND assignment_ref=%s
             AND questionnaire_revision_id IS NOT DISTINCT FROM %s""" + scope_sql +
        ' ORDER BY confirmed_at DESC,id DESC LIMIT 1',
        (user_id, readiness["organization_id"], readiness["assignment_ref"], readiness.get('questionnaire_revision_id'), *scope_params),
    ).fetchone()
    if confirmation is None or confirmation["personalized_profile_id"] is None:
        return {"status": "waiting_for_assessment_data", "reason": "W02_ANSWERS_NOT_BOUND",
                "personalized_profile_id": None}
    try:
        profile = participant_profile.profile_for_start(
            connection, user_id=user_id, profile_id=int(confirmation["personalized_profile_id"]),
        )
        binding = assignment_sources.current_binding(connection, user_id=user_id,
            organization_id=readiness['organization_id'], assignment_ref=readiness['assignment_ref'],
            questionnaire_revision_id=readiness.get('questionnaire_revision_id'))
        if assignment_sources.schema_available(connection) and readiness.get('questionnaire_revision_id') is not None:
            if (binding is None or readiness.get('organization_context_version_id') is None
                    or (readiness.get('assignment_id') is not None
                        and binding['assignment_id'] != readiness['assignment_id'])
                    or any(profile[key] != value for key, value in {
                'assessment_configuration_id': binding['assessment_configuration_id'],
                'role_profile_version_id': binding['role_profile_version_id'],
                'organization_context_version_id': readiness.get('organization_context_version_id'),
            }.items())):
                raise ValueError('W02_PROFILE_ASSIGNMENT_SCOPE_MISMATCH')
        return {"status": "ready_to_prepare", "reason": None, "personalized_profile_id": int(profile["id"])}
    except ValueError as exc:
        return {"status": "waiting_for_assessment_data", "reason": str(exc), "personalized_profile_id": None}
