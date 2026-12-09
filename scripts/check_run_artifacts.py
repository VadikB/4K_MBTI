"""Reject transient evidence in a PR and unexpected writes by test commands."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / 'scripts/run_artifact_exceptions.json'
GENERATED_DIRS = {'.test-stand', 'test-results', 'playwright-report', 'htmlcov', '__pycache__'}
BINARY_SUFFIXES = {'.png', '.jpg', '.jpeg', '.webp', '.pdf', '.zip', '.tgz', '.gz', '.log'}
EXPORT_DIRS = {"artifacts", "evidence", "exports", "export", "outputs", "results", "run-results", "browser-output", "browser-public"}
MAGICS = (b'\x89PNG\r\n\x1a\n', b'PK\x03\x04', b'PK\x05\x06', b'PK\x07\x08', b'\x1f\x8b', b'%PDF-', b'\xff\xd8\xff')


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def paths(data):
    return [p.decode(errors='surrogateescape') for p in data.split(b'\0') if p]


def is_evidence(path, blob):
    path = PurePosixPath(path)
    if GENERATED_DIRS.intersection(path.parts) or path.name in ('.coverage', 'browser-results.json'):
        return True
    binary = blob.startswith(MAGICS) or blob[:4] == b'RIFF' and blob[8:12] == b'WEBP'
    if path.parts[:2] == ('docs', 'evc') and (path.suffix.casefold() in BINARY_SUFFIXES or binary):
        return True
    resource = path.parts[:2] in {('web', 'assets'), ('tests', 'fixtures')}
    if binary and (path.suffix.casefold() not in BINARY_SUFFIXES
                   or (not resource and EXPORT_DIRS.intersection(part.casefold() for part in path.parts[:-1]))):
        return True
    if blob.lstrip().startswith(b'{'):
        try:
            data = json.loads(blob)
        except (ValueError, UnicodeError):
            return False
        if not isinstance(data, dict):
            return False
        # The remediation and repair producers omit the common completed field.
        if {'schema_version', 'created_at', 'selected', 'results'} <= data.keys() and isinstance(data['results'], list):
            return True
        return any(markers <= data.keys() for markers in (
            {'config', 'suites', 'stats'}, {'task', 'commit', 'mode', 'outcome', 'files'},
            {'provider_operation', 'created_at'},
            {'selected', 'completed', 'failed', 'results', 'errors'},
            {'schema_version', 'matrix_total', 'positions', 'consistency_errors'},
            {'schema_version', 'status_counts', 'technical_errors'},
            {'schema_version', 'created_at', 'completed', 'results', 'errors'},
            {'schema_version', 'known_response_envelopes', 'profile_02_2'},
            {'schema_version', 'created_at', 'groups'},
            {'schema_version', 'deterministic_validation', 'candidate_as', 'candidate_checksum'},
            {'schema_version', 'mutation_verification', 'negative_id'},
            {'schema_version', 'test_id', 'scenario_test', 'result'},
            {'schema_version', 'test_id', 'candidate_checksum', 'checks', 'aggregation'},
            {'schema_version', 'test_id', 'candidate_checksum', 'conclusion'},
            {'schema_version', 'negative_id', 'product_test_result'},
            {'schema_version', 'negative_id', 'source_as', 'mutation'},
            {'negative_id', 'repair_round', 'mutation', 'mutation_verification', 'created_at'},
            {'schema_version', 'test_id', 'profile', 'operation_id'},
            {'database', 'connection', 'owner_marker', 'run_id'},
        ))
    return False


def verified_frontend_build(receipt):
    manifest = json.loads(receipt.read_text())
    if (manifest.get('schema_version') != 1
            or manifest.get('source_sha') != git('rev-parse', 'HEAD').decode().strip()
            or 'web/dist/main.js' not in manifest['assets']):
        raise ValueError('Манифест сборки не соответствует checkout')
    accepted = set()
    changed = []
    for name, expected in manifest['assets'].items():
        if not name.startswith('web/dist/'):
            continue
        if not re.fullmatch(r'web/dist/(?:main|[\w-]+-[A-Z0-9]{8})\.js', name):
            raise ValueError('Манифест содержит неожиданный путь web/dist')
        path = ROOT / name
        if path.resolve() == path and path.is_file():
            data = path.read_bytes()
            if expected == {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}:
                accepted.add(name)
                continue
        changed.append(name)
    return accepted, changed


def unexpected_writes(frontend_manifest=None):
    changed = paths(git('status', '--porcelain=v1', '-z', '-uall', '--no-renames'))
    protected = ('.github', 'Api', 'assessment_definitions', 'docs', 'scripts', 'tests', 'web')
    ignored = paths(git('ls-files', '-z', '--others', '--ignored', '--exclude-standard', '--', *protected))
    accepted, modified_build = verified_frontend_build(frontend_manifest) if frontend_manifest else (set(), [])
    return changed + sorted(set(modified_build) | {name for name in ignored
        if name not in accepted
        and not (PurePosixPath(name).suffix == '.pyc' and '__pycache__' in PurePosixPath(name).parts)})


def changed_artifacts(base):
    common = git('merge-base', base, 'HEAD').decode().strip()
    exclusions = json.loads(POLICY.read_text(encoding='utf-8')) if POLICY.is_file() else {}
    changed = paths(git('diff', '--name-only', '-z', '--no-renames', '--diff-filter=ACMT', common, 'HEAD', '--'))
    historical = set()
    for entry in paths(git('ls-tree', '-r', '-z', common, '--', 'docs/evc')):
        metadata, name = entry.split('\t', 1)
        if PurePosixPath(name).suffix.casefold() in BINARY_SUFFIXES:
            historical.add(metadata.split()[2])
    for path in changed:
        if path.startswith('web/dist/'):
            yield path
            continue
        entry = git('ls-tree', '-z', 'HEAD', '--', ':(literal)' + path)
        if not entry:
            continue
        _, kind, oid = entry.split(b'\t', 1)[0].decode().split()
        data = git('cat-file', 'blob', oid) if kind == 'blob' else b''
        if oid not in historical and not is_evidence(path, data):
            continue
        exception = exclusions.get(path, {})
        consumer = exception.get('consumer', '')
        if data and consumer and (ROOT / consumer).is_file() and git('ls-files', '--', consumer) and (
            hashlib.sha256(data).hexdigest() == exception.get('sha256')
        ):
            continue
        yield path


def doctor(profile):
    print('Профиль:', profile)
    print('Git-корень:', git('rev-parse', '--show-toplevel').decode().strip())
    print('HEAD:', git('rev-parse', 'HEAD').decode().strip())
    hook = subprocess.run(['git', 'config', '--get', 'core.hooksPath'], cwd=ROOT, capture_output=True, text=True)
    default = git('rev-parse', '--git-path', 'hooks').decode().strip()
    effective = ROOT / (hook.stdout.strip() or default) / 'pre-commit'
    print('Hook:', effective, '(исполняемый)' if effective.is_file() and effective.stat().st_mode & 0o111 else '(не включён)')
    print('Корень результатов:', os.environ.get('P4K_EVIDENCE_ROOT', str(ROOT / '.test-stand/evidence')))
    needs = {'architect': ('python3.12', 'node', 'npm', 'pg_isready'),
             'methodologist': ('python3.12',), 'product': ('node', 'npm')}[profile]
    missing = [command for command in needs if not shutil.which(command)]
    if profile != 'product':
        local_python = ROOT / '.venv/bin/python'
        python = os.environ.get('BROWSER_PYTHON') or (str(local_python) if local_python.is_file() else sys.executable)
        modules = ['pydantic'] if profile == 'methodologist' else ['pydantic', 'pytest', 'psycopg', 'httpx2']
        print('Python для проверки модулей:', python)
        check = subprocess.run([python, '-B', '-c',
            'import importlib.util,sys; print("\\n".join(m for m in sys.argv[1:] if importlib.util.find_spec(m) is None))',
            *modules], check=False, capture_output=True, text=True)
        missing.extend(check.stdout.split() if check.returncode == 0 else ['Python окружение недоступно'])
    if profile != 'methodologist' and not (ROOT / 'node_modules/.bin/playwright').is_file():
        missing.append('node_modules/.bin/playwright (npm ci в отдельном дереве)')
    print('Недостающие зависимости:', ', '.join(missing) or 'нет среди проверенных команд')
    return bool(missing)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--base')
    action.add_argument('--clean', action='store_true')
    action.add_argument('--doctor', choices=('architect', 'methodologist', 'product'))
    parser.add_argument('--frontend-manifest', type=Path, help='Манифест, созданный сборкой до прогона')
    args = parser.parse_args()
    if args.frontend_manifest and not args.clean:
        parser.error('--frontend-manifest требует --clean')
    if args.doctor:
        return doctor(args.doctor)
    if args.clean:
        try:
            unexpected = unexpected_writes(args.frontend_manifest)
        except (OSError, ValueError, KeyError, TypeError) as error:
            parser.exit(1, f'Проверка манифеста сборки: {error}\n')
        message = 'Незапланированная запись после прогона'
    else:
        unexpected = list(changed_artifacts(args.base))
        message = 'В PR обнаружен результат прогона'
    for path in unexpected:
        print(f'{message}: {path}. Перенесите результат в .test-stand или проверенный локальный каталог.', file=sys.stderr)
    return bool(unexpected)


if __name__ == '__main__':
    sys.exit(main())
