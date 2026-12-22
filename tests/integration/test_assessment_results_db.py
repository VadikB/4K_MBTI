"""Новый поставщик M8: owned DB, реальные сохранённые М6, без старого расчёта."""
from uuid import uuid4
import pytest
from Api import m8_results
from Api.assessment import results,storage as db,m6,runtime
from Api.m5_case_runtime import checksum
from tests.assessment_assignment_fixtures import release_db
from tests.assessment_report_fixture import ControlledReportGateway
from tests.integration.test_assessment_m6_db import assessed,close_current,fanout,pairs
from tests.integration.test_assessment_runtime_db import T

pytestmark=pytest.mark.integration


def test_registered_new_source_reads_saved_m6_quotes_without_legacy_entities(assessed):
    connect,identity,owner,_,_=assessed
    close_current(assessed)
    fanout(connect)
    pairs(connect)
    with connect() as c:
        runtime.close_collection(c,db.assessment(c,identity),T,'participant_finish')
        packet=m6.collection(c,identity)
        assert packet['ready_for_total']
        observations=[{'revision_id':str(record['id']),'input_checksum':record['input_checksum'],
                       'm6_result':record['result_json']} for item in packet['closed_as'] for record in item['records']]
        logical_id,revision_id=uuid4(),uuid4()
        # Фикстура проверяет передачу наблюдений. Привязка повторяет штатный C56.
        frozen=db.assessment(c,identity)
        plan=frozen['plan_json']
        profile_ref={key:plan['profile'][key] for key in ('id','checksum')}
        payload={'results_version':'assessment-results/1.0.0','assessment_id':str(identity),
                 'subject_user_id':owner,'organization_id':frozen['organization_id'],
                 'profile_ref':profile_ref,'personalized_profile_snapshot':{'ref':profile_ref,'content':plan['profile']['content']},
                 'role_ref':plan['role'],'plan':plan,'plan_checksum':frozen['plan_checksum'],
                 'collection_snapshot':frozen['collection_json'],'composition_checksum':frozen['collection_checksum'],
                 'result_ref':{'id':str(revision_id),'assessment_id':str(identity)},'processing':{'status':'completed'},
                 'observations':observations,'report_dependencies':results.freeze_report_dependencies()}
        c.execute('INSERT INTO m8_results(id,assessment_id) VALUES(%s,%s)',(logical_id,identity))
        c.execute('''INSERT INTO m8_result_revisions(id,results_id,revision_no,composition_checksum,
            payload_json,payload_checksum,reason,created_by) VALUES(%s,%s,1,%s,%s::jsonb,%s,'bridge-fixture',%s)''',
            (revision_id,logical_id,packet['collection_checksum'],db.dump(payload),checksum(payload),owner))
        saved=m8_results.read_results_revision(c,revision_id)
        assert saved['assessment_id']==str(identity) and saved['revision_id']==str(revision_id)
        assert m8_results.read_latest_results(c,str(identity))==saved
        basis=results.resolve_basis(c,saved)
        assert len(basis['projections'])==len(observations)
        assert all(p['traces'][0]['fragments'][0]['quote']=='Это гипотеза. Нужна проверка.' for p in basis['projections'])
        assert all(p['criterion']['skill_id'] for p in basis['projections'])
        retired = c.execute("""
            SELECT to_regclass('public.m5_cycles') AS cycles,
                   to_regclass('public.m6_cycle_calculations') AS calculations,
                   to_regclass('public.m7_c46_revisions') AS composition
        """).fetchone()
        assert retired == {'cycles': None, 'calculations': None, 'composition': None}
        with pytest.raises(Exception,match='immutable'):
            with c.transaction():c.execute("UPDATE m8_result_revisions SET reason='rewrite' WHERE id=%s",(revision_id,))


@pytest.mark.parametrize("assessed", ["cabinet"], indirect=True)
def test_customer_registry_keeps_closed_assessment_waiting_for_real_m6(assessed):
    from Api import m8_report_access
    connect,identity,owner,administrator,_=assessed
    with connect() as c:
        row=db.assessment(c,identity)
        org=row['organization_id']
        c.execute("INSERT INTO organization_memberships(organization_id,user_id,role,admission_source) VALUES(%s,%s,'admin','admin_add')",(org,administrator))
        runtime.close_collection(c,row,T,'participant_finish')
        page=m8_report_access.page_customer_reports(c,user_id=administrator,organization_id=org,
                                                   program_definition_id=row['program_definition_id'])
        assert page['total']==1
        item=page['items'][0]
        assert item['cycle_id']==str(identity) and item['status']=='preparing' and item['report_id'] is None
        assert results.status(c,identity)['results_status']=='processing'
        assert m8_report_access.page_customer_reports(c,user_id=administrator,organization_id=org,
                                                     program_definition_id=-1)['total']==0
        with pytest.raises(PermissionError):m8_report_access.page_customer_reports(c,user_id=owner,organization_id=org)
        assert results.owned_history(c,owner)[0]['report_id'] is None


