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
transaction="$(mktemp -d)"
stage="$transaction/source"
staged=0
schema_may_have_expanded=0
dependencies_changed=0
dependencies_at_risk=0
recovering=0

cleanup() {
  if [ "$staged" -eq 1 ]; then
    git worktree remove --force "$stage" || return 1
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
"$runtime_python" "$manifest_script" --root "$project_dir" --source "$previous_commit" --allow-retained --verify-test-http > "$transaction/previous.json"
curl -fsS --noproxy '*' --max-time 10 "$health_url" |
  "$runtime_python" -c 'import json,sys; assert json.load(sys.stdin)["version"] == sys.argv[1]' "$previous_release"
target_release="$("$runtime_python" -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$transaction/target.json")"
cp -a web/dist "$transaction/previous-dist"
diff -qr web/dist "$transaction/previous-dist"
sh "$stage/scripts/retain_previous_frontend_assets.sh" \
  "$stage/web/dist" "$transaction/previous-dist" 14 "$transaction/previous.json"
"$runtime_python" "$manifest_script" --root "$stage" --source "$deploy_commit" \
  --allow-retained --verify "$transaction/target.json" >/dev/null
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

# This helper is called only after the manifest has validated the entire
# directory, or for the staged build installed by this transaction.
remove_retained_assets() {
  for asset in web/dist/*; do
    if [ -f "$asset" ] && ! git ls-files --error-unmatch -- "$asset" >/dev/null 2>&1; then
      rm -- "$asset"
    fi
  done
}

rollback() {
  trap '' HUP INT TERM
  if [ "$schema_may_have_expanded" -eq 1 ]; then
    echo "Test deployment failed after Admin 03 schema may have expanded; retaining the new checkout for compatible recovery" >&2
    exit 1
  fi
  recovering=1
  echo "Test deployment failed; rolling back to $previous_commit" >&2
  for file in .public-origin.json .env; do
    if [ -f "$transaction/$file" ]; then
      cp "$transaction/$file" "$file"
    else
      rm -f "$file"
    fi
  done
  if [ -d web/dist ]; then mv web/dist "$transaction/failed-dist"; fi
  if [ -n "$(git ls-files -- web/dist)" ]; then git restore --worktree -- web/dist; fi
  git switch --detach "$previous_commit"
  # Git may restore tracked assets, but only the preserved directory also
  # contains the still-valid resources for previously open tabs.
  if [ -d web/dist ]; then mv web/dist "$transaction/rollback-replaced-dist"; fi
  mv "$transaction/previous-dist" web/dist
  if [ "$dependencies_at_risk" -eq 1 ]; then
    mv .venv "$transaction/failed-venv"
    mv "$transaction/previous-venv" .venv
  fi
  "$runtime_python" "$manifest_script" --root "$project_dir" --source "$previous_commit"     --allow-retained --verify "$transaction/previous.json" >/dev/null
  sudo -n systemctl restart "$service_name"
  recovering=0
  exit 1
}

# Recheck after the potentially slow network operations and before checkout.
test "$(git rev-parse HEAD)" = "$previous_commit"
test -z "$(git status --porcelain --untracked-files=no)"
"$runtime_python" "$manifest_script" --root "$project_dir" --source "$previous_commit"   --allow-retained --verify "$transaction/previous.json" >/dev/null
trap rollback HUP INT TERM
remove_retained_assets || rollback
git switch main || rollback
git merge --ff-only "$deploy_commit" || rollback
test "$(git rev-parse HEAD)" = "$deploy_commit" || rollback

if [ -d web/dist ]; then mv web/dist "$transaction/replaced-dist" || rollback; fi
mv "$stage/web/dist" web/dist || rollback
sh scripts/retain_previous_frontend_assets.sh   web/dist "$transaction/previous-dist" 14 "$transaction/previous.json" || rollback
"$runtime_python" "$manifest_script" --root "$project_dir" --source "$deploy_commit"   --allow-retained --verify "$transaction/target.json" >/dev/null || rollback

.venv/bin/python scripts/configure_public_origin.py   --origin https://test.4k-assistant.ru --root "$project_dir" || rollback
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

ready_url="http://127.0.0.1:8002/health/ready"
attempt=0
until curl -fsS --noproxy '*' --max-time 3 "$ready_url" |
  "$runtime_python" -c 'import json,sys; data=json.load(sys.stdin); assert data["status"]==data["database"]=="ready"'; do
  attempt=$((attempt + 1))
  if [ "$attempt" -ge 30 ]; then rollback; fi
  sleep 2
done

actual_version="$(curl -fsS --noproxy '*' --max-time 10 "$health_url" | .venv/bin/python -c 'import json, sys; print(json.load(sys.stdin)["version"])')" || rollback
if [ "$actual_version" != "$target_release" ]; then
  echo "Backend release does not match checked-out product release" >&2
  rollback
fi
actual_origin="$(curl -fsS --noproxy '*' --max-time 10 "$health_url" | .venv/bin/python -c 'import json, sys; print(json.load(sys.stdin)["public_origin"])')" || rollback
if [ "$actual_origin" != "https://test.4k-assistant.ru" ]; then
  echo "Backend effective public origin does not match test deployment" >&2
  rollback
fi
"$runtime_python" "$manifest_script" --root "$project_dir" --source "$deploy_commit"   --allow-retained --verify "$transaction/target.json" --verify-test-http >/dev/null || rollback

echo "Test deployment completed: $(git rev-parse HEAD)"
