"""Проверка изоляции временной БД, включая проброшенный порт PostgreSQL в CI."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from Api.assessment.one_reply import require_stand
from Api.assessment.legacy_cleanup_target import ci_cluster_marker


def test_container_requires_attested_cluster_and_exact_stand(monkeypatch):
    marker = "stand-10.2:" + "a" * 48
    token = "b" * 64
    monkeypatch.setenv("AGENT4K_ISOLATED_STAND", "1")
    monkeypatch.setenv("AGENT4K_SYNTHETIC_ONLY", "1")
    monkeypatch.setenv("AGENT4K_STAND_MARKER", marker)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("P4K_LEGACY04_CI_CLUSTER_TOKEN", raising=False)
    c = Mock()
    c.info = SimpleNamespace(host="127.0.0.1", hostaddr="127.0.0.1", port=5432, server_version=160017)
    c.transaction.side_effect = nullcontext

    def execute(query, parameters=None):
        row = {"server_address": "172.18.0.2"}
        if "SELECT count" in query:
            row = {"total": int(parameters == (ci_cluster_marker(token),))}
        elif "shobj_description" in query and parameters != (marker,):
            row = None
        return SimpleNamespace(fetchone=lambda: row)

    c.execute.side_effect = execute

    def refused():
        with pytest.raises(PermissionError, match="ONE_REPLY_SYNTHETIC_STAND_REQUIRED"):
            require_stand(c)

    refused()
    monkeypatch.setenv("P4K_LEGACY04_CI_CLUSTER_TOKEN", "0" * 64)
    refused()
    monkeypatch.setenv("P4K_LEGACY04_CI_CLUSTER_TOKEN", token)
    require_stand(c)
    c.info.port = 55432
    refused()
    c.info.port = 5432
    c.info.hostaddr = "192.0.2.1"
    refused()
    c.info.hostaddr = "127.0.0.1"
    monkeypatch.setenv("AGENT4K_STAND_MARKER", "stand-10.2:" + "0" * 48)
    refused()
