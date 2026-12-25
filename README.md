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
