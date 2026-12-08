from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
TASK = Path("docs/evc/tasks/p4k-postw02-qa-04")
MANIFESTS = (
    (Path("evidence/manifest.json"), Path(".")),
    (Path("evidence/release2132/manifest.json"), Path("evidence/release2132")),
)


@pytest.fixture
def checkout(tmp_path):
    copy = tmp_path.resolve() / "checkout"
    scripts = copy / "scripts"
    scripts.mkdir(parents=True)
    for name in ("restore_qa04_evidence.py", "run_evidence.py"):
        shutil.copy2(ROOT / "scripts" / name, scripts / name)
    shutil.copytree(ROOT / TASK / "evidence", copy / TASK / "evidence")
    return copy


def run_restore(checkout, monkeypatch):
    parent = checkout.parent / "results"
    parent.mkdir()
    output = parent / "restored"
    monkeypatch.setenv("P4K_EVIDENCE_ROOT", str(parent))
    result = subprocess.run(
        [sys.executable, "-B", "scripts/restore_qa04_evidence.py", str(output)],
        cwd=checkout, capture_output=True, text=True, check=False,
    )
    return result, output


def test_restores_all_qa04_pngs(checkout, monkeypatch):
    result, output = run_restore(checkout, monkeypatch)
    assert result.returncode == 0, result.stderr
    assert "восстановлено 60 PNG" in result.stdout
    expected = {}
    for manifest, prefix in MANIFESTS:
        files = json.loads((ROOT / TASK / manifest).read_text())["evidence_sha256"]
        images = {prefix / name: digest for name, digest in files.items() if name.endswith(".png")}
        assert len(images) == 30
        expected.update(images)
    actual = {file.relative_to(output): sha256(file.read_bytes()).hexdigest() for file in output.rglob("*.png")}
    assert actual == expected


@pytest.mark.parametrize("manifest,prefix", MANIFESTS)
def test_rejects_missing_manifest_entry(checkout, monkeypatch, manifest, prefix):
    path = checkout / TASK / manifest
    key = "evidence/browser/pending-1440.png" if prefix == Path(".") else "browser/pending-1440.png"
    lines = path.read_text().splitlines(keepends=True)
    remaining = [line for line in lines if f'"{key}":' not in line]
    removed = len(lines) - len(remaining)
    assert removed == 1
    path.write_text("".join(remaining))

    result, output = run_restore(checkout, monkeypatch)
    assert result.returncode == 1
    assert "SHA-256 манифеста" in result.stderr
    assert not output.exists()


@pytest.mark.parametrize(("damage", "message"), [
    ("corrupt_png", "Не совпадают размер или SHA-256"),
    ("missing_png", "Отсутствует исходный PNG"),
    ("wrong_path", "Недопустимые каталоги в индексе QA04"),
    ("missing_duplicate", "В индексе QA04 должно быть 19 дублей"),
])
def test_rejects_invalid_sources_before_creating_output(checkout, monkeypatch, damage, message):
    evidence = checkout / TASK / "evidence"
    png = evidence / "browser/delayed-1440.png"
    if damage == "corrupt_png":
        png.write_bytes(png.read_bytes() + b"corrupt")
    elif damage == "missing_png":
        png.unlink()
    else:
        path = evidence / "png-duplicates.json"
        index = json.loads(path.read_text())
        if damage == "wrong_path":
            index["canonical_directory"] = "../browser"
        else:
            del index["duplicates"]["delayed-1440.png"]
        path.write_text(json.dumps(index))

    result, output = run_restore(checkout, monkeypatch)
    assert result.returncode == 1
    assert message in result.stderr
    assert not output.exists()
