"""Опись проверенной статики и проверка её соответствия коммиту."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tomllib
from urllib.parse import urljoin, urlsplit

from check_https_release import linked_assets

CHUNK = re.compile(r"[\w-]+-[A-Z0-9]{8}\.js\Z")


def fingerprint(data):
    return {"bytes": len(data), "sha256": sha256(data).hexdigest()}


def read_asset(root, name):
    path = root / name
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"Нет физического файла frontend: {name}")
    return path.read_bytes()


def collect(root, *, allow_retained=False):
    assets = {}
    pending = {"/"}
    while pending:
        url = pending.pop()
        pathname = urlsplit(url).path
        name = "web/index.html" if pathname == "/" else pathname.lstrip("/")
        if name in assets:
            continue
        data = read_asset(root, name)
        assets[name] = fingerprint(data)
        for link in linked_assets(pathname, data):
            candidate = urlsplit(urljoin(pathname, link))
            if not (candidate.scheme or candidate.netloc) and candidate.path.startswith("/web/"):
                pending.add(candidate.path)
    if "web/dist/main.js" not in assets:
        raise ValueError("В HTML отсутствует web/dist/main.js")
    dist = root / "web/dist"
    physical = {entry.relative_to(root).as_posix() for entry in dist.iterdir()}
    known = {name for name in assets if name.startswith("web/dist/")}
    extras = physical - known
    if extras and not allow_retained:
        raise ValueError(f"Лишние файлы frontend: {', '.join(sorted(extras))}")
    for extra in sorted(extras):
        if not CHUNK.fullmatch(Path(extra).name):
            raise ValueError(f"Неизвестный файл frontend: {extra}")
        read_asset(root, extra)
    return assets


def command(root, *args):
    return subprocess.check_output(args, cwd=root)


def compare_git(root, source, assets):
    paths = command(root, "git", "ls-tree", "-r", "--name-only", "-z", source, "--", "web/dist").decode().split("\0")
    expected = {p for p in paths if p}
    actual = {name for name in assets if name.startswith("web/dist/")}
    if expected != actual:
        raise ValueError(f"Набор web/dist отличается от Git: {sorted(expected ^ actual)}")
    for name in sorted(expected):
        if fingerprint(command(root, "git", "show", f"{source}:{name}")) != assets[name]:
            raise ValueError(f"Сборка отличается от Git: {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--source", required=True, help="Ожидаемый полный SHA checkout")
    parser.add_argument("--compare-git", action="store_true")
    parser.add_argument("--allow-retained", action="store_true")
    parser.add_argument("--verify", type=Path, help="Сверить состав и SHA со снимком")
    parser.add_argument("--record-tools", action="store_true")
    parser.add_argument("--verify-test-http", action="store_true", help="Сверить раздачу локального TEST на 8002")
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        if command(root, "git", "rev-parse", "HEAD").decode().strip() != args.source:
            raise ValueError("SHA checkout не совпадает с ожидаемым")
        version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
        if f'/web/dist/main.js?v={version}"'.encode() not in read_asset(root, "web/index.html"):
            raise ValueError("HTML не ссылается на JS-бандл версии checkout")
        assets = collect(root, allow_retained=args.allow_retained)
        if args.compare_git:
            compare_git(root, args.source, assets)
        result = {
            "schema_version": 1, "source_sha": args.source, "version": version,
            "lock_sha256": fingerprint(read_asset(root, "package-lock.json"))["sha256"],
            "assets": assets,
        }
        if args.record_tools:
            result["tools"] = {
                "node": command(root, "node", "--version").decode().strip(),
                "npm": command(root, "npm", "--version").decode().strip(),
                "esbuild": command(root, "node", "-p", "require('esbuild').version").decode().strip(),
            }
        if args.verify:
            previous = json.loads(args.verify.read_text())
            if any(previous.get(key) != value for key, value in result.items()):
                raise ValueError("Состав или содержимое frontend не соответствует манифесту")
        if args.verify_test_http:
            for name, expected in assets.items():
                pathname = "/" if name == "web/index.html" else f"/{name}"
                served = command(root, "curl", "-fsS", "--noproxy", "*", "--max-time", "10",
                                 f"http://127.0.0.1:8002{pathname}")
                if fingerprint(served) != expected:
                    raise ValueError(f"Раздаваемый файл отличается от манифеста: {name}")
        print(json.dumps(result, sort_keys=True))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Frontend: {error}\n")


if __name__ == "__main__":
    main()
