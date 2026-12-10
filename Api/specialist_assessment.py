"""Assignment-owned Specialist assessments, independent of the legacy Cycle planner."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from uuid import uuid4

from Api.cycle_execution_manifest import checksum


def ensure_schema(connection):
    connection.execute('''CREATE TABLE IF NOT EXISTS specialist_assessments (
        assessment_id UUID PRIMARY KEY,
        assignment_id BIGINT NOT NULL UNIQUE REFERENCES organization_assessment_assignments(id),
        owner_user_id BIGINT NOT NULL REFERENCES users(id),
        snapshot_json JSONB NOT NULL, snapshot_checksum TEXT NOT NULL,
        position INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL CHECK(status IN ('active','awaiting_report')),
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )''')
    connection.execute('''CREATE TABLE IF NOT EXISTS specialist_assessment_situations (
        as_id UUID PRIMARY KEY,
        assessment_id UUID NOT NULL REFERENCES specialist_assessments(assessment_id),
        ordinal INTEGER NOT NULL,
        source_json JSONB NOT NULL, source_checksum TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        admitted_json JSONB, admitted_checksum TEXT,
        history_json JSONB NOT NULL DEFAULT '[]',
        completion_json JSONB,
        UNIQUE(assessment_id,ordinal)
    )''')
    connection.execute('''CREATE TABLE IF NOT EXISTS specialist_assessment_commands (
        assessment_id UUID NOT NULL REFERENCES specialist_assessments(assessment_id),
        request_id TEXT NOT NULL, request_checksum TEXT NOT NULL, result_json JSONB NOT NULL,
        PRIMARY KEY(assessment_id,request_id)
    )''')
    connection.execute('''CREATE TABLE IF NOT EXISTS specialist_assessment_analysis_jobs (
        assessment_id UUID PRIMARY KEY REFERENCES specialist_assessments(assessment_id),
        material_json JSONB NOT NULL, material_checksum TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued', created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )''')

    connection.execute('''ALTER TABLE specialist_assessment_situations
        ADD COLUMN IF NOT EXISTS attempts_json JSONB NOT NULL DEFAULT '[]',
        ADD COLUMN IF NOT EXISTS preparation_token TEXT,
        ADD COLUMN IF NOT EXISTS preparation_lease TIMESTAMPTZ,
        ADD COLUMN IF NOT EXISTS turn_token TEXT,
        ADD COLUMN IF NOT EXISTS turn_lease TIMESTAMPTZ,
        ADD COLUMN IF NOT EXISTS dialogue_traces_json JSONB NOT NULL DEFAULT '[]' ''')

    connection.execute('''CREATE OR REPLACE FUNCTION guard_specialist_assessment_snapshot() RETURNS trigger AS $$
        BEGIN
            IF (NEW.snapshot_json,NEW.snapshot_checksum,NEW.assignment_id,NEW.owner_user_id,NEW.assessment_id)
                IS DISTINCT FROM (OLD.snapshot_json,OLD.snapshot_checksum,OLD.assignment_id,OLD.owner_user_id,OLD.assessment_id) THEN
                RAISE EXCEPTION 'Specialist assessment snapshot is immutable';
            END IF;
            RETURN NEW;
        END $$ LANGUAGE plpgsql''')
    connection.execute('DROP TRIGGER IF EXISTS specialist_assessment_snapshot ON specialist_assessments')
    connection.execute('''CREATE TRIGGER specialist_assessment_snapshot BEFORE UPDATE ON specialist_assessments
        FOR EACH ROW EXECUTE FUNCTION guard_specialist_assessment_snapshot()''')
    connection.execute('''CREATE OR REPLACE FUNCTION guard_specialist_situation_snapshot() RETURNS trigger AS $$
        BEGIN
            IF (NEW.source_json,NEW.source_checksum,NEW.as_id,NEW.assessment_id,NEW.ordinal)
                IS DISTINCT FROM (OLD.source_json,OLD.source_checksum,OLD.as_id,OLD.assessment_id,OLD.ordinal)
                OR (OLD.admitted_json IS NOT NULL AND
                    (NEW.admitted_json,NEW.admitted_checksum) IS DISTINCT FROM (OLD.admitted_json,OLD.admitted_checksum)) THEN
                RAISE EXCEPTION 'Specialist situation snapshot is immutable';
            END IF;
            RETURN NEW;
        END $$ LANGUAGE plpgsql''')
    connection.execute('DROP TRIGGER IF EXISTS specialist_situation_snapshot ON specialist_assessment_situations')
    connection.execute('''CREATE TRIGGER specialist_situation_snapshot BEFORE UPDATE ON specialist_assessment_situations
        FOR EACH ROW EXECUTE FUNCTION guard_specialist_situation_snapshot()''')


def owned(connection, assessment_id, user_id):
    row = connection.execute('''SELECT a.* FROM specialist_assessments a
        JOIN organization_assessment_assignments assignment ON assignment.id=a.assignment_id
        WHERE a.assessment_id=%s AND a.owner_user_id=%s AND assignment.status='active'
          AND assignment.revoked_at IS NULL FOR UPDATE OF a''', (assessment_id, user_id)).fetchone()
    if row is None:
        raise PermissionError('ASSESSMENT_NOT_AVAILABLE')
    if checksum(row['snapshot_json']) != row['snapshot_checksum']:
        raise ValueError('ASSESSMENT_SNAPSHOT_CHANGED')
    return dict(row)


def open_assignment(connection, *, assignment_id, user_id, profile_id):
    assignment = connection.execute('''SELECT * FROM organization_assessment_assignments
        WHERE id=%s AND recipient_user_id=%s AND status='active' AND revoked_at IS NULL
        FOR UPDATE''', (assignment_id, user_id)).fetchone()
    if assignment is None:
        raise PermissionError('ASSIGNMENT_NOT_AVAILABLE')
    existing = connection.execute('SELECT assessment_id FROM specialist_assessments WHERE assignment_id=%s',
                                  (assignment_id,)).fetchone()
    if existing:
        return present(connection, assessment_id=existing['assessment_id'], user_id=user_id)
    from Api.acquaintance import preparation_scope
    scope = preparation_scope(connection, user_id=user_id, profile_id=profile_id)
    if not scope or scope.get('assignment_id') != assignment_id:
        raise ValueError('ASSIGNMENT_PROFILE_SCOPE_MISMATCH')
    binding = connection.execute('''SELECT * FROM organization_assessment_source_bindings
        WHERE assignment_id=%s ORDER BY id DESC LIMIT 1''', (assignment_id,)).fetchone()
    if binding is None:
        raise ValueError('ASSIGNMENT_SOURCES_REQUIRED')
    profile = connection.execute('''SELECT * FROM assessment_personalized_profiles
        WHERE id=%s AND user_id=%s AND organization_id=%s AND assessment_configuration_id=%s
          AND role_profile_version_id=%s AND status='ready' ''',
        (profile_id, user_id, assignment['organization_id'], binding['assessment_configuration_id'],
         binding['role_profile_version_id'])).fetchone()
    if not profile:
        raise ValueError('ASSIGNMENT_PROFILE_REQUIRED')
    program = connection.execute('''SELECT p.* FROM assessment_program_definitions p
        WHERE p.assessment_configuration_id=%s AND p.code='specialist_pilot' AND p.version='2.3'
          AND p.status='published' ''', (binding['assessment_configuration_id'],)).fetchone()
    if not program:
        raise ValueError('SPECIALIST_PROGRAM_REQUIRED')
    catalog = connection.execute('SELECT * FROM m5_catalogs WHERE id=%s', (program['catalog_version_id'],)).fetchone()
    execution = program['source_refs_json']['assignment_execution']
    if (catalog['catalog_id'], catalog['catalog_version']) != ('specialist-pilot', '1.4.7'):
        raise ValueError('SPECIALIST_CATALOG_MISMATCH')
    members = connection.execute('''SELECT cv.* FROM m5_catalog_case_versions member
        JOIN m5_case_versions cv ON cv.id=member.case_version_id WHERE member.catalog_db_id=%s''',
        (catalog['id'],)).fetchall()
    bank = {(row['case_id'], row['case_version']): row for row in members}
    route = [bank[(ref['id'], ref['version'])] for ref in execution['route']]
    if sum(row['content_json']['passport']['Шапка']['Примерное время прохождения, мин'] for row in route) > execution['budget_minutes']:
        raise ValueError('ASSIGNMENT_BUDGET_EXCEEDED')
    from Api.specialist_preparation import prompt_snapshot
    snapshot = {
        'program': {'id': program['id'], 'code': program['code'], 'version': program['version'],
                    'checksum': program['definition_checksum']},
        'catalog': {'id': catalog['catalog_id'], 'version': catalog['catalog_version'],
                    'checksum': catalog['manifest_checksum']},
        'assignment_id': assignment_id,
        'profile': {'id': profile_id, 'checksum': profile['checksum'], 'content': profile['content_json']},
        'role': {'code': 'specialist_expert', 'version_id': binding['role_profile_version_id']},
        'execution': execution,
        'preparation_prompts': prompt_snapshot(),
    }
    assessment_id = uuid4()
    connection.execute('''INSERT INTO specialist_assessments
        (assessment_id,assignment_id,owner_user_id,snapshot_json,snapshot_checksum,status)
        VALUES(%s,%s,%s,%s::jsonb,%s,'active')''',
        (assessment_id, assignment_id, user_id, json.dumps(snapshot), checksum(snapshot)))
    for ordinal, row in enumerate(route):
        source = row['content_json']
        if checksum(source) != row['content_checksum']:
            raise ValueError('SPECIALIST_CASE_CHANGED')
        connection.execute('''INSERT INTO specialist_assessment_situations
            (as_id,assessment_id,ordinal,source_json,source_checksum) VALUES(%s,%s,%s,%s::jsonb,%s)''',
            (uuid4(), assessment_id, ordinal, json.dumps(source), checksum(source)))
    return present(connection, assessment_id=assessment_id, user_id=user_id)


def present(connection, *, assessment_id, user_id):
    assessment = owned(connection, assessment_id, user_id)
    situations = connection.execute('''SELECT * FROM specialist_assessment_situations
        WHERE assessment_id=%s ORDER BY ordinal''', (assessment_id,)).fetchall()
    route = [{'as_id': str(row['as_id']), 'case_id': row['source_json']['ref']['id'],
              'case_version': row['source_json']['ref']['version'],
              'targets': row['source_json']['passport']['Цели'], 'status': row['status']}
             for row in situations]
    current = None
    if assessment['status'] == 'active':
        row = situations[assessment['position']]
        current = {'as_id': str(row['as_id']), 'status': row['status'],
                   'findings': (row['attempts_json'][-1].get('findings', []) if row['attempts_json'] else []),
                   'history': row['history_json']}
        if row['admitted_json']:
            if checksum(row['admitted_json']) != row['admitted_checksum']:
                raise ValueError('ASSESSMENT_ADMITTED_VERSION_CHANGED')
            if not row['history_json']:
                from Api.specialist_dialogue import event
                history = [event(kind='material_delivery', author='server', recipients=['participant'],
                    text=row['admitted_json']['items'][key]['text'], material_id=key)
                    for key in row['source_json']['passport']['Сценарий']['Старт']['Последовательность предъявления']]
                connection.execute('UPDATE specialist_assessment_situations SET history_json=%s::jsonb WHERE as_id=%s',
                                   (json.dumps(history), row['as_id']))
                current['history'] = history
            scenario = row['source_json']['passport']['Сценарий']
            packet = row['admitted_json']
            current['actors'] = [{'id': actor['id'], 'name': actor['name']} for actor in packet['body']['actors']]
            current['materials'] = [packet['items'][key] for key in scenario['Старт']['Последовательность предъявления']]
    return {'assessment_id': str(assessment['assessment_id']), 'assignment_id': assessment['assignment_id'],
            'position': assessment['position'], 'status': assessment['status'],
            'program': assessment['snapshot_json']['program'], 'catalog': assessment['snapshot_json']['catalog'],
            'route': route, 'current': current}


def complete(connection, *, assessment_id, user_id, as_id, request_id, content):
    assessment = owned(connection, assessment_id, user_id)
    if not content.strip():
        raise ValueError('ASSESSMENT_EMPTY_SUBMISSION')
    request_hash = checksum({'as_id': str(as_id), 'content': content})
    prior = connection.execute('''SELECT * FROM specialist_assessment_commands
        WHERE assessment_id=%s AND request_id=%s''', (assessment_id, request_id)).fetchone()
    if prior:
        if prior['request_checksum'] != request_hash:
            raise ValueError('ASSESSMENT_COMMAND_CONFLICT')
        return prior['result_json']
    situation = connection.execute('''SELECT * FROM specialist_assessment_situations
        WHERE assessment_id=%s AND as_id=%s AND ordinal=%s FOR UPDATE''',
        (assessment_id, as_id, assessment['position'])).fetchone()
    if (not situation or situation['status'] != 'admitted' or assessment['status'] != 'active'
            or situation['turn_token']):
        raise ValueError('ASSESSMENT_SITUATION_NOT_READY')
    history = situation['history_json'] + [{'id': request_id, 'author': 'participant', 'recipients': [],
                                          'kind': 'final_submission', 'text': content,
                                          'at': datetime.now(timezone.utc).isoformat()}]
    finish(connection, assessment_id=assessment_id, as_id=as_id, position=assessment['position'],
           history=history, completion={'final_turn_id': request_id, 'last_participant_turn_id': request_id,
                                      'explicit_submission_turn_id': request_id, 'reason': 'explicit_submission'})
    result = present(connection, assessment_id=assessment_id, user_id=user_id)
    connection.execute('''INSERT INTO specialist_assessment_commands VALUES(%s,%s,%s,%s::jsonb)''',
                       (assessment_id, request_id, request_hash, json.dumps(result)))
    return result


def finish(connection, *, assessment_id, as_id, position, history, completion):
    connection.execute('''UPDATE specialist_assessment_situations SET status='completed',
        history_json=%s::jsonb,completion_json=%s::jsonb WHERE as_id=%s''',
        (json.dumps(history), json.dumps(completion), as_id))
    count = connection.execute('SELECT count(*) AS n FROM specialist_assessment_situations WHERE assessment_id=%s',
                               (assessment_id,)).fetchone()['n']
    last = position + 1 == count
    connection.execute('''UPDATE specialist_assessments SET position=position+1,status=%s
        WHERE assessment_id=%s''', ('awaiting_report' if last else 'active', assessment_id))
    if last:
        material = [dict(row) for row in connection.execute('''SELECT source_json,admitted_json,history_json,completion_json
            FROM specialist_assessment_situations WHERE assessment_id=%s ORDER BY ordinal''', (assessment_id,)).fetchall()]
        connection.execute('''INSERT INTO specialist_assessment_analysis_jobs(assessment_id,material_json,material_checksum)
            VALUES(%s,%s::jsonb,%s) ON CONFLICT DO NOTHING''', (assessment_id, json.dumps(material), checksum(material)))
