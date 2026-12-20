"""Exercise the shared TEST release lifecycle on an owned disposable PostgreSQL database."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from Api import assessment_programs as programs, m5_one_reply_catalog as bank, specialist_publication
from Api.assessment import one_reply, one_reply_presentation
from scripts import release_specialist_test as cli
from tests.assessment_assignment_fixtures import release_db
from tests.integration.test_assessment_program_installation_db import _registry, sources


pytestmark = pytest.mark.integration


def test_shared_publication_atomic_readback_and_read_only_replay(release_db, sources, monkeypatch):
    publisher, _, unauthorized = sources

    def publish(c, publisher=publisher):
        return cli.publish_test_one_reply(c, publisher=publisher, principal="synthetic-operator")

    with release_db() as c:
        # A local PostgreSQL connection must fail the production TEST check.
        with pytest.raises((ValueError, PermissionError)):
            publish(c)
        monkeypatch.setattr(one_reply, "require_environment", lambda _: "synthetic_only")
        with pytest.raises(PermissionError, match="ONE_REPLY_SHARED_TEST_REQUIRED"):
            publish(c)
        before = _registry(c)
        assert not before[0] and not before[-1]

    def simulated_test(c):
        # Model only TEST identity on the database created and dropped by release_db.
        assert c.info.dbname.startswith("specialist_release_pytest_")
        assert c.info.server_version // 10000 == 16 and c.info.port != 55432
        return "shared_test"

    with monkeypatch.context() as environment:
        environment.setattr(one_reply, "admission", lambda: "shared_test")
        environment.setattr(one_reply, "require_environment", simulated_test)
        with release_db() as c:
            with pytest.raises(PermissionError, match="configuration.publish"):
                publish(c, unauthorized)
            with pytest.raises(ValueError, match="SPECIALIST_TEST_PUBLICATION_NOT_FOUND"):
                cli.publish_test_one_reply(c, publisher=publisher, principal="synthetic-operator", verify_only=True)
            assert _registry(c) == before

            original_program = specialist_publication._program

            def missing_presentation(*args, **kwargs):
                program = original_program(*args, **kwargs)
                program["source_refs_json"]["assessment_execution"].pop(one_reply_presentation.FIELD)
                return program

            with monkeypatch.context() as fault:
                fault.setattr(specialist_publication, "_program", missing_presentation)
                with pytest.raises(ValueError, match="ONE_REPLY_RELEASE_PRESENTATION_REQUIRED"):
                    publish(c)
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
            with release_db() as c:
                return publish(c)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(apply, range(2))
        assert first == second
        assert first["applied"] and first["readback"] == "PASS"
        assert first["program"] == "specialist_pilot@2.4.1" and first["admission"] == "shared_test"
        assert first["source_status"] == "WORKING" and first["CURRENT"] is False
        assert first["route"] == cli.preview(package_version=bank.RELEASE_PACKAGE_VERSION)["route"]
        assert first["execution_contract"] == "one_reply_v1"
        assert first["timing"] == {"time_budget_seconds": 7200, "calendar_window_seconds": 259200}

        with release_db() as c:
            c.execute("SET TRANSACTION READ ONLY")
            saved = _registry(c)
            assert publish(c) == first
            verified = cli.publish_test_one_reply(c, publisher=publisher, principal="synthetic-operator", verify_only=True)
            assert verified == {**first, "applied": False}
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
            assert execution["package"]["manifest_checksum"] == bank.RELEASE_MANIFEST_SHA256
            assert execution[one_reply_presentation.FIELD] == first["material_presentation"]
            assert execution == first["assessment_execution"]
            assert len(execution["route"]) == 8
            with pytest.raises(ValueError, match="ONE_REPLY_SUPERSEDED_PUBLICATION"):
                specialist_publication.publish(
                    c, publisher=publisher, role_id=first["role_version_id"], route=first["route"],
                    reason="Historical publisher must not create new programs", package_version=bank.PACKAGE_VERSION,
                )

    # A stand may not overwrite the same version bound to a different admission.
    with release_db() as c:
        with pytest.raises(ValueError, match="PROGRAM_VERSION_CONFLICT"):
            specialist_publication.publish(
                c, publisher=publisher, role_id=first["role_version_id"], route=first["route"],
                reason="Isolated admission conflict", package_version=bank.RELEASE_PACKAGE_VERSION,
            )
        assert _registry(c) == saved
