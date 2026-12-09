#!/bin/sh
set -eu
current_dir="${1:?Current frontend asset directory is required}"
previous_dir="${2:?Previous frontend asset directory is required}"
retention_days="${3:-14}"
previous_manifest="${4:?Verified previous frontend manifest is required}"
case "$retention_days" in ''|*[!0-9]*) exit 2 ;; esac

# Keep the age of an already retained chunk. For a chunk leaving the active
# manifest today, start its retention window at this release.
python3 - "$current_dir" "$previous_dir" "$retention_days" "$previous_manifest" <<'PY'
from hashlib import sha256
import json
from pathlib import Path
import re
from shutil import copy2
import os
import sys
import time

current, previous = map(lambda value: Path(value).absolute(), sys.argv[1:3])
now = time.time()
cutoff = now - int(sys.argv[3]) * 86400
manifest = json.loads(Path(sys.argv[4]).read_text())
active = manifest["assets"]
for directory in (current, previous):
    if directory.resolve() != directory or not directory.is_dir():
        raise SystemExit(f"Ожидался физический каталог ресурсов: {directory}")
for name, expected in {**manifest["retained"], **active}.items():
    source = previous / Path(name).name
    if name != f"web/dist/{source.name}" or not re.fullmatch(r"[\w-]+-[A-Z0-9]{8}\.js", source.name):
        continue
    if source.is_symlink() or not source.is_file():
        raise SystemExit(f"Нет физического файла предыдущей сборки: {name}")
    data = source.read_bytes()
    if {"bytes": len(data), "sha256": sha256(data).hexdigest()} != expected:
        raise SystemExit(f"Изменился файл предыдущей сборки: {name}")
    target = current / source.name
    if target.exists() or target.is_symlink():
        continue
    was_active = name in active
    if not was_active and source.stat().st_mtime < cutoff:
        continue
    copy2(source, target)
    if was_active:
        os.utime(target, (now, now))
PY
