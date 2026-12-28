# Kioku — production deployment runbook

One Ubuntu 24.04 LTS VM with a static IP and an attached (encrypted) block volume, Docker
Compose, no provider-specific services (architecture Part I §10, Part II §6-§8). The cloud
provider and the domain are parameters: `KIOKU_DOMAIN` in `deploy/.env` gives
`api.${KIOKU_DOMAIN}` (FastAPI) and `media.${KIOKU_DOMAIN}` (MinIO S3, presigned URLs only).

```text
Internet ──443/80──► caddy ──app──► api ──────┐
                       │                       ├─data─► postgres
                       └────app──► minio ◄─────┤
                                   ▲           ├─ worker      ──egress──► FCM
                                   │           ├─ dispatcher  ──egress──► ElevenLabs API (default TTS)
                                   │           │                  └─────► serverless TTS endpoint (optional)
             serverless GPU ───────┘ (presigned URLs via media.)
                                               └─ backup      ──egress──► off-site S3 bucket
127.0.0.1 only: grafana :3000, prometheus :9090  (SSH tunnel)
```

| Path | What |
| --- | --- |
| `docker-compose.yml` | production stack (`docker-compose.dev.yml` is the dev stack) |
| `.env.example` | non-secret configuration → copy to `.env` |
| `secrets/`, `scripts/gen-secrets.sh` | Docker secrets ([secrets/README.md](secrets/README.md)) |
| `caddy/` | Caddy image with the rate-limit plugin + `Caddyfile` |
| `minio/init.sh` | bucket, `cache/` lifecycle, MinIO users, Prometheus token (one-shot `minio-init`) |
| `provision/` | `cloud-init.yaml` (optional) + `bootstrap.sh` (VM hardening, Docker, `/data`) |
| `fail2ban/` | jails (sshd, API login) + filter for Caddy's JSON access log |
| `backup/` | backup image, [restore.md](backup/restore.md) |
| `prometheus/`, `grafana/`, `alertmanager/` | monitoring, alert rules, dashboard "Kioku", optional alert delivery |
| `scripts/smoke-test.sh`, `scripts/restore-drill.sh` | post-deploy checks, restore drill |
| `docker-compose.local-test.yml`, `scripts/local-test.sh` | rehearsal of this stack on a laptop |

## Decisions still open (owner)

- **Provider / region / VM size** — anything that offers Ubuntu 24.04, a static IP, an attached
  block volume with encryption at rest, volume snapshots and a firewall/security group.
  Suggested start: 4 vCPU, 8 GB RAM, 40 GB OS disk, 100+ GB volume (see architecture Part II §2).
- **Domain** — two DNS records (`api.`, `media.`).
- **Off-site backup bucket** — S3-compatible, another provider or region ([restore.md](backup/restore.md)).
- **Alert channel** — e-mail or Telegram via Alertmanager (optional, see "Alerts").

## First deploy

### 1. Provider resources

1. VM: Ubuntu 24.04 LTS, static public IP. Optionally paste `provision/cloud-init.yaml` (with
   your SSH public key) as user data: the VM is then never reachable with a password.
2. Block volume for `/data`, **encryption at rest enabled** (provider-managed keys), attached to
   the VM. Note its device path (`/dev/disk/by-id/...` is stable; `lsblk` shows it).
   Encryption at rest is the provider's: Kioku does not add LUKS. If the provider has no
   encrypted volumes, use LUKS (`cryptsetup luksFormat` + a keyfile or a passphrase at boot) on
   the device before running bootstrap, and pass the `/dev/mapper/<name>` device as `DATA_DEVICE`
   — at the cost of an unattended reboot needing the key on the VM (or a manual unlock).
3. **Daily snapshots** of the volume, keep 7 (provider snapshot policy).
4. Provider firewall / security group: inbound 443/tcp, 443/udp, 80/tcp from anywhere;
   22/tcp from your IP only; everything else denied.

### 2. DNS

