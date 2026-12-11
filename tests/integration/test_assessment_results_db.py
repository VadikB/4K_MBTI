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
