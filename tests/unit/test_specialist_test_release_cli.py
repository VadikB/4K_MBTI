"""TEST publication must retain established target guards and exact repository route."""
from contextlib import nullcontext
import json
import sys
from types import SimpleNamespace

import pytest

from Api.assessment import one_reply
from scripts import release_specialist_test as cli


def test_preview_is_offline_and_uses_whole_versioned_route(monkeypatch,capsys):
    monkeypatch.setitem(sys.modules,'Api.database',None)
    assert cli.main([])==0
    result=json.loads(capsys.readouterr().out)
    assert 'baseline_program' not in result
    assert result['applied'] is False and len(result['route'])==8
    assert result["program"] == "specialist_pilot@2.4"
    assert result["source_status"] == "WORKING" and result["CURRENT"] is False
    assert result['route'][5]=={'id':'CASE.SPEC.06','version':'v0.9'}
    assert result["route"][-1]["id"] == "CASE.SPEC.09"
    assert result['role']['checksum']=='c5c2234f9fdd237e14024ea6939e3bc5561fd27bf4fac416a52196dec79cbe8f'


@pytest.mark.parametrize('args', [
    ['--publish'], ['--publisher-user-id','7'], ['--publish','--publisher-user-id','0'], ['--pub'],
    ['--publish','--one-reply'], ['--one-reply','--publisher-user-id','7'],
    ['--publish','--one-reply','--publisher-user-id','-1'], ['--one-rep'],
])
def test_explicit_apply_and_publisher_are_required(args):
    with pytest.raises(SystemExit) as exc:cli.main(args)
    assert exc.value.code==2


@pytest.mark.parametrize("selection", [[], ["--one-reply"]])
def test_wrong_checkout_fails_before_database(monkeypatch, selection):
    monkeypatch.setitem(sys.modules,'Api.database',None)
    with pytest.raises(ValueError,match='CHECKOUT_REQUIRED'):
        cli.main(['--publish','--publisher-user-id','7', *selection])


def test_publication_requires_explicit_one_reply_even_on_test(monkeypatch):
    monkeypatch.setattr(cli, "_require_test_environment", lambda: "operator")
    monkeypatch.setitem(sys.modules, "Api.database", None)
    with pytest.raises(ValueError, match="SPECIALIST_DIALOGUE_RETIRED"):
        cli.main(["--publish", "--publisher-user-id", "7"])


def test_wrong_connection_refused_before_publication(monkeypatch):
    monkeypatch.setattr(cli, "_require_test_environment", lambda: "operator")
    c = SimpleNamespace(info=SimpleNamespace(dbname="unexpected", hostaddr="127.0.0.1"))
    monkeypatch.setitem(sys.modules, "Api.database", SimpleNamespace(get_connection=lambda: nullcontext(c)))
    monkeypatch.setattr(cli, "publish_test_one_reply", lambda *_a, **_kw: pytest.fail("unexpected publication"))
    with pytest.raises(ValueError, match="DATABASE_REQUIRED"):
        cli.main(["--publish", "--one-reply", "--publisher-user-id", "7"])


def test_shared_publication_refuses_synthetic_admission(monkeypatch):
    monkeypatch.setattr(one_reply, "require_environment", lambda c: "synthetic_only")
    with pytest.raises(PermissionError, match="ONE_REPLY_SHARED_TEST_REQUIRED"):
        cli.publish_test_one_reply(None, publisher=7, principal="operator")


def test_explicit_one_reply_dispatches_after_both_target_checks(monkeypatch, capsys):
    c = object()
    events = []

    def environment():
        events.append("environment")
        return "operator"

    def connect():
        events.append("connection")
        return nullcontext(c)

    def publish(connection, *, publisher, principal):
        events.append(("publish", connection, publisher, principal))
        return {"program_version": "2.4", "readback": "PASS"}

    monkeypatch.setattr(cli, "_require_test_environment", environment)
    monkeypatch.setitem(sys.modules, "Api.database", SimpleNamespace(get_connection=connect))
    monkeypatch.setattr(cli, "_require_test_connection", lambda connection: events.append(("checked", connection)))
    monkeypatch.setattr(cli, "publish_test_one_reply", publish)
    assert cli.main(["--one-reply", "--publish", "--publisher-user-id", "7"]) == 0
    assert events == ["environment", "connection", ("checked", c), ("publish", c, 7, "operator")]
    assert json.loads(capsys.readouterr().out) == {"program_version": "2.4", "readback": "PASS"}
