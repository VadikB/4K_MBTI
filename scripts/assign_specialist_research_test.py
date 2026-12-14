"""Одно назначение №06 из подтверждённого профиля владельца на TEST."""
import argparse
import json
import re
import sys

from scripts.release_student_pilot_test import _require_test_connection, _require_test_environment


def one(rows, error):
    if len(rows) != 1:
        raise ValueError(error)
    return rows[0]


def prior_attempt(c, user_id, canonical):
    rows = c.execute("""SELECT a.assessment_id::text AS reference, a.profile_id, q.organization_id,
          q.id AS assignment_id, q.created_by_user_id, q.questionnaire_revision_id, 'assessment' AS engine
        FROM assessments a JOIN organization_assessment_assignments q ON q.id=a.assignment_id
        JOIN assessment_program_definitions p ON p.id=a.program_definition_id
        WHERE a.owner_user_id=%s AND q.recipient_user_id=%s AND q.assignment_ref=%s
          AND p.code='specialist_pilot' AND p.version='2.3' AND a.profile_id IS NOT NULL
          AND (SELECT count(*) FROM assessment_situations s WHERE s.assessment_id=a.assessment_id AND s.state='closed'
              AND s.close_reason IN ('explicit_submission','clear_submission','passport_alternative'))=3""",
        (user_id,user_id,canonical)).fetchall()
    if rows:
        return one(rows, 'SPECIALIST_PRIOR_ATTEMPT_AMBIGUOUS')
    return one(c.execute("""SELECT m.cycle_id::text AS reference,m.personalized_profile_id AS profile_id,
          q.organization_id,q.id AS assignment_id,q.created_by_user_id,q.questionnaire_revision_id,'cycle' AS engine
        FROM m5_cycles m JOIN organization_assessment_assignments q ON q.id=m.assignment_id
        WHERE m.owner_user_id=%s AND q.recipient_user_id=%s AND q.assignment_ref=%s
          AND m.usage_scope='assessment' AND m.organization_id=q.organization_id
          AND (SELECT count(*) FROM m5_assessment_situations s WHERE s.cycle_db_id=m.id AND s.status='closed')=3""",
        (user_id,user_id,canonical)).fetchall(), 'SPECIALIST_PRIOR_ATTEMPT_REQUIRED_OR_AMBIGUOUS')


def target_program(c):
    return one(c.execute("""SELECT p.*,ref.role_profile_version_id,
        b.id AS catalog_db_id
        FROM assessment_program_definitions p
        JOIN assessment_program_allowed_roles ref ON ref.program_definition_id=p.id
        JOIN assessment_role_profile_versions v ON v.id=ref.role_profile_version_id
        JOIN assessment_role_profiles r ON r.id=v.role_profile_id
        JOIN m5_catalogs b ON b.id=p.catalog_version_id
        WHERE p.code='specialist_pilot' AND p.version='2.3'
          AND p.status='published' AND r.code='specialist_expert'""").fetchall(),
        'SPECIALIST_PUBLISHED_PROGRAM_REQUIRED')


def inspect(c, assignment_id, user_id, prior, operation, *, pristine=False):
    from Api.assessment import assignment, research

    saved = assignment.read_assignment(c, assignment_id=assignment_id, owner_user_id=user_id)
    if not saved or saved.get('timing',{}).get('time_budget_seconds') != 7200:
        raise ValueError('RESEARCH_ASSIGNMENT_READBACK_INVALID')
    row = c.execute("""SELECT a.started_at,a.closed_at,a.elapsed_seconds,o.name,q.operation_id,a.plan_json
          FROM assessments a JOIN organization_assessment_assignments q ON q.id=a.assignment_id
          JOIN organizations o ON o.id=q.organization_id WHERE a.assignment_id=%s AND q.organization_id=%s""",
          (assignment_id, prior['organization_id'])).fetchone()
    if (row is None or row['operation_id'] != operation or not research.marked(row)
            or (pristine and (row['started_at'] is not None or saved['status'] != 'planned' or row['elapsed_seconds']))):
        raise ValueError('RESEARCH_ASSIGNMENT_SCOPE_MISMATCH')
    if [x['id'] for x in saved['route']] != [f'CASE.SPEC.{n:02d}' for n in range(1,10)]:
        raise ValueError('RESEARCH_ASSIGNMENT_ROUTE_INVALID')
    if sum(len(item['targets']) for item in row['plan_json']['route']) != 55:
        raise ValueError('RESEARCH_ASSIGNMENT_PAIR_COUNT_INVALID')
    return {'assignment_id':assignment_id,'assessment_id':saved['assessment_id'],'organization':row['name'],
        'state':saved['status'],'started_at':row['started_at'],'elapsed_seconds':row['elapsed_seconds'],
        'timing':saved['timing'],'program':saved['program'],'previous':prior['reference'],
        'previous_submitted':3,'previous_engine':prior['engine']}


