"""Управляемый provider; изолированные test/pytest БД, без внешнего LLM."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from threading import Event
from time import perf_counter, sleep
from types import SimpleNamespace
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
        selected = getattr(request,'param',None)
        if selected == 'catalog-spec04':
            from Api.assessment.passport import CATALOG_VERSION, prompts
            frozen['as_prompt_package'] = prompts(CATALOG_VERSION)['ref']
            selected = 'CASE.SPEC.04'
        if selected in {'addressed-spec04','research-spec04'}:
            from Api.assessment import compiled_as, passport

            frozen['as_prompt_package'] = passport.prompts(passport.COMPILED_VERSION)['ref']
            if selected == 'research-spec04':
                from Api.assessment import research
                frozen['test_research'] = research.ASSIGNMENT_REF
                monkeypatch.setattr(research, 'test_contour', lambda: True)
            selected = 'CASE.SPEC.04'
            for entry in frozen['route']:
                if entry['case']['id']==selected:
                    entry['as_structure']=compiled_as.freeze(entry['source'],None)
        if selected:
            frozen['route']=[x for x in frozen['route'] if x['case']['id']==selected]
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



def command(c,identity,owner,request_id,request,**kwargs):
    # A fixture client captures the currently displayed scope before sending a command.
    # Explicit captured scopes are preserved for stale/two-tab regressions.
    row=db.assessment(c,identity);situation=db.current(c,row)
    value={'expected_position':row['position'],**request}
    if request['kind'] in {'turn','submit'} and 'situation_id' not in value:
        value['situation_id']=str(situation['situation_id']) if situation else None
    return runtime.command(c,identity,owner,request_id,value,**kwargs)

def open_first(assigned):
    connect,identity,owner,_=assigned
    with connect() as c:assert runtime.prepare(c,identity,owner,at=T)['state']=='preparing'
    assert drain(connect)==2
    with connect() as c:
        return command(c,identity,owner,'start',{'kind':'start'},at=T)


def test_all_nine_passports_close_once_and_advance_independently_of_m6(assigned):
    from tests.assessment_incident_fixtures import verify_incident_position

    connect,identity,owner,_=assigned
    state=open_first(assigned)
    for position in range(9):
        assert state['state']=='active' and state['position']==position
        assert state['pending_action'] is None
        situation=state['current_situation'];assert situation['history'] and situation['materials']
        drain(connect,at=T+timedelta(seconds=position*10))
        request={'kind':'submit','expected_position':position,'situation_id':situation['situation_id'],'expected_revision':0,'text':'Синтетический неполный итог','recipients':['participant']}
        with connect() as c:
            if position in (0, 8):
                verify_incident_position(c, identity, position + 1, 9, T)
            result=command(c,identity,owner,f'submit-{position}',request,at=T+timedelta(seconds=position*10+1))
            assert command(c,identity,owner,f'submit-{position}',request,at=T+timedelta(seconds=999))==result
            assert c.execute("SELECT count(*) AS n FROM assessment_work WHERE kind='m6'").fetchone()['n']==position+1
            closed=c.execute('SELECT final_json,final_checksum FROM assessment_situations WHERE situation_id=%s',(situation['situation_id'],)).fetchone()
            assert checksum(closed['final_json'])==closed['final_checksum']
        if position<8:
            with connect() as c:state=command(c,identity,owner,f'next-{position}',{'kind':'next'},at=T+timedelta(seconds=(position+1)*10))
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
            with c.transaction():command(c,identity,owner,'late',{'kind':'next'},at=T+timedelta(hours=4))


def test_late_provider_response_is_saved_but_never_presented(assigned):
    connect,identity,owner,_=assigned
    with connect() as c:
        runtime.prepare(c,identity,owner,at=T)
        job=worker.claim(c,c.execute('SELECT id FROM assessment_work').fetchone()['id'],at=T)
    def late(request,job):
        with connect() as c:command(c,identity,owner,'finish',{'kind':'finish'},at=T)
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
        command(c,identity,owner,'submit',{'kind':'submit','expected_revision':0,'text':'Итог'},at=T)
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
        detail = support_preparation.read(c, card['reference'])
        assert detail['reference'] == card['reference']
        assert len({event['occurred_at'] for event in detail['history']}) == 2
        assert 'evidence' not in detail['history'][0]


@pytest.mark.parametrize("pool_max,pool_timeout", [(1, 0.4), (15, 10.0)])
def test_platform_reads_organizations_and_problems_during_pending_delivery(
    assigned, monkeypatch, pool_max, pool_timeout, test_database_url,
):
    from fastapi.responses import JSONResponse
    from psycopg.conninfo import make_conninfo
    from psycopg.errors import LockNotAvailable
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool, PoolTimeout
    from Api import auth_service, preparation_observation, routes
    from Api.org_access import LOCAL_SUPERADMIN_EMAIL

    connect, identity, _, publisher = assigned
    monkeypatch.setattr(auth_service, "get_connection", connect)
    auth_service.auth_service.ensure_schema()
    open_first(assigned)
    with connect() as connection:
        assessment = db.assessment(connection, identity)
        organization_id = assessment["organization_id"]
        situation = db.current(connection, assessment)
        for index in range(17):
            problems.record(connection, assessment, situation, {
                "cause_key": f"synthetic-{index}", "premise": f"Синтетическая проблема {index}",
                "requirement": "Требование", "consequence": "Последствие", "sources_checked": [],
            }, phase="runtime", at=T)
        resolved_finding = {"cause_key": "current-resolved", "premise": "Замечание к допуску Assessment"}
        problems.record(connection, assessment, situation, resolved_finding, phase="admission", at=T,
                        outcome="repair_required")
        problems.record(connection, assessment, situation, resolved_finding, phase="admission", at=T,
                        outcome="resolved")
        problems.reconcile(connection)
        resolved_source = connection.execute(
            "SELECT problem_id FROM assessment_problem_outbox WHERE cause_key = 'current-resolved'"
        ).fetchone()["problem_id"]
        reference_source = connection.execute(
            "SELECT problem_id FROM assessment_problem_outbox WHERE cause_key = 'synthetic-0'"
        ).fetchone()["problem_id"]
        empty_id = connection.execute(
            "INSERT INTO organizations (code, name) VALUES ('empty', 'Пустая организация') RETURNING id"
        ).fetchone()["id"]
        legacy_cycle = uuid4()
        connection.execute("""INSERT INTO m5_cycles
            (cycle_id, owner_user_id, organization_id, assignment_id, personalized_profile_id, profile_ref_json,
             selected_role_ref_json, target_set_json, target_set_checksum, time_budget_seconds,
             calendar_window_seconds, parameter_sources_json, usage_scope, status, created_by)
            VALUES (%s, %s, %s, %s, %s, '{}', '{}', '{}', 'synthetic', 60, 120, '{}', 'assessment', 'calculated', %s)
        """, (legacy_cycle, assessment["owner_user_id"], organization_id, assessment["assignment_id"],
              assessment["profile_id"], publisher))
        legacy_source = "legacy-context-alarm"
        legacy_scope = {
            "cycle_id": str(legacy_cycle), "origin_operation_id": "legacy-operation",
            "case_id": "CASE.SYNTH.LEGACY", "case_version": "1.0", "outcome": "corrected",
            "finding": {"premise": "Историческая находка"}, "receipt": {}, "history": [],
            "selected": None, "situation_id": None, "decision_id": None, "versions": {},
            "questionnaire_revision_id": "1",
        }
        connection.execute("""INSERT INTO preparation_observations
            (source, operation_id, attempt_token, kind, stage, scope_json, status)
            VALUES ('alarm', %s, 'alarm', 'context_case', 'alarm', %s::jsonb, 'resolved')
        """, (legacy_source, db.dump(legacy_scope)))
        dsn = make_conninfo(test_database_url, dbname=connection.info.dbname)

    reading_problems = Event()
    list_failures = routes.support_preparation.list_failures

    def observed_list(*args, **kwargs):
        if kwargs["organization_id"] == organization_id:
            reading_problems.set()
        return list_failures(*args, **kwargs)

    actor = SimpleNamespace(id=publisher, email=LOCAL_SUPERADMIN_EMAIL)
    monkeypatch.setattr(routes.web_session_service, "get_user_by_token",
                        lambda token: actor if token == "synthetic-superadmin" else None)
    monkeypatch.setattr(routes.support_preparation, "list_failures", observed_list)
    app = FastAPI()
    app.include_router(routes.router)

    @app.exception_handler(LockNotAvailable)
    @app.exception_handler(PoolTimeout)
    async def unavailable(_request, error):
        return JSONResponse({"error": type(error).__name__}, status_code=500)

    organizations_url = "/users/admin/organizations"
    problems_url = "/users/admin/support/preparation"
    timings = []

    with ConnectionPool(dsn, min_size=1, max_size=pool_max, timeout=pool_timeout,
                        kwargs={"row_factory": dict_row}, open=False) as pool:
        pool.wait()

        @contextmanager
        def admin_connection():
            with pool.connection() as connection:
                connection.execute("SET LOCAL lock_timeout = '1200ms'")
                yield connection

        monkeypatch.setattr(routes, "get_connection", admin_connection)
        with TestClient(app) as client:
            client.cookies.set(routes.SESSION_COOKIE_NAME, "synthetic-superadmin")

            def read(url, **params):
                started = perf_counter()
                response = client.get(url, params=params)
                timings.append((url, response.status_code, round(1000 * (perf_counter() - started)),
                                response.json().get("error") if response.status_code == 500 else None))
                return response

            initial = read(organizations_url)
            assert initial.status_code == 200
            assert {item["id"] for item in initial.json()["items"]} == {organization_id, empty_id}
            global_list = read(problems_url)
            assert global_list.status_code == 200
            with connect() as connection:
                connection.execute("UPDATE assessment_problem_outbox SET revision = 2 WHERE problem_id = %s",
                                   (reference_source,))
            with connect() as locked, ThreadPoolExecutor(max_workers=1) as executor, ExitStack() as occupied:
                # Exercise the last available connection of both pool configurations.
                for _ in range(pool_max - 1):
                    occupied.enter_context(pool.connection())
                locked.execute("SELECT 1 FROM assessment_problem_outbox WHERE problem_id = %s FOR UPDATE",
                               (reference_source,))
                pending = executor.submit(read, problems_url, organization_id=organization_id)
                assert reading_problems.wait(2)
                returned = read(organizations_url)
                scoped = pending.result(timeout=5)
                assert (scoped.status_code, returned.status_code) == (200, 200), timings
                assert scoped.json() == global_list.json()
                assert scoped.json()["next_before"] is None
                assert len({item["reference"] for item in scoped.json()["items"]}) == 17
                assert {item["organization_id"] for item in scoped.json()["items"]} == {organization_id}
                reference = preparation_observation.reference("alarm", reference_source)
                detail = read(f"{problems_url}/{reference}")
                assert detail.status_code == 200
                assert detail.json()["assessment_id"] == str(identity)
                assert read(problems_url, organization_id=empty_id).json() == {"items": [], "next_before": None}
                history = read(problems_url, organization_id=organization_id, history=True)
                resolved_reference = preparation_observation.reference("alarm", resolved_source)
                assert history.status_code == 200
                assert [item["reference"] for item in history.json()["items"]] == [resolved_reference]
                resolved = read(f"{problems_url}/{resolved_reference}")
                assert resolved.status_code == 200
                assert resolved.json()["assessment_id"] == str(identity)
                assert [event["outcome"] for event in resolved.json()["history"]] == ["repair_required", "resolved"]
                legacy_reference = preparation_observation.reference("alarm", legacy_source)
                assert read(f"{problems_url}/{legacy_reference}").status_code == 404
                with connect() as delivery:
                    delivery.execute("SET LOCAL lock_timeout = '500ms'")
                    problems.reconcile(delivery)
                assert locked.execute(
                    "SELECT revision, delivered_revision FROM assessment_problem_outbox WHERE problem_id = %s",
                    (reference_source,),
                ).fetchone() == {"revision": 2, "delivered_revision": 1}
                if pool_max > 1:
                    print(f"pool=1/{pool_max}/{pool_timeout:g}s, held={pool_max - 1}, HTTP={timings}")

    with connect() as connection:
        problems.reconcile(connection)
        assert connection.execute(
            "SELECT revision, delivered_revision FROM assessment_problem_outbox WHERE problem_id = %s",
            (reference_source,),
        ).fetchone() == {"revision": 2, "delivered_revision": 2}
        assert connection.execute(
            "SELECT status, scope_json FROM preparation_observations WHERE source='alarm' AND operation_id=%s",
            (legacy_source,),
        ).fetchone() == {"status": "resolved", "scope_json": legacy_scope}
        assert connection.execute("SELECT status FROM m5_cycles WHERE cycle_id=%s", (legacy_cycle,)).fetchone() == {
            "status": "calculated",
        }


def test_platform_problem_delivery_survives_dispatcher_restart(assigned, monkeypatch):
    from Api import routes
    from Api.org_access import LOCAL_SUPERADMIN_EMAIL

    connect, identity, owner, publisher = assigned
    with connect() as connection:
        assert runtime.prepare(connection, identity, owner, at=T)["state"] == "preparing"
    assert drain(connect) == 2
    with connect() as connection:
        organization_id = db.assessment(connection, identity)["organization_id"]
    actor = SimpleNamespace(id=publisher, email=LOCAL_SUPERADMIN_EMAIL)
    monkeypatch.setattr(routes.web_session_service, "get_user_by_token", lambda _token: actor)
    monkeypatch.setattr(routes, "get_connection", connect)
    app = FastAPI()
    app.include_router(routes.router)
    endpoint = "/users/admin/support/preparation"

    def record_findings(indices):
        with connect() as connection:
            assessment = db.assessment(connection, identity)
            situation = db.current(connection, assessment)
            for index in indices:
                problems.record(connection, assessment, situation, {
                    "cause_key": f"delivery-{index}", "premise": f"Проблема {index}",
                }, phase="runtime", at=T)
        return perf_counter()

    def outbox():
        with connect() as connection:
            return connection.execute("""SELECT problem_id, revision, delivered_revision, payload, last_error
                FROM assessment_problem_outbox ORDER BY problem_id""").fetchall()

    def wait_for_delivery(count):
        deadline = perf_counter() + 8
        while perf_counter() < deadline:
            rows = outbox()
            if len(rows) == count and all(row["revision"] == row["delivered_revision"] for row in rows):
                return rows
            sleep(0.05)
        pytest.fail(f"Delivery of {count} committed problems did not finish")

    provider_called = Event()

    def no_provider(*_args):
        provider_called.set()
        raise AssertionError("No provider work is expected for delivery")

    first_pass = Event()
    initial = worker.Dispatcher()
    original_sync = initial.sync

    def observe_first_pass():
        result = original_sync()
        first_pass.set()
        return result

    monkeypatch.setattr(initial, "sync", observe_first_pass)
    monkeypatch.setattr(initial, "provider", no_provider)
    initial.start()
    try:
        assert first_pass.wait(5)
        recorded_at = record_findings([0])
        wait_for_delivery(1)
        with TestClient(app) as client:
            response = client.get(endpoint, params={"organization_id": organization_id})
            assert response.status_code == 200 and len(response.json()["items"]) == 1
        normal_ms = round(1000 * (perf_counter() - recorded_at))
    finally:
        initial.stop()
    assert not initial.thread.is_alive()

    record_findings(range(56))  # Includes a new revision and more than one batch of 50.
    pending = outbox()
    assert len(pending) == 56
    assert all(row["revision"] > row["delivered_revision"] for row in pending)

    restarted = worker.Dispatcher()
    monkeypatch.setattr(restarted, "provider", no_provider)
    with TestClient(app) as client:
        assert len(client.get(endpoint, params={"organization_id": organization_id}).json()["items"]) == 1
        assert outbox() == pending
        restarted_at = perf_counter()
        restarted.start()
        try:
            delivered = wait_for_delivery(56)

            def pages(**params):
                items = []
                while True:
                    response = client.get(endpoint, params=params)
                    assert response.status_code == 200
                    page = response.json()
                    items.extend(page["items"])
                    if page["next_before"] is None:
                        return items
                    params["before"] = page["next_before"]

            scoped = pages(organization_id=organization_id)
            restored_ms = round(1000 * (perf_counter() - restarted_at))
            global_items = [item for item in pages() if item["organization_id"] == organization_id]
            assert scoped == global_items
            assert len({item["reference"] for item in scoped}) == len(scoped) == 56
            assert [{**row, "delivered_revision": row["revision"]} for row in pending] == delivered
            print(f"commit to HTTP/1={normal_ms}ms; restart to HTTP/56={restored_ms}ms")
        finally:
            restarted.stop()
    assert not restarted.thread.is_alive()
    assert not provider_called.is_set()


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
        result=client.post(url+'/commands',json={'request_id':'start','kind':'start','expected_position':0})
        assert result.status_code==200,result.text
        sid=result.json()['current_situation']['situation_id']
        request={'request_id':'submit','kind':'submit','expected_position':0,'situation_id':sid,'expected_revision':0,'text':'Итог'}
        submitted=client.post(url+'/commands',json=request)
        assert submitted.status_code==200,submitted.text
        assert client.post(url+'/commands',json=request).json()==submitted.json()
        assert client.post(url+'/commands',json={**request,'request_id':'other'}).status_code==409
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
        state=command(c,identity,owner,'start',{'kind':'start'},at=T)
        assert 'M04' not in state['current_situation']['materials']
        command(c,identity,owner,'proposal',{'kind':'turn','expected_revision':0,'text':'Предлагаю порядок работы','recipients':['C1','C2','C3']},at=T)
    drain(connect,provider=dialogue_provider,at=T+timedelta(seconds=30))
    with connect() as c:
        row=db.assessment(c,identity);situation=db.current(c,row)
        assert 'M04' in runtime.visible_items(c,situation,'participant')
        assert 'M04' in runtime.visible_items(c,situation,'C2')
        assert 'M04' not in runtime.visible_items(c,situation,'C1')
        assert 'M04' not in runtime.visible_items(c,situation,'C3')
        assert [x['author'] for x in db.history(c,situation['situation_id']) if x['kind']=='turn']==['participant','C1','C3']
        command(c,identity,owner,'transfer',{'kind':'turn','expected_revision':1,'text':'Передаю только часть уточнения','recipients':['C1']},at=T+timedelta(seconds=60))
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
            with connect() as c:return command(c,identity,owner,key,{'kind':'submit','expected_revision':0,'text':key},at=T)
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
        command(c,identity,owner,'start',{'kind':'start'},at=T)
        command(c,identity,owner,'handover',{'kind':'turn','expected_revision':0,'text':'Предлагаю следующий шаг и жду ответа','recipients':['C1','C2']},at=T)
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
        assert c.execute("SELECT count(*) AS n FROM preparation_observations WHERE kind='assessment_case'").fetchone()['n']==1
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


@pytest.mark.parametrize('assigned',['CASE.SPEC.01'],indirect=True)
@pytest.mark.parametrize('redundant_full_fragment',[False,True])
def test_spec01_m03_initial_m02_only_after_actual_request(assigned,redundant_full_fragment):
    connect,identity,owner,_=assigned
    def provider(request,job):
        p=json.loads(request[0]['content'])
        if job['kind']=='prepare':
            value=candidate({'spec':p['spec']})
            value['body']['actors']=[{'id':'customer','name':'Заказчик','role':'Заказчик','active':True,
                'source_quote':p['spec']['body']['actors'],'initial_items':[]}]
            for event in value['body']['events']:
                if event['id']=='E01_DOCUMENT':event.update(actor='customer',kind='reveal',recipients=['participant'],items=['M02'])
        elif job['kind']=='review':return fake(request,job)
        else:
            turn=next(h for h in reversed(p['history']) if h['kind']=='turn' and h['author']=='participant')
            value={'intent':'continue','basis':[],'respondents':[],'state':{},'events':[{
                'id':'E01_DOCUMENT','author':'customer','items':['M02'],'recipients':['participant'],'fragments':{},
                'basis':[{'history_id':turn['id'],'quote':turn['text']}]}]}
            if redundant_full_fragment:value['events'][0]['fragments']={'M02':p['situation']['items']['M02']}
        return {'content':json.dumps(value,ensure_ascii=False),'provider':{'controlled':True},'sent':{'messages':request}}
    with connect() as c:runtime.prepare(c,identity,owner,at=T)
    drain(connect,provider=provider)
    with connect() as c:
        first=command(c,identity,owner,'start',{'kind':'start'},at=T)
        assert set(first['current_situation']['materials'])=={'P00','M01','M03'}
        command(c,identity,owner,'request',{'kind':'turn','expected_revision':0,'text':'Пришлите полный документ','recipients':['customer']},at=T)
    drain(connect,provider=provider,at=T+timedelta(seconds=10))
    with connect() as c:
        shown=runtime.read(c,identity,owner,at=T+timedelta(seconds=10))
        assert 'M02' in shown['current_situation']['materials']
        attempt=c.execute("SELECT response_json FROM assessment_llm_attempts WHERE work_id IN (SELECT id FROM assessment_work WHERE kind='dialogue')").fetchone()['response_json']
        if redundant_full_fragment:
            assert json.loads(attempt['content'])['events'][0]['fragments']['M02']==shown['current_situation']['materials']['M02']
            assert attempt['wire_normalization'][0]['redundant_full_fragments']==['M02']
        else:assert 'wire_normalization' not in attempt
        command(c,identity,owner,'submit',{'kind':'submit','expected_revision':1,'text':'Частичный итог с вопросом','recipients':['customer']},at=T+timedelta(seconds=10))
        assert c.execute('SELECT count(*) AS n FROM assessment_llm_attempts').fetchone()['n']==3
        assert c.execute("SELECT count(*) AS n FROM assessment_work WHERE kind='m6'").fetchone()['n']==1


@pytest.mark.parametrize('assigned',['CASE.SPEC.02'],indirect=True)
def test_spec02_two_addressed_written_outputs_and_immediate_partial_submission(assigned):
    connect,identity,owner,_=assigned
    def provider(request,job):
        p=json.loads(request[0]['content'])
        if job['kind']=='prepare':
            value=candidate({'spec':p['spec']})
            value['body']['actors']=[{'id':k,'name':k,'role':'Адресат письменного результата','active':False,
                'source_quote':p['spec']['body']['actors'],'initial_items':[]} for k in ['recipient_a','recipient_b']]
        elif job['kind']=='review':return fake(request,job)
        else:value={'intent':'continue','basis':[],'events':[],'respondents':[],'state':{}}
        return {'content':json.dumps(value,ensure_ascii=False),'provider':{'controlled':True},'sent':{'messages':request}}
    with connect() as c:runtime.prepare(c,identity,owner,at=T)
    drain(connect,provider=provider)
    with connect() as c:
        command(c,identity,owner,'start',{'kind':'start'},at=T)
        command(c,identity,owner,'first',{'kind':'turn','expected_revision':0,'text':'Первый письменный результат','recipients':['recipient_a']},at=T)
    drain(connect,provider=provider)
    with connect() as c:
        ended=command(c,identity,owner,'second',{'kind':'submit','expected_revision':1,'text':'Второй частичный результат','recipients':['recipient_b']},at=T)
        assert ended['waiting_for_result']
        closed=c.execute('SELECT final_json FROM assessment_situations').fetchone()['final_json']
        turns=[h for h in closed['history'] if h['kind']=='turn']
        assert [(h['author'],h['recipients'],h['text']) for h in turns]==[
            ('participant',['recipient_a'],'Первый письменный результат'),('participant',['recipient_b'],'Второй частичный результат')]
        assert c.execute('SELECT count(*) AS n FROM assessment_llm_attempts').fetchone()['n']==3


def test_stock_gateway_wire_contract_without_external_provider(assigned,monkeypatch):
    from Api.llm.deepseek_gateway import DeepSeekGateway
    from Api.llm.priority import using_priority
    connect,identity,owner,_=assigned
    requests=[]
    def urlopen(request,timeout):
        wire=json.loads(request.data);requests.append(wire)
        content=json.loads(wire['messages'][0]['content'])
        if 'spec' in content:value=candidate({'spec':content['spec']})
        else:value={'working_material':True,'checks':dict.fromkeys(['role','coherence','independent_action','mechanics'],True),'issues':[]}
        class Response:
            def __enter__(self):return self
            def __exit__(self,*args):return None
            def read(self):return json.dumps({'id':'controlled-http','model':'controlled-alias','choices':[{'message':{'content':json.dumps(value,ensure_ascii=False)},'finish_reason':'stop'}]}).encode()
        return Response()
    monkeypatch.setattr('Api.llm.deepseek_gateway.request.urlopen',urlopen)
    monkeypatch.setattr(worker,'DeepSeekGateway',lambda **kwargs:DeepSeekGateway(api_keys=['synthetic-no-external-call'],**kwargs))
    def provider(messages,job):
        with using_priority(job['priority']):return worker.dispatcher.provider(messages,job)
    with connect() as c:runtime.prepare(c,identity,owner,at=T)
    assert drain(connect,provider=provider)==2
    assert len(requests)==2 and all(x['model']=='deepseek-flash' and x['thinking']=={'type':'disabled'} for x in requests)
    with connect() as c:
        row=db.assessment(c,identity);situation=db.current(c,row)
        assert situation['state']=='ready'
        attempts=c.execute('SELECT messages_json,response_json FROM assessment_llm_attempts').fetchall()
        assert all(x['response_json']['sent']['messages']==x['messages_json'] for x in attempts)
        assert all(x['response_json']['sent']['parameters']==situation['input_json']['request_parameters'] for x in attempts)
        assert all(x['response_json']['provider']['request_id']=='controlled-http' for x in attempts)


def test_old_tab_cannot_apply_answer_to_next_case_with_same_revision(assigned):
    connect,identity,owner,_=assigned
    first=open_first(assigned);drain(connect)
    stale={'kind':'turn','expected_position':0,'situation_id':first['current_situation']['situation_id'],
           'expected_revision':0,'text':'Ответ предыдущему кейсу','recipients':['participant']}
    with connect() as c:
        command(c,identity,owner,'first-submit',{'kind':'submit','expected_revision':0,'text':'Итог первого'},at=T)
        second=command(c,identity,owner,'next',{'kind':'next'},at=T)
        assert second['position']==1 and second['current_situation']['revision']==0
        with pytest.raises(ValueError,match='POSITION_CONFLICT'):
            with c.transaction():runtime.command(c,identity,owner,'stale-tab',stale,at=T)
        assert c.execute("SELECT 1 FROM assessment_history WHERE situation_id=%s AND author='participant'",
                         (second['current_situation']['situation_id'],)).fetchone() is None


def test_empty_submission_preserves_saved_partial_draft_in_closed_as_and_m6(assigned):
    connect,identity,owner,_=assigned
    state=open_first(assigned);sid=state['current_situation']['situation_id']
    with connect() as c:
        runtime.draft(c,identity,owner,sid,value={'expected_version':0,'text':'Незавершённый ответ','recipients':['C1']},at=T)
        result=command(c,identity,owner,'empty-submit',{'kind':'submit','expected_revision':0},at=T)
        assert result['state']=='between'
        closed=c.execute('SELECT final_json FROM assessment_situations WHERE situation_id=%s',(sid,)).fetchone()['final_json']
        work=c.execute("SELECT payload FROM assessment_work WHERE situation_id=%s AND kind='m6'",(sid,)).fetchone()['payload']
        assert closed['draft']['text']=='Незавершённый ответ'
        assert closed['draft']['recipients']==['C1']
        assert work['snapshot']==closed and work['checksum']==checksum(closed)


@pytest.mark.parametrize('assigned',['CASE.SPEC.08'],indirect=True)
def test_dialogue_repair_retains_same_as_and_records_completed_respondents(assigned):
    connect,identity,owner,_=assigned
    state=open_first(assigned);sid=state['current_situation']['situation_id'];drain(connect)
    with connect() as c:
        command(c,identity,owner,'technical-turn',{'kind':'turn','expected_revision':0,
            'text':'Синтетическое уточнение','recipients':['C1']},at=T)
    phases=[]
    def provider(request,job):
        payload=json.loads(request[0]['content'])
        if job['kind']=='character':value={'text':'Фактический ответ персонажа','refs':[]}
        else:
            constraints=payload['action']['execution_constraints'];phases.append(job['payload']['phase'])
            value={'intent':'continue','basis':[],'events':[],'respondents':['C1'],'state':{}}
            if job['payload']['phase']=='after_responses':
                assert constraints['respondent_ids_already_completed']==['C1']
                assert 'C1' not in constraints['eligible_respondent_ids']
                if 'previous_attempt_error' in payload:
                    assert payload['previous_attempt_error']=={'technical_error':'AS_DUPLICATE_CHARACTER_RESPONSE'}
                    value['respondents']=[]
        return {'content':json.dumps(value),'provider':{'controlled':True},'sent':{'messages':request}}
    assert drain(connect,provider=provider)==4
    with connect() as c:
        restored=runtime.read(c,identity,owner,at=T)
        assert restored['current_situation']['situation_id']==sid and restored['pending_action'] is None
        assert [x['author'] for x in restored['current_situation']['history'] if x['kind']=='turn']==['participant','C1']
        work=c.execute("SELECT state,error_code FROM assessment_work WHERE kind='dialogue' AND payload->>'phase'='after_responses'").fetchone()
        assert dict(work)=={'state':'completed','error_code':None}
        assert c.execute("SELECT count(*) AS n FROM assessment_llm_attempts WHERE error_code='AS_DUPLICATE_CHARACTER_RESPONSE'").fetchone()['n']==1


@pytest.mark.parametrize('assigned',['CASE.SPEC.06'],indirect=True)
def test_omitted_already_visible_reveal_items_preserve_raw_response_and_frozen_as(assigned):
    connect,identity,owner,_=assigned
    def prepared(request,job):
        response=fake(request,job)
        if job['kind']=='prepare':
            value=json.loads(response['content'])
            next(e for e in value['body']['events'] if e['id']=='E01_DISCUSS')['items']=['M01','M02','M03']
            response['content']=json.dumps(value)
        return response
    with connect() as c:runtime.prepare(c,identity,owner,at=T)
    assert drain(connect,provider=prepared)==2
    with connect() as c:state=command(c,identity,owner,'start',{'kind':'start'},at=T)
    sid=state['current_situation']['situation_id']
    with connect() as c:
        frozen=c.execute('SELECT input_checksum,generated_checksum FROM assessment_situations WHERE situation_id=%s',(sid,)).fetchone()
        command(c,identity,owner,'wire-turn',{'kind':'turn','expected_revision':0,'text':'Уточните ограничения'},at=T)
    raw=[]
    def provider(request,job):
        payload=json.loads(request[0]['content']);own=next(h for h in reversed(payload['history']) if h['kind']=='turn' and h['author']=='participant')
        value={'intent':'continue','basis':[],'respondents':[],'state':{},'events':[{
            'id':'E01_DISCUSS','author':'system','recipients':['participant'],'items':[],'fragments':{},
            'basis':[{'history_id':own['id'],'quote':own['text']}]}]}
        content=json.dumps(value);raw.append(content)
        return {'content':content,'provider':{'controlled':True},'sent':{'messages':request}}
    assert drain(connect,provider=provider)==1
    with connect() as c:
        restored=runtime.read(c,identity,owner,at=T)
        assert restored['pending_action'] is None and restored['current_situation']['situation_id']==sid
        assert c.execute('SELECT input_checksum,generated_checksum FROM assessment_situations WHERE situation_id=%s',(sid,)).fetchone()==frozen
        attempt=c.execute("SELECT response_json,disposition FROM assessment_llm_attempts WHERE work_id IN (SELECT id FROM assessment_work WHERE kind='dialogue')").fetchone()
        assert attempt['disposition']=='applied' and attempt['response_json']['content']==raw[0]
        assert attempt['response_json']['wire_normalization'][0]['already_delivered_items']==['M01','M02','M03']
        event=next(h for h in db.history(c,sid) if h['kind']=='event')
        assert event['payload']['items']==['M01','M02','M03']


@pytest.mark.parametrize('assigned',['CASE.SPEC.09'],indirect=True)
def test_unknown_passport_recipient_is_rejected_then_retry_uses_exact_frozen_bindings(assigned):
    connect,identity,owner,_=assigned
    def prepared(request,job):
        response=fake(request,job)
        if job['kind']=='prepare':
            value=json.loads(response['content']);source=json.loads(request[0]['content'])['spec']['body']['actors']
            value['body']['actors']=[{'id':'R_MANAGER','name':'Руководитель','role':'Синтетическая роль','active':True,
                'source_quote':source if isinstance(source,str) else json.dumps(source,ensure_ascii=False),'initial_items':[]}]
            value['body']['default_recipients']=['R_MANAGER']
            for e in value['body']['events']:
                if e['id']=='E01_MANAGER_ANSWER':e['actor']='R_MANAGER'
            response['content']=json.dumps(value)
        return response
    with connect() as c:runtime.prepare(c,identity,owner,at=T)
    assert drain(connect,provider=prepared)==2
    with connect() as c:
        state=command(c,identity,owner,'start',{'kind':'start'},at=T);sid=state['current_situation']['situation_id']
        frozen=c.execute('SELECT input_checksum,generated_checksum FROM assessment_situations WHERE situation_id=%s',(sid,)).fetchone()
        command(c,identity,owner,'manager-question',{'kind':'turn','expected_revision':0,'text':'Уточните ограничения','recipients':['R_MANAGER']},at=T)
    def provider(request,job):
        p=json.loads(request[0]['content']);constraints=p['action']['execution_constraints']
        assert constraints['participant_id']=='participant'
        assert constraints['recipient_ids']==['participant','R_MANAGER']
        binding=next(e for e in constraints['event_bindings'] if e['id']=='E01_MANAGER_ANSWER')
        assert {k:binding[k] for k in ['actor','audience','recipients']}=={
            'actor':'R_MANAGER','audience':'fixed','recipients':['participant']}
        own=next(h for h in p['history'] if h['kind']=='turn' and h['author']=='participant')
        recipients=['R_SPECIALIST']
        if job['attempt']>3:
            assert p['previous_attempt_error']=={'technical_error':'AS_EVENT_BINDING_CHANGED'}
            recipients=binding['recipients']
        value={'intent':'continue','basis':[],'respondents':[],'state':{},'events':[{
            'id':binding['id'],'author':binding['actor'],'recipients':recipients,'items':[],
            'fragments':{},'basis':[{'history_id':own['id'],'quote':own['text']}]}]}
        return {'content':json.dumps(value),'provider':{'controlled':True},'sent':{'messages':request}}
    assert drain(connect,provider=provider)==3
    with connect() as c:
        failed=runtime.read(c,identity,owner,at=T)
        assert failed['pending_action']['state']=='failed'
        assert not any(h['kind']=='event' for h in db.history(c,sid))
        command(c,identity,owner,'retry-recipient',{'kind':'retry'},at=T)
    assert drain(connect,provider=provider)==1
    with connect() as c:
        assert runtime.read(c,identity,owner,at=T)['pending_action'] is None
        assert c.execute('SELECT input_checksum,generated_checksum FROM assessment_situations WHERE situation_id=%s',(sid,)).fetchone()==frozen
        attempts=c.execute("SELECT error_code,disposition,response_json FROM assessment_llm_attempts WHERE work_id IN (SELECT id FROM assessment_work WHERE kind='dialogue') ORDER BY created_at,id").fetchall()
        assert len(attempts)==4
        rejected=[a for a in attempts if a['disposition']=='rejected']
        assert len(rejected)==3 and all(a['error_code']=='AS_EVENT_BINDING_CHANGED' for a in rejected)
        assert all(json.loads(a['response_json']['content'])['events'][0]['recipients']==['R_SPECIALIST'] for a in rejected)
        assert [h['recipients'] for h in db.history(c,sid) if h['kind']=='event']==[['participant']]


def _catalog_proof(request, origin, path):
    return next(key for key, node in request['catalog']['entries'].items()
                if node['source']==origin and node['pointer']==path)


@pytest.mark.parametrize('assigned',['catalog-spec04'],indirect=True)
def test_catalog_review_transport_and_addressed_fix_regenerate_same_as(assigned):
    from Api.llm.contracts import LlmGatewayError

    connect,identity,owner,_=assigned
    with connect() as c:
        sid=runtime.prepare(c,identity,owner,at=T)['current_situation']['situation_id']
    requests=[]

    def provider(request,job):
        value=fake(request,job)
        if job['kind']=='prepare':
            return value
        memo=job['payload']['generation']
        payload=json.loads(request[0]['content'])
        assert 'catalog' in payload and 'candidate' not in payload
        if memo==2:
            return value
        requests.append(request)
        if len(requests)==1:
            raise LlmGatewayError('synthetic timeout',sent={},provider={'transport_attempts':[{'outcome':'timeout'}]})
        reply=json.loads(value['content'])
        proof=_catalog_proof(payload,'passport','/Сценарий/Материалы/6/Условия подготовки')
        reply['issues']=[{'kind':'technical_defect','criterion':'mechanics','description':'Синтетический дефект M06',
                         'impact':'Нужна новая редакция','evidence':[
                             {'ref_id':_catalog_proof(payload,'candidate','/items/M06')},
                             {'ref_id':proof if len(requests)==3 else 'unknown-ref'},
                         ]}]
        if len(requests)==3:
            assert request[:2]==requests[1]
            data=json.loads(request[2]['content'].splitlines()[-1])
            assert data['feedback']['issues'][0]['path']==['issues',0,'evidence',1,'ref_id']
            assert 'unknown-ref' in data['previous_output']
        return {**value,'content':json.dumps(reply)}

    assert drain(connect,provider=provider)==2
    with connect() as c:
        review_job=c.execute("SELECT id,state FROM assessment_work WHERE kind='review'").fetchone()
        assert review_job['state']=='queued'
        assert worker.claim(c,review_job['id'],at=T) is None
    assert drain(connect,provider=provider,at=T+timedelta(seconds=2))==4
    assert requests[0]==requests[1]
    with connect() as c:
        row=db.assessment(c,identity)
        situation=db.current(c,row)
        assert str(situation['situation_id'])==sid
        assert situation['state']=='ready' and situation['admission_json']['admitted']
        jobs=c.execute("SELECT kind,payload FROM assessment_work ORDER BY created_at,id").fetchall()
        assert [x['payload']['generation'] for x in jobs if x['kind']=='prepare']==[1,2]
        assert c.execute("SELECT count(*) AS n FROM assessment_situations").fetchone()['n']==1


@pytest.mark.parametrize('assigned',['catalog-spec04'],indirect=True)
@pytest.mark.parametrize('repeat_invalid',[True,False])
def test_catalog_review_uses_separate_terminal_budgets(assigned,repeat_invalid):
    connect,identity,owner,_=assigned
    with connect() as c:
        runtime.prepare(c,identity,owner,at=T)

    def provider(request,job):
        value=fake(request,job)
        if job['kind']=='prepare':
            return value
        if repeat_invalid:
            return {**value,'content':'{}'}
        payload=json.loads(request[0]['content'])
        reply=json.loads(value['content'])
        reply['issues']=[{'kind':'technical_defect','criterion':'mechanics','description':'Синтетический дефект',
                         'impact':'Нужна новая редакция','evidence':[
                             {'ref_id':_catalog_proof(payload,'candidate','/items/M06')},
                             {'ref_id':_catalog_proof(payload,'passport','/Сценарий/Материалы/6/Условия подготовки')},
                         ]}]
        return {**value,'content':json.dumps(reply)}

    assert drain(connect,provider=provider)==(3 if repeat_invalid else 6)
    with connect() as c:
        assert db.current(c,db.assessment(c,identity))['state']=='failed'
        terminal,=c.execute("SELECT * FROM assessment_work WHERE kind='review' AND state='failed'").fetchall()
        assert terminal['error_code']==('AS_REVIEW_SCHEMA_INVALID' if repeat_invalid else 'AS_REPAIR_EXHAUSTED')
        result,=c.execute("SELECT disposition FROM assessment_llm_attempts WHERE work_id=%s ORDER BY created_at DESC LIMIT 1",
                          (terminal['id'],)).fetchall()
        assert result['disposition']==('rejected' if repeat_invalid else 'applied')
        from Api.assessment import incidents, problems
        problems.reconcile(c)
        entry, = [item for item in incidents.list_active(c, assessment_id=identity) if item['stage']=='review']
        detail = problems.project(problems.read(c, entry['reference']), connection=c, detail=True)
        assert detail['finding']['evidence']['error_code']==terminal['error_code']
        assert detail['outcome']=='failed'


def test_assessment_watchdog_and_failed_work_lifecycle(assigned):
    from Api import support_preparation
    from Api.assessment import incidents

    connect,identity,owner,_=assigned
    with connect() as c:
        state=runtime.prepare(c,identity,owner,at=T)
        # Work is new: preparing alone is not an incident.
        incidents.watchdog(c)
        problems.reconcile(c)
        assert incidents.list_active(c,assessment_id=identity)==[]
        work=c.execute("SELECT id FROM assessment_work WHERE kind='prepare'").fetchone()['id']
        job=worker.claim(c,work,at=T)
        incidents.watchdog(c)
        problems.reconcile(c)
        issue,=incidents.list_active(c,assessment_id=identity)
        assert issue['stage']=='queue'
        c.execute("UPDATE assessment_work SET state='queued' WHERE id=%s",(work,))
        reclaimed=worker.claim(c,work,at=T)
        assert job['attempt_token']!=reclaimed['attempt_token']
        problems.reconcile(c)
        assert support_preparation.read(c,issue['reference'])['outcome']=='resolved'

    def fail(*_):
        raise ValueError('fixture exception payload')

    worker.process(connect,reclaimed,fail,at=T)
    with connect() as c:
        reclaimed=worker.claim(c,work,at=T)
    worker.process(connect,reclaimed,fail,at=T)
    with connect() as c:
        issue,=incidents.list_active(c,assessment_id=identity)
        assert issue['stage']=='prepare'
        assert 'fixture exception payload' not in str(support_preparation.read(c,issue['reference']))
        command(c,identity,owner,'resume-prepare',{'kind':'retry'},at=T)
        problems.reconcile(c)
        current,=incidents.list_active(c,assessment_id=identity)
        assert current['reference']==issue['reference'] and current['state']=='recovering'
    assert drain(connect,at=T)==2
    with connect() as c:
        assert incidents.list_active(c,assessment_id=identity)==[]
        assert [x['outcome'] for x in support_preparation.read(c,issue['reference'])['history']]==[
            'failed','recovering','resolved']
        assert runtime.read(c,identity,owner,at=T)['current_situation']['situation_id']==state['current_situation']['situation_id']


def test_unified_incident_transaction_delivery_and_reopen(assigned):
    from Api import support_preparation
    from Api.assessment import incidents

    connect,identity,_,_=assigned

    def detect():
        with connect() as c:
            scope=incidents.assessment_scope(c,identity)
            incidents.transition(c,scope,'transition','synthetic-next','failed',at=T)

    with connect() as c:
        scope=incidents.assessment_scope(c,identity)
        with pytest.raises(RuntimeError,match='rollback'):
            with c.transaction():
                incidents.transition(c,scope,'transition','rolled-back','failed',at=T)
                raise RuntimeError('rollback')
        assert not c.execute("SELECT 1 FROM preparation_observations WHERE source='assessment_incident'").fetchone()
        c.execute("""CREATE FUNCTION fail_incident_delivery() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'fixture failure'; END $$ LANGUAGE plpgsql""")
        c.execute("""CREATE TRIGGER fail_incident_delivery BEFORE INSERT OR UPDATE ON preparation_observations
            FOR EACH ROW WHEN(NEW.source='alarm') EXECUTE FUNCTION fail_incident_delivery()""")
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: detect(), range(2)))
    with connect() as c:
        problems.reconcile(c)
        assert not incidents.list_active(c,assessment_id=identity)
        record,=c.execute("SELECT status,error_category FROM preparation_observations WHERE source='assessment_incident'").fetchall()
        assert record=={'status':'pending','error_category':'ASSESSMENT_INCIDENT_DELIVERY_FAILED'}
        c.execute("DROP TRIGGER fail_incident_delivery ON preparation_observations")
        problems.reconcile(c)
        issue,=incidents.list_active(c,assessment_id=identity)
        assert issue['stage']=='transition'
        scope=incidents.assessment_scope(c,identity)
        incidents.transition(c,scope,'transition','synthetic-next','resolved',at=T)
        problems.reconcile(c)
        assert not incidents.list_active(c,assessment_id=identity)
    detect()
    with connect() as c:
        problems.reconcile(c)
        reopened,=incidents.list_active(c,assessment_id=identity)
        assert reopened['reference']==issue['reference']
        assert [x['outcome'] for x in support_preparation.read(c,issue['reference'])['history']]==[
            'failed','resolved','failed']


@pytest.mark.parametrize('assigned',['addressed-spec04'],indirect=True)
def test_addressed_substantive_review_repairs_only_confirmed_material(assigned):
    from Api.assessment import substantive_review

    connect,identity,owner,_=assigned
    with connect() as c:
        sid=runtime.prepare(c,identity,owner,at=T)['current_situation']['situation_id']
    requested=[]

    def provider(request,job):
        payload=json.loads(request[0]['content'])
        if job['kind']=='prepare':
            required=payload['response_schema']['properties']['materials']['required']
            if job['payload']['generation']==1:
                result={'scene':'Рабочий разговор','assignment':'Уточните причину',
                        'materials':{key:f'Текст {key}' for key in required}}
            else:
                assert required==['M06']
                assert payload['retained_content_for_consistency']['materials']['M01']=='Текст M01'
                result={'materials':{'M06':'Исправленный текст M06'}}
        else:
            ids=[q['id'] for q in payload['questions']]
            requested.append(ids)
            result={'answers':[{'id':key,'result':'clear'} for key in ids]}
            if job['payload']['generation']==1:
                if job['attempt']==2:
                    assert ids==['materials']
                    assert json.loads(request[-1]['content'].rsplit('\n',1)[1])['issues'][0]['code']=='verify_conflict'
                next(item for item in result['answers'] if item['id']=='materials').update(
                    result='conflict',refs=['A-M06','P-M06'],reason='В M06 отсутствует требуемый факт')
        return {'content':json.dumps(result,ensure_ascii=False),'provider':{'controlled':True},'sent':{'messages':request}}

    assert drain(connect,provider=provider)==5
    assert len(requested[0])==len(requested[2])==6
    with connect() as c:
        final=db.current(c,db.assessment(c,identity))
        assert str(final['situation_id'])==sid and final['state']=='ready'
        assert final['admission_json']['admitted'] and final['generated_json']['items']['M06']=='Исправленный текст M06'
        assert final['input_json']['prompts']['ref']['version']==substantive_review.VERSION
        assert final['presented_at'] is None


@pytest.mark.parametrize('assigned',['addressed-spec04','research-spec04'],indirect=True)
def test_frozen_research_marker_does_not_change_review_or_skip_contract(assigned):
    connect,identity,owner,_=assigned
    with connect() as c:
        sid=runtime.prepare(c,identity,owner,at=T)['current_situation']['situation_id']

    def provider(request,job):
        payload=json.loads(request[0]['content'])
        if job['kind']=='prepare':
            required=payload['response_schema']['properties']['materials']['required']
            value={'scene':'Рабочий разговор','assignment':'Уточните причину',
                   'materials':{key:f'Текст {key}' for key in required}}
        else:
            value={'answers':[{'id':q['id'],'result':'clear'} for q in payload['questions']]}
            next(x for x in value['answers'] if x['id']=='materials').update(
                result='conflict',refs=['A-M06','P-M06'],reason='Замечание к содержанию материала')
        return {'content':json.dumps(value,ensure_ascii=False),'provider':{'controlled':True},'sent':{'messages':request}}

    for kind in ('prepare', 'review'):
        with connect() as c:
            row = c.execute("""SELECT id FROM assessment_work
                WHERE assessment_id=%s AND kind=%s AND state='queued'""", (identity, kind)).fetchone()
            job = worker.claim(c, row['id'], at=T)
        worker.process(connect, job, provider, at=T)

    with connect() as c:
        row = db.assessment(c, identity)
        final = db.current(c, row)
        assert final['state'] == 'preparing'
        assert not (final['admission_json'] or {}).get('admitted')
        assert final['presented_at'] is None
        assert c.execute("""SELECT state FROM assessment_work
            WHERE id=%s""", (job['id'],)).fetchone()['state'] == 'queued'
        view = runtime.read(c, identity, owner, at=T)
        assert 'research' not in view and 'skip' not in view['allowed_actions']
        assert view['current_situation']['materials'] == {}
        assert view['current_situation']['admission_status'] == (final['admission_json'] or {}).get('status')

        request = {'kind': 'skip', 'expected_position': row['position'], 'situation_id': sid}
        with pytest.raises(ValueError, match='ASSESSMENT_SKIP_UNAVAILABLE'):
            runtime.command(c, identity, owner, 'new-skip', request, at=T)
        assert db.receipt(c, row, 'new-skip', request) is None
        past_id = db.new_action(c, row, 'previous-skip', request, situation_id=sid)
        past_result = {'accepted': True, 'state': 'skipped'}
        db.finish_action(c, past_id, past_result)
        assert runtime.command(c, identity, owner, 'previous-skip', request, at=T) == past_result
        assert db.current(c, row)['state'] == 'preparing'
