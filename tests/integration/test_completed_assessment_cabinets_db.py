"""Приёмка закрытой Assessment через штатные HTTP двух кабинетов."""

import pytest

from tests.assessment_assignment_fixtures import payload, release_db  # noqa: F401
from tests.integration.test_assessment_cabinets_db import _cabinet, _stage
from tests.integration.test_assessment_recovery_db import scenario, s02_open_first  # noqa: F401


pytestmark = pytest.mark.integration


def _create_legacy_session_decoys(connection):
    connection.execute('''
        CREATE TABLE user_sessions (
            id SERIAL PRIMARY KEY, session_code TEXT NOT NULL, user_id BIGINT NOT NULL REFERENCES users(id),
            assessment_code TEXT, status TEXT NOT NULL);
        CREATE TABLE session_cases (
            id SERIAL PRIMARY KEY, session_id BIGINT NOT NULL REFERENCES user_sessions(id),
            user_id BIGINT NOT NULL REFERENCES users(id), case_registry_id BIGINT REFERENCES cases_registry(id), status TEXT);
        CREATE TABLE session_skill_assessments (
            id SERIAL PRIMARY KEY, session_id BIGINT NOT NULL REFERENCES user_sessions(id),
            user_id BIGINT NOT NULL REFERENCES users(id), skill_id BIGINT NOT NULL REFERENCES skills(id),
            assessed_level_code TEXT);
    ''')


def test_closed_assessment_has_one_processing_card_in_both_cabinets(scenario):
    closed = payload(scenario.owner.post(scenario.url + "/runtime/commands", json={
        "request_id": "adm04-finish", "kind": "finish", "expected_position": 0,
    }))
    assert closed["state"] == "collection_closed"
    assert closed["close_reason"] == "participant_finished"
    dashboard = _cabinet(scenario)
    assert dashboard["current_assessments"] == []
    [card] = dashboard["completed_assessments"]
    assert (card["assessment_id"], card["assignment_id"]) == (scenario.identity, scenario.assignment)
    stage = _stage(scenario.admin, scenario)
    assert stage["assessment_id"] == card["assessment_id"]
    assert card["status"] == stage["code"] == "processing"
    assert card["report_id"] is None


@pytest.fixture
def published_report(scenario):
    from tests.assessment_report_fixture import publish_controlled_result
    from tests.integration.test_assessment_assignment_db import _controlled_as
    from tests.integration.test_assessment_runtime_db import drain

    endpoint = scenario.url + "/runtime/commands"
    current = scenario.current
    payload(scenario.owner.post(endpoint, json={
        "request_id": "adm04-submit", "kind": "submit", "expected_position": 0,
        "situation_id": current["situation_id"], "expected_revision": current["revision"],
        "text": "Сопоставлю условия, запишу расхождения и уточню решение.",
        "recipients": ["participant"],
    }))
    drain(scenario.connect, provider=_controlled_as, at=scenario.clock.now)
    payload(scenario.owner.post(endpoint, json={
        "request_id": "adm04-finish", "kind": "finish", "expected_position": 1,
    }))
    return publish_controlled_result(scenario.connect, scenario.identity, at=scenario.clock.now)


def test_profile_and_qa_keep_assessment_facts_and_ignore_session_decoys(scenario, published_report, monkeypatch):
    from contextlib import contextmanager

    from Api import routes
    from tests.integration.test_assessment_assignment_db import assessment_sql_cursor

    legacy_code = 'LEGACY03.SYNTHETIC'
    with scenario.connect() as connection:
        _create_legacy_session_decoys(connection)
        case = connection.execute("""INSERT INTO cases_registry (case_id_code,case_type_passport_id,title)
            SELECT %s,id,'Синтетический кейс QA' FROM case_type_passports ORDER BY id LIMIT 1 RETURNING id""",
            (legacy_code,)).fetchone()['id']
        legacy_only = connection.execute("""INSERT INTO users (email)
            VALUES ('legacy-only@example.test') RETURNING id""").fetchone()['id']
        connection.execute("""INSERT INTO organization_memberships (organization_id,user_id,role,admission_source)
            VALUES (%s,%s,'member','admin_add')""", (scenario.organization, legacy_only))
        sessions = connection.execute("""INSERT INTO user_sessions (session_code,user_id,assessment_code,status)
            VALUES ('mixed-decoy',%s,'competencies_4k','completed'),
                   ('legacy-only-decoy',%s,'competencies_4k','completed') RETURNING id,user_id""",
            (scenario.participant, legacy_only)).fetchall()
        skill = connection.execute("""INSERT INTO skills (skill_code,skill_name,competency_name)
            VALUES ('LEGACY03-QA-SKILL','Синтетический навык QA','Компетенция QA') RETURNING id""").fetchone()['id']
        for session in sessions:
            connection.execute("""INSERT INTO session_cases (session_id,user_id,case_registry_id,status)
                VALUES (%s,%s,%s,'assessed')""", (session['id'], session['user_id'], case))
            connection.execute("""INSERT INTO session_skill_assessments (session_id,user_id,skill_id,assessed_level_code)
                VALUES (%s,%s,%s,'L3')""", (session['id'], session['user_id'], skill))
        connection.execute("""UPDATE organization_memberships SET role='admin',is_participant=TRUE
            WHERE organization_id=%s AND user_id=%s""", (scenario.organization, scenario.participant))

    def reject_legacy(statement, relations):
        assert not relations, (statement, relations)

    @contextmanager
    def guarded_connection():
        with scenario.connect() as connection:
            connection.cursor_factory = assessment_sql_cursor(reject_legacy)
            yield connection

    with monkeypatch.context() as guarded:
        guarded.setattr(routes, 'get_connection', guarded_connection)
        endpoint = f'/users/{scenario.participant}/profile-summary'
        profile = payload(scenario.owner.get(endpoint))
        assert profile['total_assessments'] == profile['completed_assessments'] == 1
        [completed] = profile['completed_assessment_history']
        assert (completed['assessment_id'], completed['report_id'], completed['results_revision_id']) == (
            scenario.identity, published_report[1]['id'], published_report[0]['revision_id'],
        )
        assert profile['current_assessments'] == []
        assert 'average_score_percent' not in profile and 'history' not in profile
        assert scenario.admin.get(endpoint).status_code == 403
        with scenario.signed_in(legacy_only) as legacy_client:
            legacy_profile = payload(legacy_client.get(f'/users/{legacy_only}/profile-summary'))
            assert legacy_profile['total_assessments'] == legacy_profile['completed_assessments'] == 0
            assert legacy_profile['current_assessments'] == legacy_profile['completed_assessment_history'] == []

        qa = payload(scenario.platform.get('/users/admin/methodology'))
        assert any(item['case_id_code'] == legacy_code for item in qa['cases'])
        assert 'case_quality_hotspots' not in qa
        case_url = '/users/admin/methodology/cases/' + legacy_code
        assert payload(scenario.platform.get(case_url))['title'] == 'Синтетический кейс QA'
        assert scenario.admin.get('/users/admin/methodology').status_code == 403
        assert scenario.owner.get(case_url).status_code == 403

    with scenario.connect() as connection:
        assert connection.execute("SELECT id,user_id FROM user_sessions ORDER BY id").fetchall() == sessions
        assert connection.execute("SELECT count(*) AS total FROM session_skill_assessments").fetchone()['total'] == 2


