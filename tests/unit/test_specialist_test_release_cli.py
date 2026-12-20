"""TEST publication must retain established target guards and exact repository route."""
from contextlib import nullcontext
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from Api import m5_one_reply_catalog as bank
from Api.assessment import one_reply, one_reply_presentation
from scripts import release_specialist_test as cli


RELEASE = ["--package-version", bank.RELEASE_PACKAGE_VERSION]


def test_preview_is_offline_and_uses_whole_versioned_route():
    process = subprocess.run(
        [sys.executable, "-B", "-c",
         "import sys; sys.modules['Api.database'] = None; "
         "from scripts.release_specialist_test import main; raise SystemExit(main(sys.argv[1:]))", *RELEASE],
        cwd=cli.ROOT, capture_output=True, text=True, check=True,
    )
    result = json.loads(process.stdout)
    assert 'baseline_program' not in result
    assert result['applied'] is False and len(result['route'])==8
    assert result["program"] == "specialist_pilot@2.4.1"
    assert result["program_name"] == "Специалист 2.4"
    assert result["catalog"] == "specialist-pilot@1.9.0"
    assert result["package"]["manifest_checksum"] == bank.RELEASE_MANIFEST_SHA256
    assert result["admission"] == "shared_test"
    assert result["material_presentation"] == one_reply_presentation.REF
    assert result["mechanism"]["m6_mechanism"]["version"] == "3.10.0"
    assert result["mechanism"]["calculation_rule"]["version"] == "1.1.0"
    assert result["assignment_contracts"]["m8_descriptive_wire"]["version"] == "1.1.0"
    assert result["execution"]["m6_start"] == "after_as_closed"
    assert result["source_status"] == "WORKING" and result["CURRENT"] is False
    assert result['route'][5]=={'id':'CASE.SPEC.06','version':'v0.9'}
    assert result["route"][-1]["id"] == "CASE.SPEC.09"
    assert result['role']['checksum']=='c5c2234f9fdd237e14024ea6939e3bc5561fd27bf4fac416a52196dec79cbe8f'


@pytest.mark.parametrize('args', [
    [], ['--publish'], ['--publish','--package-version','1.1.0','--publisher-user-id','7'],
    ['--publish','--one-reply','--publisher-user-id','7'], ['--package-ver','1.5.0'],
    [*RELEASE,'--pub'], [*RELEASE,'--publish'], [*RELEASE,'--publisher-user-id','7'],
    [*RELEASE,'--publish','--publisher-user-id','0'], [*RELEASE,'--publish','--publisher-user-id','-1'],
])
def test_explicit_apply_and_publisher_are_required(args):
    with pytest.raises(SystemExit) as exc:cli.main(args)
    assert exc.value.code==2


def test_wrong_checkout_fails_before_database(monkeypatch):
    monkeypatch.setitem(sys.modules,'Api.database',None)
    with pytest.raises(ValueError,match='CHECKOUT_REQUIRED'):
        cli.main(['--publish','--publisher-user-id','7', *RELEASE])


def test_wrong_connection_refused_before_publication(monkeypatch):
    monkeypatch.setattr(cli, "_require_test_environment", lambda: "operator")
    c = SimpleNamespace(info=SimpleNamespace(dbname="unexpected", hostaddr="127.0.0.1"))
    monkeypatch.setitem(sys.modules, "Api.database", SimpleNamespace(get_connection=lambda: nullcontext(c)))
    monkeypatch.setattr(cli, "publish_test_one_reply", lambda *_a, **_kw: pytest.fail("unexpected publication"))
    with pytest.raises(ValueError, match="DATABASE_REQUIRED"):
        cli.main(["--publish", *RELEASE, "--publisher-user-id", "7"])


def test_shared_publication_refuses_synthetic_admission(monkeypatch):
    monkeypatch.setattr(one_reply, "require_environment", lambda c: "synthetic_only")
    with pytest.raises(PermissionError, match="ONE_REPLY_SHARED_TEST_REQUIRED"):
        cli.publish_test_one_reply(None, publisher=7, principal="operator")


def test_explicit_release_dispatches_after_both_target_checks(monkeypatch, capsys):
    c = object()
    events = []

    def environment():
        events.append("environment")
        return "operator"

    def connect():
        events.append("connection")
        return nullcontext(c)

    def publish(connection, *, publisher, principal, verify_only):
        events.append(("publish", connection, publisher, principal, verify_only))
        return {"program_version": "2.4.1", "readback": "PASS"}

    monkeypatch.setattr(cli, "_require_test_environment", environment)
    monkeypatch.setitem(sys.modules, "Api.database", SimpleNamespace(get_connection=connect))
    monkeypatch.setattr(cli, "_require_test_connection", lambda connection: events.append(("checked", connection)))
    monkeypatch.setattr(cli, "publish_test_one_reply", publish)
    assert cli.main([*RELEASE, "--publish", "--publisher-user-id", "7"]) == 0
    assert events == ["environment", "connection", ("checked", c), ("publish", c, 7, "operator", False)]
    assert json.loads(capsys.readouterr().out) == {"program_version": "2.4.1", "readback": "PASS"}


@pytest.mark.parametrize("version", [
    bank.BACKGROUND_PACKAGE_VERSION, bank.OPPORTUNITY_PACKAGE_VERSION, bank.COMPLETENESS_PACKAGE_VERSION,
])
def test_draft_rejected_for_shared_test_even_with_changed_admission(monkeypatch, version):
    source = bank.load_catalog(bank.ROOT / bank.package_path(version), package_version=version)
    program = {**source["manifest"]["program"], "assignment_ref": "specialist-pilot", "mode": "dialogue"}
    monkeypatch.setattr(one_reply, "admission", lambda: "shared_test")
    monkeypatch.setattr(one_reply, "require_environment", lambda _: "shared_test")
    with pytest.raises(PermissionError, match="ONE_REPLY_SYNTHETIC_STAND_REQUIRED"):
        one_reply.require_publication_version(None, version)
    with pytest.raises(ValueError, match="ONE_REPLY_PROGRAM_BINDING_INVALID"):
        one_reply.validate(program, one_reply.execution(source, "catalog", admission="shared_test"))
