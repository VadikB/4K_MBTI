#!/usr/bin/env python3
"""Закрытые команды для записи и выгрузки внутреннего прогона 4К."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _run_number(value):
    if not re.fullmatch(r"P4K-RUN-[0-9A-F]{32}", value):
        raise argparse.ArgumentTypeError("Номер прогона должен иметь формат P4K-RUN-…")
    return value


def _positive_number(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("Ожидается целое число больше нуля")
    return number


def _write_file(path, body):
    path = path.resolve()
    # Install the finished file atomically and preserve any existing local version.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".cycle-review-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            try:
                os.link(temporary, path)
            except FileExistsError:
                if path.read_bytes() != body:
                    raise ValueError("INTERNAL_RUN_OUTPUT_EXISTS")
        finally:
            temporary.unlink(missing_ok=True)
    return path


def _parse():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    register = commands.add_parser("register", help="Пометить назначение до запуска оценки")
    register.add_argument("--assignment", type=_positive_number, required=True)
    register.add_argument("--document", nargs=2, metavar=("НАЗВАНИЕ", "ФАЙЛ_UTF8"), action="append", default=[])
    register.add_argument("--boundary", nargs=2, metavar=("НАЗВАНИЕ", "ГРАНИЦА_ДОСТУПНОГО_ТЕКСТА"),
                          action="append", default=[])
    status = commands.add_parser("status", help="Проверить состояние и список сохранённых файлов")
    status.add_argument("run_no", type=_run_number)
    checkpoint = commands.add_parser("checkpoint", help="Сохранить частичный файл по зафиксированной остановке")
    checkpoint.add_argument("run_no", type=_run_number)
    checkpoint.add_argument("--step", required=True)
    checkpoint.add_argument("--reason", required=True)
    for name in ("export", "rebuild"):
        command = commands.add_parser(name, help="Получить сохранённый HTML" if name == "export" else
                                       "Восстановить HTML той же версии из сохранённого снимка")
        command.add_argument("run_no", type=_run_number)
        command.add_argument("--version", type=_positive_number, required=name == "rebuild")
        command.add_argument("--output", type=Path, required=True)
    return parser.parse_args()


def _documents(args):
    bounds = dict(args.boundary)
    if bounds.keys() - {name for name, _ in args.document}:
        raise ValueError("INTERNAL_RUN_UNKNOWN_DOCUMENT_BOUNDARY")
    return [{"name": name, "text": Path(path).read_bytes().decode("utf-8"), "boundary": bounds.get(name)}
            for name, path in args.document]


def main():
    args = _parse()

    from Api import cycle_review_publication as publication, cycle_review_store as store
    from Api.database import get_connection
    from Api.web_session_service import web_session_service

    token = os.environ.get("AGENT4K_INTERNAL_RUN_SESSION")
    if not token and sys.stdin.isatty():
        token = getpass.getpass("Служебная сессия 4К: ")
    actor = web_session_service.get_user_by_token(token)
    if actor is None:
        raise PermissionError("INTERNAL_RUN_SESSION_REQUIRED")
    with get_connection() as connection:
        if args.command == "register":
            run = store.register(connection, actor, assignment_id=args.assignment,
                                 documents=_documents(args), release=store.app_release())
            result = {"run_no": run["run_no"], "assignment_id": run["assignment_id"]}
        else:
            result = {"run_no": args.run_no}
            if args.command == "status":
                result = publication.history(connection, actor, args.run_no)
            elif args.command == "checkpoint":
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                result.update(publication.checkpoint(connection, actor, args.run_no, step=args.step, reason=args.reason))
            else:
                action = publication.export if args.command == "export" else publication.rebuild
                file = action(connection, actor, args.run_no, version=args.version)
                output = _write_file(args.output, bytes(file.pop("html")))
                result.update(file, output=str(output))
    print(json.dumps(result, ensure_ascii=False, default=str))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, PermissionError, OSError) as exc:
        sys.exit(str(exc))
