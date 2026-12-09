"""Run the actual shell procedures against disposable Git repos and fake tools."""
from __future__ import annotations

import json
import os
import shutil
import shlex
from pathlib import Path
import subprocess
import sys
import time
import textwrap

import pytest


ROOT = Path(__file__).resolve().parents[2]
TEST_ROOT = "/home/vadim_bogachev/projects/Agent4K-Test"
DEPLOY = (ROOT / "scripts/deploy_test_remote.sh").read_text(encoding="utf-8")
WORKFLOW = (ROOT / ".github/workflows/backend-tests.yml").read_text(encoding="utf-8")


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def executable(path: Path, source: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(source).lstrip(), encoding="utf-8")
    path.chmod(0o755)


def bootstrap_source() -> str:
    return textwrap.dedent(WORKFLOW.split("<<'REMOTE'\n", 1)[1].split("\n          REMOTE", 1)[0])


@pytest.fixture
def stand(tmp_path: Path, request: pytest.FixtureRequest) -> dict:
    generated = getattr(request, "param", False)
    repo = tmp_path / "test-checkout"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Synthetic deploy test")
    git(repo, "config", "user.email", "deploy@example.invalid")
    (repo / ".gitignore").write_text(".venv/\n.public-origin.json\n.runtime/\n.env\n", encoding="utf-8")
    (repo / "scripts").mkdir()
    (repo / "web/dist").mkdir(parents=True)
    (repo / "web/fonts").mkdir()
    (repo / "web/fonts/test.woff2").write_bytes(b"synthetic font")
    (repo / "web/style.css").write_text('@font-face{src:url("./fonts/test.woff2")}')
    stylesheet = '<link rel="stylesheet" href="/web/style.css">'
    (repo / "scripts/retain_previous_frontend_assets.sh").write_bytes(
        (ROOT / "scripts/retain_previous_frontend_assets.sh").read_bytes()
    )
    # This stale script cannot deploy anything. Bootstrap must load the new Git blob.
    (repo / "scripts/deploy_test_remote.sh").write_text("exit 71\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nversion = "2.0.31"\n', encoding="utf-8")
    (repo / "package-lock.json").write_text("{}")
    (repo / "requirements.txt").write_text("synthetic==1\n")
    (repo / "web/index.html").write_text(stylesheet + '<script src="/web/dist/main.js?v=2.0.31"></script>')
    (repo / "web/dist/main.js").write_text(
        'import "/web/dist/real-12345678.js"; import "/web/dist/older-12345678.js";'
    )
    (repo / "web/dist/real-12345678.js").write_text("historical chunk")
    (repo / "web/dist/older-12345678.js").write_text("another historical chunk")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Earlier frontend build")
    git(repo, "rm", "-q", "web/dist/real-12345678.js", "web/dist/older-12345678.js")
    (repo / "web/dist/main.js").write_text('import "/web/dist/old-ABCDEFGH.js";', encoding="utf-8")
    (repo / "web/dist/old-ABCDEFGH.js").write_text("old-hashed-chunk", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Old test deployment")
    old = git(repo, "rev-parse", "HEAD")

    source = DEPLOY.replace(TEST_ROOT, str(repo))
    (repo / "Api").mkdir()
    (repo / "Api/public_origin.py").write_bytes((ROOT / "Api/public_origin.py").read_bytes())
    (repo / "scripts/configure_public_origin.py").write_bytes((ROOT / "scripts/configure_public_origin.py").read_bytes())
    (repo / "scripts/deploy_test_remote.sh").write_text(source, encoding="utf-8")
    for name in ("frontend_manifest.py", "check_https_release.py", "retain_previous_frontend_assets.sh"):
        (repo / "scripts" / name).write_bytes((ROOT / "scripts" / name).read_bytes())
    (repo / "requirements.txt").write_text("synthetic==2\n")
    (repo / "web/index.html").write_text(stylesheet + '<script src="/web/dist/main.js?v=2.0.34"></script>')
    (repo / "pyproject.toml").write_text('[project]\nversion = "2.0.34"\n', encoding="utf-8")
    (repo / "web/dist/main.js").write_text("checked-entrypoint", encoding="utf-8")
    git(repo, "rm", "-q", "web/dist/old-ABCDEFGH.js")
    if generated:
        (repo / ".gitignore").write_text((repo / ".gitignore").read_text() + "/web/dist/\n")
        git(repo, "rm", "-fq", "web/dist/main.js")
        (repo / "synthetic-build.json").write_text(json.dumps({
            "main.js": 'import "/web/dist/first-12345678.js";',
            "first-12345678.js": "first generated chunk",
        }))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "CI-checked candidate")
    target = git(repo, "rev-parse", "HEAD")

    if generated:
        (repo / "pyproject.toml").write_text('[project]\nversion = "2.0.35"\n')
        (repo / "web/index.html").write_text(stylesheet + '<script src="/web/dist/main.js?v=2.0.35"></script>')
        (repo / "synthetic-build.json").write_text(json.dumps({
            "main.js": 'import "/web/dist/next-12345678.js";',
            "next-12345678.js": "next generated chunk",
        }))
    else:
        (repo / "web/dist/main.js").write_text("future-unchecked-entrypoint", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "Later main must not be deployed by an older run")
    future = git(repo, "rev-parse", "HEAD")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "main")
    git(repo, "switch", "--detach", old)
    git(repo, "branch", "-f", "main", old)

    fakebin = tmp_path / "bin"
    log = tmp_path / "commands.log"
    env = dict(os.environ, PATH=f"{fakebin}{os.pathsep}{os.environ['PATH']}",
               SYNTHETIC_DEPLOY_LOG=str(log), SYNTHETIC_ONCE=str(tmp_path / "once"),
               SYNTHETIC_TMP_GIT=str(repo), SYNTHETIC_OLD=old, TMPDIR=str(tmp_path),
               SYNTHETIC_PYTHON=sys.executable)
    executable(repo / ".venv/bin/pip", """
        #!/bin/sh
        printf 'pip %s\\n' "$*" >> "$SYNTHETIC_DEPLOY_LOG"
        case "$1" in
          download)
            [ "${SYNTHETIC_PYPI_FAIL:-0}" = 0 ] || exit 23
            for directory do :; done
            touch "$directory/synthetic-2-py3-none-any.whl"
            ;;
          install)
            test "$2" = --no-index || exit 24
            printf new > "$SYNTHETIC_TMP_GIT/.venv/runtime"
            ;;
          *) exit 25 ;;
        esac
    """)
    (repo / ".venv/runtime").write_text("old")
    env["SYNTHETIC_REAL_GIT"] = shutil.which("git")
    executable(fakebin / "git", """
        #!/bin/sh
        if [ "$1" = fetch ]; then
          printf 'git fetch\n' >> "$SYNTHETIC_DEPLOY_LOG.git"
          if [ "${SYNTHETIC_GITHUB_FAIL:-0}" = 1 ]; then exit 26; fi
          if [ "${SYNTHETIC_OFFLINE_AFTER_SWITCH:-0}" = 1 ] && grep -q '^sudo ' "$SYNTHETIC_DEPLOY_LOG"; then exit 26; fi
        fi
        exec "$SYNTHETIC_REAL_GIT" "$@"
    """)
    executable(fakebin / "node", "#!/bin/sh\nprintf 'tool-version\\n'\n")
    executable(repo / ".venv/bin/python", f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
    executable(fakebin / "npm", """
        #!/bin/sh
        printf 'npm %s\\n' "$*" >> "$SYNTHETIC_DEPLOY_LOG"
        if [ "${SYNTHETIC_OFFLINE_AFTER_SWITCH:-0}" = 1 ] && grep -q '^sudo ' "$SYNTHETIC_DEPLOY_LOG"; then exit 24; fi
        if [ "$1" = ci ] && [ "${SYNTHETIC_NPM_FAIL:-0}" = 1 ]; then exit 24; fi
        if [ "$*" = 'run build:web' ] && [ "${SYNTHETIC_BUILD_FAIL:-0}" = 1 ] && [ ! -e "$SYNTHETIC_ONCE" ]; then
          touch "$SYNTHETIC_ONCE"
          exit 1
        fi
        if [ "$*" = 'run build:web' ] && [ -f synthetic-build.json ]; then
          "$SYNTHETIC_PYTHON" -c 'import json; from pathlib import Path; dist=Path("web/dist"); dist.mkdir(parents=True, exist_ok=True); [(dist / k).write_text(v) for k,v in json.loads(Path("synthetic-build.json").read_text()).items()]'
        fi
    """)
    executable(fakebin / "sudo", """
        #!/bin/sh
        test "$*" = '-n systemctl restart agent4k-test.service' || exit 99
        printf 'sudo %s\\n' "$*" >> "$SYNTHETIC_DEPLOY_LOG"
    """)
    executable(fakebin / "sleep", "#!/bin/sh\nexit 0\n")
    executable(fakebin / "curl", """
        #!/bin/sh
        for url do :; done
        phase=previous
        if [ "$(git rev-parse HEAD)" != "$SYNTHETIC_OLD" ]; then
          phase=target
        elif grep -q '^sudo ' "$SYNTHETIC_DEPLOY_LOG" 2>/dev/null; then
          phase=rollback
        fi
        printf 'curl %s %s\n' "$phase" "$url" >> "$SYNTHETIC_DEPLOY_LOG"
        case "$url" in
          */users/version)
            .venv/bin/python -c 'import json,tomllib,os,sys; print(json.dumps({"version": "0.0.0" if sys.argv[1] == "rollback" and os.getenv("SYNTHETIC_ROLLBACK_FAIL") == "version" else tomllib.load(open("pyproject.toml","rb"))["project"]["version"], "public_origin": os.getenv("SYNTHETIC_SMOKE_ORIGIN", "https://test.4k-assistant.ru") if sys.argv[1] == "target" else ("https://wrong.example.com" if sys.argv[1] == "rollback" and os.getenv("SYNTHETIC_ROLLBACK_FAIL") == "origin" else os.getenv("SYNTHETIC_PREVIOUS_ORIGIN", "https://previous.example.com"))}))' "$phase"
            ;;
          */health/ready)
            if [ "$phase" = rollback ] && [ "${SYNTHETIC_ROLLBACK_FAIL:-}" = database ]; then
              printf '{"status":"ready","database":"unavailable"}'
            else
              printf '{"status":"ready","database":"ready"}'
            fi
            ;;
          http://127.0.0.1:8002/) cat web/index.html ;;
          */web/*)
            if [ "$phase" = target ] && [ "${SYNTHETIC_SMOKE_FAIL:-0}" = 1 ]; then exit 1; fi
            if [ "$phase" = rollback ] && [ "${SYNTHETIC_ROLLBACK_FAIL:-}" = static ]; then printf 'corrupted static'; exit; fi
            cat "${url#http://127.0.0.1:8002/}"
            ;;
          *) exit 98 ;;
        esac
    """)
    return {"repo": repo, "old": old, "target": target, "future": future,
            "source": source, "env": env, "log": log}


def run_deploy(stand: dict, commit: str, *, bootstrap: bool = False, **env) -> subprocess.CompletedProcess:
    repo = stand["repo"]
    if bootstrap:
        command = ["sh", "-c", bootstrap_source().replace(TEST_ROOT, str(repo)), "bootstrap", commit]
    else:
        command = ["sh", "-c", stand["source"], str(repo / "scripts/deploy_test_remote.sh"), commit]
    return subprocess.run(command, env=dict(stand["env"], **env), capture_output=True, text=True)


def test_workflow_preserves_ssh_security_and_pins_ci_commit() -> None:
    assert 'DEPLOY_COMMIT: ${{ github.sha }}' in WORKFLOW
    assert 'sh -s -- "$DEPLOY_COMMIT"' in WORKFLOW
    assert '-o StrictHostKeyChecking=yes' in WORKFLOW
    assert '-o IdentitiesOnly=yes' in WORKFLOW
    assert 'SHA256:WaR/8vp4pqCqig4CjWai9WN0GGW93FJGtDFXf1GgYbo' in WORKFLOW
    assert '/home/user1/' not in WORKFLOW
    assert TEST_ROOT in bootstrap_source()
    subprocess.run(["sh", "-n"], input=bootstrap_source(), text=True, check=True)


def test_bootstrap_uses_checked_git_script_not_stale_checkout(stand: dict) -> None:
    result = run_deploy(stand, stand["target"], bootstrap=True)
    assert result.returncode == 0, result.stderr
    assert git(stand["repo"], "rev-parse", "HEAD") == stand["target"]
    assert (stand["repo"] / "web/dist/main.js").read_text() == "checked-entrypoint"
    assert (stand["repo"] / "web/dist/old-ABCDEFGH.js").read_text() == "old-hashed-chunk"
    assert stand["future"] not in result.stdout
    assert '"origin": "https://test.4k-assistant.ru"' in (stand["repo"] / ".public-origin.json").read_text()
    ledger = stand["repo"] / ".runtime/deletion-ledger/deletion-intents.jsonl"
    assert ledger.is_file()
    assert ledger.stat().st_mode & 0o777 == 0o600
    assert f"DELETION_LEDGER_PATH={ledger}" in (stand["repo"] / ".env").read_text()


def test_deploy_accepts_system_temp_directory_alias(stand: dict) -> None:
    parent = stand["repo"].parent
    alias = parent / "temp-alias"
    temp = parent / "temp-physical"
    temp.mkdir()
    alias.symlink_to(temp, target_is_directory=True)
    fakebin = Path(stand["env"]["PATH"].split(os.pathsep)[0])
    mktemp = shlex.quote(shutil.which("mktemp"))
    executable(fakebin / "mktemp", f'''#!/bin/sh
        if [ "$1" = -d ]; then exec {mktemp} -d "$SYNTHETIC_TEMP_ALIAS/deploy.XXXXXX"; fi
        exec {mktemp} "$@"
    ''')

    result = run_deploy(stand, stand["target"], bootstrap=True, SYNTHETIC_TEMP_ALIAS=str(alias))

    assert result.returncode == 0, result.stderr
    assert git(stand["repo"], "rev-parse", "HEAD") == stand["target"]
    assert not list(temp.iterdir())


@pytest.mark.parametrize("previous", [None, '{"schema_version":1,"mode":"public","origin":"https://old.example.com"}'])
def test_effective_origin_mismatch_rolls_back_public_config_without_touching_dotenv(stand: dict, previous) -> None:
    config = stand["repo"] / ".public-origin.json"
    dotenv = stand["repo"] / ".env"
    dotenv.write_text("APP_BASE_URL=http://127.0.0.1:8002\nSYNTHETIC_SECRET=not-a-real-secret\n")
    original = dotenv.read_bytes()
    if previous is not None:
        config.write_text(previous)
    result = run_deploy(stand, stand["target"], bootstrap=True,
                        SYNTHETIC_SMOKE_ORIGIN="https://wrong.example.com")
    assert result.returncode == 1
    assert "effective public origin" in result.stderr
    assert git(stand["repo"], "rev-parse", "HEAD") == stand["old"]
    assert dotenv.read_bytes() == original
    if previous is None:
        assert not config.exists()
    else:
        assert config.read_text() == previous


@pytest.mark.parametrize("failure", ["SYNTHETIC_NPM_FAIL", "SYNTHETIC_BUILD_FAIL", "SYNTHETIC_PYPI_FAIL", "SYNTHETIC_GITHUB_FAIL"])
def test_preflight_failure_does_not_switch_or_restart(stand: dict, failure: str) -> None:
    result = run_deploy(stand, stand["target"], bootstrap=True, **{failure: "1"})
    assert result.returncode != 0
    assert git(stand["repo"], "rev-parse", "HEAD") == stand["old"]
    assert (stand["repo"] / ".venv/runtime").read_text() == "old"
    assert not stand["log"].exists() or "sudo" not in stand["log"].read_text()
    assert (stand["repo"] / "web/dist/old-ABCDEFGH.js").is_file()
    assert git(stand["repo"], "worktree", "list", "--porcelain").count("worktree ") == 1


def test_post_switch_failure_rolls_back_without_network(stand: dict) -> None:
    result = run_deploy(stand, stand["target"], bootstrap=True, SYNTHETIC_SMOKE_FAIL="1")
    assert result.returncode == 1, result.stderr
    assert f'rolling back to {stand["old"]}' in result.stderr
    assert git(stand["repo"], "rev-parse", "HEAD") == stand["old"]
    assert (stand["repo"] / ".venv/runtime").read_text() == "old"
    assert (stand["repo"] / "web/dist/old-ABCDEFGH.js").is_file()
    commands = stand["log"].read_text().splitlines()
    assert commands.count("npm ci --include=dev") == commands.count("npm run build:web") == 1
    assert commands.count("sudo -n systemctl restart agent4k-test.service") == 2
    assert sum(line.startswith("pip download ") for line in commands) == 1
    assert sum(line.startswith("pip install --no-index ") for line in commands) == 1
    assert "curl rollback http://127.0.0.1:8002/health/ready" in commands
    assert "curl rollback http://127.0.0.1:8002/users/version" in commands
    assert "curl rollback http://127.0.0.1:8002/web/fonts/test.woff2" in commands
    assert "Rollback verified" in result.stderr
    assert not list(Path(stand["env"]["TMPDIR"]).glob("*/previous.json"))


@pytest.mark.parametrize("failure", ["database", "version", "origin", "static"])
def test_failed_rollback_verification_keeps_private_backups(stand: dict, failure: str) -> None:
    result = run_deploy(stand, stand["target"], bootstrap=True,
                        SYNTHETIC_SMOKE_FAIL="1", SYNTHETIC_ROLLBACK_FAIL=failure)
    assert result.returncode == 1, result.stderr
    assert "Rollback verified" not in result.stderr
    marker = "Rollback incomplete; recovery snapshot retained in private directory "
    assert marker in result.stderr
    backup = Path(result.stderr.split(marker)[-1].splitlines()[0])
    assert backup.stat().st_mode & 0o777 == 0o700
    assert (backup / "previous.json").is_file()
    assert (backup / "previous-dist/old-ABCDEFGH.js").read_text() == "old-hashed-chunk"
    assert (backup / "previous-venv/runtime").read_text() == "old"
    assert git(stand["repo"], "rev-parse", "HEAD") == stand["old"]


@pytest.mark.parametrize("smoke_failure", [False, True])
def test_admin03_transition_stops_old_writers_and_never_restores_incompatible_code(
    stand: dict, smoke_failure: bool,
) -> None:
    # The disposable fixture uses older synthetic version numbers; select the
    # exact same transition branch without changing product release constants.
    stand["source"] = stand["source"].replace('"2.1.39"', '"2.0.31"').replace('"2.1.40"', '"2.0.34"')
    fakebin = Path(stand["env"]["PATH"].split(os.pathsep)[0])
    executable(fakebin / "sudo", """
        #!/bin/sh
        case "$*" in
          '-n systemctl stop agent4k-test.service'|'-n systemctl start agent4k-test.service') ;;
          *) exit 99 ;;
        esac
        printf 'sudo %s\n' "$*" >> "$SYNTHETIC_DEPLOY_LOG"
    """)
    result = run_deploy(stand, stand["target"], SYNTHETIC_SMOKE_FAIL="1" if smoke_failure else "0")
    assert result.returncode == (1 if smoke_failure else 0), result.stderr
    commands = stand["log"].read_text().splitlines()
    assert 'sudo -n systemctl stop agent4k-test.service' in commands
    assert 'sudo -n systemctl start agent4k-test.service' in commands
    assert not any('systemctl restart' in command for command in commands)
    assert git(stand["repo"], "rev-parse", "HEAD") == stand["target"]
    if smoke_failure:
        assert 'retaining the new checkout for compatible recovery' in result.stderr


def test_dirty_checkout_is_rejected_without_mutation_or_restart(stand: dict) -> None:
    dirty = stand["repo"] / "pyproject.toml"
    dirty.write_text("user-owned local change", encoding="utf-8")
    result = run_deploy(stand, stand["target"], bootstrap=True)
    assert result.returncode == 1
    assert 'tracked local changes' in result.stderr
    assert dirty.read_text() == "user-owned local change"
    assert git(stand["repo"], "rev-parse", "HEAD") == stand["old"]
    assert not stand["log"].exists()


def test_older_target_is_rejected_without_restart(stand: dict) -> None:
    git(stand["repo"], "switch", "--detach", stand["future"])
    result = run_deploy(stand, stand["target"])
    assert result.returncode == 1
    assert 'behind or divergent' in result.stderr
    assert git(stand["repo"], "rev-parse", "HEAD") == stand["future"]
    assert not stand["log"].exists()


@pytest.mark.parametrize("bootstrap", [False, True])
@pytest.mark.parametrize("commit", ["main", "abc; touch bad", "a" * 39, "f" * 40])
def test_invalid_or_missing_commit_is_rejected_before_deploy(stand: dict, commit: str, bootstrap: bool) -> None:
    result = run_deploy(stand, commit, bootstrap=bootstrap)
    assert result.returncode != 0
    assert git(stand["repo"], "rev-parse", "HEAD") == stand["old"]
    assert not stand["log"].exists()
    assert not (stand["repo"] / "bad").exists()


def test_legacy_invocation_without_commit_still_fast_forwards_main(stand: dict) -> None:
    result = run_deploy(stand, "")
    assert result.returncode == 0, result.stderr
    assert git(stand["repo"], "rev-parse", "HEAD") == stand["future"]


def test_commit_outside_main_is_rejected(stand: dict) -> None:
    git(stand["repo"], "switch", "-c", "unreviewed", stand["old"])
    (stand["repo"] / "foreign.txt").write_text("unreviewed", encoding="utf-8")
    git(stand["repo"], "add", ".")
    git(stand["repo"], "commit", "-qm", "Not in origin/main")
    foreign = git(stand["repo"], "rev-parse", "HEAD")
    git(stand["repo"], "switch", "--detach", stand["old"])
    result = run_deploy(stand, foreign, bootstrap=True)
    assert result.returncode != 0
    assert git(stand["repo"], "rev-parse", "HEAD") == stand["old"]
    assert not stand["log"].exists()


@pytest.mark.parametrize("path", ["web/index.html", "web/style.css", "web/fonts/test.woff2", "package-lock.json"])
def test_compare_git_checks_each_manifest_input(stand: dict, path: str) -> None:
    repo = stand["repo"]
    git(repo, "switch", "--detach", stand["target"])
    args = [sys.executable, "scripts/frontend_manifest.py", "--source", stand["target"], "--compare-git"]
    subprocess.run(args, cwd=repo, check=True, capture_output=True)
    changed = repo / path
    changed.write_bytes(changed.read_bytes() + b" ")
    result = subprocess.run(args, cwd=repo, capture_output=True, text=True)
    assert result.returncode != 0
    assert path in result.stderr


@pytest.mark.parametrize("foreign", ["expired-12345678.js", "recent-12345678.js", "real-12345678.js"])
def test_deploy_refuses_unproven_dist_chunk_even_if_name_looks_generated(stand: dict, foreign: str) -> None:
    repo = stand["repo"]
    file = repo / "web/dist" / foreign
    file.write_text("owner file")
    if foreign.startswith("expired"):
        old = time.time() - 15 * 86400
        os.utime(file, (old, old))
    result = run_deploy(stand, stand["target"], bootstrap=True)
    assert result.returncode != 0, result.stderr
    assert foreign in result.stderr
    assert file.read_text() == "owner file"
    assert git(repo, "rev-parse", "HEAD") == stand["old"]
    assert "sudo" not in stand["log"].read_text()


def test_deploy_expires_only_verified_historical_chunks(stand: dict) -> None:
    repo = stand["repo"]
    recent = repo / "web/dist/real-12345678.js"
    recent.write_text("historical chunk")
    expired = repo / "web/dist/older-12345678.js"
    expired.write_text("another historical chunk")
    old = time.time() - 15 * 86400
    os.utime(expired, (old, old))

    result = run_deploy(stand, stand["target"], bootstrap=True)

    assert result.returncode == 0, result.stderr
    assert git(repo, "rev-parse", "HEAD") == stand["target"]
    assert recent.read_text() == "historical chunk"
    assert not expired.exists()
    assert (repo / "web/dist/old-ABCDEFGH.js").read_text() == "old-hashed-chunk"


@pytest.mark.parametrize("stand", [True], indirect=True)
def test_tracked_and_generated_transitions_use_receipts_and_expire_only_owned_chunks(stand: dict) -> None:
    repo = stand["repo"]
    receipt = repo / ".runtime/frontend-release.json"
    dist = repo / "web/dist"

    first = run_deploy(stand, stand["target"], bootstrap=True)
    assert first.returncode == 0, first.stderr
    assert git(repo, "rev-parse", "HEAD") == stand["target"]
    assert git(repo, "ls-files", "--", "web/dist") == ""
    first_receipt = json.loads(receipt.read_text())
    assert first_receipt["source_sha"] == stand["target"]
    assert first_receipt["version"] == "2.0.34"
    assert first_receipt["retained"].keys() == {"web/dist/old-ABCDEFGH.js"}
    assert "curl target http://127.0.0.1:8002/web/dist/old-ABCDEFGH.js" in stand["log"].read_text()

    foreign = dist / "unrelated-12345678.js"
    foreign.write_text("owner file")
    old_timestamp = time.time() - 15 * 86400
    os.utime(foreign, (old_timestamp, old_timestamp))
    stand["env"].update(SYNTHETIC_OLD=stand["target"],
                        SYNTHETIC_PREVIOUS_ORIGIN="https://test.4k-assistant.ru")
    stand["log"].unlink()
    blocked = run_deploy(stand, stand["future"], bootstrap=True)
    assert blocked.returncode != 0 and foreign.name in blocked.stderr
    assert foreign.read_text() == "owner file"
    assert git(repo, "rev-parse", "HEAD") == stand["target"]
    assert "sudo" not in stand["log"].read_text()
    foreign.unlink()

    legacy = dist / "old-ABCDEFGH.js"
    os.utime(legacy, (old_timestamp, old_timestamp))
    before = dist / "first-12345678.js"
    assert first_receipt["assets"][f"web/dist/{before.name}"]["bytes"] == len(before.read_bytes())
    # No commit has this path under web/dist. Git ancestry alone cannot prove it.
    assert git(repo, "log", "--all", "--format=%H", "--", f"web/dist/{before.name}") == ""
    second = run_deploy(stand, stand["future"], bootstrap=True)
    assert second.returncode == 0, second.stderr
    assert git(repo, "rev-parse", "HEAD") == stand["future"]
    assert not legacy.exists()
    assert before.read_text() == "first generated chunk"
    assert (dist / "next-12345678.js").read_text() == "next generated chunk"
    second_receipt = json.loads(receipt.read_text())
    assert second_receipt["source_sha"] == stand["future"]
    assert second_receipt["version"] == "2.0.35"
    assert second_receipt["retained"] == {f"web/dist/{before.name}": first_receipt["assets"][f"web/dist/{before.name}"]}
    assert "curl target http://127.0.0.1:8002/web/dist/first-12345678.js" in stand["log"].read_text()


@pytest.mark.parametrize("stand", [True], indirect=True)
@pytest.mark.parametrize("transition", ["tracked", "generated"])
def test_transition_failures_keep_and_restore_previous_release_offline(stand: dict, transition: str) -> None:
    repo = stand["repo"]
    receipt = repo / ".runtime/frontend-release.json"
    if transition == "tracked":
        previous, candidate = stand["old"], stand["target"]
    else:
        first = run_deploy(stand, stand["target"], bootstrap=True)
        assert first.returncode == 0, first.stderr
        previous, candidate = stand["target"], stand["future"]
        stand["env"].update(SYNTHETIC_OLD=previous,
                            SYNTHETIC_PREVIOUS_ORIGIN="https://test.4k-assistant.ru")
        stand["log"].unlink()
    previous_receipt = receipt.read_bytes() if receipt.exists() else None
    dist = repo / "web/dist"
    previous_dist = {p.name: p.read_bytes() for p in dist.iterdir()}
    origin = repo / ".public-origin.json"
    original_origin = origin.read_bytes() if origin.exists() else None

    preflight = run_deploy(stand, candidate, bootstrap=True, SYNTHETIC_NPM_FAIL="1")
    assert preflight.returncode != 0
    assert git(repo, "rev-parse", "HEAD") == previous
    assert "sudo" not in stand["log"].read_text()
    assert {p.name: p.read_bytes() for p in dist.iterdir()} == previous_dist
    assert (receipt.read_bytes() if receipt.exists() else None) == previous_receipt

    stand["log"].unlink()
    fetch_log = Path(str(stand["log"]) + ".git")
    fetch_log.unlink()
    failed = run_deploy(stand, candidate, bootstrap=True, SYNTHETIC_SMOKE_FAIL="1",
                        SYNTHETIC_OFFLINE_AFTER_SWITCH="1")
    assert failed.returncode == 1 and f"Rollback verified: {previous}" in failed.stderr, failed.stderr
    assert git(repo, "rev-parse", "HEAD") == previous
    assert {p.name: p.read_bytes() for p in dist.iterdir()} == previous_dist
    assert (receipt.read_bytes() if receipt.exists() else None) == previous_receipt
    assert (origin.read_bytes() if origin.exists() else None) == original_origin
    commands = stand["log"].read_text().splitlines()
    assert fetch_log.read_text().splitlines() == ["git fetch"]
    assert commands.count("npm ci --include=dev") == commands.count("npm run build:web") == 1
    assert commands.count("sudo -n systemctl restart agent4k-test.service") == 2
    for target in ("users/version", "health/ready", "web/dist/old-ABCDEFGH.js", "web/fonts/test.woff2"):
        assert f"curl rollback http://127.0.0.1:8002/{target}" in commands


@pytest.mark.parametrize("stand", [True], indirect=True)
@pytest.mark.parametrize("bad_receipt", ["missing", "source", "checksum"])
def test_generated_live_release_requires_matching_successful_receipt(stand: dict, bad_receipt: str) -> None:
    repo = stand["repo"]
    first = run_deploy(stand, stand["target"], bootstrap=True)
    assert first.returncode == 0, first.stderr
    stand["env"].update(SYNTHETIC_OLD=stand["target"],
                        SYNTHETIC_PREVIOUS_ORIGIN="https://test.4k-assistant.ru")
    stand["log"].unlink()
    path = repo / ".runtime/frontend-release.json"
    if bad_receipt == "missing":
        path.unlink()
    else:
        receipt = json.loads(path.read_text())
        if bad_receipt == "source":
            receipt["source_sha"] = stand["old"]
        else:
            receipt["assets"]["web/dist/first-12345678.js"]["sha256"] = "0" * 64
        path.write_text(json.dumps(receipt))

    result = run_deploy(stand, stand["future"], bootstrap=True)
    assert result.returncode != 0
    assert "receipt is missing" in result.stderr or "не соответствует манифесту" in result.stderr
    assert git(repo, "rev-parse", "HEAD") == stand["target"]
    assert "sudo" not in stand["log"].read_text()
    assert (repo / "web/dist/first-12345678.js").read_text() == "first generated chunk"


@pytest.mark.parametrize("stand", [True], indirect=True)
def test_receipt_publication_failure_rolls_back_even_when_temp_cleanup_fails(stand: dict) -> None:
    fakebin = Path(stand["env"]["PATH"].split(os.pathsep)[0])
    mv = shlex.quote(shutil.which("mv"))
    rm = shlex.quote(shutil.which("rm"))
    executable(fakebin / "mv", f'''#!/bin/sh
        case "$*" in *".runtime/frontend-release.json") exit 1 ;; esac
        exec {mv} "$@"
    ''')
    executable(fakebin / "rm", f'''#!/bin/sh
        case "$*" in *".runtime/.frontend-release."*) exit 1 ;; esac
        exec {rm} "$@"
    ''')

    result = run_deploy(stand, stand["target"], bootstrap=True)

    repo = stand["repo"]
    assert result.returncode == 1 and f"Rollback verified: {stand['old']}" in result.stderr, result.stderr
    assert git(repo, "rev-parse", "HEAD") == stand["old"]
    assert not (repo / ".runtime/frontend-release.json").exists()
    assert (repo / "web/dist/old-ABCDEFGH.js").read_text() == "old-hashed-chunk"