@pytest.mark.parametrize("assessed", ["cabinet"], indirect=True)
def test_total_waits_for_last_m6_then_reuses_registered_revision_and_existing_report(assessed,monkeypatch):
    from Api.assessment import total,worker,report
    from datetime import datetime,timezone
    connect,identity,owner,_,_=assessed
    close_current(assessed);fanout(connect)
    with connect() as c:
        runtime.close_collection(c,db.assessment(c,identity),T,'participant_finish')
        assert total.register(c,identity) is None
    pairs(connect)
    with connect() as c:
        saved=total.register(c,identity)
        assert total.register(c,identity)['revision_id']==saved['revision_id']
        assert m8_results.read_results_revision(c,saved['revision_id'])==saved
        assert saved['results']['calculation_rule']['rules']['level_values']['L0']==0
        assert saved['results']['indicator_contributions'][0]['score']['value']==2
        assert saved['results']['partial_result']['progress']['not_presented']==8
        basis=results.resolve_basis(c,saved)
        assert basis['projections'][0]['traces'][0]['fragments'][0]['quote']=='Это гипотеза. Нужна проверка.'
        attempt_count=c.execute('SELECT count(*) AS n FROM assessment_llm_attempts').fetchone()['n']
        job_row=c.execute("SELECT id FROM assessment_work WHERE kind='report'").fetchone()
        job=worker.claim(c,job_row['id'],at=datetime.now(timezone.utc))
    report.process(connect,job,gateway=ControlledReportGateway())
    with connect() as c:
        state=c.execute('SELECT state,error_code FROM assessment_work WHERE id=%s',(job['id'],)).fetchone()
        assert state['state']=='completed',state
        saved_report=results.latest_report(c,identity)
        assert saved_report['results_revision_id']==saved['revision_id']
        assert saved_report['c67']['descriptive']['status']=='ready'
        assert saved_report['c67']['descriptive']['wire']==saved['results']['report_dependencies']['wire_contract']
        assert results.status(c,identity)['report_status']=='ready'
        assert c.execute("SELECT count(*) AS n FROM assessment_llm_attempts WHERE disposition<>'report_transport'").fetchone()['n']==attempt_count
        assert c.execute("SELECT to_regclass('m5_cycles') AS relation").fetchone()['relation'] is None
        assert m8_results.render_pdf(saved_report).startswith(b'%PDF')
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from Api import routes
    with connect() as c:
        org=db.assessment(c,identity)['organization_id']
        c.execute("INSERT INTO organization_memberships(organization_id,user_id,role,admission_source) VALUES(%s,%s,'admin','admin_add')",(org,assessed[3]))
    monkeypatch.setattr(routes,'get_connection',connect)
    monkeypatch.setattr(routes.web_session_service,'get_user_by_token',
        lambda token:SimpleNamespace(id={'owner':owner,'admin':assessed[3],'foreign':999999}[token]) if token in {'owner','admin','foreign'} else None)
    app=FastAPI();app.include_router(routes.router)
    with TestClient(app) as client:
        url=f"/users/assessment/m8/reports/{saved_report['id']}"
        assert client.get(url).status_code==401
        client.cookies.set(routes.SESSION_COOKIE_NAME,'foreign')
        assert client.get(url).status_code==403
        assert client.get(url+'/pdf').status_code==403
        assert client.get(f"/users/admin/m8-access/reports/{saved_report['id']}").status_code==403
        client.cookies.set(routes.SESSION_COOKIE_NAME,'owner')
        response=client.get(url)
        assert response.status_code==200,response.text
        assert any(s.get('score') for s in response.json()['c67']['skills'])
        assert 'input_json' not in response.text and 'calculation_rule' not in response.text
        numeric=client.get(f'/users/assessment/m8/cycles/{identity}/results')
        assert numeric.status_code==200 and 'plan' not in numeric.json()['results']
        assert 'report_dependencies' not in numeric.text and 'observations' not in numeric.json()['results']
        assert client.get(url+'/pdf').content.startswith(b'%PDF')
        assert client.get(f'/users/assessment/m8/cycles/{identity}/status').json()['report_status']=='ready'
        client.cookies.set(routes.SESSION_COOKIE_NAME,'admin')
        admin_url=f"/users/admin/m8-access/reports/{saved_report['id']}"
        assert client.get(admin_url).status_code==200
        assert client.get(admin_url+'/pdf').content.startswith(b'%PDF')


def test_report_claim_and_contract_are_bound_to_the_exact_saved_revision(assessed):
    from copy import deepcopy
    from datetime import datetime, timezone
    from Api.assessment import total, worker

    connect, identity, owner, _, _ = assessed
    close_current(assessed)
    fanout(connect)
    pairs(connect)
    with connect() as connection:
        runtime.close_collection(connection, db.assessment(connection, identity), T, 'participant_finish')
        saved = total.register(connection, identity)
        work = connection.execute("SELECT id FROM assessment_work WHERE kind='report'").fetchone()
        claim = worker.claim(connection, work['id'], at=datetime.now(timezone.utc))
        later = deepcopy(saved['results'])
        for revision_no in (2, 3):
            revision_id = uuid4()
            later['result_ref']['id'] = str(revision_id)
            if revision_no == 2:
                wrong_revision = str(revision_id)
            else:
                artifact = next(iter(later['report_dependencies']['sha256']))
                later['report_dependencies']['sha256'][artifact] = '0' * 64
            connection.execute('''INSERT INTO m8_result_revisions
                (id,results_id,revision_no,composition_checksum,payload_json,payload_checksum,reason,created_by)
                VALUES(%s,%s,%s,%s,%s::jsonb,%s,'m8-contract-test',%s)''',
                (revision_id,saved['id'],revision_no,later['composition_checksum'],db.dump(later),checksum(later),owner))

    class NoGatewayCall:
        enabled = True

        def chat(self, *_args, **_kwargs):
            pytest.fail('A mismatched or expired claim cannot reach the gateway')

    arguments = dict(results_revision_id=saved['revision_id'], audience='assessee',
                     key=f"assessment-report:{saved['revision_id']}", target_profile=None,
                     created_by=owner, connection_factory=connect, expected_assessment_id=identity,
                     claim_work_id=claim['id'], claim_work_token=claim['attempt_token'], gateway=NoGatewayCall())
    for changed, error in (
        ({'expected_assessment_id': uuid4()}, 'ASSESSMENT_REPORT_RESULT_MISMATCH'),
        ({'results_revision_id': wrong_revision}, 'ASSESSMENT_REPORT_CLAIM_LOST'),
        ({'claim_work_token': uuid4()}, 'ASSESSMENT_REPORT_CLAIM_LOST'),
    ):
        with pytest.raises(ValueError, match=error):
            m8_results.create_report_detached(**(arguments | changed))

    class LeaseExpiresDuringGeneration(ControlledReportGateway):
        def chat(self, messages, **kwargs):
            with connect() as connection:
                connection.execute("UPDATE assessment_work SET lease_until=clock_timestamp() WHERE id=%s",
                                   (claim['id'],))
            return super().chat(messages, **kwargs)

    with pytest.raises(ValueError, match='ASSESSMENT_REPORT_CLAIM_LOST'):
        m8_results.create_report_detached(**(arguments | {'gateway': LeaseExpiresDuringGeneration()}))
    with pytest.raises(ValueError, match='ASSESSMENT_REPORT_CLAIM_LOST'):
        m8_results.create_report_detached(**arguments)
    with connect() as connection:
        assert connection.execute('SELECT count(*) AS n FROM m8_reports').fetchone()['n'] == 0
        connection.execute("UPDATE assessment_work SET state='queued' WHERE id=%s", (claim['id'],))
        claim = worker.claim(connection, claim['id'], at=datetime.now(timezone.utc))
    published = m8_results.create_report_detached(**(arguments | {
        'claim_work_token': claim['attempt_token'], 'gateway': ControlledReportGateway(),
    }))
    assert published['results_revision_id'] == saved['revision_id']
    assert published['c67']['descriptive']['wire'] == saved['results']['report_dependencies']['wire_contract']
    assert m8_results.create_report_detached(**arguments)['id'] == published['id']
    with connect() as connection:
        assert connection.execute('SELECT count(*) AS n FROM m8_reports').fetchone()['n'] == 1


