"""№07: owned synthetic HTTP path for the one Assessment engine, optional real LLM.

Private evidence/state; no developer/TEST database fallback. No automatic replay
of a failed paid run. The same directory can be exported offline after failure.
"""
from __future__ import annotations
import argparse,json,os,subprocess,sys,time,hashlib
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def write(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str)+'\n');path.chmod(0o600)


def seed(state,kind):
    if kind=='specialist':
        from Api.specialist_publication import require_installable
        require_installable()
    from scripts.test_stand import owned
    with owned(state):pass
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from Api import routes,specialist_publication,questionnaire_sources
    from Api.database import get_connection
    from Api.web_session_service import web_session_service
    from tests.assessment_assignment_fixtures import seed_baseline,create_assignment
    with get_connection() as c:
        publisher,participant,org,_,_=seed_baseline(c)
        c.execute("UPDATE users SET full_name='Синтетический участник №07' WHERE id=%s",(participant,))
        admin=c.execute("INSERT INTO users(email) VALUES('admin07@example.test') RETURNING id").fetchone()['id']
        c.execute("INSERT INTO organization_memberships(organization_id,user_id,role,admission_source,is_participant) VALUES(%s,%s,'admin','admin_add',FALSE)",(org,admin))
        if kind=='specialist':
            from Api.m5_specialist_passport_catalog import CATALOG_PATH,load_catalog
            baseline=c.execute("SELECT id FROM assessment_configurations WHERE code='specialist_pilot_v1'").fetchone()['id']
            role=c.execute('SELECT role_profile_version_id FROM assessment_personalized_profiles WHERE user_id=%s',(participant,)).fetchone()['role_profile_version_id']
            bank=load_catalog(ROOT/CATALOG_PATH)
            publication=specialist_publication.publish(c,publisher=publisher,baseline_configuration_id=baseline,
                role_id=role,route=[{'id':i,'version':v} for i,v in bank['cases']],reason='№07 owned synthetic acceptance')
        else:
            from scripts.student_pilot_test_bundle import load_test_release,publish_test_release
            publication=publish_test_release(c,load_test_release(),publisher=publisher,principal='p4k07-owned-synthetic')
    app=FastAPI();app.include_router(routes.router)
    admin_token=web_session_service.create_session(admin);publisher_token=web_session_service.create_session(publisher)
    with TestClient(app) as client:
        client.cookies.set(routes.SESSION_COOKIE_NAME,publisher_token)
        selected=client.get('/users/admin/assessment-programs');assert selected.status_code==200,selected.text
        assert any(p['id']==publication['program_id'] for p in selected.json()['items'])
        r=client.put(f'/users/admin/organizations/{org}/assessment-program',json={'program_definition_id':publication['program_id'],'operation_id':'p4k07-connect'});assert r.status_code==200,r.text
        client.cookies.set(routes.SESSION_COOKIE_NAME,admin_token)
        if kind=='specialist':assignment=create_assignment(client,org,participant)
        else:
            base=f'/users/admin/organizations/{org}'
            answers=questionnaire_sources.parse_csv((ROOT/'assessment_definitions/questionnaires/corporate/0.2/example.synthetic.csv').read_text())['answers']
            answers['C01'].update(name='Учебная организация №07',organization_type='Университет',activity_description='Учебные программы и совместные проекты');answers.pop('C02b',None)
            r=client.post(base+'/questionnaire/preview',json={'channel':'product_form','assignment_ref':'student-pilot','idempotency_key':'p4k07-form','answers':answers});assert r.status_code==201,r.text
            r=client.post(base+f"/questionnaire/{r.json()['id']}/confirm",json={});assert r.status_code==200,r.text
            r=client.post(base+'/assessment-assignments',json={'user_ids':[participant],'assignment_ref':'student-pilot','operation_id':'p4k07-assign'});assert r.status_code==200,r.text
            assignment=r.json()['items'][0]['assignment_id']
    state['acceptance']={'kind':kind,'user_id':participant,'publisher_id':publisher,'organization_id':org,
        'assignment_id':assignment,'publication':publication,'cookie_name':routes.SESSION_COOKIE_NAME,
        'owner_token':web_session_service.create_session(participant),'publisher_token':publisher_token}
    write(Path(state['state_path']),state)