def test_organization_summary_distinguishes_report_status_completeness_and_access(scenario, published_report, monkeypatch):
    from uuid import uuid4

    from psycopg.types.json import Jsonb
    from Api.assessment import results
    from Api.m5_case_runtime import checksum

    def platform_counts():
        summary = payload(scenario.platform.get("/users/admin/dashboard"))
        organizations = payload(scenario.platform.get("/users/admin/organizations"))["items"]
        organization = next(item for item in organizations if item["id"] == scenario.organization)
        return organization["reports_count"], {item["label"]: item["value"] for item in summary["metrics"]}

    report_id = published_report[1]["id"]
    assert published_report[1]["status"] == "ready"
    [card] = _cabinet(scenario)["completed_assessments"]
    assert card["report_id"] == report_id
    assert card["result_summary"]["limited"]
    completed = {"Опубликованные отчёты": "1", "Прохождение оценки": "Завершено 1 из 1"}
    assert platform_counts() == (1, completed)

    # A supported stored "limited" edition shares the same partial C56.
    # The fixture adds a new edition and preserves the immutable ready edition.
    limited_id = uuid4()
    with scenario.connect() as connection:
        content = connection.execute("SELECT c67_json FROM m8_reports WHERE id=%s", (report_id,)).fetchone()["c67_json"]
        content.update(report_id=str(limited_id), report_revision_no=2)
        connection.execute("""INSERT INTO m8_reports
            (id,result_revision_id,revision_no,audience,template_version,c67_json,c67_checksum,status,
             request_key,request_hash,created_by)
            SELECT %s,result_revision_id,2,audience,template_version,%s,%s,'limited','ac-r3-limited',%s,created_by
            FROM m8_reports WHERE id=%s""", (limited_id, Jsonb(content), checksum(content), checksum(content), report_id))
    assert platform_counts() == (1, completed)
    latest, _, pdf = _report_paths(scenario, limited_id)
    assert payload(scenario.admin.get(latest))["id"] == str(limited_id)
    assert scenario.platform.get(pdf).status_code == 403

    def temporarily_unavailable(*_args):
        raise OSError("Синтетический временный сбой чтения C67")

    with monkeypatch.context() as unavailable:
        unavailable.setattr(results, "read_report", temporarily_unavailable)
        failed_read = scenario.admin.get(pdf)
        assert failed_read.status_code == 409 and "временно недоступен" in failed_read.json()["detail"]
        assert platform_counts() == (1, completed)
    retry = scenario.admin.get(pdf)
    assert retry.status_code == 200 and retry.content.startswith(b"%PDF")

    with scenario.connect() as connection:
        connection.execute("UPDATE organization_assessment_assignments SET status='archived' WHERE id=%s",
                           (scenario.assignment,))
    assert platform_counts() == (1, {
        "Опубликованные отчёты": "1", "Прохождение оценки": "Оценки ещё не начинались",
    })

    with scenario.connect() as connection:
        connection.execute("UPDATE organizations SET is_active=FALSE WHERE id=%s", (scenario.organization,))
    assert platform_counts() == (1, {
        "Опубликованные отчёты": "1", "Прохождение оценки": "Оценки ещё не начинались",
    })
    assert scenario.admin.get(pdf).status_code == 401


_CUSTOMER_REGISTRY = "/users/admin/m8-access/reports"
_OWNER_HISTORY = "/users/assessment/m8/history?assessment_only=true"


def _report_paths(scenario, report_id, *, owner=False):
    if owner:
        cycle = f"/users/assessment/m8/cycles/{scenario.identity}"
        report = f"/users/assessment/m8/reports/{report_id}"
    else:
        cycle = f"/users/admin/m8-access/assessments/{scenario.identity}"
        report = f"{_CUSTOMER_REGISTRY}/{report_id}"
    return f"{cycle}/reports/latest", report, f"{report}/pdf"


