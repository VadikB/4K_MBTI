"""№05: опубликованный М2/паспорта, один controlled ответ на пару, owned test БД."""
from datetime import timedelta
import json
from uuid import uuid4
import pytest
from Api import specialist_publication, support_preparation
from Api.assessment import assignment, runtime, storage as db, worker, m6, problems
from Api.m5_case_runtime import checksum
from Api.m5_catalog_integrity import catalog_readback
from Api.m5_specialist_passport_catalog import CATALOG_PATH,load_catalog
from tests.assessment_assignment_fixtures import release_db,seed_baseline,ROOT
from tests.integration.test_assessment_runtime_db import fake,drain,command,T

pytestmark=pytest.mark.integration

@pytest.fixture
def assessed(release_db,monkeypatch,request):
    from tests.historical_specialist import before_retirement

    before_retirement(monkeypatch)
    worker.dispatcher.stop()  # предыдущий owned DB может оставить только ожидающие test tickets
    monkeypatch.setattr(db,'now',lambda c:T)
    with release_db() as c:
        publisher,owner,org,_,_=seed_baseline(c)
        profile=dict(c.execute('SELECT * FROM assessment_personalized_profiles WHERE user_id=%s',(owner,)).fetchone())
        baseline=c.execute("SELECT id FROM assessment_configurations WHERE code='specialist_pilot_v1'").fetchone()['id']
        bank=load_catalog(ROOT/CATALOG_PATH)
        published=specialist_publication.publish(c,publisher=publisher,baseline_configuration_id=baseline,
            role_id=profile['role_profile_version_id'],route=[{'id':i,'version':v} for i,v in bank['cases']],reason='№05 synthetic contract')
        program=dict(c.execute('SELECT * FROM assessment_program_definitions WHERE id=%s',(published['program_id'],)).fetchone())
        role=dict(c.execute('''SELECT v.id,v.version,v.checksum,p.code,v.definition_json->'description'->>'name' AS name
            FROM assessment_role_profile_versions v JOIN assessment_role_profiles p ON p.id=v.role_profile_id WHERE v.id=%s''',(profile['role_profile_version_id'],)).fetchone())
        catalog=catalog_readback(c,published['catalog_db_id']);execution=assignment._execution(program)
        plan={'schema_version':1,'program':{'id':program['id'],'code':program['code'],'version':program['version'],'checksum':program['definition_checksum']},
            'catalog':{'db_id':catalog['id'],'checksum':catalog['manifest_checksum'],'m2_checksum':catalog['manifest']['m2_checksum']},
            'role':role,'profile':{'id':profile['id'],'checksum':profile['checksum'],'content':profile['content_json'],'content_checksum':checksum(profile['content_json']),'sources':{key:profile[key+'_version_id'] for key in ('organization_context','role_profile','user_context')}},
            'route':assignment._route(c,catalog=catalog,execution=execution,role=role),'timing':execution['timing']}
        if getattr(request, 'param', None) == 'v2':
            plan['m6_mechanism'] = m6.m6_input.prompt_package(m6.m6_input.ADDRESSABLE_VERSION)['ref']
        if getattr(request, 'param', None) in {'wire-recovery', 'research-export'}:
            plan['m6_mechanism'] = m6.m6_input.prompt_package(m6.m6_input.FACTUAL_VERSION)['ref']
        if getattr(request, 'param', None) == 'ordinary-observation':
            plan['m6_mechanism'] = m6.m6_input.prompt_package(m6.m6_input.WIRE_RECOVERY_VERSION)['ref']
        if getattr(request, 'param', None) == 'report-limit-recovery':
            from Api.m8_descriptive_report import WIRE_FULL_W02_PACKAGE, load_wire_package

            plan['m8_descriptive_wire'] = load_wire_package(WIRE_FULL_W02_PACKAGE)[1]
        assignment_ref = (program['assignment_ref'] if getattr(request, 'param', None) in {'cabinet', 'report-limit-recovery'}
                          else 'm6-synthetic')
        if getattr(request, 'param', None) == 'research-export':
            from Api.assessment import research
            plan['test_research'] = research.ASSIGNMENT_REF
            assignment_ref = research.ASSIGNMENT_REF
            monkeypatch.setattr(research, 'test_contour', lambda: True)
        aid=c.execute('''INSERT INTO organization_assessment_assignments(organization_id,recipient_user_id,assignment_ref,
            operation_id,request_fingerprint) VALUES(%s,%s,%s,'m6-fixture','m6-fixture') RETURNING id''',
            (org,owner,assignment_ref)).fetchone()['id']
        identity=uuid4()
        c.execute('''INSERT INTO assessments(assessment_id,assignment_id,owner_user_id,program_definition_id,program_checksum,
            catalog_version_id,profile_id,plan_json,plan_checksum,status) VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,'planned')''',
            (identity,aid,owner,program['id'],program['definition_checksum'],published['catalog_db_id'],profile['id'],db.dump(plan),checksum(plan)))
        runtime.prepare(c,identity,owner,at=T)
    drain(release_db)
    with release_db() as c:state=command(c,identity,owner,'start',{'kind':'start'},at=T)
    yield release_db,identity,owner,publisher,state
    worker.dispatcher.stop()


def close_current(assessed,key='submit',text='Это гипотеза. Нужна проверка.'):
    connect,identity,owner,_,_=assessed
    with connect() as c:
        state=runtime.read(c,identity,owner,at=T)
        return command(c,identity,owner,key,{'kind':'submit','expected_revision':state['current_situation']['revision'],'text':text},at=T)


def evaluate(request,job):
    assert job['kind']=='m6_indicator' and job['priority']==3
    source=json.loads(request[1]['content'].split('\n',1)[1])
    turns=[h for h in source['as']['recording']['history'] if h['kind']=='turn' and h['author']=='participant']
    history=source['as']['recording']['history']
    value={'indicator_id':source['target']['indicator_id'],'m2_version':source['target']['m2_version'],
        'outcome':'level','level':'L0','opportunity':{'status':'present','basis':'Controlled contract only','history_ids':[history[0]['id']]},
        'fragments':[],'rationale':'Controlled contract only; not methodological acceptance.'}
    if turns:
        turn=turns[0]
        value.update(level='L2',fragments=[{'turn_id':turn['id'],'start':0,'end':len(turn['text']),'quote':turn['text']}])
    return {'content':json.dumps(value,ensure_ascii=False),'provider':{'controlled':True},'sent':{'messages':request}}


