#!/usr/bin/env bash
# Install frontend dependencies in CI.
#
# Root cause found in run 52662883564: every `resolved` URL in the committed
# package-lock.json points at the internal mirror
# https://mirrors.tools.huawei.com/npm/ (334 entries), which a GitHub-hosted
# runner cannot resolve — npm fails with ENOTFOUND and then dies in its own
# exit handler ("Exit handler never called!"), hiding the real error.
#
# The committed lock keeps the internal mirror on purpose: developers inside
# the intranet cannot reach the public registry and the mirror is much faster
# there. So rewrite the URLs to the public registry *in this runner workspace
# only*, prove the rewrite is URL-only by comparing every package's integrity
# hash, install, then restore the file from git and assert it is clean. Never
# commit the rewritten lock.
#
# The debug-log dump stays: it is what turned this into a diagnosable error.
# Never skip the install; the caller still runs lint / typecheck / test / build.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FRONTEND_DIR="${SCRIPT_DIR}/../frontend"
LOCK="package-lock.json"
MIRROR_PREFIX="https://mirrors.tools.huawei.com/npm/"
PUBLIC_REGISTRY="https://registry.npmjs.org/"
LOG_DIR="${HOME}/.npm/_logs"

cd "${FRONTEND_DIR}" || exit 1

# Use the public registry for this run only; the runner has no route to the
# intranet mirror. Nothing here is written to a config file.
export npm_config_registry="${PUBLIC_REGISTRY}"
echo "npm registry: $(npm config get registry)"

dump_logs() {
  echo "--- npm debug log tail (last 100 lines per file, ${LOG_DIR}) ---"
  shopt -s nullglob
  local files=("${LOG_DIR}"/*-debug-0.log)
  if [ ${#files[@]} -eq 0 ]; then
    echo "no *-debug-0.log found"
    ls -la "${LOG_DIR}" 2>/dev/null || echo "no ${LOG_DIR} directory"
    return
  fi
  local f
  for f in "${files[@]}"; do
    echo "=== ${f}"
    tail -n 100 "${f}"
  done
}

restore_lock() {
  echo "restoring package.json + ${LOCK} in the runner workspace (the committed lock keeps the internal mirror)"
  # package.json is included because the npm install fallback can touch it;
  # both must be byte-identical to the commit after this script.
  if ! git checkout -- package.json "${LOCK}" 2>/dev/null &&
    ! git restore package.json "${LOCK}" 2>/dev/null; then
    echo "ERROR: could not restore package.json / ${LOCK}"
    return 1
  fi
  local dirty
  dirty="$(git status --porcelain -- package.json "${LOCK}")"
  echo "git status --porcelain -- package.json ${LOCK}:"
  echo "${dirty}"
  if [ -n "${dirty}" ]; then
    echo "ERROR: package.json / ${LOCK} still differ from the committed version"
    return 1
  fi
  return 0
}

# Runs on success, known failures *and* cancel/Ctrl-C, so a rewritten lock can
# never be left behind. Idempotent: git checkout/restore on a clean file is a
# no-op, and LOCK_REWRITTEN prevents duplicate output.
cleanup() {
  local rc=$?
  trap - EXIT INT TERM
  if [ "${LOCK_REWRITTEN:-0}" = "1" ]; then
    restore_lock || rc=1
  fi
  rm -rf "${TMP_DIR:-}"
  exit "${rc}"
}

mirror_count="$(grep -c "${MIRROR_PREFIX}" "${LOCK}" || true)"
echo "rewriting ${mirror_count} internal-mirror URL(s) to ${PUBLIC_REGISTRY} in the runner workspace"

# Keep the pristine lock so the rewrite can be proven to be URL-only: every
# package must keep its version and integrity hash (same tarball, two sources).
TMP_DIR="$(mktemp -d)"
LOCK_REWRITTEN=0
# Cleanup always runs, but INT/TERM must still surface as a non-zero status:
# without the explicit exit the EXIT trap's `local rc=$?` would be 0 (the
# signal itself does not set $?), and a local run would read as success.
# Verify: `bash scripts/ci-npm-install.sh & pid=$!; sleep 1; kill -TERM $pid;
# wait $pid; echo $?` prints 143 (use `kill -INT` and expect 130).
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
if [ -z "${CI:-}" ]; then
  echo "WARNING: 本地运行（未设置 CI）：脚本结束时会 git 还原 package.json 与 ${LOCK}，未提交改动会被丢弃"
fi
cp "${LOCK}" "${TMP_DIR}/package-lock-before.json"

sed -i "s#${MIRROR_PREFIX}#${PUBLIC_REGISTRY}#g" "${LOCK}"
LOCK_REWRITTEN=1
echo "internal-mirror URL(s) left after rewrite: $(grep -c "${MIRROR_PREFIX}" "${LOCK}" || true)"

if ! node "${SCRIPT_DIR}/ci-lock-integrity.mjs" "${TMP_DIR}/package-lock-before.json" "${LOCK}"; then
  echo "ERROR: integrity 比对失败，拒绝用重写后的 lock 安装"
  exit 1
fi

status=0
if npm ci --no-audit --no-fund; then
  echo "npm ci succeeded"
else
  echo "npm ci failed; dumping npm's debug log, then retrying as npm install"
  dump_logs
  if npm install --no-audit --no-fund; then
    echo "npm install succeeded after npm ci failed (recorded in docs/ci-first-run.md)"
  else
    echo "npm install failed too; dumping npm's debug log again"
    dump_logs
    status=1
  fi
fi

exit "${status}"