def _report_reads(scenario, report_id):
    with scenario.connect() as connection:
        return connection.execute("""SELECT user_id,channel FROM m8_report_access_events
            WHERE report_id=%s ORDER BY id""", (report_id,)).fetchall()


def test_archived_report_remains_available_after_participant_changes_organization(scenario, published_report):
    saved, report = published_report
    report_id = report["id"]
    with scenario.connect() as connection:
        new_organization = connection.execute("""INSERT INTO organizations (code,name)
            VALUES('adm04-new-affiliation','Синтетическая организация B') RETURNING id""").fetchone()["id"]
        connection.execute("""UPDATE organization_memberships SET organization_id=%s
            WHERE organization_id=%s AND user_id=%s""",
            (new_organization, scenario.organization, scenario.participant))
        admin_id = connection.execute("""SELECT user_id FROM organization_memberships
            WHERE organization_id=%s AND role='admin'""", (scenario.organization,)).fetchone()["user_id"]

    registry = payload(scenario.admin.get(_CUSTOMER_REGISTRY, params={"organization_id": scenario.organization}))
    for client, owner in ((scenario.admin, False), (scenario.owner, True)):
        latest, direct, pdf = _report_paths(scenario, report_id, owner=owner)
        assert payload(client.get(latest))["id"] == report_id
        read = payload(client.get(direct))
        assert (read["id"], read["assessment_id"], read["results_revision_id"]) == (
            report_id, scenario.identity, saved["revision_id"],
        )
        response = client.get(pdf)
        assert response.status_code == 200 and response.content.startswith(b"%PDF")
    assert _report_reads(scenario, report_id) == [
        {"user_id": admin_id, "channel": "api"}, {"user_id": admin_id, "channel": "pdf"},
    ]
    [item] = registry["items"]
    [owned] = payload(scenario.owner.get(_OWNER_HISTORY))["cycles"]
    status = payload(scenario.owner.get(f"/users/assessment/m8/assessments/{scenario.identity}/status"))
    for entry in (item, owned, status):
        assert (entry["assessment_id"], entry["report_id"], entry["results_revision_id"]) == (
            scenario.identity, report_id, saved["revision_id"],
        )


@pytest.mark.parametrize("restriction", ["other_organization", "role_revoked", "organization_inactive"])
def test_customer_archive_requires_admin_of_active_organization(scenario, published_report, restriction):
    _, report = published_report
    report_id = report["id"]
    client = scenario.admin
    expected = 403
    with scenario.connect() as connection:
        if restriction == "other_organization":
            other_org = connection.execute("""INSERT INTO organizations(code,name)
                VALUES('adm04-other-customer','Синтетическая организация B') RETURNING id""").fetchone()["id"]
            other_admin = connection.execute("""INSERT INTO users(email)
                VALUES('adm04-other-admin@example.test') RETURNING id""").fetchone()["id"]
            connection.execute("""INSERT INTO organization_memberships
                (organization_id,user_id,role,admission_source) VALUES(%s,%s,'admin','admin_add')""",
                (other_org, other_admin))
        elif restriction == "role_revoked":
            connection.execute("""UPDATE organization_memberships SET role='member'
                WHERE organization_id=%s AND role='admin'""", (scenario.organization,))
        else:
            from Api.m8_report_access import customer_can_read_report

            admin_id = connection.execute("""SELECT user_id FROM organization_memberships
                WHERE organization_id=%s AND role='admin'""", (scenario.organization,)).fetchone()["user_id"]
            connection.execute("UPDATE organizations SET is_active=FALSE WHERE id=%s", (scenario.organization,))
            # Check the Report grant independently of the session invalidation.
            assert not customer_can_read_report(connection, report_id=report_id, user_id=admin_id)
            expected = 401
    if restriction == "other_organization":
        client = scenario.signed_in(other_admin)
        assert payload(client.get(_CUSTOMER_REGISTRY, params={"organization_id": other_org}))["items"] == []
    assert client.get(_CUSTOMER_REGISTRY, params={"organization_id": scenario.organization}).status_code == expected
    for path in _report_paths(scenario, report_id):
        assert client.get(path).status_code == expected, path
    assert _report_reads(scenario, report_id) == []


def test_conflicting_pinned_assignment_hides_report_from_both_cabinets(scenario, published_report):
    _, report = published_report
    report_id = report["id"]
    with scenario.connect() as connection:
        # Preserve the frozen Assessment, then contradict its pinned program on the assignment side.
        connection.execute("""UPDATE organization_assessment_assignments SET assignment_ref='adm04-contradiction'
            WHERE id=%s""", (scenario.assignment,))
    registry = payload(scenario.admin.get(_CUSTOMER_REGISTRY, params={"organization_id": scenario.organization}))
    history = payload(scenario.owner.get(_OWNER_HISTORY))
    read_prefix = f"/users/assessment/m8/assessments/{scenario.identity}"
    customer = [scenario.admin.get(path).status_code for path in _report_paths(scenario, report_id)]
    owner = [scenario.owner.get(path).status_code for path in _report_paths(scenario, report_id, owner=True)]
    assert registry["items"] == history["cycles"] == []
    assert scenario.owner.get(read_prefix + "/status").status_code == 403
    assert scenario.owner.get(read_prefix + "/results").status_code == 403
    assert customer == [403, 403, 403]
    assert owner == [403, 403, 403]
    assert _report_reads(scenario, report_id) == []


