"""Восстановить 60 PNG QA04 по двум историческим манифестам в новом каталоге."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from run_evidence import ROOT, checked_output


TASK = ROOT / "docs/evc/tasks/p4k-postw02-qa-04"
PRIMARY = Path("evidence/browser")
RELEASE = Path("evidence/release2132/browser")


def manifest_pngs(manifest, prefix):
    images = {}
    for key, digest in json.loads(manifest.read_text())["evidence_sha256"].items():
        if not key.endswith(".png"):
            continue
        path = Path(key)
        if path.parent != prefix or path.as_posix() != key:
            raise ValueError(f"Недопустимый путь PNG в {manifest.name}: {key}")
        images[path.name] = digest
    return images


def restore(output):
    primary = manifest_pngs(TASK / "evidence/manifest.json", PRIMARY)
    release = manifest_pngs(TASK / "evidence/release2132/manifest.json", Path("browser"))
    index = json.loads((TASK / "evidence/png-duplicates.json").read_text())
    duplicates = index["duplicates"]
    if duplicates.keys() != {name for name in primary.keys() & release.keys() if primary[name] == release[name]}:
        raise ValueError("Индекс QA04 не совпадает с парами PNG в исторических манифестах")
    if index["canonical_directory"] != PRIMARY.as_posix() or index["duplicate_directory"] != RELEASE.as_posix():
        raise ValueError("Недопустимые каталоги в индексе QA04")

    restored = {}
    for directory, manifest in ((PRIMARY, primary), (RELEASE, release)):
        for name, digest in manifest.items():
            shared = duplicates.get(name)
            source = TASK / (PRIMARY if shared else directory) / name
            if not source.is_file():
                raise ValueError(f"Отсутствует исходный PNG: {source.relative_to(TASK)}")
            data = source.read_bytes()
            if sha256(data).hexdigest() != digest or (shared and shared != [len(data), digest]):
                raise ValueError(f"Не совпадают размер или SHA-256: {source.relative_to(TASK)}")
            restored[directory / name] = data

    output.mkdir()
    for relative, data in restored.items():
        dest = output / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    return len(restored)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="Новый каталог результатов")
    args = parser.parse_args()
    try:
        output = checked_output(args.output)
        count = restore(output)
    except (OSError, ValueError) as error:
        parser.exit(1, f"QA04: {error}\n")
    print(f"QA04: восстановлено {count} PNG, SHA-256 сверены с обоими манифестами")


if __name__ == "__main__":
    main()
