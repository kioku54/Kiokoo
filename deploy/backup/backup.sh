#!/usr/bin/env bash
# Kioku backups to an off-site S3-compatible bucket (architecture Part II §7-§8).
#
#   backup.sh all                 postgres, then media (what the nightly cron runs)
#   backup.sh postgres            pg_dump -Fc | age -> <prefix>/postgres/daily/, weekly copy, prune
#   backup.sh media               mirror books/ voices/ audio/ (not cache/) -> <prefix>/media/current/
#   backup.sh list                list the dumps held off-site
#   backup.sh fetch-latest DIR    download the newest encrypted dump into DIR (restore drill)
#   backup.sh restore-media       copy media/current/ back into MinIO (needs write credentials:
#                                 RESTORE_MINIO_USER + /run/secrets/minio_root_password, see restore.md)
#
# Dumps are encrypted with age to $AGE_RECIPIENTS (public keys only: the private key never
# lives on the server). The media mirror is encrypted with rclone crypt when
# MEDIA_ENCRYPT=true (password: secret backup_media_password). Files deleted on MinIO are
# moved to <prefix>/media/deleted/<date>/ off-site and purged after MEDIA_DELETED_KEEP_DAYS.
#
# After each successful step a Prometheus textfile metric is written for node-exporter:
#   kioku_backup_last_success_timestamp_seconds{kind="postgres"|"media"}
set -euo pipefail

: "${OFFSITE_S3_BUCKET:?}" "${OFFSITE_S3_ENDPOINT:?}" "${OFFSITE_S3_ACCESS_KEY:?}"
: "${S3_BUCKET:?}" "${MINIO_BACKUP_USER:?}" "${PGUSER:?}" "${PGDATABASE:?}"

SECRETS=${SECRETS_DIR:-/run/secrets}
PREFIX=${OFFSITE_PREFIX:-kioku}
KEEP_DAILY=${KEEP_DAILY:-7}
KEEP_WEEKLY=${KEEP_WEEKLY:-4}
WEEKLY_DAY=${WEEKLY_DAY:-7} # ISO weekday of the weekly copy, 7 = Sunday
MEDIA_PREFIXES=${MEDIA_PREFIXES:-books voices audio}
MEDIA_ENCRYPT=${MEDIA_ENCRYPT:-true}
MEDIA_DELETED_KEEP_DAYS=${MEDIA_DELETED_KEEP_DAYS:-30}
METRICS_DIR=${METRICS_DIR:-/textfile}
WORK_DIR=${WORK_DIR:-/work}

secret() { tr -d '\r\n' < "${SECRETS}/$1"; }
log() { printf '%s backup: %s\n' "$(date -u +%FT%TZ)" "$*"; }

# --- rclone remotes, configured through the environment ------------------------------------
export RCLONE_CONFIG_OFFSITE_TYPE=s3
export RCLONE_CONFIG_OFFSITE_PROVIDER=${OFFSITE_S3_PROVIDER:-Other}
export RCLONE_CONFIG_OFFSITE_ENDPOINT=$OFFSITE_S3_ENDPOINT
export RCLONE_CONFIG_OFFSITE_REGION=${OFFSITE_S3_REGION:-us-east-1}
export RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID=$OFFSITE_S3_ACCESS_KEY
RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY=$(secret offsite_s3_secret_key)
export RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY
# The bucket is created by the owner; the key may lack CreateBucket permission.
export RCLONE_CONFIG_OFFSITE_NO_CHECK_BUCKET=true