@pytest.mark.parametrize("scenario", ["specialist", "student"], indirect=True)
def test_selected_publication_survives_unpublished_revision_and_rechecks_access(scenario, published_report):
    from copy import deepcopy
    from uuid import uuid4

    from psycopg.types.json import Jsonb
    from Api.m5_case_runtime import checksum

    saved, report = published_report
    report_id = report["id"]
    revision_id = uuid4()
    with scenario.connect() as connection:
        new_results = deepcopy(saved["results"])
        new_results["result_ref"]["id"] = str(revision_id)
        connection.execute("""INSERT INTO m8_result_revisions
            (id,results_id,revision_no,composition_checksum,payload_json,payload_checksum,reason,created_by)
            VALUES(%s,%s,2,%s,%s,%s,'synthetic unpublished revision',%s)""",
            (revision_id, saved["id"], new_results["composition_checksum"], Jsonb(new_results),
             checksum(new_results), scenario.participant))
        content = deepcopy(connection.execute("SELECT c67_json FROM m8_reports WHERE id=%s", (report_id,)).fetchone()["c67_json"])
        content["results_revision_id"] = str(revision_id)
        content["provenance"]["result_ref"] = new_results["result_ref"]
        content["processing"] = {"status": "failed"}
        unavailable_id = uuid4()
        connection.execute("""INSERT INTO m8_reports
            (id,result_revision_id,revision_no,audience,template_version,c67_json,c67_checksum,status,
             request_key,request_hash,created_by)
            SELECT %s,%s,1,audience,template_version,%s,%s,'limited','adm04-failed',%s,created_by
            FROM m8_reports WHERE id=%s""",
            (unavailable_id, revision_id, Jsonb(content), checksum(content), checksum(content), report_id))

    owned_status = "/users/assessment/m8/cycles/" + scenario.identity + "/status"
    owned_history = "/users/assessment/m8/history?assessment_only=true"
    owner_report = "/users/assessment/m8/reports/"
    customer_report = "/users/admin/m8-access/reports/"
    latest = f"/users/admin/m8-access/assessments/{scenario.identity}/reports/latest"
    registry = "/users/admin/m8-access/reports"
    filters = {"organization_id": scenario.organization, "page_size": 1}

    [card] = _cabinet(scenario)["completed_assessments"]
    [list_item] = payload(scenario.admin.get(registry, params=filters))["items"]
    [history] = payload(scenario.owner.get(owned_history))["cycles"]
    status = payload(scenario.owner.get(owned_status))
    for projection in (card, list_item, history, status):
        assert projection["assessment_id"] == scenario.identity
        assert projection["report_id"] == report_id
        assert projection["results_revision_id"] == saved["revision_id"]
        assert projection["result_summary"] == card["result_summary"]
    assert status["latest_results_revision_id"] == str(revision_id)
    assert payload(scenario.admin.get(latest))["id"] == report_id
    assert scenario.owner.get(owner_report + str(unavailable_id)).status_code == 403
    assert scenario.admin.get(customer_report + str(unavailable_id) + "/pdf").status_code == 403
    platform_report = "/users/admin/m8-reports/"
    assert payload(scenario.platform.get(platform_report + report_id))["results_revision_id"] == saved["revision_id"]
    assert scenario.platform.get(platform_report + report_id + "/pdf").content.startswith(b"%PDF")
    assert scenario.platform.get(platform_report + str(unavailable_id)).status_code == 404
    assert scenario.platform.get(platform_report + str(unavailable_id) + "/pdf").status_code == 404
    assert scenario.admin.get(owner_report + report_id).status_code == 403
    assert scenario.owner.get(customer_report + report_id).status_code == 403
    assert scenario.platform.get(latest).status_code == 403
    assert scenario.platform.get(registry, params=filters).status_code == 403

    # A saved technical publication uses the same immutable Results revision.
    # It demonstrates that a newer eligible edition supersedes the older one.
    with scenario.connect() as connection:
        content["processing"] = deepcopy(report["c67"]["processing"])
        eligible_id = uuid4()
        content.update(report_id=str(eligible_id), report_revision_no=2, results_revision_no=2)
        connection.execute("""INSERT INTO m8_reports
            (id,result_revision_id,revision_no,audience,template_version,c67_json,c67_checksum,status,
             request_key,request_hash,created_by)
            SELECT %s,%s,2,audience,template_version,%s,%s,status,'adm04-approved',%s,created_by
            FROM m8_reports WHERE id=%s""",
            (eligible_id, revision_id, Jsonb(content), checksum(content), checksum(content), report_id))
        sizes = connection.execute("""SELECT
            (SELECT count(*) FROM assessment_work) AS work,
            (SELECT count(*) FROM m8_result_revisions) AS revisions,
            (SELECT count(*) FROM m8_reports) AS reports""").fetchone()

    page = payload(scenario.admin.get(registry, params=filters))
    assert page["total"] == 1
    assert page["items"][0]["report_id"] == str(eligible_id)
    assert page["items"][0]["results_revision_id"] == str(revision_id)
    assert page["items"][0]["collection_closed_at"] == list_item["collection_closed_at"]
    assert payload(scenario.admin.get(latest))["id"] == str(eligible_id)
    assert payload(scenario.owner.get(owned_status))["report_id"] == str(eligible_id)
    for client, route, audience in ((scenario.owner, owner_report, "assessee"), (scenario.admin, customer_report, "customer")):
        old = payload(client.get(route + report_id))
        assert old["id"] == report_id and old["results_revision_id"] == saved["revision_id"]
        assert old["audience"] == audience and old["assessment_id"] == scenario.identity
        response = client.get(route + report_id + "/pdf")
        assert response.status_code == 200 and response.content.startswith(b"%PDF")
    with scenario.connect() as connection:
        assert sizes == connection.execute("""SELECT
            (SELECT count(*) FROM assessment_work) AS work,
            (SELECT count(*) FROM m8_result_revisions) AS revisions,
            (SELECT count(*) FROM m8_reports) AS reports""").fetchone()
        assert connection.execute("SELECT to_regclass('m5_cycles') AS cycles, "
                                  "to_regclass('m5_cycle_sessions') AS sessions").fetchone() == {
                                      'cycles': None, 'sessions': None,
                                  }
        assert connection.execute("""SELECT count(*) AS reads FROM m8_report_access_events
            WHERE report_id=%s""", (report_id,)).fetchone()["reads"] == 2
        connection.execute("UPDATE organization_memberships SET role='member' WHERE organization_id=%s AND role='admin'",
                           (scenario.organization,))
    for path in (latest, customer_report + report_id, customer_report + report_id + "/pdf"):
        assert scenario.admin.get(path).status_code == 403
    assert scenario.admin.get(registry, params=filters).status_code == 403
    assert scenario.owner.get(owner_report + report_id).status_code == 200

    with scenario.connect() as connection:
        next_org = connection.execute("""INSERT INTO organizations (code,name)
            VALUES('adm04-next-org','Синтетическая новая организация') RETURNING id""").fetchone()["id"]
        connection.execute("""UPDATE organization_memberships SET organization_id=%s
            WHERE organization_id=%s AND user_id=%s""", (next_org, scenario.organization, scenario.participant))
        connection.execute("UPDATE organizations SET is_active=FALSE WHERE id=%s", (scenario.organization,))
    [archive] = _cabinet(scenario)["completed_assessments"]
    assert archive["assessment_id"] == scenario.identity and archive["report_id"] == str(eligible_id)
    assert scenario.owner.get(owner_report + report_id).status_code == 200
    assert scenario.admin.get(customer_report + report_id).status_code in {401, 403}


