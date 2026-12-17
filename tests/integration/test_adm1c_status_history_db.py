from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from Api import m8_report_access, routes
from Api.assessment.results import organization_metrics, report_scope
from Api.m5_case_runtime import checksum
from Api.org_access import AdminScope


pytestmark = pytest.mark.integration


def _schema(connection, name):
    connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
    connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(name)))


def test_exact_assignment_readback_requires_committed_operation(test_database_url, monkeypatch):
    schema = "adm1c_receipt_pytest_" + uuid4().hex
    with psycopg.connect(test_database_url, row_factory=dict_row) as connection:
        _schema(connection, schema)
        connection.execute("""CREATE TABLE organization_assessment_assignment_operations(
            organization_id BIGINT,actor_user_id BIGINT,operation_id TEXT,request_fingerprint TEXT,
            PRIMARY KEY(organization_id,actor_user_id,operation_id))""")
        connection.execute("""CREATE TABLE organization_assessment_assignments(
            id BIGSERIAL PRIMARY KEY,organization_id BIGINT,recipient_user_id BIGINT,assignment_ref TEXT,
            status TEXT,revoked_at TIMESTAMP,created_by_user_id BIGINT,operation_id TEXT,request_fingerprint TEXT)""")
        connection.execute("""CREATE TABLE organization_invitations(
            id BIGSERIAL PRIMARY KEY,organization_id BIGINT,created_by_user_id BIGINT,purpose TEXT,
            request_id TEXT,assignment_ref TEXT,recipient_email TEXT,expires_at TIMESTAMP,
            delivery_status TEXT,delivery_error TEXT,used_at TIMESTAMP,revoked_at TIMESTAMP,created_at TIMESTAMP DEFAULT NOW())""")
        connection.execute("""INSERT INTO organization_assessment_assignments
            (organization_id,recipient_user_id,assignment_ref,status) VALUES(3,8,'assessment-a','active')""")
        connection.commit()

    @contextmanager
    def get_connection():
        with psycopg.connect(test_database_url, row_factory=dict_row) as connection:
            connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            yield connection

    monkeypatch.setattr(routes, "get_connection", get_connection)
    monkeypatch.setattr(routes, "_require_organization_admin", lambda *_args: None)
    monkeypatch.setattr(routes.web_session_service, "get_user_by_token", lambda _token: SimpleNamespace(id=18))
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as http:
        stale = http.get("/users/admin/organizations/3/assessment-assignments/operations/missing-op",
                         params={"assignment_ref": "assessment-a", "user_ids": "8"})
        assert stale.status_code == 404

        import hashlib, json
        fingerprint = hashlib.sha256(json.dumps({"assignment_ref": "assessment-a", "user_ids": [8],
            "role_profile_version_id": None}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with get_connection() as connection:
            connection.execute("INSERT INTO organization_assessment_assignment_operations VALUES(3,18,%s,%s)",
                               ("committed-op", fingerprint))
            connection.commit()
        exact = http.get("/users/admin/organizations/3/assessment-assignments/operations/committed-op",
                         params={"assignment_ref": "assessment-a", "user_ids": "8"})
        assert exact.status_code == 200
        assert exact.json()['items'][0]['status'] == 'uncertain'
        assert exact.json()['items'][0]['assignment_id'] is None
        assert exact.json()['items'][0]['reason_code'] == 'ASSIGNMENT_OPERATION_RESULT_UNKNOWN'
        # A legacy assignment created by the exact command is evidence even after
        # revocation. A later active generation is never this command's result.
        with get_connection() as connection:
            connection.execute('INSERT INTO organization_assessment_assignment_operations VALUES(3,18,%s,%s)',
                               ('proved-old-op', fingerprint))
            old_id = connection.execute("""INSERT INTO organization_assessment_assignments
                (organization_id,recipient_user_id,assignment_ref,status,revoked_at,
                 created_by_user_id,operation_id,request_fingerprint)
                VALUES(3,8,'assessment-a','revoked',NOW(),18,'proved-old-op',%s) RETURNING id""",
                (fingerprint,)).fetchone()['id']
            connection.commit()
        historical = http.get('/users/admin/organizations/3/assessment-assignments/operations/proved-old-op',
                              params={'assignment_ref':'assessment-a','user_ids':'8'})
        assert historical.status_code == 200
        assert historical.json()['items'][0]['status'] == 'assigned'
        assert historical.json()['items'][0]['assignment_id'] == old_id
        # Expand is additive: old fingerprints/rows remain unchanged. The old
        # application's operation INSERT still works while ignoring result rows.
        from Api import assessment_assignment_sources as sources
        from Api import assessment_assignment_operations as operations
        with get_connection() as connection:
            before_expand = connection.execute('SELECT * FROM organization_assessment_assignment_operations ORDER BY operation_id').fetchall()
            for table in ('users', 'organizations', 'assessment_configurations',
                          'assessment_role_profile_versions', 'questionnaire_response_revisions'):
                connection.execute('CREATE TABLE ' + table + '(id bigint PRIMARY KEY)')
            connection.execute('INSERT INTO users VALUES(18)')
            connection.execute('INSERT INTO organizations VALUES(3)')
            sources.ensure_schema(connection)
            sources.ensure_schema(connection)
            assert connection.execute('SELECT * FROM organization_assessment_assignment_operations ORDER BY operation_id').fetchall() == before_expand
            assert connection.execute('SELECT COUNT(*) AS n FROM organization_assessment_assignment_operation_results').fetchone()['n'] == 0
            sources.record_operation(connection, organization_id=3, actor_user_id=18,
                operation_id='old-application-after-expand', fingerprint=fingerprint)
            connection.commit()
        for operation, expected in (('committed-op', exact.json()), ('proved-old-op', historical.json())):
            after_expand = http.get('/users/admin/organizations/3/assessment-assignments/operations/'+operation,
                                   params={'assignment_ref':'assessment-a','user_ids':'8'})
            assert after_expand.json() == expected
        with get_connection() as connection:
            command = operations.command_request(assignment_ref='assessment-a', user_ids=[8])
            assert operations.claim(connection, organization_id=3, actor_user_id=18,
                operation_id='modern-result-op', request=command)
            result = {'items':[{'user_id':8,'status':'already_assigned','assignment_id':1,'error':None}]}
            operations.save(connection, organization_id=3, actor_user_id=18,
                operation_id='modern-result-op', request=command, result=result)
            # Legacy code's compatible INSERT does not mutate the saved result.
            sources.record_operation(connection, organization_id=3, actor_user_id=18,
                operation_id='modern-result-op', fingerprint=operations.fingerprint(command, legacy=True))
            assert operations.read(connection, organization_id=3, actor_user_id=18,
                operation_id='modern-result-op', request=command) == result
            connection.commit()
        with get_connection() as connection:
            before_ledger_id = connection.execute('''INSERT INTO organization_assessment_assignments
                (organization_id,recipient_user_id,assignment_ref,status,revoked_at,
                 created_by_user_id,operation_id,request_fingerprint)
                VALUES(3,8,'assessment-a','revoked',NOW(),18,'before-ledger-op',%s) RETURNING id''',
                (fingerprint,)).fetchone()['id']
            connection.commit()
        # No readiness/program tables are needed to replay a proven historical
        # action. The current generation and current source admission are irrelevant.
        replay = http.post('/users/admin/organizations/3/assessment-assignments', json={
            'user_ids':[8], 'assignment_ref':'assessment-a', 'operation_id':'before-ledger-op'})
        assert replay.status_code == 200, replay.text
        assert replay.json()['items'][0]['assignment_id'] == before_ledger_id
        assert replay.json()['items'][0]['status'] == 'assigned'
        with get_connection() as connection:
            connection.execute("""INSERT INTO organization_invitations
                (organization_id,created_by_user_id,purpose,request_id,assignment_ref,recipient_email,
                 expires_at,delivery_status) VALUES(3,18,'personal_registration','invite-op',
                 'assessment-a','person@example.test',NOW()+INTERVAL '1 day','queued')""")
            connection.commit()
        invitation = http.get(
            "/users/admin/organizations/3/personal-invitations/operations/invite-op",
            params={"assignment_ref": "assessment-a"},
        )
        assert invitation.status_code == 200
        assert invitation.json()["items"][0]["email"] == "person@example.test"
        assert invitation.json()["items"][0]["status"] == "queued"

    with psycopg.connect(test_database_url) as connection:
        connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        connection.commit()


def test_admin_dashboard_counts_assessment_and_publishable_reports(test_database_url):
    schema = "adm1c_metrics_pytest_" + uuid4().hex
    with psycopg.connect(test_database_url, row_factory=dict_row) as connection:
        _schema(connection, schema)
        connection.execute("""
            CREATE TABLE organizations(id BIGINT PRIMARY KEY,is_active BOOLEAN);
            CREATE TABLE organization_memberships(organization_id BIGINT,user_id BIGINT,role TEXT);
            CREATE TABLE organization_assessment_assignments(id BIGINT PRIMARY KEY,organization_id BIGINT,
                recipient_user_id BIGINT,assignment_ref TEXT,status TEXT,revoked_at TIMESTAMPTZ);
            CREATE TABLE organization_assessment_source_bindings(assignment_id BIGINT,assessment_configuration_id BIGINT);
            CREATE TABLE assessment_program_definitions(id BIGINT PRIMARY KEY,assignment_ref TEXT,code TEXT,version TEXT,
                status TEXT,catalog_version_id BIGINT,definition_checksum TEXT,assessment_configuration_id BIGINT);
            CREATE TABLE assessment_personalized_profiles(id BIGINT PRIMARY KEY,user_id BIGINT,organization_id BIGINT,
                checksum TEXT,frozen_at TIMESTAMPTZ);
            CREATE TABLE assessments(assessment_id UUID PRIMARY KEY,assignment_id BIGINT,
                owner_user_id BIGINT,program_definition_id BIGINT,program_checksum TEXT,catalog_version_id BIGINT,
                profile_id BIGINT,status TEXT,plan_json JSONB,started_at TIMESTAMPTZ,closed_at TIMESTAMPTZ,close_reason TEXT,
                plan_checksum TEXT,collection_checksum TEXT,collection_json JSONB);
            CREATE TABLE m8_results(id UUID PRIMARY KEY,assessment_id UUID,cycle_db_id BIGINT);
            CREATE TABLE m8_result_revisions(id UUID PRIMARY KEY,results_id UUID,revision_no INTEGER,payload_json JSONB,
                calculation_id UUID,c46_revision_id UUID,composition_checksum TEXT);
            CREATE TABLE m8_reports(id UUID PRIMARY KEY,result_revision_id UUID,audience TEXT,
                status TEXT,c67_json JSONB,created_at TIMESTAMPTZ,revision_no INTEGER,template_version TEXT);
            INSERT INTO organizations VALUES(10,TRUE),(20,TRUE),(30,FALSE);
            INSERT INTO organization_memberships VALUES(10,81,'admin'),(20,81,'admin'),(30,81,'admin');
            INSERT INTO assessment_program_definitions VALUES(11,'specialist','specialist_pilot','2.2',
                'published',13,'program-hash',15);
            INSERT INTO assessment_personalized_profiles VALUES
                (4,8,10,'profile-hash',NOW()),(5,8,20,'profile-hash',NOW()),(6,8,30,'profile-hash',NOW());
        """)
        report_ids = {}
        for index, (kind, organization, status, report_status, processing, outcome) in enumerate((
            ('full', 10, 'collection_closed', 'ready', 'completed', 'full_score'),
            ('partial', 10, 'collection_closed', 'limited', 'completed', 'partial_score'),
            ('failed', 10, 'collection_closed', 'ready', 'failed', 'full_score'),
            ('unfinished_c67', 10, 'collection_closed', 'ready', 'processing', 'full_score'),
            ('pending', 10, 'collection_closed', None, 'pending', 'full_score'),
            ('no_c56', 10, 'collection_closed', None, None, None),
            ('in_progress', 10, 'active', None, None, None),
            ('not_started', 10, 'waiting', None, None, None),
            ('archived', 10, 'collection_closed', 'ready', 'completed', 'full_score'),
            ('revoked', 10, 'collection_closed', 'ready', 'completed', 'full_score'),
            ('wrong_frozen_profile', 10, 'collection_closed', 'ready', 'completed', 'full_score'),
            ('wrong_c67', 10, 'collection_closed', 'ready', 'completed', 'full_score'),
            ('research', 10, 'collection_closed', 'ready', 'completed', 'full_score'),
            ('insufficient', 20, 'collection_closed', 'no_result', 'completed', 'no_result'),
            ('inactive', 30, 'collection_closed', 'ready', 'completed', 'full_score'),
        ), start=1):
            identity, result, revision, report = uuid4(), uuid4(), uuid4(), uuid4()
            profile_id = {10: 4, 20: 5, 30: 6}[organization] if kind != 'wrong_frozen_profile' else 5
            plan = {
                'program': {'id': 11, 'code': 'specialist_pilot', 'version': '2.2', 'checksum': 'program-hash'},
                'catalog': {'db_id': 13}, 'profile': {'id': profile_id, 'checksum': 'profile-hash', 'content': {'fixture': True}},
                'role': {'id': 14},
                'route': [{'case': {'id': 'CASE.SPEC.01', 'version': '1'}}],
            }
            if kind == "research":
                plan["test_research"] = True
            profile_ref = {key: plan['profile'][key] for key in ('id', 'checksum')}
            plan_hash = checksum(plan)
            collection = {'plan': plan, 'plan_checksum': plan_hash}
            composition_hash = checksum(collection)
            connection.execute("""INSERT INTO organization_assessment_assignments
                VALUES(%s,%s,8,'specialist',%s, CASE WHEN %s='revoked' THEN NOW() END)""",
                (index, organization, kind if kind in {'archived', 'revoked'} else 'active', kind))
            connection.execute("""INSERT INTO assessments
                VALUES(%s,%s,8,11,'program-hash',13,%s,%s,%s,CASE WHEN %s<>'waiting' THEN NOW()-INTERVAL '1 day' END,
                       CASE WHEN %s='collection_closed' THEN NOW() END,NULL,%s,%s,%s)""",
                (identity, index, profile_id, status, Jsonb(plan), status, status, plan_hash, composition_hash, Jsonb(collection)))
            if outcome:
                result_ref = {'id': str(revision), 'assessment_id': str(identity)}
                c56 = {'assessed_skill_profile': [{'outcome': outcome}], 'assessment_id': str(identity),
                       'subject_user_id': 8, 'organization_id': organization, 'plan_checksum': plan_hash,
                       'results_version': 'assessment-results/1.0.0', 'composition_checksum': composition_hash,
                       'profile_ref': profile_ref, 'role_ref': plan['role'], 'result_ref': result_ref,
                       'personalized_profile_snapshot': {'ref': profile_ref, 'content': plan['profile']['content']},
                       'plan': plan, 'collection_snapshot': collection, 'processing': {'status': 'completed'}}
                connection.execute("INSERT INTO m8_results VALUES(%s,%s,NULL)", (result, identity))
                connection.execute("INSERT INTO m8_result_revisions VALUES(%s,%s,1,%s,NULL,NULL,%s)",
                                   (revision, result, Jsonb(c56), composition_hash))
            if report_status:
                report_ids[kind] = report
                c67 = {'cycle_id': str(identity), 'report_id': str(report), 'report_revision_no': 1,
                       'results_id': str(result), 'results_revision_id': str(revision), 'results_revision_no': 1,
                       'template_version': '1', 'audience': 'assessee', 'profile_ref': c56['profile_ref'],
                       'role_ref': c56['role_ref'], 'processing': {'status': processing},
                       'provenance': {'result_ref': result_ref, 'composition_checksum': composition_hash}}
                if kind == 'wrong_c67':
                    c67['results_revision_id'] = str(uuid4())
                connection.execute("INSERT INTO m8_reports VALUES(%s,%s,'assessee',%s,%s,NOW(),1,'1')",
                                   (report, revision, report_status, Jsonb(c67)))
                if kind == 'full':
                    # A second valid publication for the same Assessment and a later unpublished C56.
                    second_report = uuid4()
                    second_revision = uuid4()
                    connection.execute("INSERT INTO m8_reports VALUES(%s,%s,'assessee','ready',%s,NOW(),2,'1')",
                                       (second_report, revision, Jsonb({**c67, 'report_id': str(second_report),
                                                                       'report_revision_no': 2})))
                    connection.execute("INSERT INTO m8_result_revisions VALUES(%s,%s,2,%s,NULL,NULL,%s)",
                                       (second_revision, result, Jsonb({**c56, 'result_ref': {
                                           **result_ref, 'id': str(second_revision)}}), composition_hash))

        legacy_result, legacy_revision, legacy_report = uuid4(), uuid4(), uuid4()
        connection.execute("INSERT INTO m8_results VALUES(%s,NULL,888)", (legacy_result,))
        connection.execute("INSERT INTO m8_result_revisions VALUES(%s,%s,1,'{}',NULL,NULL,'legacy')",
                           (legacy_revision, legacy_result))
        connection.execute("INSERT INTO m8_reports VALUES(%s,%s,'assessee','ready','{}',NOW(),1,'1')",
                           (legacy_report, legacy_revision))

        rows = {row['organization_id']: row for row in organization_metrics(connection)}
        assert rows == {
            10: {'organization_id': 10, 'started': 8, 'closed': 7, 'published_reports': 3, 'full_status': 2},
            20: {'organization_id': 20, 'started': 1, 'closed': 1, 'published_reports': 1, 'full_status': 0},
            30: {'organization_id': 30, 'started': 0, 'closed': 0, 'published_reports': 1, 'full_status': 1},
        }
        assert organization_metrics(connection, (30,)) == [rows[30]]
        assert organization_metrics(connection, (99,)) == []
        assert report_scope(connection, legacy_report) is None
        assert {kind for kind, report_id in report_ids.items()
                if report_scope(connection, report_id)['publishable']} == {
            'full', 'partial', 'insufficient', 'archived', 'inactive',
        }
        assert {kind for kind, report_id in report_ids.items()
                if m8_report_access.customer_can_read_report(connection, report_id=report_id, user_id=81)} == {
            'full', 'partial', 'insufficient', 'archived',
        }
        assert not m8_report_access.customer_can_read_report(connection, report_id=report_ids['full'], user_id=99)

        organization = routes._build_admin_dashboard(connection, AdminScope(organization_ids=(10,)), "30d")
        assert {item.label: item.value for item in organization.metrics} == {
            "Опубликованные отчёты": "3", "Прохождение оценки": "Завершено 7 из 8",
        }
        platform = routes._build_admin_dashboard(connection, AdminScope(is_superadmin=True), "30d")
        assert {item.label: item.value for item in platform.metrics} == {
            "Опубликованные отчёты": "5", "Прохождение оценки": "Завершено 8 из 9",
        }
        assert platform.competency_average == []
        connection.rollback()
