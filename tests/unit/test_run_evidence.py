import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
import subprocess

import pytest

from scripts import check_run_artifacts as guard, run_evidence as evidence


@pytest.fixture
def isolated_checkout(tmp_path, monkeypatch):
    root = tmp_path.resolve() / 'checkout'
    root.mkdir()
    subprocess.run(['git', 'init', '-q', str(root)], check=True)
    (root / '.gitignore').write_text('.test-stand/\n')
    monkeypatch.setattr(evidence, 'ROOT', root)
    monkeypatch.setattr(evidence, 'LOCAL', root / '.test-stand')
    monkeypatch.delenv('P4K_EVIDENCE_ROOT', raising=False)
    return root


def test_two_runs_keep_pass_and_fail_receipts(isolated_checkout):
    def run(outcome):
        output = evidence.new_output('synthetic')
        path = output / 'result.json'
        evidence.write_json(path, {'outcome': outcome}, exclusive=True)
        return output, outcome, path

    with ThreadPoolExecutor(max_workers=2) as workers:
        runs = list(workers.map(run, ['PASS', 'FAIL']))
    assert len({output for output, _, _ in runs}) == 2
    for output, outcome, stored in runs:
        assert json.loads(stored.read_text()) == {'outcome': outcome}
        with pytest.raises(FileExistsError):
            evidence.write_json(stored, {}, exclusive=True)


def test_explicit_run_and_physical_boundaries(isolated_checkout, tmp_path, monkeypatch):
    root = isolated_checkout
    external = tmp_path.resolve() / 'local-results'
    external.mkdir()
    monkeypatch.setenv('P4K_EVIDENCE_ROOT', str(external))
    prepared = external / 'prepared'
    assert evidence.new_output('synthetic', prepared) == prepared
    with pytest.raises(ValueError, match='пустой каталог'):
        evidence.new_output('synthetic', prepared)
    (root / '.test-stand').mkdir()
    (root / '.test-stand' / 'escape').symlink_to(external, target_is_directory=True)
    for target in (root / 'docs' / 'result.json', root / '.test-stand' / '..' / 'result.json',
                   root / '.test-stand' / 'escape' / 'result.json', tmp_path / 'outside.json'):
        with pytest.raises(ValueError):
            evidence.write_json(target, {'unsafe': True})
    assert not list(external.rglob('result.json'))
    (external / 'Dropbox').mkdir()
    with pytest.raises(ValueError, match='Синхронизируемый'):
        evidence.new_output('synthetic', external / 'Dropbox' / 'run')


def test_guard_detects_binary_rename_but_allows_normative_sources():
    assert guard.is_evidence('docs/evc/result.png', b'')
    assert guard.is_evidence('docs/evc/archive.zip', b'')
    assert guard.is_evidence('docs/evc/copy-renamed.txt', b'\x89PNG\r\n\x1a\n')
    assert guard.is_evidence('docs/evc/renamed.json', b'{"config": {}, "suites": [], "stats": {}}')
    assert guard.is_evidence('.test-stand/forced-add.txt', b'')
    assert not guard.is_evidence('docs/evc/manual.md', b'# Documentation')
    assert not guard.is_evidence('assessment_definitions/rules.json', b'{"rules": []}')
    assert not guard.is_evidence('tests/fixtures/reference.png', b'\x89PNG\r\n\x1a\n')


def test_doctor_accepts_empty_python_diagnostics(isolated_checkout, monkeypatch, capsys):
    subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.test',
                    '-c', 'core.hooksPath=/dev/null', 'commit', '--allow-empty', '-qm', 'Baseline'],
                   cwd=isolated_checkout, check=True)
    monkeypatch.setattr(guard, 'ROOT', isolated_checkout)
    monkeypatch.setattr(guard.shutil, 'which', lambda command: command)
    original_run = subprocess.run

    def run(command, **kwargs):
        if command[1:3] == ['-B', '-c']:
            return subprocess.CompletedProcess(command, 0, stdout='\n')
        return original_run(command, **kwargs)

    monkeypatch.setattr(guard.subprocess, 'run', run)
    assert guard.doctor('methodologist') is False
    assert 'нет среди проверенных команд' in capsys.readouterr().out


def test_guard_detects_renames_and_honors_reviewed_reference(isolated_checkout, monkeypatch):
    root = isolated_checkout
    monkeypatch.setattr(guard, 'ROOT', root)
    policy = root / 'exceptions.json'
    monkeypatch.setattr(guard, 'POLICY', policy)
    docs = root / 'docs' / 'evc'
    docs.mkdir(parents=True)
    original = docs / 'record.png'
    original.write_bytes(b'\x89PNG\r\n\x1a\nknown bytes')
    consumer = docs / 'manual.md'
    consumer.write_text('# Описание проверки\n')

    def commit(message):
        subprocess.run(['git', 'add', '.'], cwd=root, check=True)
        subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.test',
                        '-c', 'core.hooksPath=/dev/null', 'commit', '-qm', message], cwd=root, check=True)

    commit('Baseline')
    baseline = guard.git('rev-parse', 'HEAD').decode().strip()
    renamed = docs / 'renamed.txt'
    original.rename(renamed)
    reference = docs / 'approved.png'
    reference.write_bytes(renamed.read_bytes())
    policy.write_text(json.dumps({reference.relative_to(root).as_posix(): {
        'consumer': consumer.relative_to(root).as_posix(),
        'sha256': hashlib.sha256(reference.read_bytes()).hexdigest(),
    }}))
    commit('Test changes')
    assert list(guard.changed_artifacts(baseline)) == ['docs/evc/renamed.txt']
