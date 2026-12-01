"""Prepare a first Student program in an isolated synthetic PostgreSQL database."""
from __future__ import annotations

import argparse
import json
import os

from Api import pilot_plan_binding
from Api.m5_package import digest
from scripts.student_pilot_release_support import (
    RELEASE_MANIFEST, StudentReleaseBundle, _require, lock_program, publish_locked_bundle, release_inputs,
    release_reference,
)


def require_isolated_database(database: str, host: str, principal: str) -> None:
    owned_stand = database.startswith("product4k_pytest_") and os.getenv("AGENT4K_ISOLATED_STAND") == "1"
    named_fixture = database.startswith("student_battery_pytest") and database != os.getenv("DB_NAME")
    _require((owned_stand or named_fixture) and host in {"127.0.0.1", "::1", "localhost"}
             and principal.startswith("synthetic:")
             and bool(principal.removeprefix("synthetic:").strip()), "ISOLATED_TEST_DATABASE_REQUIRED")


def release(connection, *, publisher: int, principal: str) -> dict:
    require_isolated_database(connection.info.dbname, connection.info.host, principal)
    _require(connection.info.hostaddr in {"127.0.0.1", "::1"}, "ISOLATED_TEST_DATABASE_REQUIRED")
    manifest_bytes = RELEASE_MANIFEST.read_bytes()
    manifest, package, bank_manifest, runtime, execution = release_inputs(manifest_bytes)
    definition = {**manifest, "cycle_timing": manifest["isolated_cycle_timing"],
                  "decision_basis": manifest["synthetic_basis"]}
    bundle = StudentReleaseBundle(definition, digest(manifest_bytes), package, bank_manifest, runtime, execution)
    with connection.transaction():
        if connection.info.dbname.startswith("product4k_pytest_"):
            marker = os.getenv("AGENT4K_STAND_MARKER")
            actual = connection.execute("""SELECT shobj_description(oid,'pg_database') AS marker
                FROM pg_database WHERE datname=current_database()""").fetchone()
            _require(marker and actual and actual["marker"] == marker, "ISOLATED_TEST_DATABASE_REQUIRED")
        existing = lock_program(connection, bundle=bundle, publisher=publisher)
        reference = release_reference(bundle)
        publication = {**reference, "principal": principal, "publisher_user_id": publisher}
        if existing is not None:
            recorded = pilot_plan_binding.validate_published_program(connection, existing)["publisher_release"]
            _require(recorded["publisher_user_id"] == publisher
                     and all(recorded.get(key) == value for key, value in reference.items()), "PROGRAM_MISMATCH")
            publication = recorded
        return publish_locked_bundle(connection, bundle, publisher=publisher, publication=publication)


def main() -> int:
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    from psycopg.rows import dict_row

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publisher-user-id", required=True, type=int)
    parser.add_argument("--principal", required=True)
    args = parser.parse_args()
    url = os.environ.get("TEST_DATABASE_URL", "")
    parameters = conninfo_to_dict(url)
    require_isolated_database(parameters.get("dbname", ""), parameters.get("host", ""), args.principal)
    _require(not (set(parameters) - {"dbname", "host", "port", "user", "password", "connect_timeout", "sslmode"}),
             "CONNECTION_OPTIONS_INVALID")
    with psycopg.connect(url, row_factory=dict_row) as connection:
        result = release(connection, publisher=args.publisher_user_id, principal=args.principal)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
