"""Exercise the shared TEST release lifecycle on an owned disposable PostgreSQL database."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from Api import assessment_programs as programs, m5_one_reply_catalog as bank
from Api.assessment import one_reply
from scripts import release_specialist_test as cli
from tests.integration.test_assessment_program_installation_db import _registry
from tests.one_reply_stand import install, or_db


pytestmark = pytest.mark.integration


def test_shared_publication_atomic_readback_and_read_only_replay(or_db, monkeypatch):
    def publish(c, publisher=or_db.publisher):
        return cli.publish_test_one_reply(c, publisher=publisher, principal="synthetic-operator")

    with or_db() as c:
        one_reply.require_stand(c)
        with pytest.raises(PermissionError, match="ONE_REPLY_SHARED_TEST_REQUIRED"):
            publish(c)
        unauthorized = c.execute(
            "INSERT INTO users(email) VALUES('no-release-rights@example.test') RETURNING id"
        ).fetchone()["id"]
        before = _registry(c)
        assert not before[0] and not before[-1]

    def simulated_test(c):
        one_reply.require_stand(c)
        return "shared_test"

    with monkeypatch.context() as environment:
        environment.setattr(one_reply, "admission", lambda: "shared_test")
        environment.setattr(one_reply, "require_environment", simulated_test)
        with or_db() as c:
            with pytest.raises(PermissionError, match="configuration.publish"):
                publish(c, unauthorized)
            assert _registry(c) == before

            # A bad readback after all INSERTs rolls back the entire package.
            original = programs.publish_definition

            def bad_receipt(*args, **kwargs):
                saved = original(*args, **kwargs)
                return {**saved, "id": -1}

            with monkeypatch.context() as fault:
                fault.setattr(programs, "publish_definition", bad_receipt)
                with pytest.raises(ValueError, match="SPECIALIST_TEST_READBACK_MISMATCH"):
                    publish(c)
            assert _registry(c) == before

        def apply(_):
            with or_db() as c:
                return publish(c)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(apply, range(2))
        assert first == second
        assert first["applied"] and first["readback"] == "PASS"
        assert first["program"] == "specialist_pilot@2.4" and first["admission"] == "shared_test"
        assert first["source_status"] == "WORKING" and first["CURRENT"] is False
        assert first["route"] == cli.preview(one_reply=True)["route"]
        assert first["execution_contract"] == "one_reply_v1"
        assert first["timing"] == {"time_budget_seconds": 7200, "calendar_window_seconds": 259200}

        with or_db() as c:
            c.execute("SET TRANSACTION READ ONLY")
            saved = _registry(c)
            assert publish(c) == first
            assert _registry(c) == saved
            (definition,), (catalog,), (package,), configurations, connections = saved
            assert not connections and len(configurations) == len(before[3]) + 1
            assert definition["id"] == first["program_id"]
            assert definition["definition_checksum"] == first["program_checksum"]
            assert catalog["manifest_checksum"] == first["catalog_checksum"]
            assert package["package_checksum"] == first["package_checksum"]
            execution = definition["source_refs_json"]["assessment_execution"]
            assert execution["admission"] == "shared_test"
            assert execution["source_status"] == "WORKING" and execution["CURRENT"] is False
            assert execution["package"]["manifest_checksum"] == bank.MANIFEST_SHA256
            assert len(execution["route"]) == 8

    # A stand may not overwrite the same version bound to a different admission.
    with or_db() as c:
        with pytest.raises(ValueError, match="PROGRAM_VERSION_CONFLICT"):
            install(c, or_db.publisher)
        assert _registry(c) == saved
