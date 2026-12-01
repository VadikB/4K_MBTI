from contextlib import contextmanager
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import release_student_pilot_test as cli


@pytest.fixture
def cli_dependencies(monkeypatch):
    bundle = object()
    bundle_module = SimpleNamespace(
        load_test_release=Mock(return_value=bundle),
        preview_test_release=Mock(return_value={"mode": "preview"}),
        publish_test_release=Mock(return_value={"mode": "publish"}),
    )
    get_connection = Mock(side_effect=AssertionError("Unexpected database access"))
    monkeypatch.setitem(sys.modules, "scripts.student_pilot_test_bundle", bundle_module)
    monkeypatch.setitem(sys.modules, "Api.database", SimpleNamespace(get_connection=get_connection))
    return bundle, bundle_module, get_connection


def test_default_preview_is_offline(cli_dependencies, capsys, monkeypatch):
    bundle, module, get_connection = cli_dependencies
    monkeypatch.setitem(sys.modules, "Api.config", None)
    monkeypatch.setitem(sys.modules, "Api.database", None)

    assert cli.main([]) == 0
    assert json.loads(capsys.readouterr().out) == {"mode": "preview"}
    module.load_test_release.assert_called_once_with()
    module.preview_test_release.assert_called_once_with(bundle)
    module.publish_test_release.assert_not_called()
    get_connection.assert_not_called()


@pytest.mark.parametrize("argv", [
    ["--publish"],
    ["--publish", "--publisher-user-id", "0"],
    ["--publisher-user-id", "42"],
    ["--pub", "--publisher-user-id", "42"],
    ["--publish", "--publisher-user-id", "42", "--database", "agent4k_test"],
])
def test_publish_requires_exact_flag_and_publisher_without_target_override(argv, cli_dependencies):
    _, module, get_connection = cli_dependencies

    with pytest.raises(SystemExit) as exc:
        cli.main(argv)

    assert exc.value.code == 2
    module.load_test_release.assert_not_called()
    get_connection.assert_not_called()


def test_publish_from_other_checkout_stops_before_loading_bundle_or_database(cli_dependencies, monkeypatch):
    _, module, get_connection = cli_dependencies
    monkeypatch.setitem(sys.modules, "Api.config", None)
    monkeypatch.setitem(sys.modules, "Api.database", None)

    with pytest.raises(ValueError, match="STUDENT_TEST_RELEASE_CHECKOUT_REQUIRED"):
        cli.main(["--publish", "--publisher-user-id", "42"])

    module.load_test_release.assert_not_called()
    get_connection.assert_not_called()


@pytest.mark.parametrize(("overrides", "code"), [
    ({"checkout": Path("/development/worktree")}, "CHECKOUT"),
    ({"origin": None}, "ORIGIN"),
    ({"origin": "https://pilot.4k-assistant.ru"}, "ORIGIN"),
    ({"database": "student_battery_pytest_fixture"}, "DATABASE"),
    ({"host": "db.internal"}, "DATABASE"),
])
def test_configured_target_rejects_other_contours(overrides, code):
    values = {
        "checkout": Path("/home/vadim_bogachev/projects/Agent4K-Test"),
        "origin": "https://test.4k-assistant.ru",
        "database": "agent4k_test",
        "host": "localhost",
    }
    cli._require_configured_target(**values)
    values.update(overrides)

    with pytest.raises(ValueError, match=f"STUDENT_TEST_RELEASE_{code}_REQUIRED"):
        cli._require_configured_target(**values)


@pytest.mark.parametrize("flag", ["AGENT4K_ISOLATED_STAND", "AGENT4K_BROWSER_TEST_GATEWAY"])
def test_shared_release_rejects_synthetic_modes(flag, monkeypatch):
    monkeypatch.setenv(flag, "1")

    with pytest.raises(ValueError, match="STUDENT_TEST_RELEASE_SYNTHETIC_MODE"):
        cli._require_nonsynthetic_runtime()


@pytest.mark.parametrize(("variable", "value"), [
    ("PGHOSTADDR", "192.0.2.4"),
    ("PGHOSTADDR", "127.0.0.1,192.0.2.4"),
    ("PGSERVICE", "other-contour"),
])
def test_libpq_overrides_cannot_redirect_connection(variable, value, monkeypatch):
    monkeypatch.delenv("PGSERVICE", raising=False)
    monkeypatch.setenv("PGHOSTADDR", "127.0.0.1")
    cli._require_libpq_target()
    monkeypatch.setenv(variable, value)

    with pytest.raises(ValueError, match="STUDENT_TEST_RELEASE_DATABASE_REQUIRED"):
        cli._require_libpq_target()


@pytest.mark.parametrize(("dbname", "hostaddr", "current", "reads"), [
    ("student_battery_pytest_fixture", "127.0.0.1", "agent4k_test", False),
    ("agent4k_test", "192.0.2.4", "agent4k_test", False),
    ("agent4k_test", "::1", "agent4k_pilot", True),
])
def test_server_database_and_loopback_must_match(dbname, hostaddr, current, reads):
    connection = Mock(info=SimpleNamespace(dbname=dbname, hostaddr=hostaddr))
    connection.execute.return_value.fetchone.return_value = {"database_name": current}

    with pytest.raises(ValueError, match="STUDENT_TEST_RELEASE_DATABASE_REQUIRED"):
        cli._require_test_connection(connection)

    assert connection.execute.called is reads


def test_explicit_publish_passes_verified_connection_and_operator_identity(cli_dependencies, monkeypatch, capsys):
    bundle, module, get_connection = cli_dependencies
    connection = Mock(info=SimpleNamespace(dbname="agent4k_test", hostaddr="127.0.0.1"))
    connection.execute.return_value.fetchone.return_value = {"database_name": "agent4k_test"}

    @contextmanager
    def connect():
        yield connection

    monkeypatch.setattr(cli, "_require_test_environment", lambda: "release-operator")
    get_connection.side_effect = connect

    assert cli.main(["--publish", "--publisher-user-id", "42"]) == 0
    assert json.loads(capsys.readouterr().out) == {"mode": "publish"}
    connection.execute.assert_called_once_with("SELECT current_database() AS database_name")
    module.publish_test_release.assert_called_once_with(connection, bundle, publisher=42, principal="release-operator")
    module.preview_test_release.assert_not_called()
