"""Управляемый provider; изолированные test/pytest БД, без внешнего LLM."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from Api.assessment import runtime, storage as db, worker, problems
from Api.m5_case_runtime import checksum
from tests.assessment_assignment_fixtures import release_db, seed_baseline
from tests.unit.test_assessment_case_contract import plan, candidate
from tests.unit.test_m5_specialist_passport_preparation import CASES

pytestmark=pytest.mark.integration
T=datetime(2026,12,11,10,tzinfo=timezone.utc)

@pytest.fixture
def assigned(release_db,monkeypatch,request):
    monkeypatch.setattr(db,"now",lambda c:T)
    with release_db() as c:
        publisher,owner,org,program,_=seed_baseline(c)
        profile=c.execute('SELECT id FROM assessment_personalized_profiles WHERE user_id=%s',(owner,)).fetchone()['id']
        assignment=c.execute('''INSERT INTO organization_assessment_assignments(organization_id,recipient_user_id,assignment_ref,
            operation_id,request_fingerprint) VALUES(%s,%s,'synthetic-runtime','synthetic','synthetic') RETURNING id''',(org,owner)).fetchone()['id']
        frozen=plan();frozen['timing']={'time_budget_seconds':7200,'calendar_window_seconds':259200}
        frozen['route']=[]
        for case_id,version,*_ in CASES:frozen['route'].extend(plan(case_id,version)['route'])
        if getattr(request,'param',None):frozen['route']=[x for x in frozen['route'] if x['case']['id']==request.param]
        identity=uuid4()
        c.execute('''INSERT INTO assessments(assessment_id,assignment_id,owner_user_id,program_definition_id,program_checksum,
            catalog_version_id,profile_id,plan_json,plan_checksum,status) VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,'planned')''',
            (identity,assignment,owner,program['id'],program['definition_checksum'],program['catalog_version_id'],profile,db.dump(frozen),checksum(frozen)))
    return release_db,identity,owner,publisher


def fake(request,job):
    payload=json.loads(request[0]['content'])
    if job['kind']=='prepare':
        source={'spec':payload['spec']};value=candidate(source)
    elif job['kind']=='review':value={'working_material':True,'checks':dict.fromkeys(['role','coherence','independent_action','mechanics'],True),'issues':[]}
    else:raise AssertionError(job['kind'])
    return {'content':json.dumps(value,ensure_ascii=False),'provider':{'controlled':True},'sent':{'messages':request}}


def drain(connect,*,provider=fake,at=T):
    count=0
    while True:
        with connect() as c:
            row=c.execute("SELECT id FROM assessment_work WHERE state='queued' AND kind<>'m6' ORDER BY priority,created_at,id LIMIT 1").fetchone()
            job=worker.claim(c,row['id'],at=at) if row else None
        if not job:return count
        worker.process(connect,job,provider,at=at);count+=1
        assert count<80


def open_first(assigned):
    connect,identity,owner,_=assigned
    with connect() as c:assert runtime.prepare(c,identity,owner,at=T)['state']=='preparing'
    assert drain(connect)==2
    with connect() as c:
        return runtime.command(c,identity,owner,'start',{'kind':'start'},at=T)


def test_all_nine_passports_close_once_and_advance_independently_of_m6(assigned):
    connect,identity,owner,_=assigned
    state=open_first(assigned)
    for position in range(9):
        assert state['state']=='active' and state['position']==position
        situation=state['current_situation'];assert situation['history'] and situation['materials']
        drain(connect,at=T+timedelta(seconds=position*10))
        request={'kind':'submit','expected_revision':0,'text':'Синтетический неполный итог','recipients':['participant']}
        with connect() as c:
            result=runtime.command(c,identity,owner,f'submit-{position}',request,at=T+timedelta(seconds=position*10+1))
            assert runtime.command(c,identity,owner,f'submit-{position}',request,at=T+timedelta(seconds=999))==result
            assert c.execute("SELECT count(*) AS n FROM assessment_work WHERE kind='m6'").fetchone()['n']==position+1
            closed=c.execute('SELECT final_json,final_checksum FROM assessment_situations WHERE situation_id=%s',(situation['situation_id'],)).fetchone()
            assert checksum(closed['final_json'])==closed['final_checksum']
        if position<8:
            with connect() as c:state=runtime.command(c,identity,owner,f'next-{position}',{'kind':'next'},at=T+timedelta(seconds=(position+1)*10))
    assert result['waiting_for_result']
    with connect() as c:
        row=db.assessment(c,identity)
        assert len(row['collection_json']['presented'])==9
        assert len(row['collection_json']['plan']['route'])==9
        assert row['elapsed_seconds']==9
        assert c.execute('SELECT count(*) AS n FROM assessment_llm_attempts').fetchone()['n']==18
        assert c.execute("SELECT 1 FROM assessment_work WHERE kind='m6' AND state<>'queued'").fetchone() is None


def test_absence_draft_and_expiry_close_partial_same_as_cancel_prefetch(assigned):
    connect,identity,owner,_=assigned
    state=open_first(assigned);sid=state['current_situation']['situation_id']
    with connect() as c:
        runtime.draft(c,identity,owner,sid,value={'expected_version':0,'text':'Частичный черновик','recipients':['participant']},at=T)
        reentry=runtime.read(c,identity,owner,at=T+timedelta(minutes=10))
        assert reentry['remaining_seconds']==6600 and reentry['current_situation']['situation_id']==sid
        assert reentry['current_situation']['draft']['text']=='Частичный черновик'
        ended=runtime.read(c,identity,owner,at=T+timedelta(hours=3))
        assert ended['waiting_for_result'] and ended['close_reason']=='time_budget'
        row=db.assessment(c,identity)
        assert row['closed_at']==T+timedelta(hours=2)
        assert len(row['collection_json']['presented'])==1 and len(row['collection_json']['plan']['route'])==9
        assert c.execute("SELECT count(*) AS n FROM assessment_work WHERE kind='m6'").fetchone()['n']==1
        assert c.execute("SELECT count(*) AS n FROM assessment_situations WHERE state='cancelled'").fetchone()['n']==1
        with pytest.raises(ValueError,match='COLLECTION_CLOSED'):
            with c.transaction():runtime.command(c,identity,owner,'late',{'kind':'next'},at=T+timedelta(hours=4))


def test_late_provider_response_is_saved_but_never_presented(assigned):
    connect,identity,owner,_=assigned
    with connect() as c:
        runtime.prepare(c,identity,owner,at=T)
        job=worker.claim(c,c.execute('SELECT id FROM assessment_work').fetchone()['id'],at=T)
    def late(request,job):
        with connect() as c:runtime.command(c,identity,owner,'finish',{'kind':'finish'},at=T)
        return fake(request,job)
    worker.process(connect,job,late,at=T)
    with connect() as c:
        assert c.execute('SELECT disposition FROM assessment_llm_attempts').fetchone()['disposition']=='discarded'
        assert c.execute('SELECT generated_json FROM assessment_situations').fetchone()['generated_json'] is None
        assert c.execute('SELECT count(*) AS n FROM assessment_history').fetchone()['n']==0


def test_problem_delivery_failure_does_not_rollback_closed_snapshot_and_deduplicates(assigned,monkeypatch):
    connect,identity,owner,_=assigned
    state=open_first(assigned);sid=state['current_situation']['situation_id']
    finding={'cause_key':'same-defect','kind':'technical_defect','premise':'Синтетический дефект','requirement':'Исходный паспорт',
             'consequence':'Материал сохранён','sources_checked':['history'],'evidence':[]}
    with connect() as c:
        row=db.assessment(c,identity);situation=db.current(c,row)
        problems.record(c,row,situation,finding,phase='runtime',at=T)
        runtime.command(c,identity,owner,'submit',{'kind':'submit','expected_revision':0,'text':'Итог'},at=T)
        saved=c.execute('SELECT final_checksum FROM assessment_situations WHERE situation_id=%s',(sid,)).fetchone()['final_checksum']
        problems.record(c,row,situation,finding,phase='after_close',at=T+timedelta(seconds=1))
        c.execute("CREATE FUNCTION fail_assessment_alarm() RETURNS trigger AS $$ BEGIN RAISE EXCEPTION 'synthetic delivery failure'; END $$ LANGUAGE plpgsql")
        c.execute("CREATE TRIGGER fail_assessment_alarm BEFORE INSERT OR UPDATE ON preparation_observations FOR EACH ROW WHEN(NEW.kind='assessment_case') EXECUTE FUNCTION fail_assessment_alarm()")
        problems.reconcile(c)
        assert c.execute('SELECT delivered_revision,last_error FROM assessment_problem_outbox').fetchone()=={'delivered_revision':0,'last_error':'RaiseException'}
        assert c.execute('SELECT final_checksum FROM assessment_situations WHERE situation_id=%s',(sid,)).fetchone()['final_checksum']==saved
        c.execute('DROP TRIGGER fail_assessment_alarm ON preparation_observations')
        problems.reconcile(c)
        assert c.execute("SELECT count(*) AS n FROM preparation_observations WHERE kind='assessment_case'").fetchone()['n']==1
        assert c.execute('SELECT revision,delivered_revision FROM assessment_problem_outbox').fetchone()=={'revision':2,'delivered_revision':2}
        assert c.execute('SELECT final_checksum FROM assessment_situations WHERE situation_id=%s',(sid,)).fetchone()['final_checksum']==saved
        from Api import support_preparation
        result=support_preparation.list_failures(c)
        card=next(x for x in result['items'] if x['kind']=='assessment_case')
        assert support_preparation.read(c,card['reference'])['finding']['cause_key']=='same-defect'


def test_http_owner_revision_and_replay(assigned,monkeypatch):
    from Api import routes,auth_service,web_session_service as sessions
    from Api.assessment.routes import router
    connect,identity,owner,publisher=assigned
    from Api.config import settings
    from Api.org_access import LOCAL_SUPERADMIN_EMAIL
    monkeypatch.setattr(settings,'superadmin_emails_raw',LOCAL_SUPERADMIN_EMAIL)
    monkeypatch.setattr(worker.dispatcher,'notify',lambda:None)
    for module in (routes,sessions,auth_service):monkeypatch.setattr(module,'get_connection',connect)
    auth_service.auth_service.ensure_schema();sessions.web_session_service.ensure_schema()
    app=FastAPI();app.include_router(router);url=f'/users/assessment/{identity}/runtime'
    with TestClient(app) as client:
        assert client.get(url).status_code==401
        client.cookies.clear()
        client.cookies.set(routes.SESSION_COOKIE_NAME,sessions.web_session_service.create_session(publisher))
        assert client.get(url).status_code==404
        client.cookies.set(routes.SESSION_COOKIE_NAME,sessions.web_session_service.create_session(owner))
        assert client.post(url+'/prepare').status_code==200
        drain(connect)
        result=client.post(url+'/commands',json={'request_id':'start','kind':'start'})
        assert result.status_code==200,result.text
        sid=result.json()['current_situation']['situation_id']
        command={'request_id':'submit','kind':'submit','expected_revision':0,'text':'Итог'}
        submitted=client.post(url+'/commands',json=command)
        assert submitted.status_code==200,submitted.text
        assert client.post(url+'/commands',json=command).json()==submitted.json()
        assert client.post(url+'/commands',json={**command,'request_id':'other'}).status_code==409
        assert client.put(url+'/'+sid+'/draft',json={'expected_version':0,'text':'Поздно'}).status_code==409
        with connect() as c:
            h=c.execute('SELECT id FROM assessment_history WHERE situation_id=%s ORDER BY sequence_no LIMIT 1',(sid,)).fetchone()['id']
            snapshot=c.execute('SELECT final_checksum FROM assessment_situations WHERE situation_id=%s',(sid,)).fetchone()['final_checksum']
        finding={'cause_key':'manual','requirement':'Паспорт','premise':'Замечание после начала','consequence':'Материал сохранён','sources_checked':['history'],'history_ids':[str(h)]}
        assert client.post(url+'/'+sid+'/problems',json=finding).status_code==403
        client.cookies.set(routes.SESSION_COOKIE_NAME,sessions.web_session_service.create_session(publisher))
        assert client.post(url+'/'+sid+'/problems',json=finding).status_code==201
        assert client.post(url+'/'+sid+'/problems',json=finding).status_code==201
        with connect() as c:
            assert c.execute('SELECT final_checksum FROM assessment_situations WHERE situation_id=%s',(sid,)).fetchone()['final_checksum']==snapshot
            assert c.execute('SELECT count(*) AS n FROM assessment_problem_outbox WHERE cause_key=\'manual\'').fetchone()['n']==1


def dialogue_provider(request,job):
    p=json.loads(request[0]['content'])
    if job['kind']=='prepare':
        value=candidate({'spec':p['spec']});body=value['body']
        body['actors']=[{'id':k,'name':k,'role':'Синтетический коллега','active':True,
            'source_quote':p['spec']['body']['actors'],'initial_items':list(body['opening']['items'])} for k in ['C1','C2','C3']]
        body['default_recipients']=['C1','C2','C3']
        for rule in body['events']:
            if rule['id']=='E01_UPDATE':rule.update(actor='C2',kind='reveal',recipients=['participant'],items=['M04'])
            if rule['id']=='E02_TRANSFER':rule.update(actor='participant',kind='transfer',audience='actual',recipients=['C1','C2','C3'],items=['M04'],repeatable=True)
    elif job['kind']=='review':return fake(request,job)
    elif job['kind']=='character':
        assert 'passport' not in p and 'situation' not in p
        assert 'M04' not in p['items'] or p['actor']['id']=='C2' or p['items']['M04']=='Передаю только часть уточнения'
        value={'text':'Синтетический ответ '+p['actor']['id'],'refs':list(p['items'])}
    else:
        history=p['history'];own=[x for x in history if x['author']=='participant' and x['kind']=='turn'][-1]
        basis=[{'history_id':own['id'],'quote':own['text']}]
        value={'intent':'continue','basis':[],'events':[],'respondents':[],'state':{}}
        if job['payload']['phase']=='after_participant':
            if own['text']=='Передаю только часть уточнения':
                value['events']=[{'id':'E02_TRANSFER','author':'participant','recipients':['C1'],'items':['M04'],
                                 'fragments':{'M04':own['text']},'basis':basis}]
                value['respondents']=['C1']
            else:value['respondents']=['C1','C3']
        elif not any(x['kind']=='event' and x['payload']['id']=='E01_UPDATE' for x in history):
            value['events']=[{'id':'E01_UPDATE','author':'C2','recipients':['participant'],'items':['M04'],'fragments':{},'basis':basis}]
    return {'content':json.dumps(value,ensure_ascii=False),'provider':{'controlled':True},'sent':{'messages':request}}


@pytest.mark.parametrize('assigned',['CASE.SPEC.03'],indirect=True)
def test_private_update_actual_fragment_and_author_separation(assigned):
    connect,identity,owner,_=assigned
    with connect() as c:runtime.prepare(c,identity,owner,at=T)
    drain(connect,provider=dialogue_provider)
    with connect() as c:
        state=runtime.command(c,identity,owner,'start',{'kind':'start'},at=T)
        assert 'M04' not in state['current_situation']['materials']
        runtime.command(c,identity,owner,'proposal',{'kind':'turn','expected_revision':0,'text':'Предлагаю порядок работы','recipients':['C1','C2','C3']},at=T)
    drain(connect,provider=dialogue_provider,at=T+timedelta(seconds=30))
    with connect() as c:
        row=db.assessment(c,identity);situation=db.current(c,row)
        assert 'M04' in runtime.visible_items(c,situation,'participant')
        assert 'M04' in runtime.visible_items(c,situation,'C2')
        assert 'M04' not in runtime.visible_items(c,situation,'C1')
        assert 'M04' not in runtime.visible_items(c,situation,'C3')
        assert [x['author'] for x in db.history(c,situation['situation_id']) if x['kind']=='turn']==['participant','C1','C3']
        runtime.command(c,identity,owner,'transfer',{'kind':'turn','expected_revision':1,'text':'Передаю только часть уточнения','recipients':['C1']},at=T+timedelta(seconds=60))
    drain(connect,provider=dialogue_provider,at=T+timedelta(seconds=90))
    with connect() as c:
        row=db.assessment(c,identity);situation=db.current(c,row)
        assert runtime.visible_items(c,situation,'C1')['M04']=='Передаю только часть уточнения'
        assert 'M04' not in runtime.visible_items(c,situation,'C3')
        assert runtime.read(c,identity,owner,at=T+timedelta(seconds=100))['remaining_seconds']==7160
        character=c.execute("SELECT text,recipients FROM assessment_history WHERE author='C1' AND kind='turn' ORDER BY sequence_no DESC LIMIT 1").fetchone()
        assert 'participant' in character['recipients'] and 'C3' not in character['recipients']


def test_two_tabs_cannot_submit_same_revision_twice(assigned):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    connect,identity,owner,_=assigned
    open_first(assigned);barrier=threading.Barrier(2)
    def submit(key):
        barrier.wait(5)
        try:
            with connect() as c:return runtime.command(c,identity,owner,key,{'kind':'submit','expected_revision':0,'text':key},at=T)
        except ValueError:return None
    with ThreadPoolExecutor(2) as pool:results=list(pool.map(submit,['tab-1','tab-2']))
    assert sum(x is not None for x in results)==1
    with connect() as c:
        assert c.execute("SELECT count(*) AS n FROM assessment_work WHERE kind='m6'").fetchone()['n']==1
        assert c.execute("SELECT count(*) AS n FROM assessment_history WHERE author='participant'").fetchone()['n']==1


@pytest.mark.parametrize('assigned',['CASE.SPEC.08'],indirect=True)
def test_alternative_end_waits_for_actual_necessary_colleague_replies(assigned):
    connect,identity,owner,_=assigned
    with connect() as c:runtime.prepare(c,identity,owner,at=T)
    drain(connect)
    with connect() as c:
        runtime.command(c,identity,owner,'start',{'kind':'start'},at=T)
        runtime.command(c,identity,owner,'handover',{'kind':'turn','expected_revision':0,'text':'Предлагаю следующий шаг и жду ответа','recipients':['C1','C2']},at=T)
    def provider(request,job):
        p=json.loads(request[0]['content'])
        if job['kind']=='character':value={'text':'Синтетическое предметное несогласие '+p['actor']['id'],'refs':[]}
        else:
            facts=[x for x in p['history'] if x['kind']=='turn']
            value={'intent':'continue','basis':[],'events':[],'respondents':['C1','C2'],'state':{}}
            if job['payload']['phase']=='after_responses':
                assert [x['author'] for x in facts]==['participant','C1','C2']
                value.update(intent='alternative',respondents=[],basis=[{'history_id':x['id'],'quote':x['text']} for x in facts],state={'required_respondents':['C1','C2']})
        return {'content':json.dumps(value,ensure_ascii=False),'provider':{'controlled':True},'sent':{'messages':request}}
    assert drain(connect,provider=provider,at=T+timedelta(seconds=30))==4
    with connect() as c:
        row=db.assessment(c,identity)
        assert row['status']=='collection_closed'
        closed=c.execute('SELECT final_json FROM assessment_situations').fetchone()['final_json']
        assert closed['close_reason']=='passport_alternative'
        assert [x['author'] for x in closed['history'] if x['kind']=='turn']==['participant','C1','C2']
        assert c.execute("SELECT count(*) AS n FROM assessment_work WHERE kind='m6'").fetchone()['n']==1


def test_invalid_generation_repairs_same_as_and_context_issue_is_admitted(assigned):
    connect,identity,owner,_=assigned
    with connect() as c:runtime.prepare(c,identity,owner,at=T)
    generated=[]
    def provider(request,job):
        if job['kind']=='prepare':
            generated.append(request)
            if len(generated)==1:return {'content':'{"body":{},"items":{"invented":"bad"}}','provider':{'controlled':True},'sent':{'messages':request}}
            assert 'technical_error' in request[0]['content']
            return fake(request,job)
        result=fake(request,job)
        value=json.loads(result['content']);value['checks']['role']=False
        value['issues']=[{'cause_key':'role-context','kind':'context_incompatibility','requirement':'Паспортная роль',
            'premise':'Синтетическое расхождение','consequence':'Нейтральный материал той же AS',
            'sources_checked':['passport','profile','candidate'],'evidence':[{'source':'candidate','pointer':'/body/scene','quote':'Синтетическая сцена'}]}]
        return {**result,'content':json.dumps(value,ensure_ascii=False)}
    assert drain(connect,provider=provider)==3
    with connect() as c:
        row=db.assessment(c,identity);situation=db.current(c,row)
        assert situation['state']=='ready' and situation['admission_json']['status']=='admitted_with_context_issue'
        assert c.execute('SELECT count(*) AS n FROM assessment_situations').fetchone()['n']==1
        assert c.execute('SELECT count(*) AS n FROM assessment_llm_attempts').fetchone()['n']==3
        assert c.execute("SELECT count(*) AS n FROM preparation_observations WHERE kind='assessment_case'").fetchone()['n']==2
        assert c.execute("SELECT response_json->>'content' AS raw FROM assessment_llm_attempts WHERE disposition='rejected'").fetchone()['raw']=='{"body":{},"items":{"invented":"bad"}}'
        assert situation['case_id']==row['plan_json']['route'][0]['case']['id']


def test_transport_retry_is_priority_three_and_does_not_replace_as(assigned):
    connect,identity,owner,_=assigned
    with connect() as c:
        runtime.prepare(c,identity,owner,at=T)
        job=worker.claim(c,c.execute('SELECT id FROM assessment_work').fetchone()['id'],at=T)
    def unavailable(*_):raise TimeoutError('synthetic')
    worker.process(connect,job,unavailable,at=T)
    with connect() as c:
        retry=c.execute('SELECT * FROM assessment_work').fetchone()
        assert retry['state']=='queued' and retry['priority']==3
        assert retry['situation_id']==job['situation_id']
    assert drain(connect)==2