def provision(c, digest, *, apply):
    from Api import assessment_assignment_operations as receipts, assessment_assignment_sources as sources
    from Api.assessment import assignment, research
    from Api.participant_profile import profile_for_start

    user_id = one(c.execute("""SELECT id FROM users
        WHERE encode(sha256(convert_to(lower(email),'UTF8')),'hex')=%s""",
        (digest,)).fetchall(), 'RESEARCH_RECIPIENT_REQUIRED_OR_AMBIGUOUS')['id']
    program = target_program(c)
    canonical = program['assignment_ref']
    prior = prior_attempt(c,user_id,canonical)
    operation = research.ASSIGNMENT_REF
    if apply:
        c.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (operation,))
    previous = c.execute("""SELECT id,recipient_user_id,organization_id FROM organization_assessment_assignments
                              WHERE operation_id=%s AND assignment_ref=%s""",(operation,operation)).fetchall()
    if previous:
        existing = one(previous, 'RESEARCH_DUPLICATE_ASSIGNMENT')
        if (existing['recipient_user_id'],existing['organization_id']) != (user_id,prior['organization_id']):
            raise ValueError('RESEARCH_ASSIGNMENT_RECIPIENT_CONFLICT')
        return inspect(c,existing['id'],user_id,prior,operation)
    profile = profile_for_start(c,user_id=user_id,profile_id=prior['profile_id'])
    if (profile['organization_id'],profile['assessment_configuration_id'],profile['role_profile_version_id']) != (
        prior['organization_id'],program['assessment_configuration_id'],program['role_profile_version_id']):
        raise ValueError('RESEARCH_CONFIRMED_M4_PROGRAM_MISMATCH')
    role, config, org = program['role_profile_version_id'],program['assessment_configuration_id'],prior['organization_id']
    if not c.execute("""SELECT 1 FROM organization_memberships m JOIN organizations o ON o.id=m.organization_id
        WHERE m.organization_id=%s AND m.user_id=%s AND m.is_participant AND o.is_active""",(org,user_id)).fetchone():
        raise ValueError('RESEARCH_RECIPIENT_MEMBERSHIP_REQUIRED')
    if not apply:
        return {'state':'can_provision','previous_submitted':3,'previous':prior['reference']}
    actor = prior['created_by_user_id']
    if actor is None:
        raise ValueError('RESEARCH_PRIOR_ASSIGNMENT_ACTOR_MISSING')
    command = receipts.command_request(assignment_ref=operation,user_ids=[user_id],
        role_profile_version_id=role,assessment_configuration_id=config,situation_review_mode='advisory')
    if not receipts.claim(c,organization_id=org,actor_user_id=actor,operation_id=operation,request=command):
        raise ValueError('RESEARCH_OPERATION_EXISTS_WITHOUT_ASSIGNMENT')
    inserted = c.execute("""INSERT INTO organization_assessment_assignments (
        organization_id,recipient_user_id,assignment_ref,created_by_user_id,questionnaire_revision_id,
        status,operation_id,request_fingerprint)
        VALUES (%s,%s,%s,%s,%s,'active',%s,%s) RETURNING id""",
        (org,user_id,operation,actor,prior['questionnaire_revision_id'],operation,receipts.fingerprint(command))).fetchone()
    assignment_id = inserted['id']
    program_binding = {**program,'program_definition_id':program['id'],'organization_id':org}
    sources.bind(c,assignment_id=assignment_id,organization_id=org,configuration_id=config,role_version_id=role,
                 questionnaire_revision_id=prior['questionnaire_revision_id'],actor_user_id=actor,
                 operation_id=operation,program_binding=program_binding)
    receipts.save(c,organization_id=org,actor_user_id=actor,operation_id=operation,request=command,
                  result={'items':[{'assignment_id':assignment_id,'user_id':user_id,'status':'assigned'}]})
    assignment.freeze_confirmed(c,assignment_id=assignment_id,owner_user_id=user_id,profile_id=profile['id'])
    assert prior_attempt(c,user_id,canonical) == prior
    return inspect(c,assignment_id,user_id,prior,operation,pristine=True)


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--apply',action='store_true')
    args = parser.parse_args()
    digest = sys.stdin.readline().strip()
    if not re.fullmatch('[a-f0-9]{64}',digest):
        raise ValueError('RESEARCH_RECIPIENT_DIGEST_REQUIRED')
    _require_test_environment()
    from Api.database import get_connection
    with get_connection() as c:
        if not args.apply:
            c.execute('SET TRANSACTION READ ONLY')
        _require_test_connection(c)
        result = provision(c,digest,apply=args.apply)
    print(json.dumps(result,ensure_ascii=False,default=str))


if __name__ == '__main__':
    main()
