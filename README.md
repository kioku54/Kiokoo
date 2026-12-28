# Kiokoo

Personal audiobook app: EPUB → Vietnamese TTS → chaptered audio, streamed to a Flutter client.
Design docs live in `docs/` (`architecture.md`, `implementation-plan.md`).

## Repo layout

```text
backend/   FastAPI API + workers (Python 3.12, uv)
deploy/    Docker Compose files
app/       Flutter client
docs/      architecture, plan, diagrams
```

## Dev quickstart

Prerequisites: Docker (with Compose v2), [uv](https://docs.astral.sh/uv/), make.

```bash
# Full stack: postgres 17, minio (+ bucket and lifecycle rule), api with auto-reload
make dev
curl localhost:8000/healthz          # {"status":"ok"}
# MinIO console: http://localhost:9001 (minioadmin / minioadmin)

# Backend only, on the host
cd backend && uv sync
make test        # all tests; integration tests start containers via testcontainers
make test-unit   # tests that don't need Docker
make lint        # ruff + pyright
make fmt
```

Configuration comes from environment variables (see `deploy/.env.example` and
`backend/app/core/config.py`); any setting can also be supplied as a Docker secret file
`/run/secrets/<setting_name>`, e.g. `/run/secrets/jwt_secret`.

**CORS (dev only)**: the API sends CORS headers only when `ENVIRONMENT=dev` and
`CORS_ALLOW_ORIGINS` lists origins (comma-separated or a JSON list). `make dev` sets it to
`http://localhost:5173,http://127.0.0.1:5173`, the origin of `make app-run-web` (Flutter web in
Chrome). Tokens go in the `Authorization` header, so credentials (cookies) are not allowed. In
`test` and `prod` the setting is ignored with a `cors_ignored_outside_dev` warning: the
production clients are native apps and need no CORS.