def fanout(connect):
    with connect() as c:m6.fanout_pending(c)


def pairs(connect,provider=evaluate):
    n=0
    while True:
        with connect() as c:
            rows=c.execute("SELECT p.work_id FROM assessment_m6_pairs p JOIN assessment_work w ON w.id=p.work_id WHERE w.state='queued' ORDER BY p.ordinal,p.created_at").fetchall()
            job=next((job for row in rows if (job:=worker.claim(c,row['work_id'],at=T))),None)
        if job is None:return n
        worker.process(connect,job,provider);n+=1
        assert n<200


def test_first_closed_as_is_analyzed_during_second_as_and_is_idempotent(assessed):
    connect,identity,owner,_,initial=assessed
    drain(connect)
    close_current(assessed)
    fanout(connect)
    with connect() as c:
        root=c.execute("SELECT * FROM assessment_work WHERE kind='m6'").fetchone()
        assert root['state']=='completed'
        row=db.assessment(c,identity)
        m6.fanout(c,row,dict(root))
        assert c.execute('SELECT count(*) AS n FROM assessment_m6_pairs').fetchone()['n']==len(row['plan_json']['route'][0]['targets'])
        active=command(c,identity,owner,'next',{'kind':'next'},at=T)
        current_id=active['current_situation']['situation_id'];before=checksum(active['current_situation'])
    seen=[]
    def provider(request,job):
        source=json.loads(request[1]['content'].split('\n',1)[1]);seen.append(source)
        assert source['as']['id']==initial['current_situation']['situation_id'] and source['as']['id']!=current_id
        assert 'user_context' not in source and 'profile' not in source and 'full_name' not in request[1]['content']
        return evaluate(request,job)
    assert pairs(connect,provider)==len(seen)>0
    with connect() as c:
        state=runtime.read(c,identity,owner,at=T)
        assert state['state']=='active' and checksum(state['current_situation'])==before
        packet=m6.collection(c,identity)
        assert packet['accepted_pairs']==packet['expected_pairs'] and not packet['ready_for_total']
        row=c.execute('SELECT * FROM assessment_m6_pairs ORDER BY ordinal LIMIT 1').fetchone()
        assert row['input_json']['criterion']['ref']['definition_checksum']
        with pytest.raises(Exception):
            with c.transaction():c.execute("UPDATE assessment_m6_results SET result_json='{}'")


@pytest.mark.parametrize('registry_recovery',[False,True])
def test_all_nine_have_55_pairs_39_unique_and_spec06_has_five(assessed,monkeypatch,registry_recovery):
    connect,identity,owner,_,_=assessed
    for pos in range(9):
        drain(connect)
        close_current(assessed,key=f'submit-{pos}')
        # Do not consume M6 until collection closes: live advancement never waits for it.
        if pos<8:
            with connect() as c:command(c,identity,owner,f'next-{pos}',{'kind':'next'},at=T)
    fanout(connect)
    with connect() as c:
        counts=c.execute('SELECT count(*) AS pairs,count(DISTINCT indicator_id) AS unique FROM assessment_m6_pairs').fetchone()
        assert dict(counts)=={'pairs':55,'unique':39}
        assert c.execute("SELECT count(*) AS n FROM assessment_m6_pairs p JOIN assessment_situations s USING(situation_id) WHERE s.case_id='CASE.SPEC.06'").fetchone()['n']==5
        assert not m6.collection(c,identity)['ready_for_total']
    if registry_recovery:
        from tests.assessment_incident_fixtures import verify_terminal_m6,verify_result_chain
        verify_terminal_m6(connect,identity,pairs)
        with connect() as c:
            assert m6.collection(c,identity)['accepted_pairs']==55
        verify_result_chain(connect,identity,monkeypatch)
        return
    assert pairs(connect)==55
    with connect() as c:
        packet=m6.collection(c,identity)
        assert packet['ready_for_total'] and packet['accepted_pairs']==55 and len(packet['closed_as'])==9
        assert c.execute('SELECT count(*) AS n FROM assessment_llm_attempts a JOIN assessment_work w ON w.id=a.work_id WHERE w.kind=\'m6_indicator\'').fetchone()['n']==55
        assert len({x['result_json']['result']['indicator_id'] for a in packet['closed_as'] for x in a['records']})==39
    # №07: all nine closed AS reach the existing report service through new Total.
    from Api.assessment import total,report,results
    from tests.assessment_report_fixture import ControlledReportGateway
    from datetime import datetime,timezone
    with connect() as c:
        saved=total.register(c,identity)
        assert saved['results']['partial_result']['plan_completed']
        assert total.register(c,identity)['revision_id']==saved['revision_id']
        queued=c.execute("SELECT id,priority FROM assessment_work WHERE kind='report'").fetchone()
        assert queued['priority']==3
        job=worker.claim(c,queued['id'],at=datetime.now(timezone.utc))
    report.process(connect,job,gateway=ControlledReportGateway())
    with connect() as c:
        published=results.latest_report(c,identity)
        assert published['results_revision_id']==saved['revision_id']
        assert published['c67']['descriptive']['status']=='ready'
        assert c.execute("SELECT to_regclass('m5_cycles') AS relation").fetchone()['relation'] is None
        assert c.execute("SELECT to_regclass('m6_cycle_calculations') AS relation").fetchone()['relation'] is None
        from Api.m8_results import render_pdf
        assert render_pdf(published).startswith(b'%PDF')


