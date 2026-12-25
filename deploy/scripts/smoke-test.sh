#!/usr/bin/env bash
# Smoke test of a running stack, through Caddy, from the outside.
#
#   KIOKU_DOMAIN=example.com deploy/scripts/smoke-test.sh
#
# Environment:
#   KIOKU_DOMAIN     base domain (default: from deploy/.env, else localhost)
#   TARGET_IP        connect to this IP instead of DNS (curl --resolve), e.g. before DNS switch
#   INSECURE=1       accept untrusted certificates (local rehearsal with Caddy's internal CA)
#   COMPOSE_CMD      command to reach the stack, enables the presigned URL round trip
#                    (default "docker compose" when run on the server from deploy/)
#   SMOKE_TOKEN      access token: also checks that /api/v1/events streams unbuffered
#   SMOKE_RATE_LIMIT=1  fire 12 bad logins and expect a 429 (locks your IP out for a while)
set -uo pipefail

DEPLOY_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
if [[ -z "${KIOKU_DOMAIN:-}" && -f "$DEPLOY_DIR/.env" ]]; then
  KIOKU_DOMAIN=$(sed -n 's/^KIOKU_DOMAIN=//p' "$DEPLOY_DIR/.env" | tail -n 1)
fi
DOMAIN=${KIOKU_DOMAIN:-localhost}
API=api.$DOMAIN
MEDIA=media.$DOMAIN
COMPOSE_CMD=${COMPOSE_CMD:-docker compose}

curl_opts=(-sS --max-time 15)
[[ "${INSECURE:-0}" == "1" ]] && curl_opts+=(-k)
if [[ -n "${TARGET_IP:-}" ]]; then
  for h in "$API" "$MEDIA"; do curl_opts+=(--resolve "$h:443:$TARGET_IP" --resolve "$h:80:$TARGET_IP"); done
fi