```text
api.<domain>.    A     <static IP>      (+ AAAA if the VM has IPv6)
media.<domain>.  A     <static IP>
<domain>.        CAA   0 issue "letsencrypt.org"     (optional)
```

Both must resolve before the first start: Caddy gets the certificates with HTTP-01 on port 80.

### 3. Provision the VM

```sh
# from your laptop, as the provider's initial user (ubuntu/root):
rsync -a --exclude .local-test deploy/ <initial-user>@<ip>:/tmp/kioku-deploy/
ssh <initial-user>@<ip>
# DEPLOY_SSH_PUBKEY: paste your public key (not needed if cloud-init.yaml already added it)
sudo DEPLOY_SSH_PUBKEY="ssh-ed25519 AAAA... you@laptop" \
     ADMIN_CIDR=<your.ip>/32 \
     DATA_DEVICE=/dev/disk/by-id/<volume> \
     bash /tmp/kioku-deploy/provision/bootstrap.sh
```

`bootstrap.sh` (idempotent; see its header for all variables): deploy user `kioku` (sudo +
docker, key-only), sshd without passwords/root (`AllowUsers kioku`), ufw, fail2ban, sysctl,
swap, chrony/UTC, unattended-upgrades (reboot at 04:30 when needed), Docker CE, mounts the volume
at `/data` (formats it only if it has **no** filesystem). **Open a new SSH session as `kioku`
before closing the current one**: the initial user can no longer log in afterwards.

### 4. Code, configuration, secrets

```sh
ssh kioku@<ip>
git clone <repo-url> /opt/kioku          # read-only deploy key or fine-grained token
cd /opt/kioku/deploy
git checkout <release-tag>
cp .env.example .env && chmod 600 .env && $EDITOR .env    # KIOKU_DOMAIN, ACME_EMAIL, TTS_*, AGE_RECIPIENTS, OFFSITE_*
scripts/gen-secrets.sh
# then supply: secrets/elevenlabs_api_key, secrets/fcm_service_account, secrets/offsite_s3_secret_key
#   (and secrets/tts_endpoint_api_key only if you run a GPU engine; leave it empty otherwise)
```

TTS: ElevenLabs is the default engine (model `eleven_v4`, voice "Nhật Phong"). The dispatcher
calls its API in process (`TTS_INPROCESS_ENGINES`, default `["elevenlabs"]`); no GPU endpoint is
needed. **Book text is sent to ElevenLabs.** A book costs about 0.4 credit per character of text
(the book screen shows `estimated_tts_credits` before you confirm); the Starter plan has 40k
credits a month and 3 concurrent requests (`ELEVENLABS_MAX_CONCURRENCY`). When the credits run
out or the key is wrong, renders stop with `quota_exceeded` / `auth_failed` (Processing screen,
`render_failed` event); top up or fix the key, then retry the failed chapters. Credits used:
Prometheus counter `kioku_tts_credits_total`.

On your laptop: `age-keygen -o kioku-backup.key`; put the `age1…` public key in
`AGE_RECIPIENTS`, store the private key in your password manager (never on the server). Also
copy `secrets/backup_media_password` to the password manager.

### 5. Start

```sh
docker compose up -d --build
docker compose ps                         # all running/healthy; migrate + minio-init exited 0
docker compose logs -f caddy              # "certificate obtained successfully" for api. and media.
```

Order is enforced by `depends_on`: postgres → `migrate` (alembic upgrade head), minio →
`minio-init` → api/worker/dispatcher → caddy.

### 6. Account, voices, checks

```sh
docker compose run --rm --no-deps api python -m app.cli create-user --username <you> --totp
# prints the TOTP secret once: add it to your authenticator app

# default preset voice: "Nhật Phong" (ElevenLabs) when secrets/elevenlabs_api_key is set, else
# the fake engine. Runs in the dispatcher image, the only service that has the ElevenLabs key.
docker compose run --rm --no-deps dispatcher python -m app.cli seed-voices

scripts/smoke-test.sh                     # through Caddy from the VM itself
docker compose exec backup backup.sh all  # first backup now, not at 02:30
scripts/restore-drill.sh --identity /dev/shm/kioku-backup.key   # see backup/restore.md
```

