"""Synthetic PostgreSQL coverage for the AC8 portion of the migration."""

from gzip import compress
from hashlib import sha256
import json
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from Api import assessment_assignment_operations as commands
from Api.assessment import legacy_cleanup, legacy_cleanup_ac8
from tests.assessment_assignment_fixtures import payload, release_db  # noqa: F401
from tests.integration.test_assessment_program_assignment_http_db import (
    assignment_context,  # noqa: F401
    confirm_questionnaire,
    connect_program,
    sign_in,
)


pytestmark = pytest.mark.integration


@pytest.fixture
def scenario(release_db, assignment_context, request):
    context = assignment_context
    same_org = getattr(request, "param", False)
    participant, current_participant = context.participants
    with TestClient(context.app) as admin, TestClient(context.app) as root:
        sign_in(admin, context.administrator)
        sign_in(root, context.publisher)
        active_connection = connect_program(root, context, context.program["id"], "ac8-supported")
        questionnaire = confirm_questionnaire(admin, context)
        current_request = {
            "user_ids": [current_participant], "assignment_ref": context.program["assignment_ref"],
            "program_definition_id": context.program["id"], "operation_id": "ac8-preserved-receipt",
        }
        issued = None
        if not same_org:
            [issued] = payload(admin.post(context.assign_path, json=current_request))["items"]
            assert issued["status"] == "assigned"
    original_request = commands.command_request(
        assignment_ref=context.program["assignment_ref"], user_ids=[participant, current_participant],
    )
    with release_db() as connection:
        # The target bootstrap can already be free of Cycle. Recreate only the
        # old relation needed to exercise the exact source/FK in this fixture.
        connection.execute("""
            CREATE TABLE IF NOT EXISTS m5_cycles (
                id BIGSERIAL PRIMARY KEY, cycle_id UUID UNIQUE, owner_user_id BIGINT NOT NULL,
                organization_id BIGINT, assignment_id BIGINT, personalized_profile_id BIGINT NOT NULL,
                profile_ref_json JSONB NOT NULL, selected_role_ref_json JSONB NOT NULL,
                target_set_json JSONB NOT NULL, target_set_checksum TEXT NOT NULL, time_budget_seconds INTEGER NOT NULL,
                calendar_window_seconds INTEGER NOT NULL, parameter_sources_json JSONB NOT NULL,
                usage_scope TEXT NOT NULL, status TEXT NOT NULL, created_by BIGINT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT (NOW()-INTERVAL '1 day'),
                CONSTRAINT m5_cycles_assignment_id_fk FOREIGN KEY(assignment_id)
                    REFERENCES organization_assessment_assignments(id) ON DELETE RESTRICT)
            """)
        assignment = connection.execute("""
            INSERT INTO organization_assessment_assignments
                (organization_id, recipient_user_id, assignment_ref, created_by_user_id, questionnaire_revision_id,
                 status, operation_id, request_fingerprint, created_at)
            VALUES (%s,%s,%s,%s,%s,'active','ac8-legacy-web',%s,NOW()-INTERVAL '2 days') RETURNING id
            """, (context.organization, participant, context.program["assignment_ref"], context.administrator,
                  questionnaire, commands.fingerprint(original_request, legacy=True))).fetchone()["id"]
        binding = connection.execute("""
            INSERT INTO organization_assessment_source_bindings
                (assignment_id, questionnaire_revision_id, assessment_configuration_id, role_profile_version_id,
                 assigned_by_user_id, operation_id, created_at)
            VALUES (%s,%s,%s,%s,%s,'ac8-legacy-web',NOW()-INTERVAL '2 days') RETURNING id
            """, (assignment, questionnaire, context.legacy_configuration_id, context.legacy_role_id,
                  context.administrator)).fetchone()["id"]
        profile = connection.execute("""
            SELECT id, checksum FROM assessment_personalized_profiles
            WHERE user_id=%s AND organization_id=%s AND assessment_configuration_id=%s
            """, (participant, context.organization, context.legacy_configuration_id)).fetchone()
        profile_ref = {"id": f'assessment_personalized_profiles:{profile["id"]}', "version": "1",
                       "checksum": profile["checksum"]}
        connection.execute("""
            INSERT INTO m5_cycles(cycle_id,owner_user_id,organization_id,assignment_id,personalized_profile_id,
                profile_ref_json,selected_role_ref_json,target_set_json,target_set_checksum,time_budget_seconds,
                calendar_window_seconds,parameter_sources_json,usage_scope,status,created_by,created_at)
            VALUES(%s,%s,%s,%s,%s,%s,'{}','[]','synthetic',7200,259200,'{}','assessment','calculated',%s,
                   NOW()-INTERVAL '1 day')
            """, (uuid4(), participant, context.organization, assignment, profile["id"], Jsonb(profile_ref),
                  context.publisher))
        old_program = connection.execute("""
            SELECT id FROM assessment_program_definitions
            WHERE assessment_configuration_id=%s AND NOT (source_refs_json ? 'assessment_execution')
            """, (context.legacy_configuration_id,)).fetchone()["id"]
        other = connection.execute("""
            INSERT INTO organizations(code,name) VALUES('ac8-second','Синтетическая соседняя организация') RETURNING id
            """).fetchone()["id"]
        legacy_organization = context.organization if same_org else other
        if same_org:
            # The supported connection was needed to publish the synthetic
            # questionnaire. The historical source fixture starts without it.
            connection.execute("DELETE FROM organization_assessment_program_connections WHERE id=%s",
                               (active_connection["connection_id"],))
        historical_connection = connection.execute("""
            INSERT INTO organization_assessment_program_connections
                (organization_id,program_definition_id,connected_by_user_id,operation_id,request_fingerprint)
            VALUES(%s,%s,%s,'ac8-obsolete-link',%s) RETURNING id
            """, (legacy_organization, old_program, context.publisher,
                  sha256(f"{legacy_organization}:{old_program}".encode()).hexdigest())
        ).fetchone()["id"]
    return {
        "assignment": assignment, "binding": binding, "historical_connection": historical_connection,
        "other": other, "old_program": old_program, "active_connection": active_connection["connection_id"],
        "current_assignment": issued["assignment_id"] if issued else None, "current_request": current_request,
        "organization": context.organization, "profile": profile["id"], "questionnaire": questionnaire,
        "original_request": original_request,
    }


