#!/usr/bin/env bash
# Rehearse the production stack on a laptop with docker-compose.local-test.yml.
#
#   deploy/scripts/local-test.sh up       throwaway env + secrets, build, start, wait healthy
#   deploy/scripts/local-test.sh compose  ARGS...  any `docker compose` command on that stack
#   deploy/scripts/local-test.sh down     stop, delete containers, volumes and data
#
# State lives in deploy/.local-test/ (git-ignored). Needs host ports 80 and 443 free.
set -euo pipefail

DEPLOY_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
STATE=$DEPLOY_DIR/.local-test
ENV_FILE=$STATE/env
export SECRETS_DIR=$STATE/secrets

compose() {
  docker compose -p kioku-local-test --env-file "$ENV_FILE" \
    -f "$DEPLOY_DIR/docker-compose.yml" -f "$DEPLOY_DIR/docker-compose.local-test.yml" "$@"
}

write_env() {
  docker build -q -t kioku-backup:local "$DEPLOY_DIR/backup" > /dev/null
  docker run --rm --entrypoint age-keygen kioku-backup:local > "$STATE/age.key" 2> /dev/null
  chmod 600 "$STATE/age.key"
  local recipient
  recipient=$(grep -o 'age1[0-9a-z]*' "$STATE/age.key" | head -n 1)
  cat > "$ENV_FILE" <<EOF
KIOKU_DOMAIN=localhost
ACME_EMAIL=local-test@example.com
DATA_DIR=$STATE/data
SECRETS_DIR=$SECRETS_DIR
KIOKU_VERSION=local
TTS_ENDPOINT_KIND=inprocess
AGE_RECIPIENTS=$recipient
OFFSITE_S3_PROVIDER=Minio
OFFSITE_S3_ENDPOINT=http://minio:9000
OFFSITE_S3_BUCKET=offsite
OFFSITE_S3_ACCESS_KEY=kioku-root
EOF
}

case "${1:-up}" in
  up)
    mkdir -p "$STATE/data"
    [[ -f "$ENV_FILE" ]] || write_env
    ENV_FILE=$ENV_FILE "$DEPLOY_DIR/scripts/gen-secrets.sh" --placeholders
    # Stand-ins for the secrets you would supply: the "off-site" bucket is on the same MinIO.
    cp "$SECRETS_DIR/minio_root_password" "$SECRETS_DIR/offsite_s3_secret_key"
    compose up -d --build --wait
    compose ps
    ;;
  compose)
    shift
    compose "$@"
    ;;
  down)
    compose down -v --remove-orphans || true
    # Postgres/MinIO files may belong to container uids: delete them from a container.
    if [[ -d "$STATE" ]]; then
      docker run --rm -v "$STATE:/state" alpine:3.25.1 rm -rf /state/data /state/secrets
      rm -rf "$STATE"
    fi
    ;;
  *)
    echo "usage: $0 up | compose ARGS... | down" >&2
    exit 2
    ;;
esac
