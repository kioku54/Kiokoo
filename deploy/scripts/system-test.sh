#!/usr/bin/env bash
# Black-box system and resilience tests on the production Docker Compose stack.
#
#   deploy/scripts/system-test.sh run [PYTEST ARGS]   up + test + down (always tears down)
#   deploy/scripts/system-test.sh up                  build, start, wait healthy, bootstrap
#   deploy/scripts/system-test.sh test [PYTEST ARGS]  run backend/tests/system against it
#   deploy/scripts/system-test.sh compose ARGS...     any `docker compose` command on the stack
#   deploy/scripts/system-test.sh down                stop, delete containers, volumes, state
#
# Stack: docker-compose.yml + docker-compose.local-test.yml + docker-compose.system-test.yml,
# Caddy on 127.0.0.1:${SYSTEST_HTTPS_PORT} (internal CA), fake TTS engine. Bootstrap runs the
# real admin CLI inside the api container: `create-user` and `seed-voices` (migrations run in
# the one-shot `migrate` service). The tests then talk HTTPS to Caddy like the app does.
#
# Environment:
#   SYSTEST_PROJECT     compose project name (default kioku-systest); unique per stack
#   SYSTEST_HTTPS_PORT  host port of Caddy's 443 (default 18443); SYSTEST_HTTP_PORT (18080)
#   SYSTEST_SUBNET      subnet of the internal `app` network (default 172.30.77.0/24)
#   KEEP_STACK=1        `run` leaves the stack up after the tests (debugging)
set -euo pipefail

DEPLOY_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
REPO_DIR=$(cd "$DEPLOY_DIR/.." && pwd)
export SYSTEST_PROJECT=${SYSTEST_PROJECT:-kioku-systest}
export SYSTEST_HTTPS_PORT=${SYSTEST_HTTPS_PORT:-18443}
export SYSTEST_HTTP_PORT=${SYSTEST_HTTP_PORT:-18080}
STATE=$DEPLOY_DIR/.system-test/$SYSTEST_PROJECT
ENV_FILE=$STATE/env
export SECRETS_DIR=$STATE/secrets
COMPOSE_FILES=(
  "$DEPLOY_DIR/docker-compose.yml"
  "$DEPLOY_DIR/docker-compose.local-test.yml"
  "$DEPLOY_DIR/docker-compose.system-test.yml"
)

compose() {
  local args=(-p "$SYSTEST_PROJECT" --env-file "$ENV_FILE")
  local f
  for f in "${COMPOSE_FILES[@]}"; do args+=(-f "$f"); done
  docker compose "${args[@]}" "$@"
}

write_env() {
  # The backup service is disabled, but its variables are interpolated anyway.
  cat > "$ENV_FILE" <<EOF
KIOKU_DOMAIN=localhost
ACME_EMAIL=system-test@example.com
DATA_DIR=$STATE/data
SECRETS_DIR=$SECRETS_DIR
KIOKU_VERSION=systest
APP_SUBNET=${SYSTEST_SUBNET:-172.30.77.0/24}
TTS_ENDPOINT_KIND=inprocess
AGE_RECIPIENTS=age1unused
OFFSITE_S3_ENDPOINT=http://minio:9000
OFFSITE_S3_BUCKET=offsite
OFFSITE_S3_ACCESS_KEY=unused
EOF
}

# The tests trust Caddy's internal CA (copied out of the container: on Linux the bind-mounted
# data directory belongs to root).
caddy_root_ca() {
  local ca=/data/caddy/pki/authorities/local/root.crt
  for _ in $(seq 60); do
    if compose cp "caddy:$ca" "$STATE/caddy-root.crt" > /dev/null 2>&1 \
      && [[ -s "$STATE/caddy-root.crt" ]]; then
      return 0
    fi
    sleep 1
  done
  echo "Caddy root certificate $ca not found" >&2
  return 1
}

bootstrap() {
  local password
  if [[ ! -f "$STATE/password" ]]; then
    (umask 077 && openssl rand -hex 16 > "$STATE/password")
  fi
  password=$(cat "$STATE/password")
  # create-user reads the password twice from the prompt (stdin when there is no TTY).
  printf '%s\n%s\n' "$password" "$password" \
    | compose exec -T api python -m app.cli create-user --username systest \
      > "$STATE/create-user.log" 2>&1 || true
  if ! grep -qE "created user|already exists" "$STATE/create-user.log"; then
    cat "$STATE/create-user.log" >&2
    return 1
  fi
  compose exec -T api python -m app.cli seed-voices
}

up() {
  mkdir -p "$STATE/data"
  [[ -f "$ENV_FILE" ]] || write_env
  ENV_FILE=$ENV_FILE "$DEPLOY_DIR/scripts/gen-secrets.sh" --placeholders > /dev/null
  compose up -d --build --wait
  caddy_root_ca
  bootstrap
  compose ps --format 'table {{.Service}}\t{{.Status}}'
}

run_tests() {
  export SYSTEST_STATE=$STATE
  export SYSTEST_ENV_FILE=$ENV_FILE
  export SYSTEST_COMPOSE_FILES
  SYSTEST_COMPOSE_FILES=$(IFS=:; echo "${COMPOSE_FILES[*]}")
  export SYSTEST_CA=$STATE/caddy-root.crt
  export SYSTEST_USERNAME=systest
  SYSTEST_PASSWORD=$(cat "$STATE/password")
  export SYSTEST_PASSWORD
  export KIOKU_SYSTEM_TESTS=1
  cd "$REPO_DIR/backend"
  unset VIRTUAL_ENV
  local paths=(tests/system) arg
  for arg in "$@"; do
    if [[ "$arg" == tests/* ]]; then paths=(); fi
  done
  # ${a[@]+...}: an empty array is "unbound" for bash 3.2 (macOS) under set -u.
  uv run pytest -m system -p no:cacheprovider ${paths[@]+"${paths[@]}"} "$@"
}

down() {
  if [[ -f "$ENV_FILE" ]]; then
    compose --profile disabled down -v --remove-orphans || true
  fi
  # Postgres/MinIO/Caddy files may belong to container uids: delete them from a container.
  if [[ -d "$STATE" ]]; then
    docker run --rm -v "$DEPLOY_DIR/.system-test:/state" alpine:3.25.1 \
      rm -rf "/state/$SYSTEST_PROJECT"
  fi
}

case "${1:-run}" in
  up) up ;;
  test) shift; run_tests "$@" ;;
  compose) shift; compose "$@" ;;
  down) down ;;
  run)
    shift || true
    start=$(date +%s)
    down
    status=0
    up || status=$?
    if ((status == 0)); then run_tests "$@" || status=$?; fi
    if ((status != 0)); then
      # Kept for debugging (CI uploads them): container states and every service's logs.
      compose ps -a > "$DEPLOY_DIR/.system-test/$SYSTEST_PROJECT.ps.txt" 2>&1 || true
      compose logs --no-color > "$DEPLOY_DIR/.system-test/$SYSTEST_PROJECT.logs.txt" 2>&1 || true
    fi
    if [[ "${KEEP_STACK:-0}" != "1" ]]; then down; fi
    echo "system tests finished in $(($(date +%s) - start)) s (exit $status)"
    exit "$status"
    ;;
  *)
    echo "usage: $0 run [PYTEST ARGS] | up | test [PYTEST ARGS] | compose ARGS... | down" >&2
    exit 2
    ;;
esac
