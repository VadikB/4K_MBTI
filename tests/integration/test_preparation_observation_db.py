"""Narrow persistence/orchestration checks; no full synthetic Cycle or real providers."""
from contextlib import contextmanager
from uuid import uuid4
import json
import psycopg
from psycopg.rows import dict_row
import pytest
from Api import preparation_observation as observation
from scripts.preparation_diagnostics import lookup

pytestmark = pytest.mark.integration

@pytest.fixture
def observation_db(test_database_url):
    schema='preparation_pytest_'+uuid4().hex
    with psycopg.connect(test_database_url) as c:
        c.execute(psycopg.sql.SQL('CREATE SCHEMA {}').format(psycopg.sql.Identifier(schema)))
    @contextmanager
    def factory():
        with psycopg.connect(test_database_url,row_factory=dict_row) as c:
            c.execute(psycopg.sql.SQL('SET search_path TO {}').format(psycopg.sql.Identifier(schema)))
            c.commit()
            yield c
    try:
        with factory() as c:
            observation.ensure_schema(c)
            c.execute('''CREATE TABLE product_cycle_preparation_operations(operation_id TEXT,status TEXT,attempt_token UUID,
                attempts INT,locked_at TIMESTAMPTZ,error_code TEXT,request_json JSONB,result_json JSONB,
                created_at TIMESTAMP DEFAULT NOW(),completed_at TIMESTAMP)''')
            c.execute('CREATE TABLE m5_cycles(id INT,cycle_id UUID)')
            c.execute('CREATE TABLE m10_pipeline_runs(cycle_db_id INT,status TEXT)')
            c.execute('CREATE TABLE m10_report_claims(cycle_db_id INT,token UUID,lease_until TIMESTAMPTZ)')
        yield factory
    finally:
        with psycopg.connect(test_database_url) as c:
            c.execute(psycopg.sql.SQL('DROP SCHEMA {} CASCADE').format(psycopg.sql.Identifier(schema)))


def test_committed_stages_attempt_fence_read_only_lookup_and_once_only_delay(observation_db,caplog):
    factory=observation_db
    token=uuid4()
    with factory() as c:
        c.execute("INSERT INTO product_cycle_preparation_operations (operation_id,status,attempt_token,attempts,locked_at,error_code,request_json,result_json) VALUES ('operation','running',%s,1,NOW(),NULL,'{}','{}')",(token,))
    first=observation.begin('cycle','operation',token,'assessment','plan',factory=factory)
    with factory() as c:
        from datetime import datetime,timezone
        stored=c.execute("SELECT created_at FROM product_cycle_preparation_operations").fetchone()
        public=observation.attach(c,{'operation_id':'operation','status':'running','created_at':stored['created_at']})['preparation']
        assert abs((datetime.now(timezone.utc)-datetime.fromisoformat(public['started_at'])).total_seconds())<30
    observation.record(first,'checking',heartbeat=True)
    with factory() as c:
        c.execute("UPDATE preparation_observations SET stage_started_at=NOW()-INTERVAL '27 minutes',started_at=NOW()-INTERVAL '30 minutes'")
    observation.record(first,heartbeat=True)
    observation.record(first,heartbeat=True)
    with factory() as c:
        c.execute('SET TRANSACTION READ ONLY')
        observed=observation.read(c,'cycle','operation')
        result=observation.project({'operation_id':'operation','status':'running'},observed)
        assert result['delayed'] and result['freshness']=='confirmed'
        assert observed['delay_events']==['checking']
        diagnostic=lookup(c,result['reference'])
        assert diagnostic[0]['operation']['operation_id']=='operation'
        assert 'Api/assessment/validation.py:review' in diagnostic[0]['owner']
        assert observation.read(c,'cycle','operation')['stage_started_at']==observed['stage_started_at']
    assert len([r for r in caplog.records if 'preparation_delay' in r.message])==1
    successor=uuid4()
    with factory() as c:
        c.execute("UPDATE product_cycle_preparation_operations SET attempt_token=%s",(successor,))
    current=observation.begin('cycle','operation',successor,'assessment','first',factory=factory)
    observation.record(first,'plan',heartbeat=True)
    observation.record(current,'checking',heartbeat=True)
    with factory() as c:
        rows=c.execute('SELECT * FROM preparation_observations ORDER BY id').fetchall()
        assert len(rows)==2 and rows[0]['stage']=='checking' and rows[1]['stage']=='checking'
        assert rows[0]['history_json']!=rows[1]['history_json']
    with pytest.raises(RuntimeError,match='ATTEMPT_STALE'):
        observation.begin('cycle','operation',token,'assessment','plan',factory=factory)


def test_public_numbers_resolve_distinct_real_operations_attempts_and_owners(observation_db):
    """Use generated operation IDs and real public projection, never a copied fixture code."""
    factory = observation_db
    references = set()
    for kind, stage in [('assessment', 'plan'), ('next', 'checking')]:
        operation_id = 'review-' + uuid4().hex
        attempts = [uuid4(), uuid4()]
        with factory() as c:
            c.execute('''INSERT INTO product_cycle_preparation_operations
                (operation_id,status,attempt_token,attempts,locked_at,request_json,result_json)
                VALUES (%s,'running',%s,1,NOW(),%s,'{}')''',
                (operation_id, attempts[0], json.dumps({'assignment_id': 91, 'cycle_id': str(uuid4())})))
        for index, token in enumerate(attempts):
            with factory() as c:
                c.execute('UPDATE product_cycle_preparation_operations SET attempt_token=%s,attempts=%s WHERE operation_id=%s',
                          (token, index + 1, operation_id))
            observer = observation.begin('cycle', operation_id, token, kind, stage, factory=factory)
            observation.record(observer, stage, heartbeat=True)
        with factory() as c:
            c.execute('SET TRANSACTION READ ONLY')
            public = observation.project({'operation_id': operation_id, 'status': 'running'},
                                         observation.read(c, 'cycle', operation_id))
            found = lookup(c, public['reference'])
            assert len(found) == 2
            assert {item['operation_id'] for item in found} == {operation_id}
            assert {item['attempt_token'] for item in found} == {str(token) for token in attempts}
            assert {item['owner'] for item in found} == {observation.OWNERS[stage]}
            assert all(item['operation']['assignment_id'] == '91' for item in found)
            assert public['reference'] not in references
            references.add(public['reference'])
