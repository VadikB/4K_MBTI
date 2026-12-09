#!/bin/sh
set -eu

project_dir="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)"
case "$project_dir" in
  /home/user1/projects/Agent4K-Test|/home/user1/projects/4K-Mbti-Test|/home/vadim_bogachev/projects/Agent4K-Test) ;;
  *) echo "Refusing deployment outside the configured test checkouts" >&2; exit 1 ;;
esac
deploy_commit="${1:-}"
if [ -n "$deploy_commit" ]; then
  case "$deploy_commit" in
    *[!0-9a-f]*) echo "Invalid deploy commit" >&2; exit 1 ;;
  esac
  test "${#deploy_commit}" -eq 40 || { echo "Invalid deploy commit" >&2; exit 1; }
fi
service_name="agent4k-test.service"
health_url="http://127.0.0.1:8002/users/version"
ready_url="http://127.0.0.1:8002/health/ready"
test_origin="https://test.4k-assistant.ru"

cd "$project_dir"
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "Refusing deployment with tracked local changes" >&2
  exit 1
fi
if [ -z "$deploy_commit" ]; then
  git fetch origin main
  deploy_commit="$(git rev-parse origin/main)"
fi
git merge-base --is-ancestor "$deploy_commit" origin/main
git merge-base --is-ancestor HEAD "$deploy_commit" || {
  echo "Refusing a deploy commit behind or divergent from the current checkout" >&2
  exit 1
}
previous_commit="$(git rev-parse HEAD)"
previous_release="$(git show "$previous_commit:pyproject.toml" | .venv/bin/python -c 'import sys, tomllib; print(tomllib.loads(sys.stdin.read())["project"]["version"])')"

umask 077
transaction="$(mktemp -d "${TMPDIR:-/tmp}/agent4k-test.XXXXXXXX")"
transaction="$(CDPATH= cd -- "$transaction" && pwd -P)"
stage="$transaction/source"
staged=0
schema_may_have_expanded=0
dependencies_changed=0
dependencies_at_risk=0
recovering=0

cleanup() {
  if [ "$staged" -eq 1 ] && ! git worktree remove --force "$stage"; then
    echo "Could not remove staging worktree; recovery directory retained at $transaction" >&2
    return 1
  fi
  if [ "$recovering" -eq 1 ]; then
    echo "Rollback incomplete; recovery snapshot retained in private directory $transaction" >&2
    return 0
  fi
  rm -rf "$transaction"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

git worktree add --detach "$stage" "$deploy_commit"
staged=1
(
  cd "$stage"
  npm ci --include=dev
  npm run build:web
)
manifest_script="$stage/scripts/frontend_manifest.py"
runtime_python="$project_dir/.venv/bin/python"
"$runtime_python" "$manifest_script" --root "$stage" --source "$deploy_commit" --compare-git --record-tools > "$transaction/target.json"
release_receipt="$project_dir/.runtime/frontend-release.json"
check_receipt_path() {
  test ! -L "$project_dir/.runtime" && test ! -L "$release_receipt" &&
    { test ! -e "$project_dir/.runtime" || test -d "$project_dir/.runtime"; } &&
    { test ! -e "$release_receipt" || test -f "$release_receipt"; }
}
check_receipt_path || { echo "Frontend release receipt path must be physical" >&2; exit 1; }
previous_tracked_dist="$(git ls-files -- web/dist)"
set --
if [ -z "$previous_tracked_dist" ]; then
  test -s "$release_receipt" || { echo "Successful frontend release receipt is missing" >&2; exit 1; }
  "$runtime_python" -c 'import json,sys; sys.exit(not isinstance(json.load(open(sys.argv[1])).get("retained"), dict))' "$release_receipt"
  set -- --verify "$release_receipt"
fi
"$runtime_python" "$manifest_script" --root "$project_dir" --source "$previous_commit" \
  --compare-git --allow-retained --verify-test-http "$@" > "$transaction/previous.json"
previous_origin="$(curl -fsS --noproxy '*' --max-time 10 "$health_url" |
  "$runtime_python" -c '
import json, sys
data = json.load(sys.stdin)
if data["version"] != sys.argv[1]:
    sys.exit("Running release does not match the previous checkout")
print(data.get("public_origin") or "")
' "$previous_release")"
target_release="$("$runtime_python" -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$transaction/target.json")"
cp -a web/dist "$transaction/previous-dist"
diff -qr web/dist "$transaction/previous-dist"
sh "$stage/scripts/retain_previous_frontend_assets.sh" \
  "$stage/web/dist" "$transaction/previous-dist" 14 "$transaction/previous.json"