@pytest.mark.parametrize("foreign_field", ["results_revision_id", "assessment_id"])
def test_current_report_with_cross_binding_is_never_selected(scenario, published_report, foreign_field):
    from copy import deepcopy
    from uuid import uuid4

    from psycopg.types.json import Jsonb
    from Api.m5_case_runtime import checksum

    saved, original = published_report
    inconsistent_id = uuid4()
    content = deepcopy(original['c67'])
    content.update(report_id=str(inconsistent_id), report_revision_no=2)
    content[foreign_field] = str(uuid4())
    with scenario.connect() as connection:
        connection.execute("""INSERT INTO m8_reports
            (id,result_revision_id,revision_no,audience,template_version,c67_json,c67_checksum,status,
             request_key,request_hash,created_by)
            SELECT %s,result_revision_id,2,audience,template_version,%s,%s,status,'l03-cross-revision',%s,created_by
            FROM m8_reports WHERE id=%s""",
            (inconsistent_id, Jsonb(content), checksum(content), checksum(content), original['id']))
    for own, client in ((True, scenario.owner), (False, scenario.admin)):
        latest, report, pdf = _report_paths(scenario, inconsistent_id, owner=own)
        assert payload(client.get(latest))['id'] == original['id']
        assert client.get(report).status_code == client.get(pdf).status_code == 403
    assert payload(scenario.owner.get(f'/users/assessment/m8/assessments/{scenario.identity}/results'))['revision_id'] == saved['revision_id']
    assert _report_reads(scenario, inconsistent_id) == []