From your laptop: `KIOKU_DOMAIN=<domain> deploy/scripts/smoke-test.sh` (the presigned round trip
is skipped without access to the stack).

## Updates

```sh
cd /opt/kioku && git fetch --tags && git checkout <new-tag>
cd deploy
sed -i "s/^KIOKU_VERSION=.*/KIOKU_VERSION=<new-tag>/" .env   # images are tagged per release
docker compose build                      # backend, caddy, backup images
docker compose run --rm migrate           # migrations first (must stay compatible with the old code)
docker compose up -d                      # recreates only what changed
docker compose ps && scripts/smoke-test.sh
```

- `up -d` replaces each changed container in turn. With one `api` container the API is
  unavailable for a few seconds; the app retries and SSE reconnects (then `GET /processing`).
- Workers stop gracefully (`stop_grace_period` 40 s > `WORKER_SHUTDOWN_GRACE_S`); interrupted
  jobs go back to `queued`.
- Rollback: `KIOKU_VERSION=<old-tag>` in `.env`, `git checkout <old-tag>`, `docker compose up -d`
  (old images are still local). Migrations are not rolled back automatically: if the new
  release had one, `docker compose run --rm migrate alembic downgrade <rev>` first.
- Base images (Postgres, MinIO, Caddy, Prometheus, …) are pinned in `docker-compose.yml` /
  Dockerfiles: bump them deliberately, one at a time. Postgres major upgrades need
  dump/restore (`backup/restore.md`).
- Clean up old images now and then: `docker image prune -a --filter "until=720h"`.

## Logs

```sh
docker compose logs -f --tail 100 api worker dispatcher   # JSON (structlog) in prod
docker compose logs caddy                                 # Caddy runtime log
tail -f /data/caddy/logs/api.access.log | jq -c '{ts, ip: .request.client_ip, uri: .request.uri, status}'
sudo fail2ban-client status kioku-caddy-auth              # banned IPs (also: sshd)
sudo fail2ban-client set kioku-caddy-auth unbanip <ip>
```

Container logs rotate (json-file, 10 MB × 5 per container); Caddy access logs roll at 50 MB,
10 files / 30 days.

## Monitoring

```sh
ssh -N -L 3000:127.0.0.1:3000 -L 9090:127.0.0.1:9090 kioku@<ip>
```

- Grafana: <http://localhost:3000>, user `admin`, password `secrets/grafana_admin_password`,
  dashboard **Kioku** (queue depth by kind, oldest job age, chars/s and RTF per engine, failed
  segments, request rate/latency per host, disk, MinIO bucket size, backup age).
- Prometheus: <http://localhost:9090/alerts>. Targets: api, worker, dispatcher, caddy, node
  (node-exporter + backup textfile metrics), minio (bearer token from `minio-init`).

Alert rules (`prometheus/alerts.yml`): disk > 80 % / > 92 %, target down, oldest queued job
> 30 min, failed jobs, TTS segment failures, dispatcher waiting for GPU > 15 min, API 5xx > 5 %,
Postgres / media backup older than 26 h.

### Alerts

Without Alertmanager, alerts are only visible in Prometheus/Grafana. To get them by e-mail or
Telegram: `cp alertmanager/alertmanager.yml.example alertmanager/alertmanager.yml`, edit it,
put the SMTP password or bot token in `secrets/`, uncomment the `alertmanager` service in
`docker-compose.yml` and `alerting:` in `prometheus/prometheus.yml`, then
`docker compose up -d alertmanager && docker compose restart prometheus`.

## Backups and restore

