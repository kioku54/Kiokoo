#!/usr/bin/env bash
# Create the Docker secret files in deploy/secrets/ with random values.
#
#   deploy/scripts/gen-secrets.sh                 generate what is missing, list what you must supply
#   deploy/scripts/gen-secrets.sh --placeholders  also create EMPTY files for the secrets you
#                                                 supply yourself, so `docker compose up` can start
#
# Never overwrites an existing file: to rotate a secret, follow deploy/README.md "Rotating
# secrets" (delete the file, re-run, then restart the services that use it).
#
# Permissions: the directory is 0700 (only the deploy user and root can reach the files on the
# host). Files are 0600 when only root-run containers read them, 0644 when a non-root container
# user does (api/worker/dispatcher run as uid 10001, Grafana as 472): Compose bind-mounts
# file secrets with their host mode and ignores uid/gid/mode outside Swarm.
set -euo pipefail

DEPLOY_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
SECRETS_DIR=${SECRETS_DIR:-$DEPLOY_DIR/secrets}
ENV_FILE=${ENV_FILE:-$DEPLOY_DIR/.env}

placeholders=false
if [[ "${1:-}" == "--placeholders" ]]; then
  placeholders=true
elif [[ $# -gt 0 ]]; then
  echo "usage: $0 [--placeholders]" >&2
  exit 2
fi

command -v openssl > /dev/null || { echo "openssl is required" >&2; exit 1; }

# POSTGRES_USER / POSTGRES_DB from deploy/.env (database_url embeds them).
env_value() { # <name> <default>
  local v=""
  if [[ -f "$ENV_FILE" ]]; then
    v=$(sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 | tr -d '"'"'"' \r')
  fi
  printf '%s' "${v:-$2}"
}
PG_USER=$(env_value POSTGRES_USER audiobook)
PG_DB=$(env_value POSTGRES_DB audiobook)

umask 077
mkdir -p "$SECRETS_DIR"
chmod 700 "$SECRETS_DIR"

write_secret() { # <name> <mode> <value>
  local path="$SECRETS_DIR/$1"
  if [[ -e "$path" ]]; then
    echo "keep      $1"
    return
  fi
  printf '%s' "$3" > "$path.tmp"
  chmod "$2" "$path.tmp"
  mv "$path.tmp" "$path"
  echo "created   $1"
}

# Hex only: safe in URLs and env files. MinIO keys must be 8-40 characters; the backend
# refuses prod secrets shorter than 32 (app.core.config).
hex() { openssl rand -hex "$1"; }

write_secret postgres_password 0600 "$(hex 32)"
write_secret minio_root_password 0600 "$(hex 20)"
write_secret minio_backup_secret_key 0600 "$(hex 20)"
write_secret backup_media_password 0600 "$(hex 32)"
write_secret s3_secret_key 0644 "$(hex 20)"
write_secret jwt_secret 0644 "$(hex 32)"
write_secret totp_encryption_key 0644 "$(hex 32)"
write_secret grafana_admin_password 0644 "$(hex 16)"
write_secret database_url 0644 \
  "postgresql+psycopg://${PG_USER}:$(cat "$SECRETS_DIR/postgres_password")@postgres:5432/${PG_DB}"

if ! grep -qF ":$(cat "$SECRETS_DIR/postgres_password")@" "$SECRETS_DIR/database_url"; then
  echo "WARNING: database_url does not contain the current postgres_password" >&2
fi

# Supplied by you. <name>|<mode>|<what>
missing=0
for entry in \
  "fcm_service_account|0644|Firebase service account JSON (Firebase console > Service accounts)" \
  "tts_endpoint_api_key|0644|API key of the serverless TTS endpoint (RunPod/Modal)" \
  "elevenlabs_api_key|0644|ElevenLabs API key (default TTS engine; elevenlabs.io > API keys)" \
  "offsite_s3_secret_key|0600|secret key of the off-site backup bucket"; do
  IFS='|' read -r name mode what <<< "$entry"
  path="$SECRETS_DIR/$name"
  if [[ -s "$path" ]]; then
    echo "present   $name"
    continue
  fi
  if [[ ! -e "$path" && "$placeholders" == "true" ]]; then
    : > "$path"
    chmod "$mode" "$path"
    echo "EMPTY     $name (placeholder: $what)"
  else
    echo "MISSING   $name: $what" >&2
  fi
  missing=1
done

if ((missing)); then
  echo
  echo "Put the missing values in $SECRETS_DIR/<name> (printf '%s' VALUE > FILE; chmod as above)."
fi
