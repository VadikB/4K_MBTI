"""Validate and allocate local output for test runs, outside versioned inputs."""

import argparse
from contextlib import contextmanager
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


def _git(*args, cwd=ROOT):
    return subprocess.run(['git', *args], cwd=cwd, check=False, capture_output=True, text=True)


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
    if path.is_relative_to(LOCAL):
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
    existing = next(p for p in (path, *path.parents) if p.is_dir())
    if _git('rev-parse', '--is-inside-work-tree', cwd=existing).returncode == 0:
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


@contextmanager
def matrix_output(task, requested=None):
    output = new_output(task, requested, reuse=True)
    lock = output / '.p4k-running'
    lock.mkdir()
    try:
        yield output
        if not (output / 'run-receipt.json').exists():
            receipt(output, task, 'local-diagnostic', 'PASS', [])
    except (Exception, SystemExit):
        if not (output / 'run-receipt.json').exists():
            receipt(output, task, 'local-diagnostic', 'FAIL', [])
        raise
    finally:
        lock.rmdir()


def write_json(path, value, *, exclusive=False):
    path = checked_output(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2, default=str) + '\n'
    if exclusive:
        with path.open('x', encoding='utf-8') as stream:
            stream.write(payload)
        return
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload)
            stream.close()
            temporary.replace(checked_output(path))
        finally:
            temporary.unlink(missing_ok=True)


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
    args = parser.parse_args()
    try:
        result = new_output(args.task, args.directory) if args.command == 'new' else checked_output(args.path)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(result)


if __name__ == '__main__':
    main()