def test_program_and_successor_as_labels_keep_the_same_report_wire(assessed, monkeypatch):
    from copy import deepcopy
    from datetime import datetime, timezone
    from Api.assessment import report, total, worker
    from scripts.student_pilot_test_bundle import load_test_release, publish_test_release

    connect, source_id, owner, publisher, _ = assessed
    close_current(assessed)
    fanout(connect)
    pairs(connect)
    with connect() as connection:
        source = db.assessment(connection, source_id)
        runtime.close_collection(connection, source, T, 'participant_finish')
        saved = total.register(connection, source_id)
        fixture_basis = results.resolve_basis(connection, saved)
        published = publish_test_release(connection, load_test_release(), publisher=publisher, principal='a05-m8')
        programs = connection.execute('''SELECT id,code,version,name,assignment_ref,catalog_version_id,definition_checksum
            FROM assessment_program_definitions WHERE id IN (%s,%s)''',
            (source['program_definition_id'], published['program_id'])).fetchall()
        assert {(program['code'],program['version']) for program in programs} == {
            ('specialist_pilot','2.3'), ('student_pilot','1.0'),
        }

    # The successor package is a fixture at the M8 input boundary. Both variants
    # get the same already verified M6 evidence, so only the frozen AS label varies.
    def controlled_basis(connection, result):
        assert results.read(connection, result['revision_id']) == result
        return {**fixture_basis, 'cycle_id':result['assessment_id'], 'assessment_id':result['assessment_id'],
                'results_revision_id':result['revision_id'], 'results_checksum':checksum(result['results'])}

    monkeypatch.setattr(results, 'resolve_basis', controlled_basis)
    for program in programs:
        wire_refs = []
        for label in ('2.7.1', '2.7.2'):
            assessment_id, result_id, revision_id = uuid4(), uuid4(), uuid4()
            plan = deepcopy(source['plan_json'])
            plan['program'] = {'id':program['id'], 'code':program['code'], 'version':program['version'],
                               'checksum':program['definition_checksum']}
            plan['as_prompt_package'] = {'id':'assessment-case','version':label}
            payload = deepcopy(saved['results'])
            plan_checksum = checksum(plan)
            collection = {**payload['collection_snapshot'], 'plan': plan, 'plan_checksum': plan_checksum}
            collection_checksum = checksum(collection)
            payload.update(assessment_id=str(assessment_id), plan=plan, plan_checksum=plan_checksum,
                           collection_snapshot=collection, composition_checksum=collection_checksum,
                           display_snapshot={'program_name':program['name']})
            payload['result_ref'].update(id=str(revision_id), assessment_id=str(assessment_id))
            with connect() as connection:
                assignment_id = connection.execute('''INSERT INTO organization_assessment_assignments
                    (organization_id,recipient_user_id,assignment_ref,operation_id,request_fingerprint)
                    VALUES(%s,%s,%s,%s,%s) RETURNING id''',
                    (source['organization_id'],owner,f"{program['assignment_ref']}-m8-fixture-{label}",
                     str(assessment_id),str(assessment_id))
                    ).fetchone()['id']
                connection.execute('''INSERT INTO assessments(assessment_id,assignment_id,owner_user_id,
                    program_definition_id,program_checksum,catalog_version_id,profile_id,plan_json,plan_checksum,status,
                    collection_json,collection_checksum)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,'collection_closed',%s::jsonb,%s)''',
                    (assessment_id,assignment_id,owner,program['id'],program['definition_checksum'],
                     program['catalog_version_id'],source['profile_id'],db.dump(plan),plan_checksum,
                     db.dump(collection),collection_checksum))
                connection.execute('INSERT INTO m8_results(id,assessment_id) VALUES(%s,%s)', (result_id,assessment_id))
                connection.execute('''INSERT INTO m8_result_revisions
                    (id,results_id,revision_no,composition_checksum,payload_json,payload_checksum,reason,created_by)
                    VALUES(%s,%s,1,%s,%s::jsonb,%s,'m8-successor-as-fixture',%s)''',
                    (revision_id,result_id,payload['composition_checksum'],db.dump(payload),checksum(payload),owner))
                row = db.assessment(connection, assessment_id)
                queued = db.enqueue(connection, row, kind='report', key=f'report:{revision_id}',
                                    payload={'results_revision_id':str(revision_id)})
                claim = worker.claim(connection, queued['id'], at=datetime.now(timezone.utc))
            report.process(connect, claim, gateway=ControlledReportGateway())
            with connect() as connection:
                state = connection.execute('SELECT state,error_code FROM assessment_work WHERE id=%s',
                                           (claim['id'],)).fetchone()
                assert state['state'] == 'completed', state
                actual = results.latest_report(connection, assessment_id)
                assert actual['assessment_id'] == str(assessment_id)
                assert actual['results_revision_id'] == str(revision_id)
                assert actual['c67']['template_version'] == 'm8-basic-report/1.5.0'
                descriptive = actual['c67']['descriptive']
                assert descriptive['status'] == 'ready'
                assert descriptive['semantic_validation']['status'] == 'accepted'
                wire_refs.append(descriptive['wire'])
                assert results.read(connection, revision_id)['results'] == payload
        assert wire_refs == [saved['results']['report_dependencies']['wire_contract']] * 2