@pytest.mark.parametrize('contradiction', [
    'profile', 'profile_ref_type', 'profile_content', 'role', 'plan',
    'collection_snapshot', 'collection_checksum', 'processing',
])
def test_frozen_assessment_rejects_self_consistent_conflicting_revision(scenario, published_report, contradiction):
    from copy import deepcopy
    from uuid import uuid4

    from psycopg.types.json import Jsonb
    from Api.assessment import results
    from Api.m5_case_runtime import checksum

    saved, approved = published_report
    bad_report_id, bad_revision_id = uuid4(), uuid4()
    wrong = deepcopy(saved['results'])
    bad_c67 = deepcopy(approved['c67'])
    report_revision = 1
    if contradiction == 'profile':
        wrong['profile_ref']['checksum'] = 'another-profile'
        wrong['personalized_profile_snapshot']['ref'] = deepcopy(wrong['profile_ref'])
    elif contradiction == 'profile_ref_type':
        wrong['profile_ref']['id'] = str(wrong['profile_ref']['id'])
        wrong['personalized_profile_snapshot']['ref'] = deepcopy(wrong['profile_ref'])
    elif contradiction == 'profile_content':
        wrong['personalized_profile_snapshot']['content'] = {'synthetic': 'another profile snapshot'}
    elif contradiction == 'role':
        wrong['role_ref']['code'] = 'another-role'
    elif contradiction == 'plan':
        wrong['plan']['route'][0]['case']['version'] = 'another-version'
    elif contradiction == 'collection_snapshot':
        wrong['collection_snapshot']['reason'] = 'another-closure'
    elif contradiction == 'collection_checksum':
        wrong['composition_checksum'] = checksum({'synthetic': 'another closed collection'})
    else:
        report_revision = 2
        bad_revision_id = saved['revision_id']
        bad_c67['processing']['status'] = 'processing'

    def published_checksums(connection):
        return connection.execute("""SELECT rr.payload_checksum, p.c67_checksum FROM m8_reports p
            JOIN m8_result_revisions rr ON rr.id=p.result_revision_id WHERE p.id=%s""", (approved['id'],)).fetchone()

    with scenario.connect() as connection:
        original_checksums = published_checksums(connection)
        if contradiction != 'processing':
            wrong['result_ref']['id'] = str(bad_revision_id)
            connection.execute("""INSERT INTO m8_result_revisions
                (id,results_id,revision_no,composition_checksum,payload_json,payload_checksum,reason,created_by)
                VALUES(%s,%s,2,%s,%s,%s,'synthetic frozen mismatch',%s)""",
                (bad_revision_id, saved['id'], wrong['composition_checksum'], Jsonb(wrong), checksum(wrong), scenario.participant))
        bad_c67.update(report_id=str(bad_report_id), report_revision_no=report_revision,
                       results_revision_id=str(bad_revision_id), results_revision_no=1 if contradiction == 'processing' else 2,
                       profile_ref=wrong['profile_ref'], role_ref=wrong['role_ref'])
        bad_c67['provenance'].update(composition_checksum=wrong['composition_checksum'], result_ref=wrong['result_ref'])
        connection.execute("""INSERT INTO m8_reports
            (id,result_revision_id,revision_no,audience,template_version,c67_json,c67_checksum,status,
             request_key,request_hash,created_by)
            VALUES(%s,%s,%s,'assessee',%s,%s,%s,'limited','r1-frozen-mismatch',%s,%s)""",
            (bad_report_id, bad_revision_id, report_revision, bad_c67['template_version'], Jsonb(bad_c67),
             checksum(bad_c67), checksum(bad_c67), scenario.participant))

    for own, client in ((True, scenario.owner), (False, scenario.admin)):
        latest, report, pdf = _report_paths(scenario, bad_report_id, owner=own)
        assert payload(client.get(latest))['id'] == approved['id']
        assert client.get(report).status_code == client.get(pdf).status_code == 403
    root = f'/users/assessment/m8/assessments/{scenario.identity}'
    assert payload(scenario.owner.get(root + '/results'))['revision_id'] == saved['revision_id']
    status = payload(scenario.owner.get(root + '/status'))
    [history] = payload(scenario.owner.get(_OWNER_HISTORY))['assessments']
    [registry] = payload(scenario.admin.get(_CUSTOMER_REGISTRY, params={'organization_id': scenario.organization}))['items']
    for projection in (status, history, registry):
        assert projection['report_id'] == approved['id']
        assert projection['results_revision_id'] == saved['revision_id']
    bad_comparison = f'/users/assessment/m8/reports/{bad_report_id}/comparison'
    assert scenario.owner.get(bad_comparison, params={'previous_report_id': approved['id']}).status_code == 403
    with scenario.connect() as connection:
        [metrics] = results.organization_metrics(connection, [scenario.organization])
        assert (metrics['published_reports'], metrics['full_status']) == (1, 1)
        assert published_checksums(connection) == original_checksums
        assert results.latest(connection, scenario.identity)['revision_id'] == saved['revision_id']
        if contradiction != 'processing':
            with pytest.raises(ValueError, match='ASSESSMENT_RESULTS_NOT_FOUND'):
                results.read(connection, bad_revision_id)
    assert _report_reads(scenario, bad_report_id) == []


def test_revoked_before_start_does_not_become_a_completion(release_db, monkeypatch):
    from Api.assessment import runtime, storage
    from tests.integration.test_assessment_recovery_db import recovery_scenario

    with recovery_scenario(release_db, monkeypatch, open_first=False) as assigned:
        cancelled = assigned.admin.post(
            f"/users/admin/organizations/{assigned.organization}/assessment-assignments/{assigned.assignment}/cancel",
            json={"operation_id": "adm04-before-start"},
        )
        payload(cancelled)
        with assigned.connect() as connection:
            row = storage.assessment(connection, assigned.identity)
            runtime.close_collection(connection, row, assigned.clock.now, "assignment_revoked")
        assert _cabinet(assigned)["completed_assessments"] == []
        assert payload(assigned.admin.get("/users/admin/m8-access/reports",
                      params={"organization_id": assigned.organization}))["total"] == 0


