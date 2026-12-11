"""№05: опубликованный М2/паспорта, один controlled ответ на пару, owned test БД."""
from datetime import timedelta
import json
from uuid import uuid4
import pytest
from Api import specialist_publication
from Api.assessment import assignment, runtime, storage as db, worker, m6
from Api.m5_case_runtime import checksum
from Api.m5_catalog_integrity import catalog_readback
from Api.m5_specialist_passport_catalog import CATALOG_PATH,load_catalog
from tests.assessment_assignment_fixtures import release_db,seed_baseline,ROOT
from tests.integration.test_assessment_runtime_db import fake,drain,command,T

pytestmark=pytest.mark.integration

@pytest.fixture
def assessed(release_db,monkeypatch):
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
        aid=c.execute('''INSERT INTO organization_assessment_assignments(organization_id,recipient_user_id,assignment_ref,
            operation_id,request_fingerprint) VALUES(%s,%s,'m6-synthetic','m6-fixture','m6-fixture') RETURNING id''',(org,owner)).fetchone()['id']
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


def test_all_nine_have_55_pairs_39_unique_and_spec06_has_five(assessed):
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
        assert c.execute('SELECT count(*) AS n FROM m5_cycles').fetchone()['n']==0
        assert c.execute('SELECT count(*) AS n FROM m6_cycle_calculations').fetchone()['n']==0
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