export RCLONE_CONFIG_SOURCE_TYPE=s3
export RCLONE_CONFIG_SOURCE_PROVIDER=Minio
export RCLONE_CONFIG_SOURCE_ENDPOINT=${MINIO_ENDPOINT:-http://minio:9000}
export RCLONE_CONFIG_SOURCE_ACCESS_KEY_ID=$MINIO_BACKUP_USER
RCLONE_CONFIG_SOURCE_SECRET_ACCESS_KEY=$(secret minio_backup_secret_key)
export RCLONE_CONFIG_SOURCE_SECRET_ACCESS_KEY

OFFSITE_ROOT="offsite:${OFFSITE_S3_BUCKET}/${PREFIX}"
PG_DAILY="${OFFSITE_ROOT}/postgres/daily"
PG_WEEKLY="${OFFSITE_ROOT}/postgres/weekly"

# Sets MEDIA_DEST, the off-site media root (with a trailing separator).
setup_media_remote() {
  if [[ "$MEDIA_ENCRYPT" == "true" ]]; then
    export RCLONE_CONFIG_OFFSITECRYPT_TYPE=crypt
    export RCLONE_CONFIG_OFFSITECRYPT_REMOTE="${OFFSITE_ROOT}/media"
    RCLONE_CONFIG_OFFSITECRYPT_PASSWORD=$(rclone obscure "$(secret backup_media_password)")
    export RCLONE_CONFIG_OFFSITECRYPT_PASSWORD
    MEDIA_DEST="offsitecrypt:"
  else
    MEDIA_DEST="${OFFSITE_ROOT}/media/"
  fi
}

write_metric() { # <kind> [size_bytes]
  mkdir -p "$METRICS_DIR"
  local file="${METRICS_DIR}/kioku_backup_$1.prom"
  {
    echo "# HELP kioku_backup_last_success_timestamp_seconds Unix time of the last successful backup."
    echo "# TYPE kioku_backup_last_success_timestamp_seconds gauge"
    echo "kioku_backup_last_success_timestamp_seconds{kind=\"$1\"} $(date +%s)"
    if [[ -n "${2:-}" ]]; then
      echo "# HELP kioku_backup_last_size_bytes Size of the last backup artifact."
      echo "# TYPE kioku_backup_last_size_bytes gauge"
      echo "kioku_backup_last_size_bytes{kind=\"$1\"} $2"
    fi
  } > "${file}.tmp"
  mv "${file}.tmp" "$file"
}

prune() { # <remote dir> <keep>: delete all but the newest <keep> files (names sort by time)
  local old
  old=$(rclone lsf --files-only "$1/" | sort -r | awk -v keep="$2" 'NR > keep')
  while IFS= read -r name; do
    [[ -n "$name" ]] || continue
    log "prune $1/$name"
    rclone deletefile "$1/$name"
  done <<< "$old"
}

backup_postgres() {
  : "${AGE_RECIPIENTS:?set AGE_RECIPIENTS to one or more age public keys}"
  PGPASSWORD=$(secret postgres_password)
  export PGPASSWORD
  local ts name dump
  ts=$(date -u +%Y%m%dT%H%M%SZ)
  name="kioku-pg-${ts}.dump.age"
  dump="${WORK_DIR}/kioku-pg-${ts}.dump"
  mkdir -p "$WORK_DIR"
  # The plaintext dump only exists on the tmpfs of this container, for seconds.
  CLEANUP_FILES=("$dump" "${dump}.age")

  log "pg_dump ${PGDATABASE}@${PGHOST:-postgres}"
  pg_dump -Fc --file "$dump"
  pg_restore --list "$dump" > /dev/null # readable archive, or fail here

  local -a recipients=()
  for r in $AGE_RECIPIENTS; do recipients+=(-r "$r"); done
  age "${recipients[@]}" -o "${dump}.age" "$dump"

  local size
  size=$(stat -c %s "${dump}.age")
  log "upload ${name} (${size} bytes)"
  rclone copyto "${dump}.age" "${PG_DAILY}/${name}"

  if [[ "$(date -u +%u)" == "$WEEKLY_DAY" ]] || [[ -z "$(rclone lsf --files-only "${PG_WEEKLY}/" 2>/dev/null)" ]]; then
    log "weekly copy ${name}"
    rclone copyto "${PG_DAILY}/${name}" "${PG_WEEKLY}/${name}"
  fi
  prune "$PG_DAILY" "$KEEP_DAILY"
  prune "$PG_WEEKLY" "$KEEP_WEEKLY"
  write_metric postgres "$size"
  log "postgres done"
}

backup_media() {
  local dest today
  setup_media_remote
  dest=$MEDIA_DEST
  today=$(date -u +%Y-%m-%d)
  for p in $MEDIA_PREFIXES; do
    log "mirror ${S3_BUCKET}/${p}/"
    # sync, but anything deleted or replaced at the source is kept under deleted/<date>/.
    rclone sync "source:${S3_BUCKET}/${p}" "${dest}current/${p}" \
      --backup-dir "${dest}deleted/${today}/${p}" \
      --fast-list --transfers 8 --stats-one-line --stats 0
  done
  log "purge deleted/ older than ${MEDIA_DELETED_KEEP_DAYS} days"
  rclone delete "${dest}deleted" --min-age "${MEDIA_DELETED_KEEP_DAYS}d" 2>/dev/null || true
  write_metric media
  log "media done"
}

CLEANUP_FILES=()
cleanup() { if ((${#CLEANUP_FILES[@]})); then rm -f "${CLEANUP_FILES[@]}"; fi; }
trap cleanup EXIT

latest_dump() {
  rclone lsf --files-only "${PG_DAILY}/" | sort | tail -n 1
}

case "${1:-all}" in
  all)
    # Separate processes: `set -e` does not apply inside a function called from `||`.
    rc=0
    "$0" postgres || rc=1
    "$0" media || rc=1
    exit "$rc"
    ;;
  postgres) backup_postgres ;;
  media) backup_media ;;
  list)
    echo "daily:" && rclone lsl "${PG_DAILY}/"
    echo "weekly:" && rclone lsl "${PG_WEEKLY}/"
    ;;
  fetch-latest)
    dir=${2:?usage: backup.sh fetch-latest DIR}
    name=$(latest_dump)
    [[ -n "$name" ]] || { echo "no dump found under ${PG_DAILY}" >&2; exit 1; }
    rclone copyto "${PG_DAILY}/${name}" "${dir}/${name}"
    echo "${name}"
    ;;
  restore-media)
    : "${RESTORE_MINIO_USER:?set RESTORE_MINIO_USER (e.g. the MinIO root user), see restore.md}"
    export RCLONE_CONFIG_RESTORE_TYPE=s3
    export RCLONE_CONFIG_RESTORE_PROVIDER=Minio
    export RCLONE_CONFIG_RESTORE_ENDPOINT=${MINIO_ENDPOINT:-http://minio:9000}
    export RCLONE_CONFIG_RESTORE_ACCESS_KEY_ID=$RESTORE_MINIO_USER
    RCLONE_CONFIG_RESTORE_SECRET_ACCESS_KEY=$(secret minio_root_password)
    export RCLONE_CONFIG_RESTORE_SECRET_ACCESS_KEY
    setup_media_remote
    log "restore ${MEDIA_DEST}current/ -> ${S3_BUCKET}/ (existing objects are kept)"
    rclone copy "${MEDIA_DEST}current" "restore:${S3_BUCKET}" --transfers 8 --stats 30s --stats-one-line
    log "restore-media done"
    ;;
  *)
    echo "usage: backup.sh all|postgres|media|list|fetch-latest DIR|restore-media" >&2
    exit 2
    ;;
esac
