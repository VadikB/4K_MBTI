"""Квитанции S02, совместимость схемы и физическое удаление тестовой организации."""

from uuid import uuid4

from psycopg.errors import UniqueViolation
import pytest

from Api.assessment import runtime, storage as db
from Api.m5_case_runtime import checksum
from tests.assessment_assignment_fixtures import payload, release_db
from tests.integration.test_assessment_runtime_db import T, assigned, drain
from tests.integration.test_organization_purge_full_schema import (
    create_organization, organization_url, preview_command, read_receipt, session_factory,
)

pytestmark = pytest.mark.integration


def fail_generation(_messages, _job):
    raise ValueError('SYNTHETIC_GENERATION_FAILURE')


def failed_work(assigned):
    connect, assessment_id, owner, _ = assigned
    with connect() as c:
        runtime.prepare(c, assessment_id, owner, at=T)
    assert drain(connect, provider=fail_generation) == 3
    with connect() as c:
        row = db.assessment(c, assessment_id)
        work = c.execute('SELECT * FROM assessment_work WHERE assessment_id=%s', (assessment_id,)).fetchone()
        assert work['state'] == 'failed' and work['attempt'] == 3
        return {
            'assessment_id': assessment_id, 'work_id': work['id'], 'failure_version': work['attempt'],
            'organization_id': row['organization_id'], 'actor_kind': 'participant', 'actor_user_id': owner,
        }


def save(c, *, request_id, **target):
    confirmation = db.encoded({
        'work_id': target['work_id'], 'failure_version': target['failure_version'], 'request_id': request_id,
    })
    return db.save_recovery_receipt(c, **target, request_id=request_id,
                                    request_fingerprint=checksum(confirmation), receipt=confirmation, at=T)


def test_additive_schema_preserves_old_actions_work_and_snapshot(assigned):
    connect, assessment_id, owner, _ = assigned
    target = failed_work(assigned)
    with connect() as c:
        legacy_request = {'kind': 'retry', 'expected_position': 0}
        row = db.assessment(c, assessment_id)
        before_situation = db.current(c, row)
        action_id = db.new_action(c, row, 'pre-s02-retry', legacy_request,
                                  situation_id=before_situation['situation_id'])
        db.finish_action(c, action_id, {'state': 'preparing', 'position': 0})
        before_action = db.receipt(c, row, 'pre-s02-retry', legacy_request)
        before_work = c.execute('SELECT * FROM assessment_work WHERE id=%s', (target['work_id'],)).fetchone()
        before_attempts = c.execute('SELECT * FROM assessment_llm_attempts WHERE work_id=%s ORDER BY id',
                                    (target['work_id'],)).fetchall()
        assert len(before_attempts) == 3
        c.execute('DROP TABLE assessment_recovery_receipts')
        db.ensure_schema(c)
        saved = save(c, **target, request_id='migration-check')
        db.ensure_schema(c)

    with connect() as c:
        row = db.assessment(c, assessment_id)
        assert db.recovery_receipt(c, assessment_id, 'participant', owner, 'migration-check') == saved
        assert db.receipt(c, row, 'pre-s02-retry', legacy_request) == before_action
        assert db.current(c, row) == before_situation
        assert c.execute('SELECT * FROM assessment_work WHERE id=%s', (target['work_id'],)).fetchone() == before_work
        assert c.execute('SELECT * FROM assessment_llm_attempts WHERE work_id=%s ORDER BY id',
                         (target['work_id'],)).fetchall() == before_attempts


