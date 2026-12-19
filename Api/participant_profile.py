"""Participant confirmation and current-scope selection of canonical M4 snapshots."""
from Api import assessment_contexts as contexts
from Api import assessment_assignment_sources as assignment_sources
from Api.assessment_role_profiles import list_available_role_profiles, get_selected_role_profile


LEGACY_ADMIN_ROLE_CODE = "admin"
LEGACY_ADMIN_ROLE_NAME = "Администратор"
CORPORATE_ANSWER_FIELDS = {
    "work_situations": "regular_tasks",
    "decision_situations": "decision_situations",
    "constraints_interactions": "constraints_and_interactions",
}


def corporate_answers(items: list[dict]) -> dict[str, str]:
    return {CORPORATE_ANSWER_FIELDS[item["key"]]: item["raw_answer"] for item in items
            if isinstance(item, dict) and item.get("key") in CORPORATE_ANSWER_FIELDS
            and isinstance(item.get("raw_answer"), str)}


def professional_position(account: dict) -> str | None:
    position = str(account.get("raw_position") or "").strip()
    if position:
        return position
    previous = str(account.get("job_description") or "").strip()
    if ((account.get("role_code"), previous) == (LEGACY_ADMIN_ROLE_CODE, LEGACY_ADMIN_ROLE_NAME)
            or previous == str(account.get("raw_duties") or "").strip()):
        return None
    return previous or None


def read_participant_record(connection, user_id: int) -> dict:
    return connection.execute("""
        SELECT u.full_name, u.email, u.job_description, role.code AS role_code, profile.raw_position, profile.raw_duties
        FROM users u
        LEFT JOIN roles role ON role.id=u.role_id
        LEFT JOIN user_role_profiles profile ON profile.id=u.active_profile_id AND profile.user_id=u.id
        WHERE u.id=%s
    """, (user_id,)).fetchone() or {}


def _confirmed_acquaintance_professional(connection, *, user_id: int, organization_id: int) -> tuple[dict, int | None]:
    """Return the latest immutable corporate answer set for this tenant, if present."""
    available = connection.execute(
        "SELECT to_regclass(current_schema()||'.participant_acquaintance_confirmations') AS relation"
    ).fetchone()
    if not available or available['relation'] is None:
        return {}, None
    state_table = connection.execute(
        "SELECT to_regclass(current_schema()||'.participant_acquaintance_states') AS relation"
    ).fetchone()
    assignment_ref = None
    if state_table and state_table['relation'] is not None:
        state = connection.execute(
            'SELECT assignment_ref FROM participant_acquaintance_states WHERE user_id=%s', (user_id,),
        ).fetchone()
        assignment_ref = str((state or {}).get('assignment_ref') or '').strip() or None
    if assignment_ref is None:
        assignments = connection.execute('''SELECT DISTINCT assignment_ref
            FROM participant_acquaintance_confirmations WHERE user_id=%s AND organization_id=%s''',
            (user_id, organization_id)).fetchall()
        if len(assignments) != 1:
            return {}, None
        assignment_ref = str(assignments[0]['assignment_ref'])
    row = connection.execute('''SELECT id,answers_json FROM participant_acquaintance_confirmations
        WHERE user_id=%s AND organization_id=%s AND assignment_ref=%s
        ORDER BY confirmed_at DESC,id DESC LIMIT 1''', (user_id, organization_id, assignment_ref)).fetchone()
    if row is None:
        return {}, None
    answer_set = dict(row['answers_json'] or {})
    if answer_set.get('schema_variant') != 'corporate':
        return {}, None
    answers = corporate_answers(answer_set.get('items', []))
    if any(not answers.get(field, '').strip() for field in CORPORATE_ANSWER_FIELDS.values()):
        return {}, None
    return {**{field: answer.strip() for field, answer in answers.items()},
            'acquaintance_answers': answer_set}, int(row['id'])


def _link_acquaintance_confirmation(connection, *, confirmation_id: int | None,
                                     user_context_version_id: int, personalized_profile_id: int) -> None:
    if confirmation_id is not None:
        connection.execute('''UPDATE participant_acquaintance_confirmations SET
            user_context_version_id=COALESCE(user_context_version_id,%s),
            personalized_profile_id=COALESCE(personalized_profile_id,%s)
            WHERE id=%s''', (user_context_version_id, personalized_profile_id, confirmation_id))


def active_organization(connection, user_id):
    try:
        return contexts.load_single_active_organization_id(connection, user_id=user_id)
    except ValueError as exc:
        raise ValueError('M4_ORGANIZATION_REQUIRED: Ответственный специалист должен определить одну активную организацию участника.') from exc


