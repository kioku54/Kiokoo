#!/usr/bin/env bash
# Restore drill (implementation plan M1.12, deploy/backup/restore.md): restore the newest
# off-site dump into a throwaway Postgres container and run sanity queries. Touches nothing
# of the running stack.
#
#   deploy/scripts/restore-drill.sh --identity /dev/shm/kioku-backup.key
#   deploy/scripts/restore-drill.sh --identity ~/kioku-backup.key --dump ./kioku-pg-....dump.age
#
#   --identity FILE  age private key (keep it off the server: copy it to /dev/shm for the
#                    drill and delete it afterwards)
#   --dump FILE      use this encrypted dump instead of downloading the newest one
#                    (downloading needs the stack's backup service: run from the server)
#
# Environment: COMPOSE_CMD (default "docker compose", run from deploy/), BACKUP_IMAGE
# (default kioku-backup:${KIOKU_VERSION:-local}), POSTGRES_IMAGE (default postgres:17.12-bookworm).
set -euo pipefail

DEPLOY_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
COMPOSE_CMD=${COMPOSE_CMD:-docker compose --project-directory $DEPLOY_DIR}
BACKUP_IMAGE=${BACKUP_IMAGE:-kioku-backup:${KIOKU_VERSION:-local}}
POSTGRES_IMAGE=${POSTGRES_IMAGE:-postgres:17.12-bookworm}

identity="" dump=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --identity) identity=${2:?}; shift 2 ;;
    --dump) dump=${2:?}; shift 2 ;;
    *) echo "usage: $0 --identity KEYFILE [--dump FILE.dump.age]" >&2; exit 2 ;;
  esac
done
[[ -f "$identity" ]] || { echo "age identity file not found: ${identity:-<none>}" >&2; exit 2; }
identity=$(cd "$(dirname "$identity")" && pwd)/$(basename "$identity")

id=$$
volume=kioku-drill-$id
container=kioku-drill-pg-$id
cleanup() {
  docker rm -f "$container" > /dev/null 2>&1 || true
  docker volume rm -f "$volume" > /dev/null 2>&1 || true
}
trap cleanup EXIT
log() { printf '==> %s\n' "$*"; }

docker volume create "$volume" > /dev/null

if [[ -n "$dump" ]]; then
  [[ -f "$dump" ]] || { echo "dump not found: $dump" >&2; exit 2; }
  name=$(basename "$dump")
  log "using ${name}"
  docker run --rm -v "$volume:/out" -v "$(cd "$(dirname "$dump")" && pwd)/${name}:/in/${name}:ro" \
    --entrypoint cp "$BACKUP_IMAGE" "/in/${name}" /out/
else
  log "downloading the newest dump from the off-site bucket"
  name=$($COMPOSE_CMD run --rm --no-deps -T -v "$volume:/out" backup fetch-latest /out | tail -n 1)
  log "fetched ${name}"
fi

log "decrypting"
docker run --rm -v "$volume:/out" -v "$identity:/key:ro" --entrypoint age "$BACKUP_IMAGE" \
  -d -i /key -o /out/drill.dump "/out/${name}"

log "starting a throwaway Postgres (${POSTGRES_IMAGE}, no network)"
docker run -d --name "$container" --network none -e POSTGRES_PASSWORD=drill -e POSTGRES_DB=drill \
  -v "$volume:/out:ro" "$POSTGRES_IMAGE" > /dev/null
for _ in $(seq 60); do
  # The entrypoint restarts the server once after initdb: wait for the final one.
  if docker exec "$container" pg_isready -U postgres -d drill -h 127.0.0.1 > /dev/null 2>&1; then break; fi
  sleep 1
done
docker exec "$container" pg_isready -U postgres -d drill -h 127.0.0.1 > /dev/null

log "pg_restore"
start=$(date +%s)
docker exec "$container" pg_restore -U postgres -d drill --no-owner --no-privileges --exit-on-error /out/drill.dump
log "restored in $(($(date +%s) - start)) s"

psql() { docker exec "$container" psql -U postgres -d drill -v ON_ERROR_STOP=1 -At "$@"; }
log "sanity queries"
revision=$(psql -c "SELECT version_num FROM alembic_version")
[[ -n "$revision" ]] || { echo "alembic_version is empty" >&2; exit 1; }
echo "alembic revision: ${revision}"
psql -F $'\t' -c "
  SELECT 'users', count(*) FROM users
  UNION ALL SELECT 'devices', count(*) FROM devices
  UNION ALL SELECT 'books', count(*) FROM books
  UNION ALL SELECT 'chapters', count(*) FROM chapters
  UNION ALL SELECT 'segments', count(*) FROM segments
  UNION ALL SELECT 'renders', count(*) FROM renders
  UNION ALL SELECT 'chapter_audio', count(*) FROM chapter_audio
  UNION ALL SELECT 'playback_progress', count(*) FROM playback_progress
  UNION ALL SELECT 'bookmarks', count(*) FROM bookmarks
  UNION ALL SELECT 'jobs', count(*) FROM jobs"
users=$(psql -c "SELECT count(*) FROM users")
if [[ "$users" -lt 1 ]]; then
  echo "WARNING: no user in the dump (expected exactly one once the account exists)" >&2
fi

live=$($COMPOSE_CMD exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -c "SELECT version_num FROM alembic_version"' 2> /dev/null || true)
if [[ -n "$live" && "$live" != "$revision" ]]; then
  echo "NOTE: live database is at revision ${live}; the dump is at ${revision}"
fi

log "restore drill OK (${name})"
echo "Delete the private key copy now if it is on the server: shred -u ${identity}"