fails=0
pass() { printf 'PASS  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*"; fails=$((fails + 1)); }
status() { curl "${curl_opts[@]}" -o /dev/null -w '%{http_code}' "$@"; }
expect() { # <expected status> <description> <curl args...>
  local want=$1 what=$2 got
  shift 2
  got=$(status "$@")
  if [[ "$got" == "$want" ]]; then pass "$what -> $got"; else fail "$what -> $got (want $want)"; fi
}

echo "== api.$DOMAIN"
expect 308 "http://$API redirects to https" "http://$API/healthz"
expect 200 "GET /healthz" "https://$API/healthz"
headers=$(curl "${curl_opts[@]}" -D - -o /dev/null "https://$API/healthz" | tr -d '\r' | tr '[:upper:]' '[:lower:]')
for h in "strict-transport-security: max-age=31536000; includesubdomains" \
  "x-content-type-options: nosniff" "referrer-policy: no-referrer"; do
  if grep -qF "$h" <<< "$headers"; then pass "header $h"; else fail "missing header $h"; fi
done
if grep -q '^server:' <<< "$headers"; then fail "Server header present"; else pass "no Server header"; fi
expect 404 "GET /metrics is not public" "https://$API/metrics"
expect 404 "GET /openapi.json is not public" "https://$API/openapi.json"
expect 401 "GET /api/v1/devices without a token" "https://$API/api/v1/devices"
expect 413 "21 MB body is rejected" -X POST -H 'Content-Type: application/json' \
  --data-binary @<(head -c 22000000 /dev/zero) "https://$API/api/v1/auth/login"

echo "== media.$DOMAIN"
expect 403 "GET / (list buckets)" "https://$MEDIA/"
expect 403 "GET /audiobook (list objects)" "https://$MEDIA/audiobook"
expect 403 "GET /audiobook/?list-type=2" "https://$MEDIA/audiobook/?list-type=2&prefix=audio/"
expect 403 "GET /audiobook?location" "https://$MEDIA/audiobook?location"
expect 403 "GET /audiobook/x?policy" "https://$MEDIA/audiobook/x?policy"
expect 403 "GET /minio/health/live" "https://$MEDIA/minio/health/live"
expect 403 "GET /minio/v2/metrics/cluster" "https://$MEDIA/minio/v2/metrics/cluster"
expect 403 "unsigned GET of an object" "https://$MEDIA/audiobook/books/x/source.epub"
expect 405 "DELETE is not allowed" -X DELETE "https://$MEDIA/audiobook/books/x/source.epub"
expect 405 "POST is not allowed" -X POST "https://$MEDIA/audiobook/books/x/source.epub?uploads"

# Presigned round trip, signed by the backend for the public host.
if $COMPOSE_CMD ps --status running api > /dev/null 2>&1; then
  key="smoke-test/$(date +%s)-$RANDOM.txt"
  urls=$($COMPOSE_CMD exec -T api python - "$key" <<'EOF'
import sys
from app.core.config import get_settings
from app.core.storage import Storage
s = Storage.from_settings(get_settings())
key = sys.argv[1]
s.put_bytes(key, b"kioku smoke test\n", "text/plain")
for method in ("get_object", "put_object"):
    print(s.public.generate_presigned_url(method, Params={"Bucket": s.bucket, "Key": key}, ExpiresIn=300))
EOF
  )
  get_url=$(sed -n 1p <<< "$urls")
  put_url=$(sed -n 2p <<< "$urls")
  if [[ "$get_url" == "https://$MEDIA/"* ]]; then
    body=$(curl "${curl_opts[@]}" "$get_url")
    if [[ "$body" == "kioku smoke test" ]]; then pass "presigned GET via media host"; else fail "presigned GET returned: ${body:0:200}"; fi
    expect 206 "presigned GET with Range" -H 'Range: bytes=0-4' "$get_url"
    expect 200 "presigned PUT via media host" -X PUT --data-binary 'replaced' "$put_url"
    expect 403 "presigned URL reused for another key" "${get_url/smoke-test/other}"
  else
    fail "could not presign (got: ${urls:0:200})"
  fi
  $COMPOSE_CMD exec -T api python -c "
from app.core.config import get_settings
from app.core.storage import Storage
s = Storage.from_settings(get_settings()); s.internal.delete_object(Bucket=s.bucket, Key='$key')" > /dev/null 2>&1 || true
else
  echo "SKIP  presigned round trip (COMPOSE_CMD '$COMPOSE_CMD' cannot reach the api service)"
fi

if [[ -n "${SMOKE_TOKEN:-}" ]]; then
  echo "== SSE"
  # Headers must arrive at once (no proxy buffering), the stream stays open until --max-time.
  sse=$(curl "${curl_opts[@]}" -N --max-time 3 -D - -o /dev/null -w '%{time_starttransfer}' \
    -H "Authorization: Bearer $SMOKE_TOKEN" "https://$API/api/v1/events" 2> /dev/null | tr -d '\r')
  ttfb=$(tail -n 1 <<< "$sse")
  if grep -qi '^content-type: text/event-stream' <<< "$sse" && awk "BEGIN{exit !($ttfb < 2)}"; then
    pass "SSE headers after ${ttfb}s"
  else
    fail "SSE not streaming (ttfb ${ttfb:-?}s)"
  fi
fi

if [[ "${SMOKE_RATE_LIMIT:-0}" == "1" ]]; then
  echo "== rate limit"
  codes=""
  for _ in $(seq 12); do
    codes+="$(status -X POST -H 'Content-Type: application/json' \
      -d '{"username":"smoke","password":"wrong-password","device_name":"smoke"}' \
      "https://$API/api/v1/auth/login") "
  done
  if [[ "$codes" == *429* ]]; then pass "auth rate limit ($codes)"; else fail "no 429 after 12 logins ($codes)"; fi
fi

echo
if ((fails)); then
  echo "$fails check(s) failed"
  exit 1
fi
echo "all checks passed"
