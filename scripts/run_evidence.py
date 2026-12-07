"""Validate and allocate local output for test runs, outside versioned inputs."""

import argparse
from contextlib import contextmanager
from contextvars import ContextVar
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / '.test-stand'
CLOUD = ('mobile documents', 'cloudstorage', 'icloud', 'onedrive', 'dropbox', 'google drive')


def _git(*args, cwd=None):
    return subprocess.run(['git', *args], cwd=cwd or ROOT, check=False, capture_output=True, text=True)


def _physical(path):
    path = Path(path).expanduser()
    if '..' in path.parts:
        raise ValueError(f'Переход .. в пути результата: {path}')
    path = path if path.is_absolute() else ROOT / path
    for part in reversed((path, *path.parents)):
        if any(name in part.name.casefold() for name in CLOUD):
            raise ValueError(f'Синхронизируемый каталог результата: {part}')
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_flags', 0) & 0x40000000:
            raise ValueError(f'Ссылка или облачный объект в пути результата: {part}')
    return path


def checked_output(path):
    """Check physical containment before any call that creates an output file."""
    path = _physical(path)
    existing = next(p for p in (path, *path.parents) if p.is_dir())
    if path.is_relative_to(LOCAL):
        top = _git('rev-parse', '--show-toplevel', cwd=existing)
        if top.returncode or Path(top.stdout.rstrip()).resolve() != ROOT:
            raise ValueError(f'Вложенное Git-дерево в пути результата: {path}')
        if _git('check-ignore', '-q', '--no-index', '.test-stand/').returncode != 0:
            raise ValueError('Каталог .test-stand должен быть исключён из Git')
        tracked = _git('ls-files', '--', '.test-stand')
        if tracked.returncode or tracked.stdout:
            raise ValueError('Git отслеживает файлы в .test-stand')
        return path
    external = os.environ.get('P4K_EVIDENCE_ROOT')
    if not external:
        raise ValueError(f'Путь результата вне .test-stand. Для внешнего каталога задайте P4K_EVIDENCE_ROOT: {path}')
    external = _physical(external)
    if (path.is_relative_to(ROOT) or ROOT.is_relative_to(external) or not external.is_dir()
            or not path.is_relative_to(external) or path == external):
        raise ValueError(f'Требуется подкаталог разрешённого локального корня результатов: {path}')
    if _git('rev-parse', '--git-dir', cwd=existing).returncode == 0:
        raise ValueError(f'Внешний результат находится в Git-дереве: {path}')
    return path


def new_output(task, requested=None, *, reuse=False):
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]*', task):
        raise ValueError('Некорректное имя проверки')
    external = os.environ.get('P4K_EVIDENCE_ROOT')
    if requested is None:
        parent = checked_output(Path(external) / task if external else LOCAL / 'evidence' / task)
        parent.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix='run-', dir=parent))
    path = checked_output(requested)
    if path in (LOCAL, LOCAL / 'evidence'):
        raise ValueError(f'Укажите каталог конкретного запуска: {path}')
    path.mkdir(parents=True, exist_ok=True)
    if not reuse:
        if any(path.iterdir()):
            raise ValueError(f'Выберите пустой каталог конкретного запуска: {path}')
        (path / '.p4k-run').mkdir()
    return path


_summaries = ContextVar('matrix_summaries', default=None)


def child_output(task, parent):
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]*', task):
        raise ValueError('Некорректное имя проверки')
    # Check a prospective child so the explicitly configured root can itself be the parent.
    slot = checked_output(Path(parent) / task)
    slot.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix='run-', dir=slot))


def matrix_input(root, reference, historical_root):
    """Resolve saved result references under the selected input. Never fall back to history."""
    root = Path(root).resolve()
    reference = Path(reference)
    historical_root = Path(historical_root)
    if not reference.is_absolute():
        legacy = ROOT / reference
        if legacy.is_relative_to(historical_root):
            reference = legacy.relative_to(historical_root)
    elif not reference.is_relative_to(root) and reference.is_relative_to(historical_root):
        reference = reference.relative_to(historical_root)
    result = (root / reference).resolve()
    if not result.is_relative_to(root):
        raise ValueError(f'Артефакт вне выбранного входа: {reference}')
    return result


@contextmanager
def matrix_output(task, requested=None):
    output = new_output(task, requested, reuse=True)
    lock = checked_output(output / '.p4k-running')
    # An advisory lock is released by the OS even if a process is killed.
    with lock.open('a') as lease:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        receipt(output, task, 'local-diagnostic', 'RUNNING', [])
        summaries = set()
        token = _summaries.set((output, summaries))
        try:
            yield output
            last = json.loads((output / 'run-receipt.json').read_text(encoding='utf-8'))
            outcome = 'PASS' if last['outcome'] == 'RUNNING' else last['outcome']
            receipt(output, task, last['mode'], outcome, sorted(summaries))
        except BaseException:
            receipt(output, task, 'local-diagnostic', 'FAIL', sorted(summaries))
            raise
        finally:
            _summaries.reset(token)


def _write_bytes(path, payload, *, exclusive=False):
    path = checked_output(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if exclusive:
        with path.open('xb') as stream:
            stream.write(payload)
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload)
            stream.close()
            temporary.replace(checked_output(path))
        finally:
            temporary.unlink(missing_ok=True)


def write_json(path, value, *, exclusive=False):
    path = checked_output(path)
    payload = (json.dumps(value, ensure_ascii=False, indent=2, default=str) + '\n').encode()
    _write_bytes(path, payload, exclusive=exclusive)
    active = _summaries.get()
    if active and path.parent == active[0] and (
        path.name.endswith('summary.json') or path.name == 'transformation-verification.json'
    ):
        active[1].add(path)


def bundle_reference(output, source, *, relative=None):
    """Keep immutable input bytes in the result bundle and return its relative reference."""
    source = Path(source).resolve()
    output = Path(output).resolve()
    if source.is_relative_to(output):
        return source.relative_to(output).as_posix()
    payload = source.read_bytes()
    reference = Path(relative) if relative is not None else Path('inputs') / hashlib.sha256(payload).hexdigest() / source.name
    if reference.is_absolute():
        raise ValueError(f'Абсолютная ссылка в комплекте результатов: {reference}')
    target = checked_output(output / reference)
    if not target.is_file() or target.read_bytes() != payload:
        _write_bytes(target, payload)
    return target.relative_to(output).as_posix()


def receipt(directory, task, mode, outcome, files, *, name='run-receipt.json'):
    """Index only the files chosen by the caller for transfer."""
    directory = checked_output(directory)
    entries = []
    for path in files:
        path = checked_output(path)
        entries.append({'path': path.relative_to(directory).as_posix(),
                        'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
    commit = _git('rev-parse', 'HEAD')
    commit.check_returncode()
    write_json(directory / name, {
        'task': task, 'commit': commit.stdout.strip(), 'mode': mode, 'outcome': outcome, 'files': entries,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    new = sub.add_parser('new')
    new.add_argument('task')
    new.add_argument('directory', nargs='?')
    sub.add_parser('check').add_argument('path')
    child = sub.add_parser('child')
    child.add_argument('task')
    child.add_argument('parent')
    args = parser.parse_args()
    try:
        if args.command == 'new':
            result = new_output(args.task, args.directory)
        elif args.command == 'child':
            result = child_output(args.task, args.parent)
        else:
            result = checked_output(args.path)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(result)


if __name__ == '__main__':
    main()