See [backup/restore.md](backup/restore.md): nightly age-encrypted `pg_dump -Fc` (7 daily, 4
weekly) and an rclone-crypt mirror of `books/`, `voices/`, `audio/` to the off-site bucket,
daily provider snapshots of `/data`, the restore drill, restoring Postgres or MinIO, rebuilding
the VM.

## Disk full

Alert `DiskUsageHigh` at 80 %. `cache/` segment WAVs expire after 30 days (MinIO lifecycle).
Check: `docker compose exec minio mc du --depth 2 local/audiobook` (alias `local` needs the root
credentials: `mc alias set local http://localhost:9000 kioku-root "$(cat /run/secrets/minio_root_password)"`),
`docker system df`. Grow the volume at the provider, then `sudo resize2fs <device>` (online).

## Rotating secrets

Compose mounts secret files by inode: after replacing a file, **recreate** the services that use
it (`--force-recreate`), a restart is not enough.

| Secret | Procedure | Effect |
| --- | --- | --- |
| `jwt_secret` | `rm secrets/jwt_secret && scripts/gen-secrets.sh && docker compose up -d --force-recreate api worker dispatcher` | access tokens invalid (apps refresh) |
| `s3_secret_key` | `rm …`, `gen-secrets.sh`, `docker compose up -d --force-recreate minio-init api worker dispatcher` | outstanding presigned URLs stop working (players fetch new ones) |
| `minio_backup_secret_key` | `rm …`, `gen-secrets.sh`, `docker compose up -d --force-recreate minio-init backup` | — |
| `minio_root_password` | `rm …`, `gen-secrets.sh`, `docker compose up -d --force-recreate minio minio-init prometheus` | brief media downtime |
| `postgres_password` | new value in the DB first: `docker compose exec postgres psql -U audiobook -c "ALTER ROLE audiobook PASSWORD '<new>'"`; write it to `secrets/postgres_password`; `rm secrets/database_url && scripts/gen-secrets.sh`; `docker compose up -d --force-recreate api worker dispatcher backup` | — (the env var is only read at initdb) |
| `totp_encryption_key` | do not rotate casually: stored TOTP secrets become unreadable. If needed: rotate, recreate backend services, then `create-user --force-reset-password --totp` and re-enroll | all devices logged out |
| `grafana_admin_password` | only read on the first start: `docker compose exec grafana grafana cli admin reset-admin-password '<new>'` and update the file | — |
| age key pair | new key pair; `AGE_RECIPIENTS="<old> <new>"` during the transition, then only the new one; `docker compose up -d backup` | old dumps still need the old private key |
| `backup_media_password` | only if compromised: new value + new `OFFSITE_PREFIX` (full re-upload), delete the old prefix later | — |
| `fcm_service_account`, `tts_endpoint_api_key`, `elevenlabs_api_key`, `offsite_s3_secret_key` | replace the file; `docker compose up -d --force-recreate worker` / `dispatcher` / `backup` | — |

## Hardening checklist (architecture Part II §7)