def test_total_last_pending_pair_blocks_revision_and_dispatcher_registers_after_acceptance(assessed):
    from Api.assessment import total,worker
    from tests.integration.test_assessment_m6_db import evaluate
    connect,identity,owner,_,_=assessed
    close_current(assessed);fanout(connect)
    with connect() as c:
        runtime.close_collection(c,db.assessment(c,identity),T,'participant_finish')
        works=c.execute('SELECT work_id FROM assessment_m6_pairs ORDER BY ordinal').fetchall()
        before=c.execute('SELECT count(*) AS n FROM assessment_llm_attempts').fetchone()['n']
    for item in works[:-1]:
        with connect() as c:job=worker.claim(c,item['work_id'],at=T)
        worker.process(connect,job,evaluate)
    with connect() as c:
        assert m6.collection(c,identity)['accepted_pairs']==len(works)-1
        assert total.register(c,identity) is None
        assert c.execute('SELECT count(*) AS n FROM m8_result_revisions').fetchone()['n']==0
        job=worker.claim(c,works[-1]['work_id'],at=T)
    worker.process(connect,job,evaluate)
    dispatcher=worker.Dispatcher()
    dispatcher.sync()
    dispatcher.stop()
    with connect() as c:
        assert results.latest(c,identity)['revision_no']==1
        assert c.execute("SELECT count(*) AS n FROM assessment_work WHERE kind='report' AND priority=3").fetchone()['n']==1
        assert c.execute('SELECT count(*) AS n FROM assessment_llm_attempts').fetchone()['n']==len(works)+before


@pytest.mark.parametrize("assessed", ["cabinet"], indirect=True)
def test_technical_total_failure_retries_without_re_evaluating_m6(assessed,monkeypatch):
    from Api.assessment import total
    connect,identity,owner,_,_=assessed
    close_current(assessed);fanout(connect);pairs(connect)
    with connect() as c:runtime.close_collection(c,db.assessment(c,identity),T,'participant_finish')
    load=total.aggregation.load_package
    def unavailable(package):
        assert package == total.aggregation.PACKAGES[total.aggregation.LEGACY_VERSION]
        raise ValueError('TOTAL_RULE_TEMPORARILY_UNAVAILABLE_FIXTURE')

    monkeypatch.setattr(total.aggregation,'load_package',unavailable)
    with connect() as c:
        before=c.execute('SELECT count(*) AS n FROM assessment_llm_attempts').fetchone()['n']
        total.pending(c)
        assert results.status(c,identity)['failure_stage']=='calculation'
        assert results.logical(c,identity) is None
        assert total.retry(c,identity)['queued']
    monkeypatch.setattr(total.aggregation,'load_package',load)
    with connect() as c:
        total.pending(c)
        assert results.latest(c,identity)['revision_no']==1
        assert results.status(c,identity)['failure_stage'] is None
        assert c.execute('SELECT count(*) AS n FROM assessment_llm_attempts').fetchone()['n']==before
        assert len(c.execute('SELECT errors_json FROM assessment_result_failures WHERE assessment_id=%s',(identity,)).fetchone()['errors_json'])==1
        with pytest.raises(ValueError,match='ALREADY_REGISTERED'):total.retry(c,identity)


def test_full_saved_m6_set_aggregates_repeated_indicator_and_keeps_non_numeric_outcomes(assessed):
    from Api.assessment import total
    from tests.integration.test_assessment_m6_db import evaluate
    from tests.integration.test_assessment_runtime_db import drain,command
    import json
    connect,identity,owner,_,_=assessed
    for pos in range(9):
        drain(connect);close_current(assessed,key=f'total-submit-{pos}')
        if pos<8:
            with connect() as c:command(c,identity,owner,f'total-next-{pos}',{'kind':'next'},at=T)
    fanout(connect)
    with connect() as c:
        repeated=c.execute('SELECT indicator_id FROM assessment_m6_pairs GROUP BY indicator_id HAVING count(*)=2 ORDER BY indicator_id LIMIT 1').fetchone()['indicator_id']
        unique=[r['indicator_id'] for r in c.execute('SELECT indicator_id FROM assessment_m6_pairs GROUP BY indicator_id HAVING count(*)=1 ORDER BY indicator_id LIMIT 2').fetchall()]
    seen=0
    def mixed(request,job):
        nonlocal seen
        response=evaluate(request,job);value=json.loads(response['content'])
        if value['indicator_id']==repeated:
            value['level']='L0' if seen==0 else 'L3';seen+=1
        elif value['indicator_id']==unique[0]:
            value.update(outcome='no_opportunity',level=None,fragments=[])
            value['opportunity']['status']='absent'
        elif value['indicator_id']==unique[1]:value.update(outcome='insufficient_data',level=None)
        response['content']=json.dumps(value,ensure_ascii=False);return response
    assert pairs(connect,mixed)==55
    with connect() as c:
        saved=total.register(c,identity)['results']
        contribution=next(x for x in saved['indicator_contributions'] if x['indicator_id']==repeated)
        assert contribution['score']=={'value':1.5,'numerator':3,'denominator':2}
        assert contribution['as_count']==2 and len(contribution['included_revision_ids'])==2
        assert {o['level'] for o in saved['observations'] if o['revision_id'] in contribution['included_revision_ids']}=={'L0','L3'}
        assert {o['outcome'] for o in saved['non_numeric_observations']}=={'no_opportunity','insufficient_data'}
        assert saved['coverage']['cycle_plan']['admissible_contributions']['numerator']==37
        assert saved['coverage']['cycle_plan']['admissible_contributions']['denominator']==39
        assert saved['partial_result']['plan_completed']
        assert len(saved['actual_route'])==9
        assert c.execute("SELECT count(*) AS n FROM assessment_llm_attempts a JOIN assessment_work w ON w.id=a.work_id WHERE w.kind='m6_indicator'").fetchone()['n']==55


