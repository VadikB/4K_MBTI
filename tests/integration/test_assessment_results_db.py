"""Новый поставщик M8: owned DB, реальные сохранённые М6, без старого расчёта."""
from uuid import uuid4
import pytest
from Api import m8_results
from Api.assessment import results,storage as db,m6,runtime
from Api.m5_case_runtime import checksum
from tests.assessment_assignment_fixtures import release_db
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
        # Только fixture регистрации/чтения. Числовая политика здесь не задаётся.
        payload={'observations':observations,'report_dependencies':results.freeze_report_dependencies()}
        logical_id,revision_id=uuid4(),uuid4()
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
        assert c.execute('SELECT count(*) AS n FROM m5_cycles').fetchone()['n']==0
        assert c.execute('SELECT count(*) AS n FROM m6_cycle_calculations').fetchone()['n']==0
        assert c.execute('SELECT count(*) AS n FROM m7_c46_revisions').fetchone()['n']==0
        with pytest.raises(Exception,match='immutable'):
            with c.transaction():c.execute("UPDATE m8_result_revisions SET reason='rewrite' WHERE id=%s",(revision_id,))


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


def test_total_waits_for_last_m6_then_reuses_registered_revision_and_existing_report(assessed,monkeypatch):
    from Api.assessment import total,worker,report
    from datetime import datetime,timezone
    import json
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
    class Gateway:
        enabled=True
        def chat(self,messages,**kwargs):
            body=json.loads(messages[1]['content'])
            if 'candidate' in body:
                return json.dumps({kind+'_decisions':[{'index':n,'decision':'supported','reason_code':'CONTROLLED'}
                    for n,_ in enumerate(body['candidate'][plural])] for kind,plural in [('claim','claims'),('summary','summary')]})
            basis=next(x for x in body['bases'] if x['fragments'])
            return json.dumps({'summary':[], 'claims':[{'kind':'quote','skill_ids':[basis['skill_id']],
                'basis_refs':[basis['ref']],'text':basis['fragments'][0]['quote'],'limitations':[],'context_refs':[]}]},ensure_ascii=False)
    report.process(connect,job,gateway=Gateway())
    with connect() as c:
        state=c.execute('SELECT state,error_code FROM assessment_work WHERE id=%s',(job['id'],)).fetchone()
        assert state['state']=='completed',state
        saved_report=results.latest_report(c,identity)
        assert saved_report['results_revision_id']==saved['revision_id']
        assert saved_report['c67']['descriptive']['status']=='ready'
        assert results.status(c,identity)['report_status']=='ready'
        assert c.execute('SELECT count(*) AS n FROM assessment_llm_attempts').fetchone()['n']==attempt_count
        assert c.execute('SELECT count(*) AS n FROM m5_cycles').fetchone()['n']==0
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


def test_historical_revision_and_report_survive_additive_schema_without_old_executor(assessed):
    from Api import m6_cycle_aggregation_repository as legacy
    connect,identity,owner,_,_=assessed
    with connect() as c:
        row=db.assessment(c,identity)
        cid=uuid4()
        cycle=c.execute('''INSERT INTO m5_cycles(cycle_id,owner_user_id,personalized_profile_id,
            profile_ref_json,selected_role_ref_json,target_set_json,target_set_checksum,time_budget_seconds,
            calendar_window_seconds,parameter_sources_json,usage_scope,status,created_by,collection_closed_at)
            VALUES(%s,%s,%s,'{}','{}','[]',%s,7200,259200,'{}','assessment','calculated',%s,NOW()) RETURNING id''',
            (cid,owner,row['profile_id'],checksum([]),owner)).fetchone()['id']
        calculation_id,c46,logical_id,rev,report_id=(uuid4() for _ in range(5))
        archived={'contract':'C-56','historical_only':True};digest=checksum(archived)
        c.execute('''INSERT INTO m6_cycle_calculations(id,cycle_db_id,revision_no,request_key,request_hash,
            composition_checksum,input_json,input_hash,result_json,result_hash,c56_json,c56_hash,created_by)
            VALUES(%s,%s,1,'archive',%s,%s,%s::jsonb,%s,%s::jsonb,%s,%s::jsonb,%s,%s)''',
            (calculation_id,cycle,digest,digest,db.dump(archived),digest,db.dump(archived),digest,db.dump(archived),digest,owner))
        c.execute("INSERT INTO m7_c46_revisions(id,cycle_db_id,revision_no,status,composition_checksum,payload_json,payload_checksum) VALUES(%s,%s,1,'reconciled',%s,%s::jsonb,%s)",
            (c46,cycle,digest,db.dump(archived),digest))
        c.execute('INSERT INTO m8_results(id,cycle_db_id) VALUES(%s,%s)',(logical_id,cycle))
        c.execute('''INSERT INTO m8_result_revisions(id,results_id,revision_no,calculation_id,c46_revision_id,
            composition_checksum,payload_json,payload_checksum,reason,created_by)
            VALUES(%s,%s,1,%s,%s,%s,%s::jsonb,%s,'historical',%s)''',
            (rev,logical_id,calculation_id,c46,digest,db.dump(archived),digest,owner))
        report={'contract':'C-67','template_version':'m8-basic-report/1.5.0','display':{'program_name':'Архив'},
            'skills':[{'skill_id':'S','skill_name':'Исторический навык','outcome':'full_score',
                       'score':{'value':0,'numerator':0,'denominator':1}}],
            'limitations':[],'descriptive':{'status':'historical','summary':[],'claims':[]}}
        report_hash=checksum(report)
        c.execute('''INSERT INTO m8_reports(id,result_revision_id,revision_no,audience,template_version,c67_json,c67_checksum,
            status,request_key,request_hash,created_by) VALUES(%s,%s,1,'assessee','m8-basic-report/1.5.0',%s::jsonb,%s,'ready','archive',%s,%s)''',
            (report_id,rev,db.dump(report),report_hash,report_hash,owner))
        results.ensure_schema(c)
        assert m8_results.read_results_revision(c,rev)['results']==archived
        assert legacy.read(c,calculation_id)['c56']==archived
        saved=m8_results.read_report(c,report_id)
        assert saved['c67']['skills'][0]['score']['value']==0
        assert m8_results.render_pdf(saved).startswith(b'%PDF')
        assert c.execute('SELECT c67_checksum FROM m8_reports WHERE id=%s',(report_id,)).fetchone()['c67_checksum']==report_hash
        assert not hasattr(legacy,'create')


def test_technical_total_failure_retries_without_re_evaluating_m6(assessed,monkeypatch):
    from Api.assessment import total
    connect,identity,owner,_,_=assessed
    close_current(assessed);fanout(connect);pairs(connect)
    with connect() as c:runtime.close_collection(c,db.assessment(c,identity),T,'participant_finish')
    load=total.aggregation.load_package
    def unavailable():raise ValueError('TOTAL_RULE_TEMPORARILY_UNAVAILABLE_FIXTURE')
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