def test_recovery_receipt_rolls_back_with_work_and_enforces_both_identities(assigned):
    connect, assessment_id, owner, operator = assigned
    target = failed_work(assigned)
    work_id = target['work_id']
    with pytest.raises(RuntimeError, match='synthetic rollback'), connect() as c:
        c.execute("UPDATE assessment_work SET state='queued' WHERE id=%s", (work_id,))
        save(c, **target, request_id='rolled-back')
        raise RuntimeError('synthetic rollback')

    with connect() as c:
        work = c.execute('SELECT state FROM assessment_work WHERE id=%s', (work_id,)).fetchone()
        assert work['state'] == 'failed'
        assert db.latest_recovery_receipt(c, work_id) is None
        with pytest.raises(ValueError, match='ASSESSMENT_RECOVERY_RECEIPT_SCOPE_CHANGED'):
            save(c, **{**target, 'assessment_id': uuid4()}, request_id='wrong-assessment')
        foreign_org = create_organization(c, 'receipt-foreign-organization')
        with pytest.raises(ValueError, match='ASSESSMENT_RECOVERY_RECEIPT_SCOPE_CHANGED'):
            save(c, **{**target, 'organization_id': foreign_org}, request_id='wrong-organization')
        c.execute("UPDATE assessment_work SET state='queued' WHERE id=%s", (work_id,))
        first = save(c, **target, request_id='same-key')
        by_operator = {**target, 'actor_kind': 'operator', 'actor_user_id': operator}
        with pytest.raises(UniqueViolation), c.transaction():
            save(c, **by_operator, request_id='other-role-other-key')
        next_version = target['failure_version'] + 1
        with pytest.raises(ValueError, match='ASSESSMENT_RECOVERY_RECEIPT_SCOPE_CHANGED'):
            save(c, **{**by_operator, 'failure_version': next_version}, request_id='yet-unclaimed')
        c.execute('UPDATE assessment_work SET attempt=%s WHERE id=%s', (next_version, work_id))
        with pytest.raises(UniqueViolation), c.transaction():
            save(c, **{**target, 'failure_version': next_version}, request_id='same-key')
        next_receipt = save(c, **{**by_operator, 'failure_version': next_version}, request_id='same-key')

    with connect() as c:
        assert db.recovery_receipt(c, assessment_id, 'participant', owner, 'same-key') == first
        assert db.recovery_receipt(c, assessment_id, 'operator', operator, 'same-key') == next_receipt
        assert db.recovery_receipt(c, assessment_id, 'operator', owner, 'same-key') is None
        assert db.latest_recovery_receipt(c, work_id) == next_receipt


def test_organization_purge_detaches_external_actor_then_removes_target_receipt(assigned, session_factory):
    connect, _, _, operator = assigned
    signed_in, _ = session_factory
    http = signed_in(operator)
    target = failed_work(assigned)
    with connect() as c:
        actor_org = create_organization(c, 'receipt-actor-organization')
        external_actor = c.execute("INSERT INTO users (email) VALUES ('receipt-actor@example.test') RETURNING id").fetchone()['id']
        c.execute("""INSERT INTO organization_memberships (organization_id,user_id,role,admission_source)
            VALUES (%s,%s,'member','admin_add')""", (actor_org, external_actor))
        receipt = save(c, **{**target, 'actor_kind': 'operator', 'actor_user_id': external_actor},
                       request_id='cross-organization-receipt')

    _, actor_command = preview_command(http, actor_org)
    payload(http.post(organization_url(actor_org) + '/purge', json=actor_command))
    payload(read_receipt(http, actor_org, actor_command))
    with connect() as c:
        assert c.execute('SELECT 1 FROM users WHERE id=%s', (external_actor,)).fetchone() is None
        assert db.latest_recovery_receipt(c, target['work_id']) == {**receipt, 'actor_user_id': None}
        assert db.recovery_receipt(c, target['assessment_id'], 'operator', external_actor,
                                   receipt['request_id']) is None

    organization_id = target['organization_id']
    preview, target_command = preview_command(http, organization_id)
    assert preview['tables']['public.assessment_recovery_receipts'] == 1
    payload(http.post(organization_url(organization_id) + '/purge', json=target_command))
    payload(read_receipt(http, organization_id, target_command))
    with connect() as c:
        assert db.latest_recovery_receipt(c, target['work_id']) is None
        assert c.execute('SELECT 1 FROM assessment_work WHERE id=%s', (target['work_id'],)).fetchone() is None