def export(state,directory):
    from scripts.test_stand import owned
    with owned(state):pass
    from Api.database import get_connection
    from Api.assessment import storage as db,m6,results
    data=state['acceptance'];aid=data.get('assessment_id')
    with get_connection() as c:
        if aid is None:
            found=c.execute('SELECT assessment_id FROM assessments WHERE assignment_id=%s',(data['assignment_id'],)).fetchone();aid=str(found['assessment_id'])
        row=db.assessment(c,aid)
        value=db.encoded({'scope':'OWNED_SYNTHETIC_REAL_PROVIDER' if state['provider_mode']=='real' else 'OWNED_SYNTHETIC_CONTROLLED',
            'code_sha':subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
            'assessment':row,'situations':c.execute('SELECT * FROM assessment_situations WHERE assessment_id=%s ORDER BY position',(aid,)).fetchall(),
            'work':c.execute('SELECT * FROM assessment_work WHERE assessment_id=%s ORDER BY created_at',(aid,)).fetchall(),
            'attempts':c.execute('SELECT a.* FROM assessment_llm_attempts a JOIN assessment_work w ON w.id=a.work_id WHERE w.assessment_id=%s ORDER BY a.created_at',(aid,)).fetchall(),
            'm6':m6.collection(c,aid)})
        try:value['result']=results.latest(c,aid)
        except ValueError:pass
        try:
            from Api.m8_results import render_pdf
            value['report']=results.latest_report(c,aid);(directory/'report.pdf').write_bytes(render_pdf(value['report']))
        except ValueError:pass
    write(directory/'recording.json',value)