"$runtime_python" "$manifest_script" --root "$stage" --source "$deploy_commit" \
  --allow-retained --verify "$transaction/target.json" --retained-from "$transaction/previous.json" --record-tools \
  > "$transaction/target-live.json"
for file in .public-origin.json .env; do
  if [ -f "$file" ]; then cp "$file" "$transaction/$file"; fi
done

# Fetch wheels before touching the live checkout. Snapshot the existing runtime
# only for releases that actually change its requirements.
if ! cmp -s requirements.txt "$stage/requirements.txt"; then
  dependencies_changed=1
  mkdir "$transaction/wheels"
  .venv/bin/pip download --only-binary=:all: --no-deps -r "$stage/requirements.txt" -d "$transaction/wheels"
  cp -a .venv "$transaction/previous-venv"
  "$transaction/previous-venv/bin/python" -c 'import fastapi, psycopg, uvicorn'
fi

# Drop only copies already verified against the previous Git builds and backed up.
remove_retained_assets() {
  "$runtime_python" - "$transaction/previous.json" <<'PYTHON'
from hashlib import sha256
import json
from pathlib import Path
import sys

retained = json.loads(Path(sys.argv[1]).read_text())["retained"]
for name, expected in retained.items():
    path = Path(name)
    if path.absolute() != path.resolve() or not path.is_file():
        sys.exit(f"Retained asset is no longer a physical file: {name}")
    data = path.read_bytes()
    if {"bytes": len(data), "sha256": sha256(data).hexdigest()} != expected:
        sys.exit(f"Retained asset changed: {name}")
for name in retained:
    Path(name).unlink()
PYTHON
}

check_running_release() {
  expected_release="$1"
  expected_origin="$2"
  expected_commit="$3"
  expected_manifest="$4"
  attempt=0
  until curl -fsS --noproxy '*' --max-time 3 "$ready_url" |
    "$runtime_python" -c 'import json,sys; data=json.load(sys.stdin); sys.exit(data.get("status") != "ready" or data.get("database") != "ready")'; do
    attempt=$((attempt + 1))
    if [ "$attempt" -ge 30 ]; then
      echo "Backend and PostgreSQL readiness could not be verified" >&2
      return 1
    fi
    sleep 2
  done

  curl -fsS --noproxy '*' --max-time 10 "$health_url" |
    "$runtime_python" -c '
import json, sys
data = json.load(sys.stdin)
if data["version"] != sys.argv[1]:
    sys.exit("Backend release does not match checked-out product release")
if (data.get("public_origin") or "") != sys.argv[2]:
    sys.exit("Backend effective public origin does not match expected release")
' "$expected_release" "$expected_origin" || return 1

  "$runtime_python" "$manifest_script" --root "$project_dir" --source "$expected_commit" \
    --allow-retained --verify "$expected_manifest" --verify-test-http >/dev/null
}

rollback() {
  trap '' HUP INT TERM
  recovering=1
  if [ "$schema_may_have_expanded" -eq 1 ]; then
    echo "Test deployment failed after Admin 03 schema may have expanded; retaining the new checkout for compatible recovery" >&2
    exit 1
  fi
  echo "Test deployment failed; rolling back to $previous_commit" >&2
  for file in .public-origin.json .env; do
    if [ -f "$transaction/$file" ]; then
      cp "$transaction/$file" "$file" || exit 1
    else
      rm -f "$file" || exit 1
    fi
  done
  if [ -d web/dist ]; then mv web/dist "$transaction/failed-dist" || exit 1; fi
  if [ -n "$(git ls-files -- web/dist)" ]; then git restore --worktree -- web/dist || exit 1; fi
  git switch --no-overwrite-ignore --detach "$previous_commit" || exit 1
  # Git may restore tracked assets, but only the preserved directory also
  # contains the still-valid resources for previously open tabs.
  if [ -d web/dist ]; then mv web/dist "$transaction/rollback-replaced-dist" || exit 1; fi
  cp -a "$transaction/previous-dist" web/dist || exit 1
  if [ "$dependencies_at_risk" -eq 1 ]; then
    mv .venv "$transaction/failed-venv" || exit 1
    cp -a "$transaction/previous-venv" .venv || exit 1
  fi
  "$runtime_python" "$manifest_script" --root "$project_dir" --source "$previous_commit" \
    --allow-retained --verify "$transaction/previous.json" >/dev/null || exit 1
  sudo -n systemctl restart "$service_name" || exit 1
  check_running_release "$previous_release" "$previous_origin" "$previous_commit" "$transaction/previous.json" || exit 1
  echo "Rollback verified: $previous_commit" >&2
  recovering=0
  exit 1
}

