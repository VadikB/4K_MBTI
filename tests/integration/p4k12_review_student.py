"""Native PostgreSQL fixture for fixed, synthetic STUD.03 and STUD.04 PM-04 inputs."""

from contextlib import contextmanager
import json
import os
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest

from Api.cycle_execution_manifest import (
    ROOT, STUDENT_BATTERY_CASE_PACKAGE, STUDENT_BATTERY_SCENARIO_PACKAGE, resolve_cycle_dependency,
)
from Api.database import ensure_m5_runtime_schema
from Api.m5_battery_contract import compile_candidate, load_scenario
from Api.m5_case_runtime import build_assessment_situation, checksum
from Api.m5_functional_generation_service import checksum as candidate_checksum
from Api.m5_passport_generation import load_bank_case
from Api.m5_rule_engine import build_m5_ai_operations_snapshot
from Api.m5_storage import import_package_directory, save_assessment_situation
from scripts.build_m5_case_package import OUTPUT


PROFILE = {"base_role": "student", "role_profile": {"code": "student"}}
PUBLISHER = 99
PROFILE_ID = 7


@pytest.fixture(scope="module")
def student_review_db():
    # This fixture is module-scoped to replay identical initial passages in separate M7 cycles.
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not configured")
    params = psycopg.conninfo.conninfo_to_dict(url)
    assert params.get("host") in {"127.0.0.1", "::1", "localhost"}
    assert "test" in params.get("dbname", "") and params["dbname"] != os.getenv("DB_NAME")
    schema = "p4k12_student_pytest_" + uuid4().hex

    @contextmanager
    def connect():
        with psycopg.connect(url, row_factory=dict_row, options=f"-c search_path={schema}") as connection:
            yield connection

    with psycopg.connect(url) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    try:
        with connect() as connection:
            connection.execute("CREATE TABLE users (id BIGINT PRIMARY KEY)")
            connection.execute("INSERT INTO users VALUES (%s)", (PUBLISHER,))
            connection.execute("""CREATE TABLE assessment_personalized_profiles
                (id BIGINT PRIMARY KEY,status TEXT NOT NULL,content_json JSONB NOT NULL,
                 provenance_json JSONB NOT NULL,checksum TEXT NOT NULL)""")
            connection.execute("INSERT INTO assessment_personalized_profiles VALUES (%s,'ready',%s,'{}',%s)",
                               (PROFILE_ID, Jsonb(PROFILE), checksum(PROFILE)))
            ensure_m5_runtime_schema(connection)
            import_package_directory(connection, ROOT / STUDENT_BATTERY_CASE_PACKAGE)
        yield connect
    finally:
        with psycopg.connect(url) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