@pytest.fixture
def two_completed_assessments(scenario):
    from datetime import timedelta

    from tests.assessment_assignment_fixtures import confirm_profile
    from tests.assessment_report_fixture import publish_controlled_result
    from tests.integration.test_assessment_assignment_db import _controlled_as
    from tests.integration.test_assessment_recovery_db import _assign_student, _publish
    from tests.integration.test_assessment_runtime_db import drain

    def close_with_answer(identity, current, slug):
        runtime = f"/users/assessment/{identity}/runtime"
        payload(scenario.owner.post(runtime + "/commands", json={
            "request_id": slug + "-submit", "kind": "submit", "expected_position": 0,
            "situation_id": current["situation_id"], "expected_revision": current["revision"],
            "recipients": ["participant"], "text": "Сопоставлю условия и проверю результат.",
        }))
        drain(scenario.connect, provider=_controlled_as, at=scenario.clock.now)
        payload(scenario.owner.post(runtime + "/commands", json={
            "request_id": slug + "-finish", "kind": "finish", "expected_position": 1,
        }))
        return publish_controlled_result(scenario.connect, identity, at=scenario.clock.now)

    saved_a, report_a = close_with_answer(scenario.identity, scenario.current, "first")
    [first] = _cabinet(scenario)["completed_assessments"]
    scenario.clock.now += timedelta(hours=1)
    with scenario.connect() as connection:
        program = _publish(connection, "student", scenario.operator, scenario.participant)
    org = f"/users/admin/organizations/{scenario.organization}"
    payload(scenario.platform.put(org + "/assessment-program", json={
        "program_definition_id": program["program_id"], "operation_id": "adm04-second-program",
    }))
    assignment_b = _assign_student(scenario.admin, org, scenario.participant)
    confirm_profile(scenario.owner, scenario.participant, {"answer_5": "Стажировка в библиотеке, сверял списки."})
    assessment_b = payload(scenario.owner.post(f"/users/assessment/assignments/{assignment_b}/prepare"))["assessment_id"]
    dashboard = _cabinet(scenario)
    [previous] = dashboard["completed_assessments"]
    for field in ("assessment_id", "assignment_id", "program_definition_id", "program_version", "closed_at",
                  "report_id", "results_revision_id", "completed_cases", "result_summary"):
        assert previous[field] == first[field], field
    [current] = dashboard["current_assessments"]
    assert current["assessment_id"] == assessment_b and current["assignment_id"] == assignment_b
    assert current["status"] == "planned" and current["report_id"] is None
    runtime = f"/users/assessment/{assessment_b}/runtime"
    payload(scenario.owner.post(runtime + "/prepare"))
    drain(scenario.connect, provider=_controlled_as, at=scenario.clock.now)
    active = payload(scenario.owner.post(runtime + "/commands", json={
        "request_id": "second-start", "kind": "start", "expected_position": 0,
    }))
    saved_b, report_b = close_with_answer(assessment_b, active["current_situation"], "second")
    dashboard = _cabinet(scenario)
    assert dashboard["current_assessments"] == []
    assert [(entry["assessment_id"], entry["report_id"]) for entry in dashboard["completed_assessments"]] == [
        (assessment_b, report_b["id"]), (scenario.identity, report_a["id"]),
    ]
    return (saved_a, report_a), (saved_b, report_b)


def test_new_assignment_and_two_completions_keep_their_own_identity(scenario, two_completed_assessments):
    dashboard = _cabinet(scenario)
    registry = "/users/admin/m8-access/reports"
    filters = {"organization_id": scenario.organization, "page_size": 1}
    for page, card in enumerate(dashboard["completed_assessments"], start=1):
        listing = payload(scenario.admin.get(registry, params=filters | {"page": page}))
        assert listing["total"] == 2 and listing["items"][0]["report_id"] == card["report_id"]
        exact = payload(scenario.admin.get(registry, params=filters | {
            "program_definition_id": card["program_definition_id"], "query": "Синтетический",
        }))
        assert exact["total"] == 1
        assert exact["items"][0]["assessment_id"] == card["assessment_id"]


