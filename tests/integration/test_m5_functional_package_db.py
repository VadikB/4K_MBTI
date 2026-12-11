from __future__ import annotations

import copy
import json
from contextlib import nullcontext
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from Api import database
from Api.database import ensure_m5_runtime_schema
from Api.m5_case_runtime import checksum
from Api.m5_case_type_catalog import load_case_type_catalog
from Api.m5_catalog_integrity import publication_plan
from Api.m5_package import digest, json_bytes
from Api.m5_storage import M5ImportConflict, import_package, package_readback
from Api.m5_storage import prepare_assessment_situation
from Api.m5_rule_engine import ControlledCharacterAdapter, ControlledSemanticAdapter
from Api.m5_runtime_rules import import_runtime_rule_version, load_runtime_rule_package, resolve_runtime_rules
from Api.m5_scenario_runtime import build_c45, trace
from Api.m6_input_resolver import resolve as resolve_m6_input
from scripts.build_m5_sales_package import build_execution_rules
from scripts.build_m5_functional_package import OUTPUT
from scripts import plan_specialist_program_release as release

RUNTIME_PACKAGE = OUTPUT.parent.parent / "functional-personalization-runtime/1.2.0"
FUNCTIONAL_PACKAGES = OUTPUT.parent


@pytest.fixture
def specialist_release_connection(test_database_url, monkeypatch):
    schema = psycopg.sql.Identifier("m5_release_" + uuid4().hex)
    with psycopg.connect(test_database_url, row_factory=dict_row) as connection:
        connection.execute(psycopg.sql.SQL("CREATE SCHEMA {}").format(schema))
        connection.execute(psycopg.sql.SQL("SET search_path TO {}").format(schema))
        connection.execute("CREATE TABLE users(id BIGINT PRIMARY KEY)")
        connection.execute("INSERT INTO users VALUES (99)")
        connection.execute("CREATE TABLE organizations(id BIGINT PRIMARY KEY)")
        connection.execute("INSERT INTO organizations VALUES (11)")
        connection.execute(
            "CREATE TABLE assessment_personalized_profiles "
            "(id BIGINT PRIMARY KEY, status TEXT NOT NULL, content_json JSONB NOT NULL, "
            "provenance_json JSONB NOT NULL, checksum TEXT NOT NULL)"
        )
        ensure_m5_runtime_schema(connection)
        connection.execute(
            """INSERT INTO assessment_personalized_profiles
               VALUES (7,'ready','{"base_role":"specialist_expert"}','{}',%s)""", ("7" * 64,),
        )
        connection.commit()
        monkeypatch.setattr(database, "get_connection", lambda: nullcontext(connection))
        try:
            yield connection
        finally:
            connection.rollback()
            connection.execute(psycopg.sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


@pytest.mark.integration
@pytest.mark.parametrize("previous_version", ["0.2", "0.3"])
def test_functional_package_round_trip_is_idempotent_and_preserves_old_versions(
    test_database_url, previous_version
):
    package = json.loads((OUTPUT / "case-package.json").read_text())
    manifest = json.loads((OUTPUT / "manifest.json").read_text())
    rules = json.loads((OUTPUT / "execution-rules.json").read_text())
    previous = FUNCTIONAL_PACKAGES / previous_version
    previous_package = json.loads((previous / "case-package.json").read_text())
    previous_manifest = json.loads((previous / "manifest.json").read_text())
    previous_rules = json.loads((previous / "execution-rules.json").read_text())
    with psycopg.connect(test_database_url, row_factory=dict_row) as connection:
        schema = "m5_functional_" + uuid4().hex
        connection.execute(psycopg.sql.SQL("CREATE SCHEMA {}").format(psycopg.sql.Identifier(schema)))
        connection.execute(psycopg.sql.SQL("SET LOCAL search_path TO {}").format(psycopg.sql.Identifier(schema)))
        connection.execute("CREATE TABLE users (id BIGINT PRIMARY KEY)")
        connection.execute("INSERT INTO users VALUES (99)")
        connection.execute(
            "CREATE TABLE assessment_personalized_profiles "
            "(id BIGINT PRIMARY KEY, status TEXT NOT NULL, content_json JSONB NOT NULL, "
            "provenance_json JSONB NOT NULL, checksum TEXT NOT NULL)"
        )
        ensure_m5_runtime_schema(connection)
        old_import = import_package(
            connection,
            package=previous_package,
            manifest=previous_manifest,
            execution_rules=previous_rules,
        )
        old_readback_before = package_readback(connection, old_import["package_db_id"])
        old_checksums = {
            item["case_id"]: item["content_checksum"] for item in old_readback_before["cases"]
        }
        first = import_package(connection, package=package, manifest=manifest, execution_rules=rules)
        second = import_package(connection, package=package, manifest=manifest, execution_rules=rules)
        assert first["created"] is True
        assert second["created"] is False
        old_readback_after = package_readback(connection, old_import["package_db_id"])
        assert {
            item["case_id"]: item["content_checksum"] for item in old_readback_after["cases"]
        } == old_checksums
        assert connection.execute("SELECT count(*) AS count FROM m5_packages").fetchone()["count"] == 2
        assert connection.execute("SELECT count(*) AS count FROM m5_case_versions").fetchone()["count"] == 18
        old_case_id = old_readback_after["cases"][0]["id"]
        new_case_id = package_readback(connection, first["package_db_id"])["cases"][0]["id"]
        catalog_ids = []
        for suffix, package_id, case_version_id in (
            ("old", old_import["package_db_id"], old_case_id),
            ("new", first["package_db_id"], new_case_id),
        ):
            catalog = connection.execute("""
                INSERT INTO m5_catalogs
                    (catalog_id,catalog_version,usage_scope,package_db_id,manifest_json,
                     manifest_checksum,status,published_by,decision_basis,idempotency_key,
                     request_hash,published_at)
                VALUES (%s,'1','qa',%s,%s::jsonb,%s,'published',99,'R03 isolated regression',
                        %s,%s,NOW()) RETURNING id
            """, (
                f"r03-{previous_version}-{suffix}", package_id,
                json.dumps({"case_version_ids": [case_version_id]}),
                f"{previous_version}-{suffix}-manifest", f"{previous_version}-{suffix}-key",
                f"{previous_version}-{suffix}-request",
            )).fetchone()
            connection.execute(
                "INSERT INTO m5_catalog_case_versions(catalog_db_id,case_version_id) VALUES (%s,%s)",
                (catalog["id"], case_version_id),
            )
            catalog_ids.append(int(catalog["id"]))
        linked = connection.execute("""
            SELECT member.catalog_db_id,cv.package_id,cv.content_checksum
            FROM m5_catalog_case_versions member
            JOIN m5_case_versions cv ON cv.id=member.case_version_id
            WHERE member.catalog_db_id=ANY(%s) ORDER BY member.catalog_db_id
        """, (catalog_ids,)).fetchall()
        assert {item["package_id"] for item in linked} == {
            old_import["package_db_id"], first["package_db_id"]
        }
        assert next(item for item in linked if item["package_id"] == old_import["package_db_id"])[
            "content_checksum"
        ] == old_checksums[previous_package["cases"][0]["case_id"]]
        readback = package_readback(connection, first["package_db_id"])
        assert [(item["case_id"], item["case_version"]) for item in readback["cases"]] == [
            (f"CASE.SPEC.{number:02d}", version) for number, version in enumerate(
                ("v0.5", "v0.6", "v0.4", "v0.5", "v0.5", "v0.4", "v0.4", "v0.4", "v0.4"), 1
            )
        ]
        assert sum(item["target_count"] for item in readback["cases"]) == 55
        stored = readback["package"]["runtime_rules_json"]
        assert stored["cases"]["CASE.SPEC.02"]["actorless"] is True
        assert stored["cases"]["CASE.SPEC.07"]["actorless"] is True
        assert stored["cases"]["CASE.SPEC.03"]["scenario"][0]["condition"]
        changed = copy.deepcopy(package)
        changed["cases"][0]["passport"]["16 Инвариантное ядро"] = {"changed": True}
        with pytest.raises(M5ImportConflict, match="PACKAGE_VERSION_CONTENT_CONFLICT"):
            with connection.transaction():
                import_package(connection, package=changed, manifest=manifest, execution_rules=rules)
        connection.rollback()


def read_rules_version(connection, runtime_version_id):
    return connection.execute(
        "SELECT artifact_version FROM m5_runtime_rule_versions WHERE id=%s", (runtime_version_id,)
    ).fetchone()["artifact_version"]
