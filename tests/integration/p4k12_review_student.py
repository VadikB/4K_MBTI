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
from Api.m5_cycle_runtime import create_cycle, create_session, start_session
from Api.m5_functional_generation_service import checksum as candidate_checksum
from Api.m5_passport_generation import load_bank_case
from Api.m5_rule_engine import build_m5_ai_operations_snapshot
from Api.m5_scenario_runtime import start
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


def start_student_case(connection_factory, fixture, *, case_id="CASE.STUD.03"):
    """Install the compiled fixed input, then create all history through runtime commands."""
    fixed = fixture["fixed"]
    bank_path = ROOT / STUDENT_BATTERY_CASE_PACKAGE
    manifest = json.loads((bank_path / "manifest.json").read_bytes())
    case, _ = load_bank_case(case_id, bank_path)
    design = load_scenario(case, ROOT / STUDENT_BATTERY_SCENARIO_PACKAGE)
    assert design["ref"] == fixed["scenario"]
    assert design["start_ids"] == fixed["start_ids"]
    assert case["passport_source"]["sha256"] == fixed["passport_sha256"]
    candidate = fixed["candidate"]
    assert checksum(candidate) == fixed["candidate_sha256"]
    fixed_candidate_digest = candidate_checksum(candidate)
    compiled, rules = compile_candidate({"case_version": case, "battery_scenario": design},
                                        candidate, fixed_candidate_digest)
    runtime = rules["cases"][case_id]
    policy = json.loads((OUTPUT / "admission-policy.json").read_bytes())
    targets = [{key: value[key] for key in ("indicator_id", "m2_version")} for value in case["indicator_targets"]]
    as_id = str(uuid4())
    with connection_factory() as connection:
        case_row = connection.execute("SELECT id,content_checksum FROM m5_case_versions WHERE case_id=%s AND case_version=%s",
                                      (case_id, case["version"])).fetchone()
        cycle = create_cycle(connection, personalized_profile_id=PROFILE_ID, usage_scope="qa",
                             selected_role_ref={"id": "student", "version": "1", "checksum": checksum(PROFILE)},
                             target_set=targets, created_by=PUBLISHER)
        session = create_session(connection, cycle_id=str(cycle["cycle_id"]), created_by=PUBLISHER)
        start_session(connection, session_id=str(session["session_id"]))
        operations = build_m5_ai_operations_snapshot(prompt_packages={
            "semantic_decision": resolve_cycle_dependency(cycle, "m5_semantic_decision"),
            "character_response": resolve_cycle_dependency(cycle, "m5_character_response"),
            "technical_c45": resolve_cycle_dependency(cycle, "m5_technical_c45"),
        }, provider_contract_path=resolve_cycle_dependency(cycle, "provider_contract") / "manifest.json")
        operations["functional_personalization"] = {
            "schema_version": 2, "candidate_checksum": fixed_candidate_digest,
            "compiled_case_checksum": checksum(compiled), "source_snapshot": {"refs": {
                "package": {"compiler": manifest["compiler"]},
                "case": {"case_version_checksum": case_row["content_checksum"]},
            }},
        }
        snapshot, execution = build_assessment_situation(
            assessment_situation_id=as_id, case_value=compiled,
            cycle_ref={"id": str(cycle["id"]), "version": "1", "checksum": checksum({
                "cycle_id": str(cycle["cycle_id"]), "target_set_checksum": cycle["target_set_checksum"],
            })},
            session_ref={"id": str(session["id"]), "version": "1", "checksum": checksum({
                "session_id": str(session["session_id"]), "cycle_id": str(cycle["cycle_id"]),
                "ordinal": session["ordinal"],
            })},
            profile_ref=cycle["profile_ref_json"], profile_snapshot=PROFILE,
            methodology_refs=[{"id": "m2-competencies-4k", "version": "1.1",
                               "checksum": manifest["dependencies"]["m2"]}],
            substitutions=[], qa_evidence=[], policy=policy, ai_operations=operations,
        )
        execution.update(runtime_rules=runtime, runtime_schema_version=3,
                         initial_materials=snapshot["participant_payload"]["initial_materials"],
                         runtime_rule_ref={"source": "functional_generation", "candidate_checksum": fixed_candidate_digest})
        execution["materials"] = [
            {"material_id": item["material_id"], "kind": "initial_material", "speaker_id": None,
             "participant_payload": item, "disclosure_condition": {"type": "initial_presentation"},
             "event_condition": {"type": "scenario_start"}, "reaction_rule": None,
             "result_check": "Initial participant material is available from scenario start."}
            for item in execution["initial_materials"]
        ]
        execution["characters"] = [
            {"character_id": item["character_id"],
             "name_and_role": " / ".join(filter(None, [item["content"].get("Имя"), item["content"].get("Роль")])),
             "public_position": item["content"].get("Текст") or "",
             "known_facts": item["content"].get("Начальные знания") or [],
             "disclosure_constraints": {"material_access": {}, "own_authority_only": True},
             "closed_card": item["content"], "source": item["source"]}
            for item in runtime["characters"]
        ]
        snapshot["execution_payload_ref"]["checksum"] = checksum(execution)
        save_assessment_situation(connection, situation=snapshot, execution_payload=execution,
                                  personalized_profile_id=PROFILE_ID, cycle_db_id=cycle["id"],
                                  session_db_id=session["id"], policy=policy, evidence_ids=[], usage_scope="qa",
                                  qa_authorized_by=PUBLISHER, case_version_db_id=case_row["id"])
        start(connection, as_id)
    return as_id, execution