@pytest.fixture
def report_transport_fixture(assessed, monkeypatch, request):
    from datetime import UTC, datetime
    from io import BytesIO
    import json
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from Api import routes
    from Api.assessment import report, routes as runtime_routes, total, worker
    from Api.llm import deepseek_gateway
    from tests.assessment_report_fixture import process_registered_report

    connect, identity, owner, platform, _ = assessed
    quote = "Сначала проверю записанные предположения и согласую границы."
    large = getattr(request, 'param', None) == 'large'
    if large:
        from tests.integration.test_assessment_runtime_db import command, drain

        text = quote + " " + ("Проверю материалы, сопоставлю ограничения и запишу вывод. " * 70)[:3650]
        for position in range(9):
            drain(connect)
            close_current(assessed, key=f"m8-size-submit-{position}", text=text)
            if position < 8:
                with connect() as c:
                    command(c, identity, owner, f"m8-size-next-{position}", {"kind": "next"}, at=T)
    else:
        close_current(assessed, text=quote)
    fanout(connect)
    processed = pairs(connect)
    assert processed == 55 if large else processed > 0
    with connect() as connection:
        row = db.assessment(connection, identity)
        runtime.close_collection(connection, row, T, "participant_finish")
        saved = total.register(connection, identity)
        assert saved["results"]["report_dependencies"]["wire_contract"]["version"] == "1.1.0"
        work_id = connection.execute("SELECT id FROM assessment_work WHERE kind='report'").fetchone()["id"]
        m6_attempts = connection.execute("SELECT count(*) AS n FROM assessment_llm_attempts").fetchone()["n"]
        customer = connection.execute("INSERT INTO users(email) VALUES('customer@example.test') RETURNING id").fetchone()["id"]
        connection.execute("""INSERT INTO organization_memberships(organization_id,user_id,role,admission_source)
            VALUES(%s,%s,'admin','admin_add')""", (row['organization_id'], customer))

    sent = []
    answers = ControlledReportGateway()
    transport = SimpleNamespace(on_request=lambda request, stage: None)

    def send(request, *, timeout):
        messages = json.loads(request.data)["messages"]
        body = json.loads(messages[1]["content"])
        stage = "semantic_validation" if "candidate" in body else "generation"
        sent.append((stage, len(request.data)))
        output = transport.on_request(request, stage)
        if output is None:
            output = answers.chat(messages)
        return BytesIO(json.dumps({"choices": [{"message": {"content": output}, "finish_reason": "stop"}]}).encode())

    monkeypatch.delenv("AGENT4K_SYNTHETIC_ONLY", raising=False)
    monkeypatch.setattr(deepseek_gateway.request, "urlopen", send)
    monkeypatch.setattr(deepseek_gateway, "pause_thread_connections_for_external_io", lambda: 0)
    monkeypatch.setattr(worker.dispatcher, "notify", lambda: None)
    gateway = deepseek_gateway.DeepSeekGateway(api_keys=["first-offline-fixture", "second-offline-fixture"])
    monkeypatch.setattr(routes, "get_connection", connect)
    users = {"platform": SimpleNamespace(id=platform, email=routes.ADMIN_EMAIL),
             "owner": SimpleNamespace(id=owner, email="participant@example.test"),
             "customer": SimpleNamespace(id=customer, email="customer@example.test")}
    monkeypatch.setattr(routes.web_session_service, "get_user_by_token", users.get)
    app = FastAPI()
    app.include_router(runtime_routes.router)
    app.include_router(routes.router)

    def run_report(job=None):
        if job is not None:
            report.process(connect, job, gateway=gateway)
        else:
            process_registered_report(connect, saved, at=datetime.now(UTC), gateway=gateway)

    with TestClient(app) as client:
        yield SimpleNamespace(connect=connect, identity=identity, saved=saved, work_id=work_id, quote=quote,
            m6_attempts=m6_attempts, sent=sent, transport=transport, run_report=run_report, large=large,
            client=client, cookie=routes.SESSION_COOKIE_NAME,
            url=f"/users/assessment/{identity}/report", status=f"/users/assessment/m8/cycles/{identity}/status")


