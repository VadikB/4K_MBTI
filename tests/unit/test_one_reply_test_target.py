"""Admission requires both the configured deployment and its actual database."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from Api import shared_test_target as target
from Api.assessment import one_reply
from Api.config import settings


SOCKET = "/home/vadim_bogachev/.legacy04-c132.release.Abc123Xy/socket"


def test_no_admission_from_flags_or_program_version(monkeypatch):
    for name in ("AGENT4K_ISOLATED_STAND", "AGENT4K_STAND_MARKER", "AGENT4K_SYNTHETIC_ONLY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(target, "_require_test_environment", Mock(side_effect=ValueError("not TEST")))
    assert one_reply.admission() is None
    with pytest.raises(PermissionError):
        one_reply.require_environment(None)
    monkeypatch.setattr(target, "_require_test_environment", lambda: "operator")
    monkeypatch.setenv("AGENT4K_SYNTHETIC_ONLY", "1")
    assert one_reply.admission() is None
    monkeypatch.delenv("AGENT4K_SYNTHETIC_ONLY")
    assert one_reply.admission() == "shared_test"
    wrong = SimpleNamespace(info=SimpleNamespace(dbname="agent4k_pilot", hostaddr="127.0.0.1"))
    with pytest.raises(PermissionError, match="ONE_REPLY_TEST_DATABASE_REQUIRED"):
        one_reply.require_environment(wrong)
    with pytest.raises(ValueError, match="ASSESSMENT_SQL_ALIAS_INVALID"):
        one_reply.permitted_sql("a.b")


@pytest.mark.parametrize("host", ["/tmp/socket", "/var/run/postgresql", SOCKET + "/..", SOCKET + "/extra",
                                  SOCKET.replace(".release.", ".copy."), "prod.internal"])
def test_other_socket_directories_are_not_test(host):
    assert not target._test_socket(host)


def test_socket_requires_same_configured_path_and_owned_private_server(monkeypatch):
    monkeypatch.setattr(target, "_test_socket", lambda h: h == SOCKET)
    monkeypatch.setattr(settings, "db_host", SOCKET)
    c = Mock(info=SimpleNamespace(host=SOCKET, dbname="agent4k_test", hostaddr="", port=5432))
    c.execute.return_value.fetchone.return_value = None
    with pytest.raises(ValueError, match="DATABASE_REQUIRED"):
        target._require_test_connection(c)
    c.execute.return_value.fetchone.return_value = {"verified": 1}
    target._require_test_connection(c)
    assert c.execute.call_args.args[1] == ("agent4k_test",)
    c.info.port = 55432
    with pytest.raises(ValueError, match="DATABASE_REQUIRED"):
        target._require_test_connection(c)
    c.info.port = 5432
    monkeypatch.setattr(settings, "db_host", "localhost")
    with pytest.raises(ValueError, match="DATABASE_REQUIRED"):
        target._require_test_connection(c)