def profile_for_start(connection, *, user_id, profile_id=None):
    organization_id = active_organization(connection, user_id)
    role = get_selected_role_profile(connection, user_id=user_id)
    rows = connection.execute('''SELECT DISTINCT ON (assessment_configuration_id) *
        FROM assessment_personalized_profiles WHERE user_id=%s AND organization_id=%s
        ORDER BY assessment_configuration_id,frozen_at DESC,id DESC''', (user_id, organization_id)).fetchall()
    if profile_id is not None:
        selected = connection.execute('''SELECT * FROM assessment_personalized_profiles
            WHERE id=%s AND user_id=%s AND organization_id=%s''',
            (profile_id, user_id, organization_id)).fetchone()
        if selected is None:
            raise ValueError('M4_PROFILE_SCOPE_MISMATCH: Подтвердите актуальный профиль для выбранной организации и конфигурации.')
    elif len(rows) == 1:
        selected = rows[0]
    elif len(rows) > 1:
        raise ValueError('M4_PROFILE_SELECTION_REQUIRED: Выберите конфигурацию оценки и подтвердите профиль.')
    else:
        raise ValueError('M4_PROFILE_NOT_READY: Завершите подтверждение контекста оценки.')
    if not assignment_sources.profile_has_binding(connection, selected) and (
            role is None or selected['role_profile_version_id'] != role['id']):
        raise ValueError('M4_PROFILE_NOT_READY: Подтвердите контекст для выбранной роли.')
    if selected['status'] != 'ready':
        raise ValueError('M4_PROFILE_NOT_READY: Ответственный специалист должен разрешить противоречия контекста.')
    validate_snapshot(connection, selected)
    return dict(selected)


def validate_snapshot(connection, row):
    try:
        snapshot = contexts.build_from_confirmed_sources(connection, user_id=row['user_id'],
            assessment_configuration_id=row['assessment_configuration_id'],
            organization_context_version_id=row['organization_context_version_id'],
            role_profile_version_id=row['role_profile_version_id'], user_context_version_id=row['user_context_version_id'],
            conflicts=row['conflicts_json'])
    except ValueError as exc:
        raise ValueError('M4_SOURCE_UNAVAILABLE: Ответственный специалист должен проверить опубликованные источники и подтверждённый контекст профиля.') from exc
    if any(snapshot[k] != row[column] for k, column in
           [('checksum', 'checksum'), ('content', 'content_json'), ('provenance', 'provenance_json'), ('status', 'status')]):
        raise ValueError('M4_CHECKSUM_MISMATCH: Ответственный специалист должен проверить источники профиля.')
    return snapshot


def readiness(connection, *, user_id, profile_id=None):
    try:
        row = profile_for_start(connection, user_id=user_id, profile_id=profile_id)
        return {'status': 'ready', 'id': row['id'], 'assessment_configuration_id': row['assessment_configuration_id'],
                'organization_id': row['organization_id'], 'message': ''}
    except ValueError as exc:
        return {'status': 'not_ready', 'id': None, 'message': str(exc)}


def options(connection, *, user_id):
    organization_id = active_organization(connection, user_id)
    organizations = connection.execute('''SELECT v.id AS version_id,v.version,c.code,v.definition_json
        FROM assessment_organization_context_versions v
        JOIN assessment_organization_contexts c ON c.id=v.organization_context_id
        WHERE c.organization_id=%s AND v.status='published'
        ORDER BY c.code,v.version DESC''', (organization_id,)).fetchall()
    catalog_schema = connection.execute("""SELECT
        to_regclass(current_schema()||'.m5_catalogs') IS NOT NULL AS has_catalog,
        EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema()
          AND table_name='assessment_configurations' AND column_name='catalog_version_id') AS has_binding""").fetchone()
    if catalog_schema['has_catalog'] and catalog_schema['has_binding']:
        configurations = connection.execute('''SELECT c.id,c.code,c.name,c.catalog_version_id,
            (catalog.id IS NOT NULL AND catalog.status='published') AS catalog_available
            FROM assessment_configurations c
            JOIN assessment_methodology_versions m ON m.id=c.methodology_version_id
            LEFT JOIN m5_catalogs catalog ON catalog.id=c.catalog_version_id
            WHERE c.status='published' AND m.status='published'
              AND m.definition_json->>'methodology_version'='1.1'
            ORDER BY (catalog.id IS NOT NULL AND catalog.status='published') DESC,c.is_default DESC,c.id''').fetchall()
    else:
        configurations = connection.execute('''SELECT c.id,c.code,c.name,NULL::BIGINT AS catalog_version_id,
            FALSE AS catalog_available FROM assessment_configurations c
            JOIN assessment_methodology_versions m ON m.id=c.methodology_version_id
            WHERE c.status='published' AND m.status='published'
              AND m.definition_json->>'methodology_version'='1.1' ORDER BY c.id''').fetchall()
    roles = list_available_role_profiles(connection, user_id=user_id)
    selected = get_selected_role_profile(connection, user_id=user_id)
    current = readiness(connection, user_id=user_id)
    user_context = connection.execute('''SELECT v.professional_context_json FROM assessment_user_context_versions v
        JOIN assessment_user_contexts u ON u.id=v.user_context_id
        WHERE u.user_id=%s AND u.organization_id=%s AND v.status='confirmed'
        ORDER BY v.version DESC,v.id DESC LIMIT 1''', (user_id, organization_id)).fetchone()
    return {
        'organization_id': organization_id,
        'current_profile': current if current['id'] else None,
        'readiness': current,
        'user_context': user_context['professional_context_json'] if user_context else None,
        'organization_contexts': [{'version_id': row['version_id'], 'version': row['version'], 'name': row['definition_json']['name']} for row in organizations],
        'configurations': [dict(row) for row in configurations],
        'roles': [{'version_id': r['id'], 'name': r['definition'].get('description', {}).get('name', r['code']),
                   'version': r['version']} for r in roles],
        'selected_role_version_id': selected['id'] if selected else None,
    }


