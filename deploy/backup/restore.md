# Backups and restore

Architecture Part II §7 (encrypted backups, one copy off the server) and §8 (Postgres data
loss, VM failure). Three independent layers:

| Layer | What | Where | Schedule / retention | Restores |
| --- | --- | --- | --- | --- |
| Provider disk snapshots | the whole `/data` block volume | provider, same region | daily, keep 7 (set it up in the provider console) | everything, fastest (VM lost, volume corrupted) |
| `pg_dump -Fc`, age-encrypted | Postgres | off-site bucket `<prefix>/postgres/{daily,weekly}/` | nightly (`BACKUP_SCHEDULE`), 7 daily + 4 weekly | library, progress, users, jobs |
| MinIO mirror, rclone crypt | `books/`, `voices/`, `audio/` (not `cache/`) | off-site bucket `<prefix>/media/current/`; deleted/replaced files under `media/deleted/<date>/` for 30 days | nightly after the dump | sources, voice samples, rendered audio |

`cache/` (segment WAVs) is not backed up: it is a cache, re-rendered on demand.

The `backup` service runs both off-site jobs (`deploy/backup/backup.sh all`) and writes
`kioku_backup_last_success_timestamp_seconds{kind="postgres"|"media"}`; Prometheus alerts when
either is older than 26 h (`PostgresBackupTooOld`, `MediaBackupTooOld`).

## Keys you must keep off the server

- **age private key** for the dumps (`age-keygen -o kioku-backup.key` on your laptop; the public
  key `age1…` goes in `AGE_RECIPIENTS`). Store it in your password manager + one offline copy.
  You can list several recipients (space separated), e.g. a laptop key and a paper backup key.
- **`deploy/secrets/backup_media_password`** (rclone crypt password of the media mirror). Copy
  it to your password manager right after `gen-secrets.sh`.

Without them the off-site copies are unreadable — that is the point, and also the risk.

## Off-site bucket

Any S3-compatible storage at another provider or region (Backblaze B2, Cloudflare R2, Wasabi,
AWS S3, the provider's own object storage in another region, …). Recommended:

- a dedicated bucket and an access key limited to that bucket (list, get, put, delete);
- bucket **versioning or object lock** (e.g. 30 days), so a compromised server cannot erase
  the history (the key can delete, because retention pruning needs it);
- `OFFSITE_S3_PROVIDER` = the rclone provider name (`Other`, `AWS`, `Cloudflare`, `Wasabi`,
  `Minio`, …), `OFFSITE_S3_ENDPOINT`, `OFFSITE_S3_REGION`, `OFFSITE_S3_BUCKET`,
  `OFFSITE_S3_ACCESS_KEY` in `deploy/.env`, the secret key in `deploy/secrets/offsite_s3_secret_key`.

## Day to day

```sh
cd /opt/kioku/deploy
docker compose exec backup backup.sh all        # run now (also right after the first deploy)
docker compose exec backup backup.sh list       # dumps held off-site
docker compose logs --tail 100 backup           # last runs
```

## Restore drill (do it once after the first deploy, then every few months)

Restores the newest dump into a throwaway Postgres container (no network) and runs sanity
queries; the running stack is not touched.

```sh
# from your laptop: put the private key on the server's RAM disk only
scp ~/kioku-backup.key kioku@<vm>:/dev/shm/kioku-backup.key
ssh kioku@<vm>
cd /opt/kioku/deploy
scripts/restore-drill.sh --identity /dev/shm/kioku-backup.key
shred -u /dev/shm/kioku-backup.key
```

Expected output ends with `restore drill OK`, the Alembic revision and row counts (one user).
Without the server (laptop with Docker): download a `.dump.age` from the bucket, build the
image (`docker build -t kioku-backup:local deploy/backup`) and run
`scripts/restore-drill.sh --identity ~/kioku-backup.key --dump ./kioku-pg-<ts>.dump.age`.

## Restore Postgres into production

Use this when the database is lost or corrupted but the VM is fine. Everything written after
the dump (progress, new books) is lost; audio files on MinIO are kept.

```sh
cd /opt/kioku/deploy
# 1. stop everything that writes to the database
docker compose stop api worker dispatcher backup

# 2. fetch and decrypt the dump (private key on the RAM disk, see the drill)
docker volume create kioku-restore
docker compose run --rm --no-deps -T -v kioku-restore:/out backup fetch-latest /out
#    (or pick one: docker compose exec backup backup.sh list, then rclone copyto by hand)
docker run --rm -v kioku-restore:/out -v /dev/shm/kioku-backup.key:/key:ro --entrypoint sh \
  kioku-backup:${KIOKU_VERSION:-local} -c 'age -d -i /key -o /out/restore.dump /out/*.dump.age'

# 3. recreate the database and restore (as the app's own role, so ownership stays right)
docker compose exec postgres sh -c 'dropdb -U "$POSTGRES_USER" --if-exists "$POSTGRES_DB" && createdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
docker run --rm --network kioku_data -v kioku-restore:/out:ro \
  -v "$PWD/secrets/postgres_password:/pw:ro" postgres:17.12-bookworm sh -c \
  'PGPASSWORD=$(cat /pw) pg_restore -h postgres -U audiobook -d audiobook --no-owner --exit-on-error /out/restore.dump'
#    (replace audiobook with POSTGRES_USER / POSTGRES_DB if you changed them)

# 4. clean up, migrate (no-op if the dump is current) and start
docker volume rm kioku-restore && shred -u /dev/shm/kioku-backup.key
docker compose up -d
docker compose exec backup backup.sh postgres   # fresh dump of the restored state
```

After a restore, jobs that were `running` in the dump are requeued by the reaper within
2 minutes; the app re-syncs with `GET /processing` on open.

## Restore MinIO objects

From the off-site mirror (bucket lost, or objects deleted by mistake):

```sh
cd /opt/kioku/deploy
docker compose run --rm --no-deps \
  -v "$PWD/secrets/minio_root_password:/run/secrets/minio_root_password:ro" \
  -e RESTORE_MINIO_USER="$(sed -n 's/^MINIO_ROOT_USER=//p' .env)" \
  backup restore-media
```

`restore-media` copies `media/current/` back into the bucket and never deletes anything.
A file deleted in the last 30 days is under `media/deleted/<date>/` off-site; copy it back with
`rclone` inside the backup container if needed. Segment WAVs (`cache/`) are re-rendered on demand.

## Rebuild the VM from a snapshot (VM or volume lost)

1. In the provider console, create a volume from the latest `/data` snapshot (same region).
2. Create a new VM (Ubuntu 24.04), attach the volume, point the DNS records `api.` and `media.`
   at the new IP (or move the static IP).
3. Follow deploy/README.md "First deploy" with `DATA_DEVICE=<the restored volume>`:
   `bootstrap.sh` only formats a device **without** a filesystem, so the data is kept.
4. Restore `deploy/.env` and `deploy/secrets/` from your password manager (the secrets must
   match the data: Postgres password, MinIO root and user keys, `totp_encryption_key`).
   If you lost them: regenerate, then follow README "Rotating secrets" for Postgres and MinIO.
5. `docker compose up -d --build`, then `scripts/smoke-test.sh`.

If no snapshot is usable: fresh volume, `docker compose up -d`, then restore Postgres and MinIO
from the off-site copies as above.
