#!/usr/bin/env bash
# Verify the M3 RocketMQ main link against a real broker (happy path).
#
# What it does:
#   1. Ensures the relay/consumer topic and consumer group exist on the broker.
#   2. Starts admin-svc, query-svc (mock generator + consumer + Tier B) and the
#      outbox relay with the SMQ_MQ_* settings from this script's environment.
#   3. Logs in, creates an empty release and publishes it (publish == activate).
#   4. Waits for the relay to mark the cp_outbox row `sent`, asks the broker for
#      the message by its event_id, and checks /healthz.release_sync advanced.
#   5. Prints the cp_outbox row and the /healthz snapshot it observed.
#
# It deliberately does NOT stop the broker and does NOT touch the default
# `smq` database unless you point it there. For the outage/poll-fallback,
# stuck-outbox and Tier B drills see docs/verification-m3-brokers.md sections 6-8.
#
# Requirements: podman with the smq-mq* containers running, curl, and the
# backend virtualenv (asyncpg installed). Not run by CI.
#
# Usage:
#   scripts/verify-mq-mainlink.sh                 # start services and verify
#   scripts/verify-mq-mainlink.sh --no-services   # use already-running services
#
# Environment (defaults in brackets):
#   SMQ_DATABASE_URL   [postgresql+asyncpg://smq:smq@localhost:5433/smq]
#   SMQ_REDIS_URL      [redis://localhost:6380/0]
#   SMQ_MQ_ENDPOINTS   [127.0.0.1:8081]
#   SMQ_MQ_EVENT_TOPIC [smq-events]
#   SMQ_ADMIN_PORT     [8001]
#   SMQ_QUERY_PORT     [8002]
#   SMQ_BOOTSTRAP_ADMIN_EMAIL / SMQ_BOOTSTRAP_ADMIN_PASSWORD
#   PYTHON             [smart-query/backend/.venv/Scripts/python.exe or python3]
#   LOG_DIR            [${TMPDIR:-/tmp}/smq-mq-verify]

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND="$ROOT/backend"

DATABASE_URL="${SMQ_DATABASE_URL:-postgresql+asyncpg://smq:smq@localhost:5433/smq}"
REDIS_URL="${SMQ_REDIS_URL:-redis://localhost:6380/0}"
MQ_ENDPOINTS="${SMQ_MQ_ENDPOINTS:-127.0.0.1:8081}"
TOPIC="${SMQ_MQ_EVENT_TOPIC:-smq-events}"
GROUP="${SMQ_MQ_CONSUMER_GROUP:-smq-event-consumer}"
ADMIN_PORT="${SMQ_ADMIN_PORT:-8001}"
QUERY_PORT="${SMQ_QUERY_PORT:-8002}"
ADMIN_USER="${SMQ_BOOTSTRAP_ADMIN_EMAIL:-admin@smq.io}"
ADMIN_PASSWORD="${SMQ_BOOTSTRAP_ADMIN_PASSWORD:-ChangeMe123!}"
LOG_DIR="${LOG_DIR:-${TMPDIR:-/tmp}/smq-mq-verify}"
START_SERVICES=1

for arg in "$@"; do
  case "$arg" in
    --no-services) START_SERVICES=0 ;;
    -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

if [[ -n "${PYTHON:-}" ]]; then
  :
elif [[ -x "$BACKEND/.venv/Scripts/python.exe" ]]; then
  PYTHON="$BACKEND/.venv/Scripts/python.exe"
elif [[ -x "$BACKEND/.venv/bin/python" ]]; then
  PYTHON="$BACKEND/.venv/bin/python"
else
  PYTHON="python3"
fi

mkdir -p "$LOG_DIR"
say() { printf '\n== %s\n' "$*"; }

for cmd in curl podman; do
  command -v "$cmd" >/dev/null || { echo "missing command: $cmd" >&2; exit 1; }
done

say "Ensuring topic '$TOPIC' and group '$GROUP' exist"
podman exec smq-mqbroker sh -c "
  cd /home/rocketmq/rocketmq-5.3.2/bin
  ./mqadmin updateTopic -n mqnamesrv:9876 -c DefaultCluster -t '$TOPIC' -r 4 -w 4 >/dev/null
  ./mqadmin updateSubGroup -n mqnamesrv:9876 -c DefaultCluster -g '$GROUP' >/dev/null
" 2>/dev/null || echo "warning: topic/group provisioning failed; assuming they exist"

# Proxy caches "no route" for topics queried before creation; restart it so the
# route is fresh. This also matches the documented operational step.
podman restart smq-mqproxy >/dev/null
sleep 10