@pytest.mark.parametrize("assessed", ["report-limit-recovery"], indirect=True)
@pytest.mark.parametrize("stage,status,corrective,report_transport_fixture,diagnostic_size", [
    ("generation", 413, False, "small", 0), ("semantic_validation", 413, False, "small", 0),
    ("generation", 400, False, "small", 0), ("semantic_validation", 400, False, "small", 0),
    ("semantic_validation", 413, True, "large", 0),
    ("semantic_validation", 422, True, "small", 8193),
    ("semantic_validation", 400, False, "small", 65_537),
], indirect=["report_transport_fixture"])
def test_permanent_m8_refusal_stops_report_queue(report_transport_fixture, stage, status, corrective, diagnostic_size):
    from datetime import UTC, datetime
    from io import BytesIO
    from urllib.error import HTTPError

    from Api import support_preparation
    from Api.assessment import incidents, worker
    from Api.m8_input_policy import PROVIDER_BODY_LIMIT, PROVIDER_CONTEXT_LIMIT, PROVIDER_DIAGNOSTIC_LIMIT
    from Api.preparation_observation import reference

    f = report_transport_fixture
    count = 0

    def reject(request, current):
        nonlocal count
        if current == stage:
            count += 1
            if corrective and count == 1:
                return '{"claim_decisions":[],"summary_decisions":[]}'
            prefix = b'{"error":{"code":"context_length_exceeded","message":"body must never be logged'
            end = b'"}}'
            value = prefix + b'x' * (diagnostic_size - len(prefix) - len(end)) + end
            raise HTTPError(request.full_url, status, "synthetic", {}, BytesIO(value))

    f.transport.on_request = reject
    f.run_report()
    code = PROVIDER_BODY_LIMIT if status == 413 else PROVIDER_CONTEXT_LIMIT
    if diagnostic_size == 65_537:
        code = PROVIDER_DIAGNOSTIC_LIMIT
    stages = (["generation"] if stage == "semantic_validation" else []) + [stage] * (1 + corrective)
    assert [stage for stage, _ in f.sent] == stages
    if f.large:
        assert f.sent[-1][1] > 160_000
    with f.connect() as c:
        state = c.execute("SELECT state, attempt, error_code FROM assessment_work WHERE id=%s", (f.work_id,)).fetchone()
        assert state == {"state": "failed", "attempt": 1, "error_code": code}
        assert all(row['id'] != f.work_id for row in worker.dispatcher.refresh_tickets(c))
        assert worker.claim(c, f.work_id, at=datetime.now(UTC)) is None
        assert results.latest(c, f.identity) == f.saved
        assert c.execute("SELECT count(*) AS n FROM m8_reports").fetchone()["n"] == 0
        incidents.deliver(c)
        issue = c.execute("SELECT operation_id FROM preparation_observations WHERE source='alarm' AND stage='report'").fetchone()
        diagnostic = support_preparation.read(c, reference("alarm", issue["operation_id"]))["diagnosis"]
        assert diagnostic["error_code"] == code and diagnostic["http_status"] == status
        assert "request_size" not in diagnostic
    assert len(f.sent) == len(stages)
    f.client.cookies.set(f.cookie, "owner")
    participant = f.client.get(f.status)
    assert participant.status_code == 200 and participant.json()["report_status"] != "ready"
    assert code not in participant.text and "actual_bytes" not in participant.text
    assert f.client.get(f.url + "/receipts").status_code == 403
    f.client.cookies.set(f.cookie, "platform")
    response = f.client.get(f.url + "/receipts")
    receipt, = response.json()["receipts"]
    assert receipt["policy"] == "m8-input-policy/1" and receipt["error_code"] == code
    assert receipt["results_revision_id"] == f.saved["revision_id"] and receipt["work_attempt"] == 1
    assert [(item["stage"], item["actual_bytes"]) for item in receipt["requests"]] == f.sent
    last = receipt["requests"][-1]
    assert last["attempt"] == (2 if corrective else 1) and last["dispatched"] == 1
    assert last["transport_attempts"] == [{"attempt": 1, "outcome": "input_rejected", "http_status": status}]
    assert "body must never be logged" not in response.text and "offline-fixture" not in response.text


@pytest.mark.parametrize("assessed", ["report-limit-recovery"], indirect=True)
def test_retry_m8_after_historical_limit_publishes_same_results_revision(report_transport_fixture, monkeypatch):
    from datetime import UTC, datetime
    from io import BytesIO

    from pypdf import PdfReader

    from Api import support_preparation
    from Api.assessment import incidents, worker
    from Api.preparation_observation import reference

    f = report_transport_fixture
    code = "M8_DESCRIPTION_INPUT_TOO_LARGE"
    size = {"stage": "semantic_validation", "actual_bytes": 160_027, "limit_bytes": 160_000}
    with f.connect() as c:
        job = worker.claim(c, f.work_id, at=datetime.now(UTC))
        c.execute("UPDATE assessment_work SET state='failed',error_code=%s,lease_until=NULL WHERE id=%s", (code, f.work_id))
        incidents.work_state(c, job, "failed", code=code, request_size=size)
        incidents.deliver(c)
        issue = c.execute("SELECT operation_id FROM preparation_observations WHERE source='alarm' AND stage='report'").fetchone()
        issue_ref = reference("alarm", issue["operation_id"])
        assert support_preparation.read(c, issue_ref)["diagnosis"]["request_size"] == size
        with pytest.raises(ValueError, match="M8_REPORT_NOT_FOUND"):
            results.latest_report(c, f.identity)

    f.client.cookies.set(f.cookie, "platform")
    queued = f.client.post(f.url + "/retry")
    assert queued.status_code == 200 and queued.json() == {"queued": True, "work_id": str(f.work_id)}
    f.run_report()
    assert [stage for stage, _ in f.sent] == ["generation", "semantic_validation"]
    with f.connect() as c:
        state = c.execute("SELECT state, attempt, error_code FROM assessment_work WHERE id=%s", (f.work_id,)).fetchone()
        assert state == {"state": "completed", "attempt": 2, "error_code": None}
        assert worker.claim(c, f.work_id, at=datetime.now(UTC)) is None
        assert results.latest(c, f.identity) == f.saved
        assert c.execute("SELECT count(*) AS n FROM m8_result_revisions").fetchone()["n"] == 1
        assert c.execute("SELECT count(*) AS n FROM assessment_llm_attempts WHERE disposition<>'report_transport'").fetchone()["n"] == f.m6_attempts
        published = results.latest_report(c, f.identity)
        assert published["results_revision_id"] == f.saved["revision_id"]
        assert published["c67"]["descriptive"]["status"] == "ready"
        incidents.deliver(c)
        resolved = support_preparation.read(c, issue_ref)
        assert resolved["outcome"] == "resolved" and resolved["history"][0]["diagnosis"]["request_size"] == size

    receipt, = f.client.get(f.url + "/receipts").json()["receipts"]
    assert receipt["work_attempt"] == 2 and receipt["error_code"] is None
    assert [item["actual_bytes"] for item in receipt["requests"]] == [size for _, size in f.sent]
    report_id = published["id"]
    delivered = []
    pdf_payloads = []
    render = m8_results.render_typst_report

    def observe_pdf(payload, template):
        pdf_payloads.append(payload)
        return render(payload, template)

    monkeypatch.setattr(m8_results, "render_typst_report", observe_pdf)
    for role, base in (("owner", "/users/assessment/m8/reports"), ("customer", "/users/admin/m8-access/reports")):
        f.client.cookies.set(f.cookie, role)
        assert f.client.get(f.url + "/receipts").status_code == 403
        url = f"{base}/{report_id}"
        response = f.client.get(url)
        assert response.status_code == 200, response.text
        assert (f.quote in response.text) == (role == "owner")
        assert "actual_bytes" not in response.text and "report_dependencies" not in response.text
        delivered.append(response.json()["c67"])
        pdf = f.client.get(url + "/pdf")
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")
        pdf_text = " ".join(" ".join(page.extract_text().split()) for page in PdfReader(BytesIO(pdf.content)).pages)
        assert (f.quote in pdf_text) == (role == "owner")
    for key in ("skills", "coverage", "coverage_context"):
        assert delivered[0][key] == delivered[1][key]
    for public, stored in zip(delivered[0]["skills"], published["c67"]["skills"], strict=True):
        for key in ("skill_id", "outcome", "score", "completeness"):
            assert public.get(key) == stored.get(key)
    assert pdf_payloads[0]["radars"] == pdf_payloads[1]["radars"]
    assert pdf_payloads[0]["coverage"] == pdf_payloads[1]["coverage"]
    scores = {skill["skill_name"]: (skill.get("score") or {}).get("value") for skill in published["c67"]["skills"]}
    for axis in (axis for radar in pdf_payloads[0]["radars"] for axis in radar["axes"]):
        assert axis["current"] == scores[axis["name"]]
    with f.connect() as c:
        assert c.execute("SELECT count(*) AS n FROM m8_reports").fetchone()["n"] == 1
        assert results.latest_report(c, f.identity) == published
    assert len(f.sent) == 2