def test_bad_quote_retries_only_one_pair_and_keeps_source_and_accepted_records(assessed):
    connect,identity,owner,_,_=assessed
    close_current(assessed);fanout(connect)
    with connect() as c:first=c.execute('SELECT id,input_checksum FROM assessment_m6_pairs ORDER BY ordinal LIMIT 1').fetchone()
    def bad(request,job):
        value=evaluate(request,job)
        if job['payload']['pair_id']==str(first['id']):
            decoded=json.loads(value['content']);decoded['fragments'][0]['quote']='foreign quote';value['content']=json.dumps(decoded)
        return value
    count=pairs(connect,bad)
    with connect() as c:
        ready={str(r['pair_id']):r['result_checksum'] for r in c.execute('SELECT * FROM assessment_m6_results').fetchall()}
        failed=c.execute("SELECT * FROM assessment_work WHERE kind='m6_indicator' AND state='failed'").fetchone()
        assert failed and failed['attempt']==3
        assert count==len(ready)+3
        m6.retry(c,identity,failed['id'])
    assert pairs(connect)==1
    with connect() as c:
        for r in c.execute('SELECT * FROM assessment_m6_results').fetchall():
            if str(r['pair_id']) in ready:assert r['result_checksum']==ready[str(r['pair_id'])]
        assert c.execute('SELECT input_checksum FROM assessment_m6_pairs WHERE id=%s',(first['id'],)).fetchone()['input_checksum']==first['input_checksum']


def test_offline_revalidation_uses_latest_actual_response_without_provider_or_history_change(assessed,monkeypatch):
    from Api.assessment import m6_result
    connect,identity,_,_,_=assessed
    close_current(assessed);fanout(connect)
    native=m6_result.align_fragments
    def old_offsets(value,source):return value,[]
    def incorrect_offsets(request,job):
        value=evaluate(request,job);decoded=json.loads(value['content'])
        decoded['fragments'][0]['end']=900;value['content']=json.dumps(decoded);return value
    monkeypatch.setattr(m6_result,'align_fragments',old_offsets)
    pairs(connect,incorrect_offsets)
    monkeypatch.setattr(m6_result,'align_fragments',native)
    with connect() as c:
        failed=c.execute("SELECT * FROM assessment_work WHERE kind='m6_indicator' AND state='failed' ORDER BY created_at,id LIMIT 1").fetchone()
        pair=m6.pair(c,dict(failed));source=checksum(db.encoded(pair))
        before=c.execute('SELECT * FROM assessment_llm_attempts WHERE work_id=%s ORDER BY created_at,id',(failed['id'],)).fetchall()
        m6.retry(c,identity,failed['id'],revalidate=True)
        job=worker.claim(c,failed['id'],at=T)
    def forbidden(*_):raise AssertionError('No network during revalidation')
    worker.process(connect,job,forbidden)
    with connect() as c:
        assert checksum(db.encoded(m6.pair(c,job)))==source
        attempts=c.execute('SELECT * FROM assessment_llm_attempts WHERE work_id=%s ORDER BY created_at,id',(failed['id'],)).fetchall()
        assert attempts[:-1]==before and attempts[-1]['disposition']=='applied'
        assert attempts[-1]['response_json']['replay']=={'attempt_id':str(before[-1]['id']),'network_call':False}
        result=c.execute('SELECT result_json FROM assessment_m6_results WHERE pair_id=%s',(pair['id'],)).fetchone()['result_json']
        assert result['fragment_alignment'] and result['accepted_response_ref']['attempt_id']==str(before[-1]['id'])
        assert result['result']==json.loads(before[-1]['response_json']['content'])|{'fragments':result['result']['fragments']}


def test_partial_expiry_analyzes_presented_case_but_not_unpresented_prefetch(assessed):
    connect,identity,owner,_,_=assessed
    with connect() as c:
        state=runtime.read(c,identity,owner,at=T+timedelta(hours=3))
        assert state['waiting_for_result']
    fanout(connect);pairs(connect)
    with connect() as c:
        packet=m6.collection(c,identity)
        assert packet['ready_for_total'] and len(packet['closed_as'])==1
        assert c.execute('SELECT count(DISTINCT situation_id) AS n FROM assessment_m6_pairs').fetchone()['n']==1
        assert c.execute("SELECT count(*) AS n FROM assessment_situations WHERE state='cancelled'").fetchone()['n']==1


def test_same_as_pair_order_is_enforced_at_claim(assessed):
    connect,_,_,_,_=assessed
    close_current(assessed);fanout(connect)
    with connect() as c:
        work=c.execute('SELECT work_id FROM assessment_m6_pairs ORDER BY ordinal LIMIT 2').fetchall()
        assert worker.claim(c,work[1]['work_id'],at=T) is None
        assert worker.claim(c,work[0]['work_id'],at=T) is not None
        assert worker.claim(c,work[1]['work_id'],at=T) is None


def test_stock_gateway_uses_one_frozen_wire_request_per_indicator(assessed,monkeypatch):
    from Api.llm.deepseek_gateway import DeepSeekGateway
    from Api.llm.priority import using_priority
    connect,_,_,_,_=assessed
    close_current(assessed);fanout(connect)
    wire=[]
    def urlopen(request,timeout):
        value=json.loads(request.data);wire.append(value)
        content=evaluate(value['messages'],{'kind':'m6_indicator','priority':3})['content']
        class Response:
            def __enter__(self):return self
            def __exit__(self,*args):return None
            def read(self):return json.dumps({'id':'controlled-m6-http','model':'controlled-alias','choices':[{'message':{'content':content},'finish_reason':'stop'}]}).encode()
        return Response()
    monkeypatch.setattr('Api.llm.deepseek_gateway.request.urlopen',urlopen)
    monkeypatch.setattr(worker,'DeepSeekGateway',lambda **kwargs:DeepSeekGateway(api_keys=['synthetic-no-external-call'],**kwargs))
    monkeypatch.setenv('DEEPSEEK_MODEL','must-not-use-current-model')
    def provider(messages,job):
        with using_priority(job['priority']):return worker.dispatcher.provider(messages,job)
    assert pairs(connect,provider)==len(wire)>0
    assert all(value['model']=='deepseek-flash' and value['thinking']=={'type':'disabled'} for value in wire)
    with connect() as c:
        count=c.execute('SELECT count(*) AS n FROM assessment_m6_results').fetchone()['n']
        attempts=c.execute("SELECT a.messages_json,a.response_json FROM assessment_llm_attempts a JOIN assessment_work w ON w.id=a.work_id WHERE w.kind='m6_indicator'").fetchall()
        assert len(attempts)==count==len(wire)
        assert all(a['response_json']['sent']['messages']==a['messages_json'] and a['response_json']['provider']['request_id']=='controlled-m6-http' for a in attempts)


