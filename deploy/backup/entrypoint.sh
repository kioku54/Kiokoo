#!/usr/bin/env bash
# `cron` (default): run backup.sh on $BACKUP_SCHEDULE with supercronic (logs to stdout).
# Anything else is passed to backup.sh, e.g. `docker compose exec backup backup.sh all`.
set -euo pipefail

if [[ "${1:-cron}" != "cron" ]]; then
  [[ "$1" == "backup.sh" ]] && shift # `docker compose run backup backup.sh all` works too
  exec /usr/local/bin/backup.sh "$@"
fi

schedule="${BACKUP_SCHEDULE:-30 2 * * *}"
crontab=/tmp/crontab
printf '%s /usr/local/bin/backup.sh all\n' "$schedule" > "$crontab"
echo "backup schedule (${TZ:-UTC}): ${schedule}"
exec supercronic -passthrough-logs "$crontab"