def _m8_receipt_readback(f):
    f.client.cookies.set(f.cookie, "platform")
    response = f.client.get(f.url + "/receipts")
    assert response.status_code == 200 and "offline-fixture" not in response.text
    receipts = response.json()["receipts"]
    assert all(receipt["results_revision_id"] == f.saved["revision_id"] for receipt in receipts)
    observed = [(item["stage"], item["actual_bytes"]) for receipt in receipts for item in receipt["requests"]
                for _ in range(item["dispatched"])]
    assert observed == f.sent
    return receipts


def _reoffer_expired_report(f, *, maintenance=False):
    from Api.assessment import worker

    with f.connect() as c:
        c.execute("""UPDATE assessment_work SET lease_until=clock_timestamp()-interval '1 second'
            WHERE id=%s AND state='running'""", (f.work_id,))
    assert any(row["id"] == f.work_id for row in worker.dispatcher.sync(maintenance=maintenance))
    ticket = str(f.work_id)
    assert worker.dispatcher.slots.take(ticket)
    worker.dispatcher.tickets.discard(ticket)
    worker.dispatcher.slots.release()


@pytest.mark.parametrize("assessed", ["report-limit-recovery"], indirect=True)
def test_published_report_and_transport_receipt_survive_interruption_before_work_completion(report_transport_fixture, monkeypatch):
    from Api.assessment import worker

    class ProcessStopped(BaseException):
        pass

    f = report_transport_fixture
    create = m8_results.create_report_detached

    def stop_after_commit(*args, **kwargs):
        create(*args, **kwargs)
        raise ProcessStopped()

    with monkeypatch.context() as monkey:
        monkey.setattr(m8_results, "create_report_detached", stop_after_commit)
        with pytest.raises(ProcessStopped):
            f.run_report()
    with f.connect() as c:
        published = results.latest_report(c, f.identity)
        assert c.execute("SELECT state FROM assessment_work WHERE id=%s", (f.work_id,)).fetchone()["state"] == "running"
    assert len(f.sent) == 2
    before = _m8_receipt_readback(f)
    assert [item["work_attempt"] for item in before] == [1]
    _reoffer_expired_report(f)
    f.run_report()
    assert _m8_receipt_readback(f) == before
    with f.connect() as c:
        assert c.execute("SELECT state, attempt FROM assessment_work WHERE id=%s", (f.work_id,)).fetchone() == {
            "state": "completed", "attempt": 2}
        assert results.latest(c, f.identity) == f.saved
        assert results.latest_report(c, f.identity) == published
        assert c.execute("SELECT count(*) AS n FROM m8_reports").fetchone()["n"] == 1
    assert all(row["id"] != f.work_id for row in worker.dispatcher.sync(maintenance=False))
    assert len(f.sent) == 2


@pytest.mark.parametrize("assessed", ["report-limit-recovery"], indirect=True)
@pytest.mark.parametrize("late_outcome", ["terminal_queued", "terminal_reclaimed", "valid_reclaimed"])
def test_late_review_receipt_is_preserved_without_changing_new_claim(report_transport_fixture, late_outcome):
    from datetime import UTC, datetime
    from io import BytesIO
    from urllib.error import HTTPError

    from Api.assessment import worker
    from Api.m8_input_policy import PROVIDER_BODY_LIMIT

    f = report_transport_fixture
    newer = None

    def review_after_expiration(request, stage):
        nonlocal newer
        if stage != "semantic_validation":
            return
        _reoffer_expired_report(f)
        if late_outcome != "terminal_queued":
            with f.connect() as c:
                newer = worker.claim(c, f.work_id, at=datetime.now(UTC))
                assert newer and newer["attempt"] == 2
        if late_outcome != "valid_reclaimed":
            raise HTTPError(request.full_url, 413, "stub", {}, BytesIO(b'{}'))

    f.transport.on_request = review_after_expiration
    f.run_report()
    assert len(f.sent) == 2
    first, = _m8_receipt_readback(f)
    assert first["work_attempt"] == 1
    assert first["error_code"] == (None if late_outcome == "valid_reclaimed" else PROVIDER_BODY_LIMIT)
    with f.connect() as c:
        row = c.execute("SELECT state, attempt, attempt_token, lease_until, error_code FROM assessment_work WHERE id=%s",
                        (f.work_id,)).fetchone()
        assert results.latest(c, f.identity) == f.saved
        assert c.execute("SELECT count(*) AS n FROM m8_reports").fetchone()["n"] == 0
        if newer is None:
            assert row["state"] == "failed" and row["attempt"] == 1 and row["error_code"] == PROVIDER_BODY_LIMIT
        else:
            assert row == {"state": "running", "attempt": 2, "attempt_token": newer["attempt_token"],
                           "lease_until": newer["lease_until"], "error_code": None}
    assert all(row["id"] != f.work_id for row in worker.dispatcher.sync(maintenance=False))
    assert len(f.sent) == 2
    if newer is not None:
        f.transport.on_request = lambda request, stage: None
        f.run_report(newer)
        old, new = _m8_receipt_readback(f)
        assert old == first and new["work_attempt"] == 2 and new["error_code"] is None
        assert len(f.sent) == 4
        with f.connect() as c:
            assert c.execute("SELECT state FROM assessment_work WHERE id=%s", (f.work_id,)).fetchone()["state"] == "completed"
            assert results.latest(c, f.identity) == f.saved
            assert results.latest_report(c, f.identity)["results_revision_id"] == f.saved["revision_id"]
            assert c.execute("SELECT count(*) AS n FROM m8_reports").fetchone()["n"] == 1


