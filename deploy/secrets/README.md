# deploy/secrets/

Docker secret files for `deploy/docker-compose.yml`. Everything in this directory except this
README is git-ignored. Containers see each file as `/run/secrets/<name>`; the backend reads
`/run/secrets/<setting name>` (pydantic-settings `secrets_dir`, see `backend/app/core/config.py`).

Create them on the VM with:

```sh
deploy/scripts/gen-secrets.sh            # random values for everything it can generate
```

The script never overwrites a file. Values are written without a trailing newline.

| File | Generated | Used by | Notes |
| --- | --- | --- | --- |
| `postgres_password` | yes | postgres, backup | Only applied when the Postgres data dir is initialised; see README "Rotating secrets" |
| `database_url` | yes (from `postgres_password`, `POSTGRES_USER`, `POSTGRES_DB`) | api, worker, dispatcher, migrate | `postgresql+psycopg://user:password@postgres:5432/db` |
| `minio_root_password` | yes | minio, minio-init | MinIO root; never given to the backend |
| `s3_secret_key` | yes | api, worker, dispatcher, minio-init | Secret of MinIO user `S3_ACCESS_KEY` (bucket-scoped policy) |
| `minio_backup_secret_key` | yes | minio-init, backup | Secret of MinIO user `MINIO_BACKUP_USER` (read-only) |
| `jwt_secret` | yes | api, worker, dispatcher, migrate | All backend roles load it: prod refuses secrets < 32 chars |
| `totp_encryption_key` | yes | api, worker, dispatcher, migrate | Changing it makes stored TOTP secrets unreadable |
| `grafana_admin_password` | yes | grafana | User `admin` |
| `backup_media_password` | yes | backup | rclone crypt password of the off-site media mirror. **Keep a copy off the server** |
| `fcm_service_account` | **you** | worker | Firebase service account JSON (`send_push`) |
| `tts_endpoint_api_key` | **you** | dispatcher | RunPod / Modal API key (GPU engines only; may stay empty) |
| `elevenlabs_api_key` | **you** | dispatcher | ElevenLabs API key: the default TTS engine (voice "Nhật Phong"). Empty = not configured: renders with an ElevenLabs voice fail with `auth_failed` |
| `offsite_s3_secret_key` | **you** | backup | Secret key of the off-site bucket (`OFFSITE_S3_ACCESS_KEY`) |

Supply your own with, for example:

```sh
install -m 0644 ~/Downloads/firebase-adminsdk.json deploy/secrets/fcm_service_account
printf '%s' 'rpa_XXXX' > deploy/secrets/tts_endpoint_api_key && chmod 0644 deploy/secrets/tts_endpoint_api_key
printf '%s' 'sk_XXXX' > deploy/secrets/elevenlabs_api_key && chmod 0644 deploy/secrets/elevenlabs_api_key
printf '%s' 'XXXX' > deploy/secrets/offsite_s3_secret_key && chmod 0600 deploy/secrets/offsite_s3_secret_key
```

## Permissions

- The directory is `0700`, owned by the deploy user: no other host user can reach the files.
- Files read only by containers running as root (postgres entrypoint, minio, backup) are `0600`.
- Files read by non-root container users (backend uid 10001, Grafana uid 472) are `0644`.
  Docker Compose (outside Swarm) bind-mounts file secrets with their host owner and mode and
  ignores `uid`/`gid`/`mode`, so a `0600` file owned by the deploy user would be unreadable
  inside those containers. The `0700` directory is what protects them on the host.

## Off the server

Keep copies of `backup_media_password` and of the age **private** key (whose public key is
`AGE_RECIPIENTS`) in your password manager. Without them the off-site backups cannot be read.
Everything else can be regenerated (see deploy/README.md "Rotating secrets").