def test_shared_dispatcher_selects_live_then_preparation_then_m6(assessed):
    from Api.llm.priority import PrioritySlots
    connect,identity,owner,_,_=assessed
    drain(connect);close_current(assessed);fanout(connect)
    with connect() as c:
        state=command(c,identity,owner,'next',{'kind':'next'},at=T)
        command(c,identity,owner,'live',{'kind':'turn','expected_revision':0,'text':'Синтетическое уточнение','recipients':['participant']},at=T)
    dispatcher=worker.Dispatcher();dispatcher.slots=PrioritySlots(1)
    priorities=[]
    try:
        for _ in range(4):
            rows=dispatcher.sync(maintenance=False)
            chosen=next(row for row in rows if dispatcher.slots.take(str(row['id'])))
            with connect() as c:job=worker.claim(c,chosen['id'],at=T)
            assert job is not None
            priorities.append(job['priority'])
            def provider(request,job):
                if job['kind']=='dialogue':return {'content':json.dumps({'intent':'continue','basis':[],'events':[],'respondents':[],'state':{}})}
                if job['kind']=='m6_indicator':return evaluate(request,job)
                return fake(request,job)
            worker.process(connect,job,provider)
            dispatcher.sync(maintenance=False)
            dispatcher.slots.release()
        assert priorities==[1,2,2,3]
    finally:dispatcher.stop()


def test_late_old_claim_cannot_duplicate_or_replace_accepted_pair(assessed):
    connect,_,_,_,_=assessed
    close_current(assessed);fanout(connect)
    with connect() as c:
        work_id=c.execute('SELECT work_id FROM assessment_m6_pairs ORDER BY ordinal LIMIT 1').fetchone()['work_id']
        first=worker.claim(c,work_id,at=T)
    def late(request,job):
        with connect() as c:
            c.execute("UPDATE assessment_work SET state='queued' WHERE id=%s",(work_id,))
            recovered=worker.claim(c,work_id,at=T)
        assert recovered['attempt_token']!=job['attempt_token']
        worker.process(connect,recovered,evaluate)
        return evaluate(request,job)
    worker.process(connect,first,late)
    with connect() as c:
        assert c.execute('SELECT count(*) AS n FROM assessment_m6_results').fetchone()['n']==1
        attempts=c.execute('SELECT disposition FROM assessment_llm_attempts WHERE work_id=%s ORDER BY created_at',(work_id,)).fetchall()
        assert [x['disposition'] for x in attempts]==['applied','discarded']