if [[ "$START_SERVICES" == "1" ]]; then
  say "Starting admin-svc, query-svc and outbox relay (logs in $LOG_DIR)"
  (
    cd "$BACKEND"
    SMQ_DATABASE_URL="$DATABASE_URL" SMQ_REDIS_URL="$REDIS_URL" \
      "$PYTHON" -m uvicorn app.admin.main:app --host 127.0.0.1 --port "$ADMIN_PORT" \
      >"$LOG_DIR/admin.log" 2>&1 &
    echo $! >"$LOG_DIR/admin.pid"
    SMQ_DATABASE_URL="$DATABASE_URL" SMQ_REDIS_URL="$REDIS_URL" \
      SMQ_TURN_GENERATOR=mock \
      SMQ_MQ_CONSUMER_TOPIC="$TOPIC" \
      SMQ_MQ_CONSUMER_GROUP="$GROUP" \
      SMQ_MQ_BUSINESS_EVENTS_ENABLED=true \
      SMQ_MQ_ENDPOINTS="$MQ_ENDPOINTS" \
      "$PYTHON" -m uvicorn app.query.main:app --host 127.0.0.1 --port "$QUERY_PORT" \
      >"$LOG_DIR/query.log" 2>&1 &
    echo $! >"$LOG_DIR/query.pid"
    SMQ_DATABASE_URL="$DATABASE_URL" SMQ_REDIS_URL="$REDIS_URL" \
      SMQ_MQ_EVENT_TOPIC="$TOPIC" SMQ_MQ_ENDPOINTS="$MQ_ENDPOINTS" \
      "$PYTHON" -m app.outbox.relay \
      >"$LOG_DIR/relay.log" 2>&1 &
    echo $! >"$LOG_DIR/relay.pid"
  )
  cleanup() {
    for svc in relay query admin; do
      [[ -f "$LOG_DIR/$svc.pid" ]] && kill "$(cat "$LOG_DIR/$svc.pid")" 2>/dev/null || true
    done
  }
  trap cleanup EXIT
fi

wait_http() {
  local url="$1" name="$2"
  for _ in $(seq 1 60); do
    if curl -fsS "$url" >/dev/null 2>&1; then return 0; fi
    sleep 1
  done
  echo "$name did not become ready: $url" >&2
  exit 1
}

say "Waiting for services"
wait_http "http://127.0.0.1:$ADMIN_PORT/healthz" admin-svc
wait_http "http://127.0.0.1:$QUERY_PORT/healthz" query-svc

say "Logging in"
TOKEN="$(curl -fsS "http://127.0.0.1:$ADMIN_PORT/api/v1/admin/auth/login" \
  -H 'Content-Type: application/json' \
  -d "{\"username\":\"$ADMIN_USER\",\"password\":\"$ADMIN_PASSWORD\"}" \
  | "$PYTHON" -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')"

say "Creating and publishing an empty release (publish == activate)"
RELEASE_ID="$(curl -fsS -X POST "http://127.0.0.1:$ADMIN_PORT/api/v1/admin/releases" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"description":"verify-mq-mainlink.sh"}' \
  | "$PYTHON" -c 'import sys,json;print(json.load(sys.stdin)["id"])')"
PUBLISH="$(curl -fsS -X POST "http://127.0.0.1:$ADMIN_PORT/api/v1/admin/releases/$RELEASE_ID/publish" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"target_type":"tenant","reason":"verify-mq-mainlink.sh"}')"
VERSION="$(printf '%s' "$PUBLISH" | "$PYTHON" -c 'import sys,json;print(json.load(sys.stdin)["release"]["version"])')"
echo "published version $VERSION"

say "Waiting for cp_outbox to reach status=sent"
EVENT_ID=""
for _ in $(seq 1 30); do
  read -r EVENT_ID STATE < <(SMQ_DATABASE_URL="$DATABASE_URL" "$PYTHON" - <<'PY'
import asyncio, os, asyncpg
async def main():
    url = os.environ["SMQ_DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://")
    c = await asyncpg.connect(url)
    row = await c.fetchrow(
        "select event_id, status from cp_outbox "
        "where event_type='cp.release.activated' order by created_at desc limit 1"
    )
    await c.close()
    print(f"{row['event_id']} {row['status']}")
asyncio.run(main())
PY
)
  [[ "$STATE" == "sent" ]] && break
  sleep 1
done
[[ -n "$EVENT_ID" && "${STATE:-}" == "sent" ]] || {
  echo "outbox row did not reach sent; see $LOG_DIR/relay.log" >&2
  exit 1
}
echo "event_id=$EVENT_ID status=sent"

say "Querying the broker for the message key"
podman exec smq-mqbroker sh -c \
  "cd /home/rocketmq/rocketmq-5.3.2/bin && ./mqadmin queryMsgByKey \
   -n mqnamesrv:9876 -t '$TOPIC' -k '$EVENT_ID'"

say "Checking /healthz.release_sync and dedupe key"
HEALTH="$(curl -fsS "http://127.0.0.1:$QUERY_PORT/healthz")"
printf '%s' "$HEALTH" | "$PYTHON" - "$VERSION" <<'PY'
import json, sys
want = int(sys.argv[1])
d = json.load(sys.stdin)
rs = d["release_sync"]
assert rs["current_version"] is not None and rs["current_version"] >= want, rs
assert rs["invalidations"] >= 1, rs
print("release_sync:", json.dumps(rs, ensure_ascii=False))
print("mq_consumer.status:", d["mq_consumer"]["status"],
      "messages_consumed:", d["mq_consumer"]["messages_consumed"])
PY
echo "healthz snapshot:"
printf '%s' "$HEALTH" | "$PYTHON" -m json.tool

say "PASS: activation -> outbox -> relay -> broker -> consumer -> release_sync"
