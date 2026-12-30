#!/usr/bin/env bash
# Install frontend dependencies in CI.
#
# npm on the GitHub runner keeps dying inside its own exit path with
# "Exit handler never called! This is an error with npm itself." — after the
# install has run for ~70s. That message alone says nothing about the real
# cause, so on failure print the tail of npm's debug log (the file npm itself
# tells users to inspect) before trying again. Never skip the install: the
# caller still runs lint / typecheck / test / build afterwards.
set -uo pipefail

LOG_DIR="${HOME}/.npm/_logs"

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

if npm ci --no-audit --no-fund; then
  exit 0
fi

echo "npm ci failed; dumping npm's debug log, then retrying as npm install"
dump_logs

if npm install --no-audit --no-fund; then
  echo "npm install succeeded after npm ci failed (recorded in docs/ci-first-run.md)"
  exit 0
fi

echo "npm install failed too; dumping npm's debug log again"
dump_logs
exit 1