def run(state,directory,resume=False,revalidate_saved=False):
    import httpx
    from tests.assessment_assignment_fixtures import confirm_profile
    data=state['acceptance'];base=f"http://127.0.0.1:{state['port']}";timeline=json.loads((directory/'timeline.json').read_text()) if resume and (directory/'timeline.json').exists() else []
    def mark(event,**fields):
        timeline.append({'event':event,'at':time.time(),**fields});write(directory/'timeline.json',timeline)
        print(json.dumps({'event':event,**fields},ensure_ascii=False),flush=True)
    with httpx.Client(base_url=base,timeout=60) as client:
        client.cookies.set(data['cookie_name'],data['owner_token'])
        for _ in range(150):
            try:
                if client.get('/health/ready').status_code==200:break
            except httpx.HTTPError:pass
            time.sleep(.2)
        else:raise ValueError('ACCEPTANCE_SERVER_NOT_READY')
        if not resume:
            confirm_profile(client,data['user_id'],{'answer_1':'Проверяю заявки и рекомендую способ обработки.','answer_2':'Сопоставляю данные и условия работы.','answer_3':'Сроки и обещания подтверждает руководитель.'} if data['kind']=='specialist' else {'answer_5':'Стажировка в библиотеке, сверял списки.'})
            assigned=client.post(f"/users/assessment/assignments/{data['assignment_id']}/prepare");assert assigned.status_code==200,assigned.text
            aid=assigned.json()['assessment_id'];data['assessment_id']=aid;write(Path(state['state_path']),state)
        else:
            aid=data['assessment_id']
            assigned=client.get(f"/users/assessment/assignments/{data['assignment_id']}/assessment")
        url=f'/users/assessment/{aid}/runtime'
        if revalidate_saved:
            with httpx.Client(base_url=base,cookies={data['cookie_name']:data['publisher_token']},timeout=30) as admin:
                packet=admin.get(f'/users/assessment/{aid}/m6');assert packet.status_code==200,packet.text
                for case in packet.json()['closed_as']:
                    for record in case['records']:
                        if record['state']=='failed' and record['error_code']=='M6_FRAGMENT_QUOTE_MISMATCH':
                            response=admin.post(f"/users/assessment/{aid}/m6/{record['work_id']}/revalidate")
                            assert response.status_code==200,response.text
                            mark('offline_revalidation',work_id=record['work_id'],network_call=False)
        def get():
            response=client.get(url);assert response.status_code==200,response.text;return response.json()
        def wait(predicate,phase,seconds=900):
            end=time.monotonic()+seconds;last=0
            while time.monotonic()<end:
                model=get()
                if predicate(model):return model
                if model.get('current_situation',{}).get('state')=='failed' or (model.get('pending_action') or {}).get('state')=='failed':
                    raise ValueError('ACCEPTANCE_RUNTIME_FAILED:'+phase)
                if time.monotonic()-last>20:mark('waiting',phase=phase,state=model['state']);last=time.monotonic()
                time.sleep(1)
            raise ValueError('ACCEPTANCE_TIMEOUT:'+phase)
        def command(kind,**extra):
            model=get();s=model['current_situation']
            body={'request_id':f'p4k07-{kind}-{model["position"]}-{len(timeline)}','kind':kind,'expected_position':model['position'],**extra}
            if s:body.update(situation_id=s['situation_id'],expected_revision=s['revision'])
            r=client.post(url+'/commands',json=body);assert r.status_code==200,r.text;return r.json()
        if not resume:
            r=client.post(url+'/prepare');assert r.status_code==200,r.text
        elif (get().get('pending_action') or {}).get('state')=='failed':
            command('retry');wait(lambda m:not m['pending_action'],'resume-dialogue')
        for position in range(get()['position'],2) if not get()['waiting_for_result'] else []:
            if get()['current_situation']['state']=='failed':command('retry')
            if get()['state']!='active':
                wait(lambda m:m['current_situation'] is not None and m['current_situation']['state']=='ready','prepare')
                command('start' if position==0 else 'next')
            model=wait(lambda m:m['state']=='active','open')
            mark('opened',position=position,as_id=model['current_situation']['situation_id'],remaining=model['remaining_seconds'])
            if position==0 and not resume:
                sid=model['current_situation']['situation_id'];r=client.put(url+f'/{sid}/draft',json={'expected_version':0,'text':'Синтетический сохранённый черновик №07','recipients':['participant']});assert r.status_code==200,r.text
                time.sleep(2);again=get();assert again['current_situation']['situation_id']==sid and again['current_situation']['draft']['text']=='Синтетический сохранённый черновик №07'
                assert again['elapsed_seconds']>=model['elapsed_seconds']+1
                mark('reentry_timer_draft',position=position)
            recipients=model['current_situation']['default_recipients']
            if not (resume and any(h['author']=='participant' and h['kind']=='turn' and h.get('text')=='Уточните, пожалуйста, какие ограничения и ожидания для вас важнее всего? Хочу проверить понимание задачи.' for h in model['current_situation']['history'])):
                command('turn',text='Уточните, пожалуйста, какие ограничения и ожидания для вас важнее всего? Хочу проверить понимание задачи.',recipients=recipients)
            model=wait(lambda m:not m['pending_action'],'dialogue')
            if position==1:
                admin=httpx.Client(base_url=base,cookies={data['cookie_name']:data['publisher_token']},timeout=30)
                end=time.monotonic()+300
                while time.monotonic()<end:
                    packet=admin.get(f'/users/assessment/{aid}/m6').json()
                    if packet['accepted_pairs']>0:break
                    time.sleep(2)
                else:raise ValueError('ACCEPTANCE_BACKGROUND_M6_NOT_OBSERVED')
                assert get()['state']=='active';mark('m6_during_as2',accepted=packet['accepted_pairs']);admin.close()
            if model['state']=='active':
                command('submit',text='Мой итог: сначала уточню цель и проверю данные, сопоставлю варианты и ограничения, предложу согласованный порядок действий. Обещания и сроки подтвержу с ответственным, спорные предположения отдельно проверю. Это синтетический контрольный ответ №07.',recipients=['participant'])
                wait(lambda m:not m['pending_action'] and m['state']=='between','submit')
            mark('case_closed',position=position)
        if not get()['waiting_for_result']:command('finish')
        deadline=time.monotonic()+1200
        while time.monotonic()<deadline:
            r=client.get(f'/users/assessment/m8/cycles/{aid}/status');assert r.status_code==200,r.text;status=r.json()
            if status.get('report_id'):break
            if status.get('processing',{}).get('status')=='failed':raise ValueError('ACCEPTANCE_RESULT_FAILED:'+str(status.get('processing_error')))
            mark('waiting_report',stage=status.get('pipeline_stage'));time.sleep(10)
        else:raise ValueError('ACCEPTANCE_REPORT_TIMEOUT')
        report=client.get(f"/users/assessment/m8/reports/{status['report_id']}");assert report.status_code==200,report.text
        pdf=client.get(f"/users/assessment/m8/reports/{status['report_id']}/pdf");assert pdf.status_code==200 and pdf.content.startswith(b'%PDF')
        write(directory/'public-report.json',report.json());(directory/'report.pdf').write_bytes(pdf.content)
        mark('PASS',assessment_id=aid,report_id=status['report_id'],program=assigned.json()['program'],planned_total=len(assigned.json()['route']))


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--directory',type=Path,required=True);p.add_argument('--kind',choices=['specialist','student'],required=True)
    p.add_argument('--provider',choices=['real','controlled'],default='controlled');p.add_argument('--env-file',type=Path);p.add_argument('--port',type=int,default=18871)
    p.add_argument('--resume',action='store_true');p.add_argument('--revalidate-saved',action='store_true');p.add_argument('--internal',choices=['seed','run','export']);a=p.parse_args()
    if a.kind=='specialist' and a.internal!='export':
        from Api.specialist_publication import require_installable
        require_installable()
    directory=a.directory.resolve();directory.mkdir(parents=True,exist_ok=True);directory.chmod(0o700)
    if a.revalidate_saved and not a.resume:raise ValueError('ACCEPTANCE_REVALIDATION_REQUIRES_RESUME')
    if directory.is_relative_to(ROOT):raise ValueError('ACCEPTANCE_PRIVATE_DIRECTORY_REQUIRED')
    statepath=directory/'state.json'
    if a.internal:
        state=json.loads(statepath.read_text())
        if a.internal=='seed':seed(state,a.kind)
        elif a.internal=='run':run(state,directory,a.resume,a.revalidate_saved)
        else:export(state,directory)
        return
    if statepath.exists() and not a.resume:raise ValueError('ACCEPTANCE_NO_AUTOMATIC_PAID_REPLAY')
    if a.resume and not statepath.exists():raise ValueError('ACCEPTANCE_RESUME_STATE_REQUIRED')
    if a.provider=='real':
        if a.env_file is not None:
            from dotenv import dotenv_values
            values=dotenv_values(a.env_file)
            for key in ('DEEPSEEK_API_KEYS','DEEPSEEK_API_KEY','DEEPSEEK_API_KEY_2','DEEPSEEK_API_KEY_3'):
                if values.get(key):os.environ[key]=values[key]
        if not any(os.getenv(k) for k in ('DEEPSEEK_API_KEYS','DEEPSEEK_API_KEY','DEEPSEEK_API_KEY_2','DEEPSEEK_API_KEY_3')):raise ValueError('ACCEPTANCE_PROVIDER_CREDENTIALS_MISSING')
    cli=[sys.executable,'-B',str(ROOT/'scripts/test_stand.py')]
    if not a.resume:
        subprocess.run(cli+['create','--state',str(statepath),'--port',str(a.port),'--provider',a.provider,'--gateway','0'],check=True)
        subprocess.run(cli+['bootstrap','--state',str(statepath)],check=True)
    state=json.loads(statepath.read_text())
    from scripts.test_stand import environment
    env=environment(state);env['PYTHON_DOTENV_DISABLED']='1';env['DEEPSEEK_MAX_CONCURRENCY']='1';env['SUPERADMIN_EMAILS']='superadmin@example.test,admin@agent4k.local'
    command=[sys.executable,'-B',str(Path(__file__).resolve()),'--directory',str(directory),'--kind',a.kind]
    if not a.resume:subprocess.run(command+['--internal','seed'],env=env,check=True)
    else:command+=['--resume']
    if a.revalidate_saved:command+=['--revalidate-saved']
    log=(directory/'app.log').open('w');server=subprocess.Popen([sys.executable,'-m','uvicorn','main:app','--host','127.0.0.1','--port',str(a.port),'--no-access-log'],env=env,stdout=log,stderr=log,cwd=ROOT)
    result=1
    try:result=subprocess.run(command+['--internal','run'],env=env,cwd=ROOT).returncode
    finally:
        server.terminate()
        try:server.wait(10)
        except subprocess.TimeoutExpired:server.kill();server.wait()
        log.close();subprocess.run(command+['--internal','export'],env=env,cwd=ROOT,check=True)
    print(json.dumps({'result':'PASS' if result==0 else 'FAIL','directory':str(directory),'database':state['database'],'provider':a.provider}),flush=True)
    raise SystemExit(result)

if __name__=='__main__':main()