def _migrate(connection, scenario):
    cleanup = legacy_cleanup_ac8.plan(connection)
    assert tuple(item.id for item in cleanup.assignments) == (scenario["assignment"],)
    assert tuple(item.id for item in cleanup.connections) == (scenario["historical_connection"],)
    _retire_cycle(connection, scenario)
    return legacy_cleanup_ac8.apply(connection, cleanup)


def _retire_cycle(connection, scenario):
    connection.execute("DELETE FROM m5_cycles WHERE assignment_id=%s", (scenario["assignment"],))
    connection.execute("ALTER TABLE m5_cycles DROP CONSTRAINT m5_cycles_assignment_id_fk RESTRICT")


def _current_state(connection, scenario):
    return connection.execute("""
        SELECT to_jsonb(a) AS assessment, to_jsonb(q) AS assignment, to_jsonb(c) AS connection
        FROM assessments a JOIN organization_assessment_assignments q ON q.id=a.assignment_id
        JOIN organization_assessment_program_connections c ON c.organization_id=q.organization_id AND c.is_current
        WHERE a.assignment_id=%s AND c.id=%s
        """, (scenario["current_assignment"], scenario["active_connection"])).fetchone()


def test_c132_exact_failed_preparation_retires_receipt_and_releases_assignment_key(release_db, assignment_context):
    context = assignment_context
    participant, current_participant = context.participants
    ref = context.program['assignment_ref']
    with TestClient(context.app) as admin, TestClient(context.app) as root:
        sign_in(admin, context.administrator)
        sign_in(root, context.publisher)
        connect_program(root, context, context.program['id'], 'c132-active-program')
        questionnaire = confirm_questionnaire(admin, context)
        request = {'assignment_ref': ref, 'program_definition_id': context.program['id'],
                   'operation_id': 'c132-current', 'user_ids': [current_participant]}
        [current] = payload(admin.post(context.assign_path, json=request))['items']

        original = commands.command_request(assignment_ref=ref, user_ids=[participant])
        operation = {'organization_id': context.organization, 'actor_user_id': context.administrator,
                     'operation_id': 'c132-failed-legacy'}
        with release_db() as connection:
            connection.execute("SET LOCAL TIME ZONE 'UTC'")
            connection.execute('''CREATE TABLE IF NOT EXISTS m5_cycles (
                id BIGSERIAL PRIMARY KEY, assignment_id BIGINT REFERENCES organization_assessment_assignments(id)
                ON DELETE RESTRICT)''')
            connection.execute('''CREATE TABLE IF NOT EXISTS product_cycle_preparation_operations (
                id BIGSERIAL PRIMARY KEY, user_id BIGINT, status TEXT, request_json JSONB, request_checksum TEXT,
                result_json JSONB, locked_at TIMESTAMPTZ, attempt_token TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), completed_at TIMESTAMPTZ)''')
            assert commands.claim(connection, **operation, request=original)
            assignment = connection.execute('''INSERT INTO organization_assessment_assignments
                (organization_id,recipient_user_id,assignment_ref,created_by_user_id,questionnaire_revision_id,
                 status,operation_id,request_fingerprint)
                VALUES(%s,%s,%s,%s,%s,'active',%s,%s) RETURNING id''',
                (context.organization, participant, ref, context.administrator, questionnaire,
                 operation['operation_id'], commands.fingerprint(original, legacy=True))).fetchone()['id']
            commands.save(connection, **operation, request=original, result={'items': [
                {'assignment_id': assignment, 'user_id': participant, 'status': 'assigned'}]})
            policy = {'id': 'synthetic-policy'}
            binding = connection.execute('''INSERT INTO organization_assessment_source_bindings
                (assignment_id,questionnaire_revision_id,assessment_configuration_id,role_profile_version_id,
                 assigned_by_user_id,operation_id,specialist_preparation_binding_json) VALUES(%s,%s,%s,%s,%s,%s,%s)
                RETURNING id,questionnaire_revision_id,operation_id,assessment_configuration_id,role_profile_version_id''',
                (assignment, questionnaire, context.legacy_configuration_id, context.legacy_role_id,
                 context.administrator, operation['operation_id'], Jsonb({'specialist_preparation_policy_ref': policy}))).fetchone()
            profile = connection.execute('''SELECT id,checksum FROM assessment_personalized_profiles
                WHERE user_id=%s AND organization_id=%s AND assessment_configuration_id=%s''',
                (participant, context.organization, context.legacy_configuration_id)).fetchone()
            history = {'assignment_id': assignment, 'assignment_ref': ref, 'questionnaire_revision_id': questionnaire,
                       'organization_id': context.organization, 'personalized_profile_id': profile['id'],
                       'profile_checksum': profile['checksum'], 'specialist_preparation_policy_ref': policy}
            digest = sha256(json.dumps(history, ensure_ascii=False,
                                                        sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            connection.execute('''INSERT INTO product_cycle_preparation_operations
                (user_id,status,request_json,request_checksum,result_json,completed_at)
                VALUES(%s,'failed',%s,'bad',%s,NOW())''', (participant, Jsonb(history), Jsonb({'stage': 'profile_fit'})))
            refused = legacy_cleanup_ac8.plan(connection, diagnostic=True)
            assert (assignment, 'LEGACY04_AC8_UNPROVEN_ASSIGNMENT') in refused.assignment_ownership.unknown
            assert not refused.deletions()['organization_assessment_assignment_operations']
            connection.execute('UPDATE product_cycle_preparation_operations SET request_checksum=%s', (digest,))
            registration = json.dumps({
                'assignment': {'id': assignment, 'organization_id': context.organization,
                               'recipient_user_id': participant, 'assignment_ref': ref},
                'binding': binding,
            }).encode()
            review_digest = sha256(registration).hexdigest()
            connection.execute('''INSERT INTO internal_cycle_review_runs(run_no,assignment_id,owner_user_id)
                VALUES('c132-review',%s,%s)''', (assignment, context.administrator))
            connection.execute('''INSERT INTO internal_cycle_review_content(run_no,sha256,body)
                VALUES('c132-review',%s,%s)''', (review_digest, compress(b'invalid')))
            connection.execute('''INSERT INTO internal_cycle_review_events(run_no,kind,scope,body_sha256)
                VALUES('c132-review','registration','{}',%s)''', (review_digest,))
            assert not legacy_cleanup_ac8.prove_failed_preparations(connection)
            connection.execute("UPDATE internal_cycle_review_content SET body=%s WHERE run_no='c132-review'",
                               (compress(registration),))
            assert legacy_cleanup_ac8.prove_failed_preparations(connection)[assignment][-1] == 'c132-review'
            cleanup = legacy_cleanup_ac8.plan(connection, retired_review_runs=['c132-review'])
            assert cleanup.deletions()['organization_assessment_assignments'] == ((assignment,),)
            assert cleanup.deletions()['organization_assessment_assignment_operation_results'] == (
                (context.organization, context.administrator, operation['operation_id']),)
            connection.execute("DELETE FROM internal_cycle_review_runs WHERE run_no='c132-review'")
            connection.execute('DROP TABLE m5_cycles, product_cycle_preparation_operations RESTRICT')
            legacy_cleanup_ac8.apply(connection, cleanup)
            assert not connection.execute('''SELECT 1 FROM organization_assessment_assignment_operations
                WHERE organization_id=%s AND actor_user_id=%s AND operation_id=%s''',
                (context.organization, context.administrator, operation['operation_id'])).fetchone()
            assert connection.execute('SELECT 1 FROM assessments WHERE assignment_id=%s',
                                      (current['assignment_id'],)).fetchone()
            with pytest.raises(ValueError, match='ASSIGNMENT_OPERATION_RETIRED'):
                commands.read(connection, **operation, request=original)

        [new] = payload(admin.post(context.assign_path, json={**request, 'operation_id': 'c132-new',
                                                             'user_ids': [participant]}))['items']
        assert new['status'] == 'assigned' and new['assignment_id'] != assignment


def test_preserves_an_audited_archived_telegram_assignment_with_old_cycle(release_db, scenario):
    from Api.telegram_channel import ensure_schema

    with release_db() as connection:
        ensure_schema(connection)
        row = connection.execute("""SELECT * FROM organization_assessment_assignments WHERE id=%(assignment)s""",
                                 scenario).fetchone()
        subject = uuid4()
        connection.execute("""INSERT INTO telegram_assessment_subjects
            (external_subject_ref,organization_id,runtime_owner_id) VALUES(%s,%s,%s)""",
            (subject,row["organization_id"],row["recipient_user_id"]))
        connection.execute("""INSERT INTO external_educational_contexts
            (source_system,assignment_ref,organization_id,recipient_user_id,external_subject_ref,runtime_assignment_ref,
             archived_at,assessment_assignment_id,status,snapshot_json,snapshot_checksum)
            VALUES('4k_tg_bot','ac8-archived-context',%s,%s,%s,%s,NOW(),%s,'prepared','{}','synthetic')""",
            (row["organization_id"],row["recipient_user_id"],subject,row["assignment_ref"],row["id"]))
        connection.execute("UPDATE organization_assessment_assignments SET status='archived' WHERE id=%s",(row["id"],))
        incomplete = legacy_cleanup_ac8.plan(connection, diagnostic=True)
        assert (row["id"], "LEGACY04_AC8_ASSIGNMENT_STATUS_UNKNOWN") in incomplete.assignment_ownership.unknown

        connection.execute("""INSERT INTO organization_assessment_assignment_audit
            (organization_id,assignment_id,recipient_user_id,actor_user_id,operation_id,previous_status,new_status)
            VALUES(%s,%s,%s,%s,'tg-repeat:ac8-synthetic','active','archived')""",
            (row["organization_id"],row["id"],row["recipient_user_id"],row["created_by_user_id"]))
        proven = legacy_cleanup_ac8.plan(connection, diagnostic=True)
        assert row["id"] in proven.assignment_ownership.retained
        assert (row["id"],) not in proven.deletions()["organization_assessment_assignments"]


def test_specialist_cycle_proof_rejects_mismatched_cycle_or_request_digest(monkeypatch):
    from types import SimpleNamespace

    cycle_id = uuid4()
    cycle = {"cycle_db_id":1,"cycle_id":cycle_id,"profile_id":2,"profile_checksum":"synthetic-profile"}
    row = {"id":7,"recipient_user_id":3,"organization_id":4,"questionnaire_revision_id":5,
           "assignment_ref":"specialist-pilot","created_by_user_id":6,"operation_id":"synthetic-issuance"}
    request = {key:row[key] for key in ("organization_id","assignment_ref","questionnaire_revision_id")}
    request.update(personalized_profile_id=cycle["profile_id"],profile_checksum=cycle["profile_checksum"],
                   specialist_preparation_policy_ref={"synthetic":True})
    binding = {"questionnaire_revision_id":5,"assigned_by_user_id":6,"operation_id":row["operation_id"],
               "assessment_configuration_id":12,"specialist_preparation_binding_json":{
                   "specialist_preparation_policy_ref":request["specialist_preparation_policy_ref"],
                   "program_ref":{"id":10,"connection_id":11,"code":"synthetic","version":"1","checksum":"synthetic"}}}
    receipt = {"user_id":row["recipient_user_id"],"request_json":request,"result_json":{"cycle_id":str(cycle_id)},
               "request_checksum":sha256(json.dumps(request,sort_keys=True,ensure_ascii=False,
                                                     separators=(",",":")).encode()).hexdigest()}
    connection = SimpleNamespace(execute=lambda query, parameters: SimpleNamespace(fetchall=lambda:[receipt]))
    monkeypatch.setattr(legacy_cleanup_ac8,"_reference_exists",lambda connection,query,parameters:True)
    receipt_checks = []
    monkeypatch.setattr(legacy_cleanup_ac8,"_assignment_operations",
                        lambda connection,row,*,exclusive:receipt_checks.append(exclusive))
    assert legacy_cleanup_ac8._specialist_cycle_binding(connection,row,binding,cycle)
    assert receipt_checks == [True]
    receipt["result_json"]["cycle_id"] = str(uuid4())
    assert not legacy_cleanup_ac8._specialist_cycle_binding(connection,row,binding,cycle)
    receipt["result_json"]["cycle_id"] = str(cycle_id)
    receipt["request_checksum"] = "changed"
    assert not legacy_cleanup_ac8._specialist_cycle_binding(connection,row,binding,cycle)
    assert receipt_checks == [True]


def test_removes_only_proven_ac8_rows_and_releases_both_keys(release_db, assignment_context, scenario):
    context = assignment_context
    old_user = context.participants[0]
    with release_db() as connection:
        before = _current_state(connection, scenario)
        assert before is not None
        assert _migrate(connection, scenario) == {"assignments": 1, "connections": 1, "bindings": 1}
        assert _current_state(connection, scenario) == before
        assert connection.execute("SELECT 1 FROM organization_assessment_assignments WHERE id=%(assignment)s",
                                  scenario).fetchone() is None
        assert connection.execute("SELECT 1 FROM organization_assessment_source_bindings WHERE id=%(binding)s",
                                  scenario).fetchone() is None
        assert connection.execute("""
            SELECT 1 FROM organization_assessment_program_connections WHERE id=%(historical_connection)s
            """, scenario).fetchone() is None
        assert connection.execute("SELECT 1 FROM assessment_program_definitions WHERE id=%(old_program)s",
                                  scenario).fetchone() is not None
        none_orphaned = connection.execute("""
            SELECT NOT EXISTS (SELECT 1 FROM organization_assessment_source_bindings b
                LEFT JOIN organization_assessment_assignments a ON a.id=b.assignment_id WHERE a.id IS NULL) AS valid
            """).fetchone()["valid"]
        assert none_orphaned
    with TestClient(context.app) as admin, TestClient(context.app) as root:
        sign_in(admin, context.administrator)
        sign_in(root, context.publisher)
        old_request = {**scenario["original_request"], "operation_id": "ac8-legacy-web"}
        retired = admin.post(context.assign_path, json=old_request)
        assert retired.status_code == 409 and retired.json()["detail"] == "ASSIGNMENT_OPERATION_RETIRED"
        changed = admin.post(context.assign_path, json={**old_request, "user_ids": [old_user]})
        assert changed.status_code == 409 and changed.json()["detail"] == "ASSIGNMENT_OPERATION_SCOPE_MISMATCH"
        path = f'/users/admin/organizations/{scenario["other"]}/assessment-program'
        retired = root.put(path, json={"program_definition_id": scenario["old_program"],
                                      "operation_id": "ac8-obsolete-link"})
        assert retired.status_code == 409 and retired.json()["detail"] == "PROGRAM_CONNECTION_OPERATION_RETIRED"
        changed = root.put(path, json={"program_definition_id": context.program["id"],
                                      "operation_id": "ac8-obsolete-link"})
        assert changed.status_code == 409 and changed.json()["detail"] == "PROGRAM_CONNECTION_IDEMPOTENCY_CONFLICT"
        [restored] = payload(admin.post(context.assign_path, json=scenario["current_request"]))["items"]
        assert restored["assignment_id"] == scenario["current_assignment"]
        [issued] = payload(admin.post(context.assign_path, json={
            **scenario["current_request"], "user_ids": [old_user], "operation_id": "ac8-after-migration",
        }))["items"]
        assert issued["status"] == "assigned" and issued["assignment_id"] != scenario["assignment"]
        response = payload(root.put(f'/users/admin/organizations/{scenario["other"]}/assessment-program', json={
            "program_definition_id": context.program["id"], "operation_id": "ac8-new-connection",
        }))["connection"]
        assert response["connection_id"] != scenario["historical_connection"]


def test_retired_batch_receipt_is_preserved_and_real_legacy_dependencies_are_removed(release_db, assignment_context, scenario):
    from Api.acquaintance import _checksum

    context = assignment_context
    old_user, current_user = context.participants
    command = scenario["original_request"]
    operation_id = "ac8-legacy-web"
    scope = {'organization_id': context.organization, 'actor_user_id': context.administrator,
             'operation_id': operation_id}
    issued = {
        "items": [
            {"user_id": old_user, "status": "assigned", "assignment_id": scenario["assignment"]},
            {"user_id": current_user, "status": "already_assigned", "assignment_id": scenario["current_assignment"]},
        ],
    }
    with release_db() as connection:
        assert commands.claim(connection, **scope, request=command)
        commands.save(connection, **scope, request=command, result=issued)
        answers = {"assignment_id": scenario["assignment"], "assignment_ref": command["assignment_ref"],
                   "questionnaire_revision_id": scenario["questionnaire"], "items": []}
        confirmation = connection.execute("""
            INSERT INTO participant_acquaintance_confirmations
                (user_id,organization_id,assignment_ref,questionnaire_revision_id,question_schema_json,
                 answers_json,answers_checksum,personalized_profile_id,confirmed_at)
            VALUES (%s,%s,%s,%s,'{}',%s,%s,%s,NOW()-INTERVAL '36 hours') RETURNING id
            """, (old_user, context.organization, command["assignment_ref"], scenario["questionnaire"],
                  Jsonb(answers), _checksum(answers), scenario["profile"])).fetchone()["id"]
        connection.execute("""
            INSERT INTO participant_acquaintance_states
                (user_id,organization_id,assignment_ref,questionnaire_revision_id,
                 status,current_step,answers_confirmed_at,created_at,updated_at)
            VALUES (%s,%s,%s,%s,'answers_confirmed',4,NOW()-INTERVAL '36 hours',NOW()-INTERVAL '40 hours',
                    NOW()-INTERVAL '35 hours')
            """, (old_user, context.organization, command["assignment_ref"], scenario["questionnaire"]))
        connection.execute("""
            INSERT INTO participant_acquaintance_scope_states
                (user_id,organization_id,assignment_ref,questionnaire_revision_key,state_json)
            SELECT s.user_id,s.organization_id,s.assignment_ref,s.questionnaire_revision_id,to_jsonb(s)
            FROM participant_acquaintance_states s WHERE s.user_id=%s
            """, (old_user,))
    with TestClient(context.app) as admin:
        sign_in(admin, context.administrator)
        cancel_path = context.assign_path + f'/{scenario["assignment"]}/cancel'
        payload(admin.post(cancel_path, json={"operation_id": "ac8-old-revoke"}))
        with release_db() as connection:
            audited = connection.execute("SELECT id FROM organization_assessment_assignment_audit WHERE assignment_id=%s",
                                         (scenario["assignment"],)).fetchone()
            assert audited
            assert _migrate(connection, scenario) == {"assignments": 1, "connections": 1, "bindings": 1}
            assert connection.execute("SELECT 1 FROM participant_acquaintance_confirmations WHERE id=%s",
                                      (confirmation,)).fetchone() is None
            assert connection.execute("SELECT 1 FROM participant_acquaintance_states WHERE user_id=%s",
                                      (old_user,)).fetchone() is None
            assert connection.execute("SELECT 1 FROM participant_acquaintance_scope_states WHERE user_id=%s",
                                      (old_user,)).fetchone() is None
            assert connection.execute("SELECT 1 FROM organization_assessment_assignment_audit WHERE id=%s",
                                      (audited["id"],)).fetchone() is None
            assert connection.execute("""
                SELECT result_json FROM organization_assessment_assignment_operation_results
                WHERE organization_id=%s AND actor_user_id=%s AND operation_id=%s
                """, (context.organization, context.administrator, operation_id)).fetchone()["result_json"] == issued
        retired = admin.post(cancel_path, json={"operation_id": "ac8-old-revoke"})
        assert retired.status_code == 409 and retired.json()["detail"] == "ASSIGNMENT_CANCEL_OPERATION_RETIRED"
        changed = admin.post(context.assign_path + f'/{scenario["current_assignment"]}/cancel',
                             json={"operation_id": "ac8-old-revoke"})
        assert changed.status_code == 409 and changed.json()["detail"] == "ASSIGNMENT_CANCEL_IDEMPOTENCY_CONFLICT"
        retired = admin.post(context.assign_path, json={**command, "operation_id": operation_id})
        assert retired.status_code == 409 and retired.json()["detail"] == "ASSIGNMENT_OPERATION_RETIRED"
        changed = admin.post(context.assign_path, json={**command, "operation_id": operation_id,
                                                        "user_ids": [old_user]})
        assert changed.status_code == 409 and changed.json()["detail"] == "ASSIGNMENT_OPERATION_SCOPE_MISMATCH"
        exact = admin.get(context.assign_path + f'/operations/{operation_id}', params={
            "assignment_ref": command["assignment_ref"], "user_ids": f"{old_user},{current_user}",
        })
        assert exact.status_code == 409 and exact.json()["detail"] == "ASSIGNMENT_OPERATION_RETIRED"
        new = payload(admin.post(context.assign_path, json={**command, "operation_id": "ac8-new-batch"}))["items"]
        assert new == payload(admin.post(context.assign_path, json={**command, "operation_id": "ac8-new-batch"}))["items"]
        by_user = {row["user_id"]: row for row in new}
        assert by_user[old_user]["status"] == "assigned" and by_user[old_user]["assignment_id"] != scenario["assignment"]
        assert by_user[current_user]["status"] == "already_assigned"
        assert by_user[current_user]["assignment_id"] == scenario["current_assignment"]


@pytest.mark.parametrize("scenario", [True], indirect=True, ids=["same-organization"])
def test_ac8_keeps_the_proven_old_profile_and_releases_both_keys_in_one_organization(
        release_db, assignment_context, scenario):
    context = assignment_context
    with release_db() as connection:
        profile = connection.execute("SELECT to_jsonb(p) AS saved FROM assessment_personalized_profiles p WHERE id=%(profile)s",
                                     scenario).fetchone()["saved"]
        with connection.transaction(force_rollback=True):
            connection.execute("""
                INSERT INTO assessment_personalized_profiles
                    (user_id,organization_id,assessment_configuration_id,organization_context_version_id,
                     role_profile_version_id,user_context_version_id,status,content_json,provenance_json,checksum)
                SELECT user_id,organization_id,assessment_configuration_id,organization_context_version_id,
                       role_profile_version_id,user_context_version_id,status,content_json,provenance_json,'ac8-unproven-profile'
                FROM assessment_personalized_profiles WHERE id=%(profile)s
                """, scenario)
            with pytest.raises(legacy_cleanup_ac8.CleanupBlocked, match="AC8_CONNECTION_HAS_PROTECTED_DEPENDENCY"):
                legacy_cleanup_ac8.plan(connection)
        with connection.transaction(force_rollback=True):
            connection.execute("""
                INSERT INTO preparation_observations(source,operation_id,attempt_token,kind,stage,status,scope_json)
                VALUES('assessment_incident','ac8-profile-reference','synthetic','assessment_case','running','pending',%s)
                """, (Jsonb({"profile_ref": {"id": f'assessment_personalized_profiles:{scenario["profile"]}'}}),))
            with pytest.raises(legacy_cleanup_ac8.CleanupBlocked, match="AC8_CONNECTION_HAS_PROTECTED_DEPENDENCY"):
                legacy_cleanup_ac8.plan(connection)
        assert _migrate(connection, scenario) == {"assignments": 1, "connections": 1, "bindings": 1}
        assert connection.execute("SELECT to_jsonb(p) AS saved FROM assessment_personalized_profiles p WHERE id=%(profile)s",
                                  scenario).fetchone()["saved"] == profile
        assert connection.execute("SELECT 1 FROM organization_assessment_program_connections WHERE id=%(historical_connection)s",
                                  scenario).fetchone() is None
    with TestClient(context.app) as admin, TestClient(context.app) as root:
        sign_in(admin, context.administrator)
        sign_in(root, context.publisher)
        connect_program(root, context, context.program["id"], "ac8-supported-after-cleanup")
        [issued] = payload(admin.post(context.assign_path, json={
            **scenario["current_request"], "user_ids": [context.participants[0]], "operation_id": "ac8-reissued-same-org",
        }))["items"]
        assert issued["status"] == "assigned" and issued["assignment_id"] != scenario["assignment"]


def test_ac8_stops_on_unknown_ownership_and_rolls_back_both_removals(release_db, scenario):
    with release_db() as connection:
        before = _current_state(connection, scenario)
        with connection.transaction(force_rollback=True):
            connection.execute("DELETE FROM m5_cycles WHERE assignment_id=%s", (scenario["assignment"],))
            with pytest.raises(legacy_cleanup_ac8.CleanupBlocked, match="AC8_UNPROVEN_ASSIGNMENT"):
                legacy_cleanup_ac8.plan(connection)
        with pytest.raises(psycopg.errors.DivisionByZero), connection.transaction():
            _migrate(connection, scenario)
            connection.execute("SELECT 1 / 0")
        assert _current_state(connection, scenario) == before
        for table, key in (
            ("organization_assessment_assignments", "assignment"),
            ("organization_assessment_source_bindings", "binding"),
            ("organization_assessment_program_connections", "historical_connection"),
        ):
            # Table names come from this fixed test matrix.
            assert connection.execute(f"SELECT 1 FROM {table} WHERE id=%s", (scenario[key],)).fetchone() is not None
        assert connection.execute("SELECT 1 FROM m5_cycles WHERE assignment_id=%s", (scenario["assignment"],)).fetchone()
        assert connection.execute("""
            SELECT tgenabled FROM pg_trigger WHERE tgrelid='organization_assessment_source_bindings'::regclass
              AND tgname='assignment_source_binding_immutable'
            """).fetchone()["tgenabled"] == "O"


def test_ac8_read_only_preflight_reports_all_unknown_keys_with_proven_rows(release_db, scenario):
    unknown_assignments, unknown_connections = [], []
    with release_db() as connection:
        for index in range(2):
            organization = connection.execute("""
                INSERT INTO organizations(code,name) VALUES(%s,'Диагностика AC8') RETURNING id
                """, (f"ac8-unknown-{index}",)).fetchone()["id"]
            unknown_assignments.append(connection.execute("""
                INSERT INTO organization_assessment_assignments
                    (organization_id,recipient_user_id,assignment_ref,created_by_user_id,operation_id,request_fingerprint)
                SELECT %s,a.recipient_user_id,p.assignment_ref,a.created_by_user_id,a.operation_id,a.request_fingerprint
                FROM organization_assessment_assignments a JOIN assessment_program_definitions p ON p.id=%s
                WHERE a.id=%s RETURNING id
                """, (organization, scenario["old_program"], scenario["assignment"])).fetchone()["id"])
            receipt = f'{organization}:{scenario["old_program"]}'.encode()
            fingerprint = sha256(receipt).hexdigest() if index else "0" * 64
            unknown_connections.append(connection.execute("""
                INSERT INTO organization_assessment_program_connections
                    (organization_id,program_definition_id,connected_by_user_id,operation_id,request_fingerprint)
                SELECT %s,program_definition_id,connected_by_user_id,operation_id,%s
                FROM organization_assessment_program_connections WHERE id=%s RETURNING id
                """, (organization, fingerprint, scenario["historical_connection"])).fetchone()["id"])
        retained = connection.execute("""
            INSERT INTO organization_assessment_assignments
                (organization_id,recipient_user_id,assignment_ref,status,revoked_at,operation_id,request_fingerprint)
            SELECT organization_id,recipient_user_id,'ac8-outside-cleanup','revoked',NOW(),
                   'ac8-outside-cleanup',request_fingerprint
            FROM organization_assessment_assignments WHERE id=%s RETURNING id
            """, (unknown_assignments[0],)).fetchone()["id"]

    with release_db() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        diagnostic = legacy_cleanup_ac8.plan(connection, lock=False, diagnostic=True)
        assert diagnostic.transaction_id is None

    ownership = diagnostic.ownership()
    assignment_ownership = ownership["organization_assessment_assignments"]
    connection_ownership = ownership["organization_assessment_program_connections"]
    assert assignment_ownership == {
        "rows": 5,
        "delete_keys": [[scenario["assignment"]]],
        "keep_keys": [[scenario["current_assignment"]]],
        "retained_keys": [[retained]],
        "unknown_keys": [[pk] for pk in unknown_assignments],
        "unknown_reasons": [
            {"key": [pk], "reason": "LEGACY04_AC8_UNPROVEN_ASSIGNMENT"} for pk in unknown_assignments
        ],
    }
    assert connection_ownership == {
        "rows": 4,
        "delete_keys": [[scenario["historical_connection"]]],
        "keep_keys": [[scenario["active_connection"]]],
        "retained_keys": [],
        "unknown_keys": [[pk] for pk in unknown_connections],
        "unknown_reasons": [
            {"key": [unknown_connections[0]], "reason": "LEGACY04_AC8_PROGRAM_OR_CONNECTION_CHECKSUM_MISMATCH"},
            {"key": [unknown_connections[1]], "reason": "LEGACY04_AC8_CONNECTION_HAS_PROTECTED_DEPENDENCY"},
        ],
    }
    assert diagnostic.deletions()["organization_assessment_source_bindings"] == ((scenario["binding"],),)

    with release_db() as connection:
        locked = legacy_cleanup_ac8.plan(connection, diagnostic=True)
        assert locked.ownership() == ownership
        with pytest.raises(legacy_cleanup_ac8.CleanupBlocked, match="AC8_UNPROVEN_ASSIGNMENT"):
            legacy_cleanup_ac8.apply(connection, locked)
    with release_db() as connection:
        after = legacy_cleanup_ac8.plan(connection, lock=False, diagnostic=True)
        assert after.ownership() == ownership
        assert after.operations == diagnostic.operations


def test_ac8_preserves_a_current_dependency_on_an_old_assignment_key(release_db, scenario):
    with release_db() as connection:
        preserved = _current_state(connection, scenario)
        observation = connection.execute("""
            INSERT INTO preparation_observations
                (source, operation_id, attempt_token, kind, stage, scope_json)
            VALUES('assessment_incident','ac8-protected','synthetic','assessment_case','running',%s)
            RETURNING id
            """, (Jsonb({"assignment_id": scenario["assignment"],
                       "organization_id": scenario["organization"]}),)).fetchone()["id"]
        with pytest.raises(legacy_cleanup_ac8.CleanupBlocked, match="AC8_ASSIGNMENT_HAS_PROTECTED_DEPENDENCY"), \
                connection.transaction():
            legacy_cleanup_ac8.plan(connection)
        assert _current_state(connection, scenario) == preserved
        assert connection.execute("SELECT 1 FROM preparation_observations WHERE id=%s", (observation,)).fetchone()
        assert connection.execute("SELECT 1 FROM organization_assessment_assignments WHERE id=%(assignment)s",
                                  scenario).fetchone()
        assert connection.execute("""
            SELECT 1 FROM organization_assessment_program_connections WHERE id=%(historical_connection)s
            """, scenario).fetchone()


def test_ac8_requires_explicit_removal_of_the_proven_review_before_assignment(release_db, scenario):
    with release_db() as connection:
        connection.execute("""
            INSERT INTO internal_cycle_review_runs(run_no,assignment_id,owner_user_id,cycle_id)
            SELECT 'ac8-legacy-review',assignment_id,owner_user_id,cycle_id FROM m5_cycles WHERE assignment_id=%s
            """, (scenario["assignment"],))
        cleanup = legacy_cleanup_ac8.plan(connection, retired_review_runs=["ac8-legacy-review"])
        _retire_cycle(connection, scenario)
        with pytest.raises(legacy_cleanup_ac8.CleanupBlocked, match="AC8_LEGACY_REVIEW_OR_OBSERVATION_STILL_PRESENT"):
            legacy_cleanup_ac8.apply(connection, cleanup)
        assert connection.execute("""
            DELETE FROM internal_cycle_review_runs WHERE run_no='ac8-legacy-review' RETURNING run_no
            """).fetchone()["run_no"] == "ac8-legacy-review"
        assert legacy_cleanup_ac8.apply(connection, cleanup) == {"assignments": 1, "connections": 1, "bindings": 1}


def test_legacy_observation_with_current_assignment_scope_blocks_cleanup(release_db, scenario):
    with release_db() as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS m5_assessment_situations (
                id BIGSERIAL PRIMARY KEY, assessment_situation_id UUID NOT NULL UNIQUE,
                cycle_db_id BIGINT NOT NULL REFERENCES m5_cycles(id))
            """)
        source = connection.execute("""
            SELECT cycle_id, owner_user_id FROM m5_cycles WHERE assignment_id=%(assignment)s
            """, scenario).fetchone()
        scope = {"organization_id": scenario["organization"], "assignment_id": scenario["assignment"],
                 "user_id": source["owner_user_id"]}
        observation = connection.execute("""
            INSERT INTO preparation_observations(source,operation_id,attempt_token,kind,stage,status,scope_json)
            VALUES('report',%s,'synthetic','report','unknown','completed',%s) RETURNING id
            """, (str(source["cycle_id"]), Jsonb(scope))).fetchone()["id"]
        tables = legacy_cleanup._tables(connection)
        assert legacy_cleanup._observation_ids(connection, tables) == [observation]
        for conflict in ({"assignment_id": scenario["current_assignment"]}, {"organization_id": scenario["other"]}):
            connection.execute("UPDATE preparation_observations SET scope_json=%s WHERE id=%s",
                               (Jsonb({**scope, **conflict}), observation))
            with pytest.raises(ValueError, match="LEGACY04_OBSERVATION_SOURCE_UNKNOWN"):
                legacy_cleanup._observation_ids(connection, tables)
