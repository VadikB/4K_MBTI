"""Инвентаризация, предпросмотр и адресное снятие программ на общем TEST."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

from Api import assessment_program_retirement as retirement
from Api.assessment.validation import decode_json
from Api.shared_test_target import _require_test_connection, _require_test_environment


ROOT = Path(__file__).resolve().parents[1]


def _checkout(expected):
    head = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    if not re.fullmatch(r"[a-f0-9]{40}", expected) or head != expected or subprocess.run(
        ["git", "-C", str(ROOT), "diff", "--quiet", "HEAD", "--"], check=False,
    ).returncode:
        raise ValueError("PROGRAM_RETIREMENT_CHECKOUT_MISMATCH")
    return head


def _read_approved_roster(path, checksum):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != checksum:
        raise ValueError("PROGRAM_RETIREMENT_ROSTER_CHECKSUM_MISMATCH")
    approved = decode_json(raw)
    retirement.validate_approved(approved)
    return approved


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--inventory", action="store_true", help="Прочитать редакции и агрегаты")
    modes.add_argument("--preview", type=Path, metavar="SCOPE_JSON", help="Проверить поимённые действия")
    modes.add_argument("--apply", type=Path, metavar="REVIEWED_PLAN_JSON", help="Применить подтверждённый предпросмотр")
    parser.add_argument("--expected-sha", required=True, help="Действующий подтверждённый SHA TEST")
    parser.add_argument("--publisher-user-id", required=True, type=int)
    parser.add_argument("--approved-roster", type=Path, help="Отдельный реестр трёх утверждённых редакций")
    parser.add_argument("--approved-roster-sha256", help="Отдельно подтверждённая сумма файла реестра")
    args = parser.parse_args(argv)
    if args.publisher_user_id < 1:
        parser.error("--publisher-user-id must be positive")
    if args.inventory:
        if args.approved_roster is not None or args.approved_roster_sha256 is not None:
            parser.error("--inventory does not take an approved roster")
        approved = None
    else:
        if args.approved_roster is None or not re.fullmatch(r"[a-f0-9]{64}", args.approved_roster_sha256 or ""):
            parser.error("--preview and --apply require --approved-roster and --approved-roster-sha256")
        approved = _read_approved_roster(args.approved_roster, args.approved_roster_sha256)
    sha = _checkout(args.expected_sha)
    _require_test_environment()
    if args.apply:
        saved = decode_json(args.apply.read_bytes())
        if (saved.get("sha") != sha or saved.get("mode") != "preview"
                or saved.get("approved_roster_sha256") != args.approved_roster_sha256):
            raise ValueError("PROGRAM_RETIREMENT_REVIEWED_PREVIEW_REQUIRED")
    from Api.database import get_connection

    with get_connection() as connection:
        if not args.apply:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        connection.execute("SET LOCAL lock_timeout='2s'")
        connection.execute("SET LOCAL statement_timeout='15s'")
        _require_test_connection(connection)
        if args.apply:
            result = retirement.apply(connection, reviewed=saved["result"], approved=approved,
                                      actor_user_id=args.publisher_user_id)
        else:
            retirement.require_operator(connection, args.publisher_user_id)
            if args.preview:
                scope = decode_json(args.preview.read_bytes())
                result = retirement.preview(connection, scope=scope, approved=approved)
            else:
                result = retirement.inventory(connection)
        connection.commit()
    mode = "apply" if args.apply else "preview" if args.preview else "inventory"
    receipt = {"sha": sha, "mode": mode, "result": result}
    if approved is not None:
        receipt["approved_roster_sha256"] = args.approved_roster_sha256
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