def test_m6_http_requires_superadmin_and_retired_writers_stay_absent(assessed,monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from Api import routes,auth_service,web_session_service as sessions
    from Api.assessment.routes import router
    from Api.config import settings
    from Api.org_access import LOCAL_SUPERADMIN_EMAIL
    connect,identity,owner,publisher,_=assessed
    monkeypatch.setattr(settings,'superadmin_emails_raw',LOCAL_SUPERADMIN_EMAIL)
    monkeypatch.setattr(worker.dispatcher,'notify',lambda:None)
    for module in (routes,sessions,auth_service):monkeypatch.setattr(module,'get_connection',connect)
    auth_service.auth_service.ensure_schema();sessions.web_session_service.ensure_schema()
    app=FastAPI();app.include_router(routes.router);app.include_router(router)
    close_current(assessed);fanout(connect)
    def broken(request,job):raise TimeoutError('synthetic-no-provider')
    pairs(connect,broken)
    with connect() as c:work=c.execute("SELECT id FROM assessment_work WHERE kind='m6_indicator' AND state='failed' ORDER BY created_at LIMIT 1").fetchone()['id']
    with TestClient(app) as client:
        url=f'/users/assessment/{identity}/m6'
        assert client.get(url).status_code==401
        client.cookies.set(routes.SESSION_COOKIE_NAME,sessions.web_session_service.create_session(owner))
        assert client.get(url).status_code==403
        assert client.post(url+f'/{work}/retry').status_code==403
        client.cookies.set(routes.SESSION_COOKIE_NAME,sessions.web_session_service.create_session(publisher))
        packet=client.get(url)
        assert packet.status_code==200,packet.text
        assert packet.json()['accepted_pairs']==0 and not packet.json()['ready_for_total']
        assert client.post(url+f'/{work}/retry').status_code==200
        for path in ['/users/admin/m6-evidence/requests','/users/admin/m6-assessments/requests',
                     f'/users/admin/m6-cycles/{identity}/substantive-calculations',f'/users/{owner}/assessment/1/analysis-retry',
                     '/users/admin/assessment-shadow-batches']:
            response=client.post(path,json={})
            assert response.status_code in {404,405},(path,response.text)


def test_terminal_m6_pairs_share_one_registry_issue_through_retry_and_resolution(assessed):
    connect,identity,owner,_,_=assessed
    close_current(assessed)
    with connect() as c:
        command(c,identity,owner,'next',{'kind':'next'},at=T)
    drain(connect)
    close_current(assessed,key='submit-second')
    fanout(connect)
    with connect() as c:
        row=db.assessment(c,identity)
        organization=row['organization_id']
        bad_ids=[p['work_id'] for p in c.execute(
            """SELECT p.work_id FROM assessment_m6_pairs p JOIN assessment_situations s USING(situation_id)
            WHERE p.ordinal=0 ORDER BY s.position""").fetchall()]
        assert len(bad_ids)==2
        first=worker.claim(c,bad_ids[0],at=T)
        saved=c.execute("SELECT final_checksum FROM assessment_situations WHERE state='closed' ORDER BY position").fetchall()

    def malformed(request,job):
        if job['id'] not in bad_ids:
            return evaluate(request,job)
        value=evaluate(request,job)
        decoded=json.loads(value['content'])
        decoded['fragments'][0].update(end=0,quote='')
        value['content']=json.dumps(decoded)
        return value

    worker.process(connect,first,malformed)
    with connect() as c:
        assert support_preparation.list_failures(c,organization_id=organization)['items']==[]
    pairs(connect,malformed)
    with connect() as c:
        problems.reconcile(c)
        active=support_preparation.list_failures(c,organization_id=organization)['items']
        issue,=active
        ref=issue['reference']
        assert issue['outcome']=='failed' and issue['active'] and issue['stage_label']=='М6'
        assert support_preparation.list_failures(c,organization_id=organization+1)['items']==[]
        detail=support_preparation.read(c,ref)
        assert detail['receipt']['source_checksum']==saved[0]['final_checksum']
        evidence=detail['finding']['evidence']['work']
        assert [x['work_id'] for x in evidence]==[str(x) for x in bad_ids]
        assert {x['error_code'] for x in evidence}=={'M6_OUTPUT_SCHEMA_INVALID'}
        assert all(x['indicator_id'] for x in evidence)
        assert len({x['situation_id'] for x in evidence})==2
        approved=c.execute("SELECT pair_id,result_checksum FROM assessment_m6_results ORDER BY pair_id").fetchall()
        m6.retry(c,identity,bad_ids[0])
        problems.reconcile(c)
        assert support_preparation.list_failures(c,organization_id=organization)['items'][0]['outcome']=='failed'
        m6.retry(c,identity,bad_ids[1])
        problems.reconcile(c)
        assert support_preparation.list_failures(c,organization_id=organization)['items'][0]['outcome']=='recovering'
    assert pairs(connect)==2
    with connect() as c:
        problems.reconcile(c)
        assert support_preparation.list_failures(c,organization_id=organization)['items']==[]
        restored,=support_preparation.list_failures(c,organization_id=organization,history=True)['items']
        assert restored['reference']==ref and restored['outcome']=='resolved' and not restored['active']
        assert restored['status']=='alarm'  # Existing history renderer uses the alarm detail contract.
        detail=support_preparation.read(c,ref)
        assert detail['history'][0]['outcome']=='failed'
        assert detail['history'][-1]['outcome']=='resolved'
        assert c.execute("SELECT final_checksum FROM assessment_situations WHERE state='closed' ORDER BY position").fetchall()==saved
        for record in approved:
            assert c.execute("SELECT result_checksum FROM assessment_m6_results WHERE pair_id=%s",
                             (record['pair_id'],)).fetchone()['result_checksum']==record['result_checksum']


def test_terminal_m6_root_is_durable_and_its_private_error_is_not_projected(assessed,monkeypatch):
    connect,identity,_,_,_=assessed
    close_current(assessed)
    resolve=m6.m6_input.resolve_criteria

    def broken(*args):
        raise ValueError('synthetic private diagnostic')

    monkeypatch.setattr(m6.m6_input,'resolve_criteria',broken)
    fanout(connect)
    with connect() as c:
        row=db.assessment(c,identity)
        organization=row['organization_id']
        failed=c.execute("SELECT id,state FROM assessment_work WHERE kind='m6'").fetchone()
        assert failed['state']=='failed'
        assert c.execute("SELECT revision,delivered_revision FROM assessment_problem_outbox").fetchone()=={
            'revision':1,'delivered_revision':0}
    with connect() as c:
        c.execute("CREATE FUNCTION fail_m6_alarm() RETURNS trigger AS $$ BEGIN RAISE EXCEPTION 'synthetic delivery failure'; END $$ LANGUAGE plpgsql")
        c.execute("CREATE TRIGGER fail_m6_alarm BEFORE INSERT OR UPDATE ON preparation_observations FOR EACH ROW WHEN(NEW.kind='assessment_case') EXECUTE FUNCTION fail_m6_alarm()")
        problems.reconcile(c)
        assert c.execute("SELECT delivered_revision,last_error FROM assessment_problem_outbox").fetchone()=={
            'delivered_revision':0,'last_error':'RaiseException'}
    with connect() as c:
        assert support_preparation.list_failures(c,organization_id=organization)['items']==[]
        c.execute("DROP TRIGGER fail_m6_alarm ON preparation_observations")
        problems.reconcile(c)
        problems.reconcile(c)
        issue,=support_preparation.list_failures(c,organization_id=organization)['items']
        detail=support_preparation.read(c,issue['reference'])
        screen=detail['finding']['evidence']['work']
        assert len(screen)==1 and screen[0]['work_id']==str(failed['id'])
        assert screen[0]['error_code']=='M6_PROCESSING_FAILED'
        assert screen[0]['indicator_id'] is None
        assert 'synthetic private diagnostic' not in json.dumps(detail,ensure_ascii=False)
        m6.retry(c,identity,failed['id'])
    monkeypatch.setattr(m6.m6_input,'resolve_criteria',resolve)
    fanout(connect)
    with connect() as c:
        problems.reconcile(c)
        resolved,=support_preparation.list_failures(c,organization_id=organization,history=True)['items']
        assert resolved['reference']==issue['reference']
        payload,=c.execute("SELECT input_json FROM assessment_m6_pairs ORDER BY ordinal LIMIT 1").fetchone().values()
        assert all(item['phase']!='m6' for item in payload['as']['recording']['problems'])


def evaluate_v2(request,job):
    original_fields=json.loads(request[1]['content'].splitlines()[-1])
    legacy_request=[request[0],{'role':'user','content':'fixture\n'+json.dumps(original_fields)}]
    response=evaluate(legacy_request,job)
    result=json.loads(response['content'])
    result.pop('indicator_id')
    result.pop('m2_version')
    for fragment in result['fragments']:
        fragment.pop('start')
        fragment.pop('end')
    return {'content':json.dumps(result,ensure_ascii=False),'sent':{'messages':request}}


@pytest.mark.parametrize('assessed',['v2'],indirect=True)
def test_m6_v2_provider_backoff_then_one_addressable_repair(assessed):
    from Api.llm.contracts import LlmGatewayError
    connect,identity,_,_,_=assessed
    close_current(assessed)
    fanout(connect)
    with connect() as c:
        first=c.execute("SELECT id,work_id,input_checksum FROM assessment_m6_pairs WHERE ordinal=0").fetchone()
        job=worker.claim(c,first['work_id'],at=T)
    calls=[]

    def provider(request,job):
        calls.append(request)
        if len(calls)==1:
            raise LlmGatewayError('synthetic timeout',sent={},provider={'transport_attempts':[{'outcome':'timeout'}]})
        reply=evaluate_v2(request,job)
        if len(calls)==2:
            value=json.loads(reply['content'])
            value['fragments'][0]['quote']=''
            reply['content']=json.dumps(value)
        return reply

    worker.process(connect,job,provider)
    with connect() as c:
        assert worker.claim(c,first['work_id'],at=T) is None
        job=worker.claim(c,first['work_id'],at=T+timedelta(seconds=2))
    worker.process(connect,job,provider)
    assert calls[0]==calls[1]
    with connect() as c:
        job=worker.claim(c,first['work_id'],at=T+timedelta(seconds=2))
    worker.process(connect,job,provider)
    assert calls[2][:2]==calls[1]
    repair=json.loads(calls[2][2]['content'].splitlines()[-1])
    assert repair['feedback']['issues'][0]['path']==['fragments',0,'quote']
    assert json.loads(repair['previous_output'])['fragments'][0]['quote']==''
    assert pairs(connect,evaluate_v2)>0
    with connect() as c:
        result=c.execute("SELECT result_json FROM assessment_m6_results WHERE pair_id=%s",(first['id'],)).fetchone()['result_json']
        assert result['contract']=='assessment-m6-result/1'
        assert result['mechanism_ref']['version']=='2.0.0'
        assert result['result']['level']=='L2'
        assert result['result']['fragments'][0]['start']==0
        assert result['input_checksum']==first['input_checksum']
        assert c.execute("SELECT count(*) AS n FROM assessment_llm_attempts WHERE work_id=%s",(first['work_id'],)).fetchone()['n']==3


@pytest.mark.parametrize('assessed',['v2'],indirect=True)
def test_m6_v2_repeated_schema_failure_goes_to_registry_without_third_call(assessed):
    connect,identity,_,_,_=assessed
    close_current(assessed)
    fanout(connect)
    with connect() as c:
        first=c.execute("SELECT work_id FROM assessment_m6_pairs WHERE ordinal=0").fetchone()['work_id']

    def provider(request,job):
        return {'content':'{}'} if job['id']==first else evaluate_v2(request,job)

    pairs(connect,provider)
    with connect() as c:
        attempts=c.execute("SELECT disposition FROM assessment_llm_attempts WHERE work_id=%s",(first,)).fetchall()
        assert attempts==[{'disposition':'rejected'},{'disposition':'rejected'}]
        problems.reconcile(c)
        problem,=support_preparation.list_failures(c)['items']
        assert problem['stage_label']=='М6'
        assert c.execute("SELECT state FROM assessment_work WHERE id=%s",(first,)).fetchone()['state']=='failed'


def test_discovers_legacy_terminal_m6_and_restores_three_case_report(assessed, monkeypatch):
    from datetime import datetime, timezone

    from Api.assessment import report, results, total
    from tests.assessment_report_fixture import ControlledReportGateway

    connect, identity, owner, _, _ = assessed
    for position in range(3):
        if position:
            with connect() as c:
                command(c, identity, owner, f'legacy-next-{position}', {'kind': 'next'}, at=T)
            drain(connect)
        close_current(assessed, key=f'legacy-submit-{position}')
    with connect() as c:
        command(c, identity, owner, 'legacy-finish', {'kind': 'finish'}, at=T)
    fanout(connect)
    with connect() as c:
        terminal = c.execute("""SELECT p.work_id FROM assessment_m6_pairs p
            JOIN assessment_situations s USING (situation_id)
            ORDER BY p.ordinal,s.position LIMIT 7""").fetchall()
        terminal_ids = {row['work_id'] for row in terminal}
        assert len(terminal_ids) == 7

    def incomplete_quote(request, job):
        value = evaluate(request, job)
        if job['id'] in terminal_ids:
            decoded = json.loads(value['content'])
            decoded['fragments'][0].update(end=0, quote='')
            value['content'] = json.dumps(decoded)
        return value

    # Execute ordinary work and retries with the old absence of a terminal producer.
    with monkeypatch.context() as legacy:
        legacy.setattr(problems, 'update_m6', lambda *_args, **_kwargs: None)
        pairs(connect, incomplete_quote)
    with connect() as c:
        baseline = m6.collection(c, identity)
        row = db.assessment(c, identity)
        assert not row['plan_json'].get('m6_mechanism')
        assert baseline['expected_pairs'] == 22 and baseline['accepted_pairs'] == 15
        accepted = c.execute("SELECT pair_id,result_checksum FROM assessment_m6_results ORDER BY pair_id").fetchall()
        assert c.execute("SELECT count(*) AS n FROM assessment_problem_outbox").fetchone()['n'] == 0
        problems.reconcile(c)
        issues = support_preparation.list_failures(c, organization_id=row['organization_id'])['items']
        issue, = [item for item in issues if item['stage_label'] == 'М6']
        evidence = support_preparation.read(c, issue['reference'])['finding']['evidence']['work']
        assert {item['work_id'] for item in evidence} == {str(work) for work in terminal_ids}
        for work in terminal_ids:
            m6.retry(c, identity, work)
        problems.reconcile(c)
        recovering = support_preparation.read(c, issue['reference'])
        assert recovering['outcome'] == 'recovering'

    assert pairs(connect) == 7
    with connect() as c:
        restored = m6.collection(c, identity)
        for key in ('plan_checksum', 'collection_checksum'):
            assert restored[key] == baseline[key]
        assert [item['source_checksum'] for item in restored['closed_as']] == [
            item['source_checksum'] for item in baseline['closed_as']]
        assert restored['accepted_pairs'] == 22 and len(restored['closed_as']) == 3
        assert all(c.execute("SELECT result_checksum FROM assessment_m6_results WHERE pair_id=%s",
                             (item['pair_id'],)).fetchone()['result_checksum'] == item['result_checksum']
                   for item in accepted)
        problems.reconcile(c)
        detail = support_preparation.read(c, issue['reference'])
        assert detail['outcome'] == 'resolved'
        assert [item['outcome'] for item in detail['history']][0] == 'failed'
        assert c.execute("SELECT count(*) AS n FROM assessment_problem_outbox").fetchone()['n'] == 1
        calculation = total.register(c, identity)
        assert not calculation['results']['partial_result']['plan_completed']
        queued = c.execute("SELECT id FROM assessment_work WHERE kind='report'").fetchone()['id']
        job = worker.claim(c, queued, at=datetime.now(timezone.utc))
    report.process(connect, job, gateway=ControlledReportGateway())
    with connect() as c:
        published = results.latest_report(c, identity)
        assert published['results_revision_id'] == calculation['revision_id']
        assert published['c67']['descriptive']['status'] == 'ready'
        from Api.m8_results import render_pdf
        assert render_pdf(published).startswith(b'%PDF')


def evaluate_linked(request, job):
    source = json.loads(request[1]['content'].splitlines()[-1])
    history = source['as']['recording']['history']
    fragment_id, _ = source['participant_fragments'][0]['fragments'][0]
    value = {
        'decision': 'L1',
        'opportunity': {'status': 'present', 'basis': 'Controlled response', 'history_ids': [history[0]['id']]},
        'fragments': [{'fragment_id': fragment_id}],
        'rationale': 'Controlled response',
        'action_proof': {'manifestation': 'performed', 'object_identified': True},
    }
    return {'content': json.dumps(value, ensure_ascii=False), 'sent': {'messages': request}}


@pytest.mark.parametrize('assessed', ['wire-recovery'], indirect=True)
@pytest.mark.parametrize('first,second,expected_error', [
    ('syntax', 'valid', None),
    ('truncated', 'valid', None),
    ('empty', 'valid', None),
    ('syntax', 'semantic', 'M6_ACTION_UNSUPPORTED'),
    ('structure', 'valid', None),
    ('structure', 'detached_property', None),
    ('syntax', 'syntax', 'M6_OUTPUT_JSON_INVALID'),
])
def test_m6_wire_recovery_uses_persisted_feedback_and_one_correction(assessed, first, second, expected_error):
    from Api.llm.contracts import LlmGatewayError
    from tests.assessment_incident_fixtures import active

    connect, identity, _, _, _ = assessed
    close_current(assessed)
    fanout(connect)
    with connect() as c:
        work_id = c.execute("SELECT work_id FROM assessment_m6_pairs WHERE ordinal=0").fetchone()['work_id']

    seen = []
    def provider(request, job):
        raw = evaluate_linked(request, job)
        value = json.loads(raw['content'])
        stage = (first, second)[len(seen)]
        seen.append(request)
        if stage == 'syntax':
            raw['content'] = '{"decision":'
        elif stage in {'truncated', 'empty'}:
            truncated = stage == 'truncated'
            raise LlmGatewayError('Controlled response', sent=raw['sent'], response_content='{"decision":' if truncated else '',
                provider={'finish_reason': 'length' if truncated else 'stop', 'http_status': 200,
                          'transport_attempts': [{'outcome': 'truncated' if truncated else 'empty_response'}]})
        elif stage == 'structure':
            del value['decision']
            raw['content'] = json.dumps(value)
        elif stage == 'semantic':
            value['action_proof']['manifestation'] = 'intention'
            raw['content'] = json.dumps(value)
        elif stage == 'detached_property':
            proof = value.pop('action_proof')
            raw['content'] = json.dumps(value) + ',' + json.dumps({'action_proof': proof})[1:]
        return raw

    for n in range(2):
        # Между попытками новый claim и новое соединение, как у перезапущенного воркера.
        with connect() as c:
            job = worker.claim(c, work_id, at=T)
        assert job['attempt'] == n + 1
        worker.process(connect, job, provider)
    assert seen[0] == seen[1][:2]
    repair = json.loads(seen[1][2]['content'].splitlines()[-1])
    assert repair['feedback']['class'] == 'response'
    assert repair['previous_decision'] is None
    with connect() as c:
        row = c.execute("SELECT state,error_code FROM assessment_work WHERE id=%s", (work_id,)).fetchone()
        traces = c.execute("""SELECT disposition,response_json FROM assessment_llm_attempts
            WHERE work_id=%s ORDER BY created_at,id""", (work_id,)).fetchall()
        assert len(traces) == 2
        assert traces[0]['disposition'] == 'rejected'
        if first in {'truncated', 'empty'}:
            assert traces[0]['response_json']['provider']['http_status'] == 200
        if first == 'structure':
            assert traces[0]['response_json']['m6_feedback']['issues'][0]['path'] == ['decision']
        if second == 'detached_property':
            assert traces[1]['response_json']['wire_normalization'][-1]['kind'] == 'reattached_final_property'
        assert worker.claim(c, work_id, at=T) is None
        if expected_error:
            assert row == {'state': 'failed', 'error_code': expected_error}
            issue = active(c, identity, 'М6')
            assert issue['outcome'] == 'failed'
            if second == 'semantic':
                assert traces[1]['response_json']['m6_feedback']['class'] == 'reassessment'
            m6.retry(c, identity, work_id)
            assert active(c, identity, 'М6')['outcome'] == 'recovering'
            reopened = worker.claim(c, work_id, at=T)
            assert reopened
        else:
            assert row == {'state': 'completed', 'error_code': None}
    if expected_error:
        worker.process(connect, reopened, evaluate_linked)
    worker.process(connect, reopened if expected_error else job, evaluate_linked)
    with connect() as c:
        assert c.execute("""SELECT count(*) AS n FROM assessment_m6_results r JOIN assessment_m6_pairs p
            ON p.id=r.pair_id WHERE p.work_id=%s""", (work_id,)).fetchone()['n'] == 1
        if expected_error:
            problems.reconcile(c)
            assert support_preparation.read(c, issue['reference'])['outcome'] == 'resolved'


@pytest.mark.parametrize('assessed', ['wire-recovery'], indirect=True)
def test_m6_restores_last_of_55_and_renders_full_report(assessed):
    from Api import m8_results
    from Api.assessment import report, results, total
    from tests.assessment_incident_fixtures import active
    from tests.assessment_report_fixture import ControlledReportGateway

    connect, identity, owner, _, _ = assessed
    for pos in range(9):
        drain(connect)
        close_current(assessed, key=f'submit-wire-{pos}')
        if pos < 8:
            with connect() as c:
                command(c, identity, owner, f'next-wire-{pos}', {'kind': 'next'}, at=T)
    fanout(connect)
    with connect() as c:
        target = c.execute("""SELECT p.work_id FROM assessment_m6_pairs p
            JOIN assessment_situations s USING(situation_id)
            WHERE s.case_id='CASE.SPEC.07' AND p.indicator_id='K3.I06'""").fetchone()['work_id']

    def provider(request, job):
        if job['id'] == target:
            return {'content': '{"decision":'}
        return evaluate_linked(request, job)

    assert pairs(connect, provider) == 56
    with connect() as c:
        before = m6.collection(c, identity)
        assert before['accepted_pairs'] == 54 and not before['ready_for_total']
        old = c.execute('SELECT pair_id,result_checksum FROM assessment_m6_results ORDER BY pair_id').fetchall()
        assert len(old) == 54 and total.register(c, identity) is None
        issue = active(c, identity, 'М6')
        m6.retry(c, identity, target)
        assert active(c, identity, 'М6')['outcome'] == 'recovering'
    assert pairs(connect, evaluate_linked) == 1
    with connect() as c:
        after = m6.collection(c, identity)
        assert after['accepted_pairs'] == 55 and after['ready_for_total']
        assert [x['source_checksum'] for x in before['closed_as']] == [x['source_checksum'] for x in after['closed_as']]
        current = {x['pair_id']: x['result_checksum'] for x in
                   c.execute('SELECT pair_id,result_checksum FROM assessment_m6_results').fetchall()}
        assert len(current) == 55 and all(current[x['pair_id']] == x['result_checksum'] for x in old)
        problems.reconcile(c)
        assert support_preparation.read(c, issue['reference'])['outcome'] == 'resolved'
        saved = total.register(c, identity)
        assert saved['results']['partial_result']['plan_completed']
        assert any(item['score'] for item in saved['results']['indicator_contributions'])
        at = c.execute('SELECT clock_timestamp() AS now').fetchone()['now']
        job_id = c.execute("SELECT id FROM assessment_work WHERE kind='report'").fetchone()['id']
        job = worker.claim(c, job_id, at=at)
    report.process(connect, job, gateway=ControlledReportGateway())
    with connect() as c:
        full = results.latest_report(c, identity)
        assert full['results_revision_id'] == saved['revision_id']
        assert full['c67']['descriptive']['status'] == 'ready'
        assert m8_results.render_pdf(full).startswith(b'%PDF')
        assert c.execute("SELECT count(*) AS n FROM assessment_work WHERE state IN ('queued','running')").fetchone()['n'] == 0


@pytest.mark.parametrize('assessed', ['ordinary-observation'], indirect=True)
def test_ordinary_observation_fanout_does_not_wait_for_collection_closed(assessed):
    connect, identity, _, _, _ = assessed
    close_current(assessed, text='Синтетический рабочий ответ')
    fanout(connect)
    with connect() as c:
        assert db.assessment(c, identity)['status'] != 'collection_closed'
        inputs = c.execute('SELECT input_json FROM assessment_m6_pairs WHERE assessment_id=%s',
                           (identity,)).fetchall()
        assert inputs
        assert all('observation' in row['input_json'] and 'test_research' not in row['input_json']
                   for row in inputs)


@pytest.mark.parametrize('assessed',['research-export'],indirect=True)
def test_owner_export_after_m6_and_m8_failures(assessed,monkeypatch):
    from io import BytesIO
    from types import SimpleNamespace
    from zipfile import ZipFile
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from Api import routes as web, database
    from Api.assessment import routes, research

    connect,identity,owner,other,_=assessed
    app=FastAPI()
    app.include_router(routes.router)
    client=TestClient(app)
    monkeypatch.setattr(database,'get_connection',connect)
    monkeypatch.setattr(web.web_session_service,'get_user_by_token',lambda token:SimpleNamespace(id=owner if token=='mine' else other))
    url=f'/users/assessment/{identity}/research-export'
    session={web.SESSION_COOKIE_NAME:'mine'}
    assert client.get(url,cookies=session).status_code==409
    drain(connect)
    close_current(assessed,text='Синтетический рабочий ответ')
    fanout(connect)
    with connect() as c:
        assert not c.execute('SELECT 1 FROM assessment_m6_pairs').fetchone()
        held_root = c.execute("SELECT id,state FROM assessment_work WHERE kind='m6'").fetchone()
        assert held_root['state'] == 'queued'
        assert research.closed_owner_entry(c, owner) is None
        command(c,identity,owner,'next',{'kind':'next'},at=T)
    close_current(assessed,key='submit-next',text='Синтетический ответ с M03')
    with connect() as c:
        runtime.close_collection(c,db.assessment(c,identity),T,'explicit_finish')
    fanout(connect)
    with connect() as c:
        root = c.execute('SELECT state FROM assessment_work WHERE id=%s', (held_root['id'],)).fetchone()
        assert root['state'] == 'completed'
        inputs = c.execute('SELECT input_json FROM assessment_m6_pairs').fetchall()
        assert inputs and all('test_research' not in item['input_json'] for item in inputs)
        failed_id=c.execute("SELECT work_id FROM assessment_m6_pairs ORDER BY ordinal LIMIT 1").fetchone()['work_id']

    def controlled_provider(request, job):
        if job['id']==failed_id:
            from Api.llm.contracts import LlmGatewayError
            raise LlmGatewayError('M6_RESEARCH_INPUT_MISMATCH',sent={'input_audit':{'status':'invalid'}},provider={})
        return evaluate_linked(request,job)

    assert pairs(connect,controlled_provider)>1
    with connect() as c:
        assert not m6.collection(c,identity)['ready_for_total']
        assert research.closed_owner_entry(c, owner)['assessment_id'] == str(identity)
        assert research.closed_owner_entry(c, other) is None
        # Имитация отказов под owned БД. Результаты реальных оценок неизменяемы.
        report=db.enqueue(c,db.assessment(c,identity),kind='report',key='research-test-report',payload={})
        c.execute("UPDATE assessment_work SET state='failed',error_code='M8_TEST_FAILURE' WHERE id=%s",(report['id'],))
    assert client.get(url,cookies={web.SESSION_COOKIE_NAME:'other'}).status_code==404
    response=client.get(url,cookies=session)
    assert response.status_code==200 and response.headers['cache-control']=='private, no-store'
    with ZipFile(BytesIO(response.content)) as bundle:
        raw=json.loads(bundle.read('research.json'))
        page=bundle.read('research.html').decode()
    assert 'Синтетический рабочий ответ' in page and 'Синтетический ответ с M03' in page
    second=raw['situations'][1]
    material=next(event['material'] for event in second['events'] if (event.get('material') or {}).get('material_id')=='M03')
    assert material['text'] and any(p['accepted'] for p in second['pairs'])
    assert any(p['error_code']=='M6_RESEARCH_INPUT_MISMATCH' for p in raw['situations'][0]['pairs'])
    assert all(not case['scene'] for case in raw['situations'][2:])
