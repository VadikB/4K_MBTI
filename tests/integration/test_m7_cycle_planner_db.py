from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime,timedelta,timezone
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from Api.database import ensure_m5_runtime_schema
from Api.m5_case_runtime import checksum
from Api.m5_storage import import_package
from Api.m5_storage import prepare_assessment_situation
from Api.m5_scenario_runtime import build_c45
from Api.m7_route_replacement import replacement_metadata
from scripts.build_m5_case_package import OUTPUT

pytestmark=pytest.mark.integration


def setup(connection, admitted=False):
    package=json.loads((OUTPUT/'case-package.json').read_text());manifest=json.loads((OUTPUT/'manifest.json').read_text())
    rules=json.loads((OUTPUT/'execution-rules.json').read_text());case=package['cases'][0]
    if admitted:
        case['status']='FROZEN'
    connection.execute('CREATE TABLE users(id BIGINT PRIMARY KEY)');connection.execute('INSERT INTO users VALUES(99)')
    connection.execute('''CREATE TABLE assessment_personalized_profiles(id BIGINT PRIMARY KEY,status TEXT,
        content_json JSONB,provenance_json JSONB,checksum TEXT)''')
    ensure_m5_runtime_schema(connection);import_package(connection,package=package,manifest=manifest,execution_rules=rules)
    connection.execute("INSERT INTO assessment_personalized_profiles VALUES(7,'ready',%s::jsonb,'{}',%s)",
        (json.dumps({'role_profile':{'code':case['base_role']}}),'c'*64))
    return case


def admit_case(connection,case):
    row=connection.execute("SELECT id FROM m5_case_versions WHERE case_id=%s",(case['case_id'],)).fetchone()
    for scope in ('case_format','case_dialogue','assessment_situation'):
        evidence={'eligibility':'user_admission','scope':scope,'synthetic':True}
        connection.execute("INSERT INTO m5_qa_evidence(case_version_id,scope,result,evidence_json,evidence_checksum) VALUES(%s,%s,'PASS',%s::jsonb,%s)",
            (row['id'],scope,json.dumps(evidence),checksum(evidence)))


@pytest.fixture
def db(test_database_url):
    schema='m7_plan_pytest_'+uuid4().hex
    with psycopg.connect(test_database_url,row_factory=dict_row) as c:
        c.execute(psycopg.sql.SQL('CREATE SCHEMA {}').format(psycopg.sql.Identifier(schema)))
    def connect():
        c=psycopg.connect(test_database_url,row_factory=dict_row)
        c.execute(psycopg.sql.SQL('SET search_path TO {}').format(psycopg.sql.Identifier(schema)));c.commit();return c
    try:yield connect
    finally:
        with psycopg.connect(test_database_url) as c:c.execute(psycopg.sql.SQL('DROP SCHEMA {} CASCADE').format(psycopg.sql.Identifier(schema)))
