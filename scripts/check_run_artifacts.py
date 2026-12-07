"""Reject transient evidence in a PR and unexpected writes by test commands."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / 'scripts/run_artifact_exceptions.json'
GENERATED_DIRS = {'.test-stand', 'test-results', 'playwright-report', 'htmlcov', '__pycache__'}
BINARY_SUFFIXES = {'.png', '.jpg', '.jpeg', '.webp', '.pdf', '.zip', '.tgz', '.gz', '.log'}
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
    if path.parts[:2] != ('docs', 'evc'):
        return binary and path.suffix.casefold() not in BINARY_SUFFIXES
    if path.suffix.casefold() in BINARY_SUFFIXES or binary:
        return True
    if blob.lstrip().startswith(b'{'):
        try:
            data = json.loads(blob)
        except (ValueError, UnicodeError):
            return False
        return any(markers <= data.keys() for markers in (
            {'config', 'suites', 'stats'}, {'task', 'commit', 'mode', 'outcome', 'files'},
            {'provider_operation', 'created_at'},
        ))
    return False


def changed_artifacts(base):
    common = git('merge-base', base, 'HEAD').decode().strip()
    exclusions = json.loads(POLICY.read_text(encoding='utf-8')) if POLICY.is_file() else {}
    changed = paths(git('diff', '--name-only', '-z', '--no-renames', '--diff-filter=ACMT', common, 'HEAD', '--'))
    for path in changed:
        parts = PurePosixPath(path).parts
        mode = git('ls-tree', '-z', 'HEAD', '--', path).split(b' ', 1)[0]
        inspect_bytes = parts[:2] == ('docs', 'evc') or PurePosixPath(path).suffix.casefold() not in BINARY_SUFFIXES
        data = git('cat-file', 'blob', f'HEAD:{path}') if inspect_bytes and mode not in (b'160000', b'') else b''
        if not is_evidence(path, data):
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
    args = parser.parse_args()
    if args.doctor:
        return doctor(args.doctor)
    if args.clean:
        unexpected = paths(git('status', '--porcelain=v1', '-z', '-uall', '--no-renames'))
        message = 'Незапланированная запись после прогона'
    else:
        unexpected = list(changed_artifacts(args.base))
        message = 'В PR обнаружен результат прогона'
    for path in unexpected:
        print(f'{message}: {path}. Перенесите результат в .test-stand или проверенный локальный каталог.', file=sys.stderr)
    return bool(unexpected)


if __name__ == '__main__':
    sys.exit(main())