| Item | Where it is implemented |
| --- | --- |
| Firewall opens only 80 and 443; SSH only from your IP, key-only | provider security group (step 1); `provision/bootstrap.sh` (ufw: 80/tcp, 443/tcp+udp, SSH from `ADMIN_CIDR`; sshd drop-in: no password, no root, `AllowUsers`); `provision/cloud-init.yaml` |
| Postgres, MinIO console and Grafana publish no ports | `docker-compose.yml`: only `caddy` publishes 80/443; Postgres/MinIO on internal networks; `MINIO_BROWSER=off`; Grafana/Prometheus on `127.0.0.1` only; `media.` blocks `/minio/*`, bucket listing and sub-resources (`caddy/Caddyfile`, checked by `scripts/smoke-test.sh`) |
| fail2ban reading Caddy and API logs | `fail2ban/` installed by `bootstrap.sh`: `sshd` jail + `kioku-caddy-auth` (401/429 on `POST /api/v1/auth/login` in Caddy's JSON access log, which records the API's answers incl. its own login limiter's 429); bans in `DOCKER-USER` |
| Caddy rate limiting and security headers (HSTS) | `caddy/Dockerfile` (xcaddy + caddy-ratelimit), `caddy/Caddyfile`: auth 10/min/IP, API 300/min/IP, media 1200/min/IP; HSTS 1 y + includeSubDomains, nosniff, no-referrer, frame deny, CSP, no `Server`; body limits 20 MB (API) / 200 MB (media) |
| Automatic security updates | `bootstrap.sh`: unattended-upgrades (+ reboot window) |
| Encrypted `pg_dump` and bucket backups, one copy off the server | `backup/` (age for dumps, rclone crypt for media, off-site bucket), alerts on backup age, `scripts/restore-drill.sh` |
| Presigned URLs signed for the public host | `S3_PUBLIC_ENDPOINT=https://media.${KIOKU_DOMAIN}` (backend), `MINIO_SERVER_URL`, Caddy passes `Host` unchanged |
| Least privilege inside the stack | MinIO users per role (`minio/init.sh`: backend read/write on the bucket only, backup read-only), `no-new-privileges`, resource limits, internal networks (`api`, Postgres, MinIO have no Internet access) |
| Encryption at rest | provider-encrypted block volume (step 1), optional LUKS |
| No CORS in production | the API adds CORS headers only with `ENVIRONMENT=dev` (`CORS_ALLOW_ORIGINS`, set by `docker-compose.dev.yml` for Flutter web); with `ENVIRONMENT=prod` a stray `CORS_ALLOW_ORIGINS` is ignored and logged (`cors_ignored_outside_dev`) |

## Local rehearsal (laptop)

```sh
deploy/scripts/local-test.sh up           # needs ports 80/443 free; certificates from Caddy's internal CA
INSECURE=1 COMPOSE_CMD="deploy/scripts/local-test.sh compose" deploy/scripts/smoke-test.sh
deploy/scripts/local-test.sh compose exec backup backup.sh all
COMPOSE_CMD="deploy/scripts/local-test.sh compose" BACKUP_IMAGE=kioku-backup:local \
  deploy/scripts/restore-drill.sh --identity deploy/.local-test/age.key
deploy/scripts/local-test.sh down
```

Uses `KIOKU_DOMAIN=localhost` (`api.localhost`, `media.localhost`), the fake in-process TTS
engine, and a second bucket on the same MinIO as the "off-site" target. The in-process "GPU"
signs its segment URLs for `http://minio:9000` (`media.localhost` does not resolve inside the
containers).

## System tests (black-box, chaos)

```sh
make test-system                                  # build, start, bootstrap, test, tear down
make test-system PYTEST_ARGS="-k resilience -s"   # one file, print recovery times
SYSTEST_PROJECT=kioku-dbg deploy/scripts/system-test.sh up      # keep a stack to iterate on
SYSTEST_PROJECT=kioku-dbg deploy/scripts/system-test.sh test -x tests/system/test_journey.py
SYSTEST_PROJECT=kioku-dbg deploy/scripts/system-test.sh down
```

The production stack plus `docker-compose.local-test.yml` and `docker-compose.system-test.yml`
(Caddy on `127.0.0.1:18443`, no monitoring/backup, short heartbeat/reaper timings, a local
fake TTS endpoint). The account and the preset voice are created with the admin CLI; the tests
in `backend/tests/system/` then use only HTTPS through Caddy (journeys) plus `docker` and
`psql` for the chaos scenarios and queue invariants. Several stacks can run side by side with
different `SYSTEST_PROJECT`, `SYSTEST_HTTPS_PORT`/`SYSTEST_HTTP_PORT` and `SYSTEST_SUBNET`.
CI: `.github/workflows/system-tests.yml` (manual and nightly).

## Known gaps

- `/metrics` of the API is per uvicorn worker (2 workers, no Prometheus multiprocess mode): the
  API's own process metrics are sampled from one worker per scrape. Request metrics come from Caddy.
