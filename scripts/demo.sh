#!/usr/bin/env bash
# Live walkthrough for the user-management API.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

export JWT_SECRET="${JWT_SECRET:-dev-only-change-me-32bytes-min!!}"
export DATABASE_URL="${DATABASE_URL:-postgresql+psycopg://ums:ums@localhost:5433/user_mgmt}"
API_URL="${API_URL:-http://localhost:8000}"
MAIL_URL="${MAIL_URL:-http://localhost:1080}"
RUN_ID="$(date +%s)-$$"  # fresh user and key per run, so the demo can be repeated

echo "=== wait for API health ==="
for _ in $(seq 1 60); do
  if curl -sf "$API_URL/v1/health" >/dev/null; then
    break
  fi
  sleep 1
done
curl -sf "$API_URL/v1/health" >/dev/null

echo "=== seed ==="
SEED_OUT="$(uv run python scripts/seed.py)"
echo "$SEED_OUT"
ADMIN_TOKEN="$(echo "$SEED_OUT" | awk '/^  admin:/{print $2}')"
MEMBER_TOKEN="$(echo "$SEED_OUT" | awk '/^  member:/{print $2}')"
AUDITOR_TOKEN="$(echo "$SEED_OUT" | awk '/^  auditor:/{print $2}')"
ORG_ID="$(echo "$SEED_OUT" | awk -F= '/^org_id=/{print $2}')"

echo "=== login ==="
LOGIN=$(curl -sf -X POST -H "Content-Type: application/json" \
  -d '{"email":"member@example.com","password":"password12345"}' \
  "$API_URL/v1/auth/login")
echo "$LOGIN"
LOGIN_TOKEN=$(echo "$LOGIN" | uv run python -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')

echo "=== me ==="
curl -sf -H "Authorization: Bearer $LOGIN_TOKEN" "$API_URL/v1/me" | tee /tmp/ums_me.json
echo

echo "=== create user ==="
CREATE=$(curl -sf -X POST -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" -H "Idempotency-Key: demo-create-$RUN_ID" \
  -d "{\"email\":\"demo.user.$RUN_ID@example.com\",\"display_name\":\"Demo User\",\"role\":\"member\",\"status\":\"invited\",\"org_id\":\"$ORG_ID\"}" \
  "$API_URL/v1/users")
echo "$CREATE"
USER_ID=$(echo "$CREATE" | uv run python -c 'import sys,json; print(json.load(sys.stdin)["uuid"])')

echo "=== idempotency replay ==="
REPLAY=$(curl -sf -X POST -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H "Content-Type: application/json" -H "Idempotency-Key: demo-create-$RUN_ID" \
  -d "{\"email\":\"demo.user.$RUN_ID@example.com\",\"display_name\":\"Demo User\",\"role\":\"member\",\"status\":\"invited\",\"org_id\":\"$ORG_ID\"}" \
  "$API_URL/v1/users")
echo "$REPLAY" | uv run python -c 'import sys,json; b=json.load(sys.stdin); assert b["uuid"] == sys.argv[1]' "$USER_ID"
echo "idempotency replay OK"

echo "=== activate ==="
curl -sf -X POST -H "Authorization: Bearer $ADMIN_TOKEN" \
  "$API_URL/v1/users/$USER_ID/activate" | tee /tmp/ums_activate.json
echo

echo "=== stats ==="
curl -sf -H "Authorization: Bearer $ADMIN_TOKEN" "$API_URL/v1/users/stats"
echo

echo "=== disable / enable ==="
curl -sf -X POST -H "Authorization: Bearer $ADMIN_TOKEN" \
  "$API_URL/v1/users/$USER_ID/disable" >/dev/null
curl -sf -X POST -H "Authorization: Bearer $ADMIN_TOKEN" \
  "$API_URL/v1/users/$USER_ID/enable" >/dev/null
echo "disable/enable OK"

echo "=== audit ==="
curl -sf -H "Authorization: Bearer $AUDITOR_TOKEN" \
  "$API_URL/v1/users/$USER_ID/audit" | tee /tmp/ums_audit.json
echo

echo "=== MailDev (welcome email) ==="
sleep 3
curl -sf "$MAIL_URL/email" | uv run python -c 'import sys,json; m=json.load(sys.stdin); print("messages", len(m))'
echo
echo "Grafana LGTM: http://localhost:3000  (OTLP traces/logs/metrics)"
echo "demo complete"