# Recheck after the potentially slow network operations and before checkout.
test "$(git rev-parse HEAD)" = "$previous_commit"
test -z "$(git status --porcelain --untracked-files=no)"
"$runtime_python" "$manifest_script" --root "$project_dir" --source "$previous_commit" \
  --allow-retained --verify "$transaction/previous.json" >/dev/null
trap rollback HUP INT TERM
if [ -n "$previous_tracked_dist" ]; then
  remove_retained_assets || rollback
else
  mv web/dist "$transaction/replaced-dist" || rollback
fi
git switch --no-overwrite-ignore main || rollback
git merge --ff-only --no-overwrite-ignore "$deploy_commit" || rollback
test "$(git rev-parse HEAD)" = "$deploy_commit" || rollback

if [ -d web/dist ]; then mv web/dist "$transaction/replaced-dist" || rollback; fi
mv "$stage/web/dist" web/dist || rollback
"$runtime_python" "$manifest_script" --root "$project_dir" --source "$deploy_commit" \
  --allow-retained --verify "$transaction/target-live.json" >/dev/null || rollback

.venv/bin/python scripts/configure_public_origin.py --origin "$test_origin" --root "$project_dir" || rollback
# The test ledger is PII-free and survives Git fast-forwards and web cleanup.
ledger_path="$(sed -n 's/^DELETION_LEDGER_PATH=//p' .env 2>/dev/null | tail -n 1)"
if [ -z "$ledger_path" ]; then
  ledger_dir="$project_dir/.runtime/deletion-ledger"
  ledger_path="$ledger_dir/deletion-intents.jsonl"
  mkdir -p "$ledger_dir" || rollback
  chmod 700 "$project_dir/.runtime" "$ledger_dir" || rollback
  touch "$ledger_path" || rollback
  chmod 600 "$ledger_path" || rollback
  printf '\nDELETION_LEDGER_PATH=%s\n' "$ledger_path" >> .env || rollback
else
  case "$ledger_path" in
    /*) ;;
    *) echo "DELETION_LEDGER_PATH must be absolute" >&2; rollback ;;
  esac
  test -f "$ledger_path" || { echo "Configured deletion ledger is not provisioned" >&2; rollback; }
fi


if [ "$dependencies_changed" -eq 1 ]; then
  dependencies_at_risk=1
  set -- "$transaction"/wheels/*.whl
  if [ -f "$1" ]; then .venv/bin/pip install --no-index --no-deps "$@" || rollback; fi
fi


if [ "$previous_release" = "2.1.39" ] && [ "$target_release" = "2.1.40" ]; then
  sudo -n systemctl stop "$service_name" || rollback
  schema_may_have_expanded=1
  sudo -n systemctl start "$service_name" || rollback
else
  sudo -n systemctl restart "$service_name" || rollback
fi

check_running_release "$target_release" "$test_origin" "$deploy_commit" "$transaction/target-live.json" || rollback

# Commit the receipt only after HTTP verification. Until then rollback keeps
# the receipt of the previous release, including a legacy release without one.
trap '' HUP INT TERM
check_receipt_path || rollback
mkdir -p "$project_dir/.runtime" || rollback
receipt_tmp="$(mktemp "$project_dir/.runtime/.frontend-release.XXXXXXXX")" || rollback
if ! cat "$transaction/target-live.json" > "$receipt_tmp" || ! mv -f "$receipt_tmp" "$release_receipt"; then
  rm -f "$receipt_tmp" || :
  rollback
fi

echo "Test deployment completed: $(git rev-parse HEAD)"