@pytest.mark.parametrize("assessed", ["report-limit-recovery"], indirect=True)
@pytest.mark.parametrize("new_claim", [False, True])
def test_terminal_report_resolves_only_the_queue_alarm_it_owns(report_transport_fixture, monkeypatch, new_claim):
    from datetime import UTC, datetime
    from io import BytesIO
    from urllib.error import HTTPError

    from Api.assessment import incidents, worker
    from Api.m8_input_policy import PROVIDER_BODY_LIMIT
    from Api.preparation_observation import reference

    f = report_transport_fixture
    dispatcher = worker.dispatcher
    monkeypatch.setattr(dispatcher, "last_watchdog", None)
    with f.connect() as c:
        scope = incidents.assessment_scope(c, f.identity)
        neighbor = c.execute("""SELECT id FROM assessment_work WHERE assessment_id=%s AND kind='m6_indicator'
            ORDER BY id LIMIT 1""", (f.identity,)).fetchone()["id"]
        incidents.transition(c, scope, "queue", neighbor, "failed", code="ASSESSMENT_WORK_DELAYED", work_id=neighbor)
    support_url = f"/users/admin/support/preparation?organization_id={scope['organization_id']}"

    def queue_reference(c, work_id):
        row = c.execute("""SELECT operation_id FROM preparation_observations WHERE source='alarm' AND stage='queue'
            AND scope_json->'finding'->'evidence'->>'operation'=%s""", (str(work_id),)).fetchone()
        return reference("alarm", row["operation_id"])

    def support_detail(ref):
        f.client.cookies.set(f.cookie, "platform")
        response = f.client.get(f"/users/admin/support/preparation/{ref}")
        assert response.status_code == 200
        return response.json()

    queue_before = None
    neighbor_before = None
    newer = None

    def late_refusal(request, stage):
        nonlocal queue_before, neighbor_before, newer
        if stage != "semantic_validation":
            return
        _reoffer_expired_report(f, maintenance=True)
        with f.connect() as c:
            if new_claim:
                newer = worker.claim(c, f.work_id, at=datetime.now(UTC))
                assert newer and newer["attempt"] == 2
                c.execute("""UPDATE assessment_work SET lease_until=clock_timestamp()-interval '1 second'
                    WHERE id=%s""", (f.work_id,))
                incidents.watchdog(c)
            incidents.deliver(c)
            work_ref = queue_reference(c, f.work_id)
            neighbor_ref = queue_reference(c, neighbor)
        queue_before = support_detail(work_ref)
        neighbor_before = support_detail(neighbor_ref)
        assert queue_before["outcome"] == "failed"
        assert queue_before["history"][-1]["diagnosis"]["error_code"] == "ASSESSMENT_LEASE_EXPIRED"
        raise HTTPError(request.full_url, 413, "stub", {}, BytesIO(b"{}"))

    f.transport.on_request = late_refusal
    f.run_report()
    if not new_claim:
        for _ in range(2):
            dispatcher.last_watchdog = None
            assert all(row["id"] != f.work_id for row in dispatcher.sync(maintenance=True))
    with f.connect() as c:
        incidents.deliver(c)
        row = c.execute("SELECT state, attempt, attempt_token, error_code FROM assessment_work WHERE id=%s",
                        (f.work_id,)).fetchone()
        if new_claim:
            assert row == {"state": "running", "attempt": 2, "attempt_token": newer["attempt_token"], "error_code": None}
        else:
            assert row["state"] == "failed" and row["attempt"] == 1 and row["error_code"] == PROVIDER_BODY_LIMIT
        assert results.latest(c, f.identity) == f.saved
        assert c.execute("SELECT count(*) AS n FROM m8_reports").fetchone()["n"] == 0

    receipt, = _m8_receipt_readback(f)
    assert receipt["work_attempt"] == 1 and receipt["error_code"] == PROVIDER_BODY_LIMIT and len(f.sent) == 2
    queue_ref, neighbor_ref = queue_before["reference"], neighbor_before["reference"]
    after = support_detail(queue_ref)
    assert support_detail(neighbor_ref)["history"] == neighbor_before["history"]
    if new_claim:
        assert after["outcome"] == "failed" and after["history"] == queue_before["history"]
    else:
        assert after["outcome"] == "resolved"
        assert after["history"][:-1] == queue_before["history"] and after["history"][-1]["outcome"] == "resolved"
    support = f.client.get(support_url)
    assert support.status_code == 200
    active = {item["reference"] for item in support.json()["items"]}
    if new_claim:
        assert active == {queue_ref, neighbor_ref}
        expected = {queue_ref: "queue", neighbor_ref: "queue"}
    else:
        report_ref, = active - {neighbor_ref}
        assert active == {report_ref, neighbor_ref}
        assert support_detail(report_ref)["diagnosis"]["error_code"] == PROVIDER_BODY_LIMIT
        expected = {report_ref: "report", neighbor_ref: "queue"}
    f.client.cookies.set(f.cookie, "owner")
    owner = f.client.get(f"/users/assessment/{f.identity}/problems")
    assert owner.status_code == 200 and PROVIDER_BODY_LIMIT not in owner.text
    assert {item["reference"]: item["stage"] for item in owner.json()["items"]} == expected