def confirm(connection, *, user_id, selection, full_name, position, duties):
    connection.execute('SELECT id FROM users WHERE id=%s FOR UPDATE', (user_id,))
    organization_id = active_organization(connection, user_id)
    available = options(connection, user_id=user_id)
    if selection.role_profile_version_id not in {r['version_id'] for r in available['roles']}:
        raise ValueError('Выбранная опубликованная роль недоступна.')
    if selection.organization_context_version_id not in {r['version_id'] for r in available['organization_contexts']}:
        raise ValueError('Нужен подтверждённый контекст вашей организации.')
    if selection.assessment_configuration_id not in {r['id'] for r in available['configurations']}:
        raise ValueError('Нужна опубликованная конфигурация оценки M4/M5.')
    previous = connection.execute('''SELECT * FROM assessment_personalized_profiles
        WHERE user_id=%s AND organization_id=%s AND assessment_configuration_id=%s
        ORDER BY frozen_at DESC,id DESC LIMIT 1''', (user_id, organization_id, selection.assessment_configuration_id)).fetchone()
    conflicts = previous['conflicts_json'] if previous else []
    if any(c.get('type') in contexts.BLOCKING_CONFLICTS and not c.get('resolved') for c in conflicts):
        raise ValueError('Сначала требуется разрешить существенные противоречия профиля с ответственным специалистом.')
    professional = {'position_or_status': position, 'regular_tasks': duties}
    acquaintance_professional, acquaintance_confirmation_id = _confirmed_acquaintance_professional(
        connection, user_id=user_id, organization_id=organization_id,
    )
    professional.update(acquaintance_professional)
    if previous and previous['status'] == 'ready' and all(previous[k] == getattr(selection, k) for k in
            ('role_profile_version_id', 'organization_context_version_id', 'assessment_configuration_id')):
        source = connection.execute('SELECT checksum FROM assessment_user_context_versions WHERE id=%s', (previous['user_context_version_id'],)).fetchone()
        expected = contexts.context_checksum({'identity': {'full_name': full_name}, 'professional': professional})
        if previous['content_json'].get('user_context') == professional and source and source['checksum'] == expected:
            snapshot = validate_snapshot(connection, previous)
            if available['selected_role_version_id'] != selection.role_profile_version_id:
                contexts.assign_role_profile(connection, user_id=user_id, role_profile_version_id=selection.role_profile_version_id,
                                             determined_by='user', determined_by_user_id=user_id)
            _link_acquaintance_confirmation(
                connection, confirmation_id=acquaintance_confirmation_id,
                user_context_version_id=int(previous['user_context_version_id']),
                personalized_profile_id=int(previous['id']),
            )
            return {'id': previous['id'], **snapshot}
    contexts.assign_role_profile(connection, user_id=user_id, role_profile_version_id=selection.role_profile_version_id,
                                 determined_by='user', determined_by_user_id=user_id)
    version = contexts.create_user_context_draft(connection, user_id=user_id,
        identity={'full_name': full_name}, professional=professional)
    contexts.confirm_user_context(connection, version_id=version, user_id=user_id)
    profile = contexts.create_personalized_profile(connection, user_id=user_id,
        assessment_configuration_id=selection.assessment_configuration_id,
        organization_context_version_id=selection.organization_context_version_id,
        role_profile_version_id=selection.role_profile_version_id, user_context_version_id=version,
        conflicts=conflicts)
    _link_acquaintance_confirmation(
        connection, confirmation_id=acquaintance_confirmation_id,
        user_context_version_id=version, personalized_profile_id=int(profile['id']),
    )
    return profile