def test_mixed_schema_reporting_http_never_queries_legacy_relations(scenario, two_completed_assessments, monkeypatch):
    from contextlib import contextmanager

    from Api import auth_service, database, routes, web_session_service
    from tests.assessment_report_fixture import insert_legacy_crosslinks
    from tests.integration.test_assessment_assignment_db import assessment_sql_cursor

    (first_saved, first_report), (second_saved, second_report) = two_completed_assessments
    first_identity, second_identity = first_saved["assessment_id"], second_saved["assessment_id"]
    with scenario.connect() as connection:
        _create_legacy_session_decoys(connection)
        legacy_report = insert_legacy_crosslinks(connection, scenario, first_saved, first_report)
        legacy_cycle = connection.execute("""SELECT c.cycle_id FROM m5_cycles c
            JOIN m8_results r ON r.cycle_db_id=c.id
            JOIN m8_result_revisions rr ON rr.results_id=r.id
            JOIN m8_reports p ON p.result_revision_id=rr.id
            WHERE p.id=%s""", (legacy_report,)).fetchone()["cycle_id"]
        legacy_session = connection.execute("""INSERT INTO user_sessions (session_code,user_id,assessment_code,status)
            VALUES ('legacy03-r5-mixed',%s,'competencies_4k','completed') RETURNING id""",
            (scenario.participant,)).fetchone()["id"]
        connection.execute("INSERT INTO session_cases (session_id,user_id) VALUES (%s,%s)",
                           (legacy_session, scenario.participant))

    def observe(statement, retired_relations):
        assert not retired_relations, f"Обращение к историческим таблицам {retired_relations}: {statement}"
        observed.append(statement)

    observed = []
    cursor_factory = assessment_sql_cursor(observe)

    @contextmanager
    def guarded_connection():
        with scenario.connect() as connection:
            connection.cursor_factory = cursor_factory
            yield connection

    for module in (auth_service, database, routes, web_session_service):
        monkeypatch.setattr(module, "get_connection", guarded_connection)

    def get(client, url, *, status=200, **kwargs):
        observed.clear()
        response = client.get(url, **kwargs)
        assert response.status_code == status, (url, response.status_code, status)
        assert any("assessments" in sql or "m8_reports" in sql for sql in observed), f"Нет SQL Assessment/M8 для {url}"
        return response

    owner_api = "/users/assessment/m8"
    registry = "/users/admin/m8-access/reports"
    expected_history = [(second_identity, second_report["id"]), (first_identity, first_report["id"])]
    for params in ({}, {"assessment_only": "false"}):
        history = get(scenario.owner, owner_api + "/history", params=params).json()
        assert [(row["assessment_id"], row["report_id"]) for row in history["assessments"]] == expected_history

    for saved, report in two_completed_assessments:
        identity, report_id, revision = saved["assessment_id"], report["id"], saved["revision_id"]
        for segment in ("assessments", "cycles"):
            current = f"{owner_api}/{segment}/{identity}"
            status = get(scenario.owner, current + "/status").json()
            assert (status["assessment_id"], status["report_id"], status["results_revision_id"]) == (
                identity, report_id, revision,
            )
            results = get(scenario.owner, current + "/results").json()
            assert (results["assessment_id"], results["id"], results["revision_id"]) == (
                identity, saved["id"], revision,
            )
            assert get(scenario.owner, current + "/reports/latest").json()["id"] == report_id

        owner_report = f"{owner_api}/reports/{report_id}"
        customer_report = f"{registry}/{report_id}"
        platform_report = f"/users/admin/m8-reports/{report_id}"
        for client, url in ((scenario.owner, owner_report), (scenario.admin, customer_report),
                            (scenario.platform, platform_report)):
            read = get(client, url).json()
            assert (read["assessment_id"], read["id"], read["results_revision_id"]) == (identity, report_id, revision)
            assert get(client, url + "/pdf").content.startswith(b"%PDF-")
        customer_latest = f"/users/admin/m8-access/assessments/{identity}/reports/latest"
        assert get(scenario.admin, customer_latest).json()["id"] == report_id

    comparison = f"{owner_api}/reports/{second_report['id']}/comparison"
    for params in ({}, {"previous_report_id": first_report["id"]}):
        compared = get(scenario.owner, comparison, params=params).json()
        assert [(compared[key]["assessment_id"], compared[key]["report_id"], compared[key]["results_revision_id"])
                for key in ("current", "previous")] == [
            (second_identity, second_report["id"], second_saved["revision_id"]),
            (first_identity, first_report["id"], first_saved["revision_id"]),
        ]
        assert compared["skills"] and all(skill["difference"] is None for skill in compared["skills"])
        assert get(scenario.owner, comparison + ".pdf", params=params).content.startswith(b"%PDF-")

    profile = get(scenario.owner, f"/users/{scenario.participant}/profile-summary").json()
    assert profile["total_assessments"] == profile["completed_assessments"] == 2
    assert [(row["assessment_id"], row["report_id"]) for row in profile["completed_assessment_history"]] == expected_history
    listing = get(scenario.admin, registry, params={"organization_id": scenario.organization}).json()
    assert listing["total"] == 2
    assert [(row["assessment_id"], row["report_id"]) for row in listing["items"]] == expected_history
    organizations = get(scenario.platform, "/users/admin/organizations").json()["items"]
    assert next(row for row in organizations if row["id"] == scenario.organization)["reports_count"] == 2
    summary = get(scenario.platform, "/users/admin/dashboard").json()["metrics"]
    assert next(row["value"] for row in summary if row["label"] == "Опубликованные отчёты") == "2"

    for suffix in ("status", "results", "reports/latest"):
        get(scenario.owner, f"{owner_api}/cycles/{legacy_cycle}/{suffix}", status=404)
    for suffix in ("", "/pdf"):
        get(scenario.owner, f"{owner_api}/reports/{legacy_report}{suffix}", status=404)
        get(scenario.admin, f"{registry}/{legacy_report}{suffix}", status=403)
    for suffix in ("", ".pdf"):
        denied = get(scenario.owner, comparison + suffix, status=404,
                     params={"previous_report_id": str(legacy_report)})
        assert denied.json()["detail"] == "M8_REPORT_NOT_FOUND"


@pytest.mark.parametrize("failure_stage", ["calculation", "report"])
def test_processing_failure_is_not_a_ready_or_restarted_assessment(scenario, failure_stage):
    from datetime import timedelta
    from uuid import uuid4

    scenario.clock.now += timedelta(days=4)
    closed = payload(scenario.owner.get(scenario.url + "/runtime"))
    assert closed["state"] == "collection_closed" and closed["close_reason"] == "time_budget"
    with scenario.connect() as connection:
        if failure_stage == "report":
            connection.execute("""INSERT INTO assessment_work
                (id,assessment_id,kind,priority,work_key,payload,state,error_code)
                VALUES(%s,%s,'report',3,'ac-r3-generation-failure','{}','failed','R3_SYNTHETIC_REPORT_FAILURE')""",
                (uuid4(), scenario.identity))
        else:
            connection.execute("""INSERT INTO assessment_result_failures(assessment_id,error_code)
                VALUES(%s,'ADM04_SYNTHETIC_FAILURE')""", (scenario.identity,))
    [card] = _cabinet(scenario)["completed_assessments"]
    assert card["status"] == "failed" and card["failure_stage"] == failure_stage
    assert card["report_id"] is None and card["action"] == "open_processing"
    assert card["close_reason"] == "time_budget" and card["completed_cases"] == 0
    stage = _stage(scenario.admin, scenario)
    assert stage["failure_stage"] == failure_stage
    assert stage["action"] == "open_processing" and not stage["can_cancel"]
    [item] = payload(scenario.admin.get("/users/admin/m8-access/reports",
                      params={"organization_id": scenario.organization, "status": "failed"}))["items"]
    assert item["assessment_id"] == scenario.identity and item["report_id"] is None
    summary = payload(scenario.platform.get("/users/admin/dashboard"))
    assert {item["label"]: item["value"] for item in summary["metrics"]} == {
        "Опубликованные отчёты": "0", "Прохождение оценки": "Завершено 1 из 1",
    }
