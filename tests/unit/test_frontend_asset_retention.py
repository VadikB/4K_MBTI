from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import time


SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "retain_previous_frontend_assets.sh"
DEPLOY_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "deploy_test_remote.sh"


def _run_retention(current: Path, previous: Path, *, active=(), retained=()) -> None:
    def fingerprints(paths):
        return {f"web/dist/{path.name}": {
            "bytes": path.stat().st_size, "sha256": sha256(path.read_bytes()).hexdigest(),
        } for path in paths}

    manifest = previous.parent / "previous.json"
    manifest.write_text(json.dumps({"assets": fingerprints(active), "retained": fingerprints(retained)}))
    subprocess.run(
        ["sh", str(SCRIPT), str(current), str(previous), "14", str(manifest)],
        check=True,
        capture_output=True,
        text=True,
    )


def test_previous_hashed_chunk_is_retained_without_replacing_current_entrypoint(tmp_path: Path) -> None:
    current = tmp_path / "current"
    previous = tmp_path / "previous"
    current.mkdir()
    previous.mkdir()
    (current / "main.js").write_text("current entrypoint", encoding="utf-8")
    (current / "admin-dashboard-NEWABCDE.js").write_text("new chunk", encoding="utf-8")
    (previous / "main.js").write_text("previous entrypoint", encoding="utf-8")
    (previous / "admin-dashboard-OLDABCDE.js").write_text("old chunk", encoding="utf-8")

    _run_retention(current, previous, active=[previous / "admin-dashboard-OLDABCDE.js"])

    assert (current / "main.js").read_text(encoding="utf-8") == "current entrypoint"
    assert (current / "admin-dashboard-NEWABCDE.js").read_text(encoding="utf-8") == "new chunk"
    assert (current / "admin-dashboard-OLDABCDE.js").read_text(encoding="utf-8") == "old chunk"


def test_expired_hashed_chunk_is_removed(tmp_path: Path) -> None:
    current = tmp_path / "current"
    previous = tmp_path / "previous"
    current.mkdir()
    previous.mkdir()
    expired = previous / "admin-dashboard-EXPIREDD.js"
    expired.write_text("expired chunk", encoding="utf-8")
    old_timestamp = time.time() - 16 * 24 * 60 * 60
    os.utime(expired, (old_timestamp, old_timestamp))

    _run_retention(current, previous, retained=[expired])

    assert not (current / expired.name).exists()


def test_test_deploy_installs_frontend_build_dependencies() -> None:
    deploy_script = DEPLOY_SCRIPT.read_text(encoding="utf-8")

    assert deploy_script.count("npm ci --include=dev") == 1


def test_deploy_refuses_unknown_checkout_before_touching_git_or_service(tmp_path: Path) -> None:
    isolated = tmp_path / 'scripts'
    isolated.mkdir()
    script = isolated / 'deploy_test_remote.sh'
    script.write_bytes(DEPLOY_SCRIPT.read_bytes())
    result = subprocess.run(['sh', str(script)], capture_output=True, text=True)
    assert result.returncode == 1
    assert 'Refusing deployment outside the configured test checkouts' in result.stderr


def test_active_manifest_starts_retention_when_a_chunk_is_replaced(tmp_path: Path) -> None:
    current = tmp_path / "current"
    previous = tmp_path / "previous"
    current.mkdir()
    previous.mkdir()
    name = "active-ABCDEFGH.js"
    old = previous / name
    old.write_text("already open tab")
    cutoff = time.time() - 14 * 86400
    os.utime(old, (cutoff - 60, cutoff - 60))
    expired = previous / "expired-12345678.js"
    expired.write_text("expired")
    os.utime(expired, (cutoff - 1, cutoff - 1))
    recent = previous / "recent-12345678.js"
    recent.write_text("retained")
    os.utime(recent, (cutoff + 60, cutoff + 60))
    unknown = previous / "unknown-12345678.js"
    unknown.write_text("not from a previous build")
    _run_retention(current, previous, active=[old], retained=[expired, recent])
    assert not (current / unknown.name).exists()
    assert unknown.read_text() == "not from a previous build"
    assert (current / name).read_bytes() == old.read_bytes()
    assert (current / name).stat().st_mtime > cutoff
    assert (current / recent.name).stat().st_mtime == recent.stat().st_mtime
    assert not (current / expired.name).exists()
