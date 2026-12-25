# tts-endpoint

The TTS worker (`worker-tts`, architecture Part I §10, Part II §4): receives a batch of
segments, synthesizes them, PUTs each WAV straight to MinIO through its presigned URL and
returns `{results, chars, gpu_seconds}`. It never touches Postgres.

## Layout

| File | Role |
| --- | --- |
| `handler.py` | Process wiring: picks the engine (`TTS_ENGINE`), loads it once, exposes `handle(request, engine=None)` |
| `server_local.py` | `POST /synth` + `GET /healthz` (FastAPI) for local dev, fake engine by default |
| `runpod_entry.py` | RunPod Serverless worker (`runpod.serverless.start`) |
| `modal_entry.py` | Modal app stub serving the same ASGI app as `server_local` |
| `Dockerfile` | Local/dev image (fake engine, CPU) |

The logic itself lives in the backend package so the dispatcher, its in-process test client and
the endpoint share one copy:

- `backend/app/tts/base.py` — `TTSEngine` protocol, `Voice`, `VoiceState`
- `backend/app/tts/fake.py`, `registry.py` — engines
- `backend/app/tts/protocol.py` — wire contract (`SynthRequest` / `SynthResponse`)
- `backend/app/tts/handler.py` — `SynthHandler`: voice LRU cache, batch synthesis with
  per-item isolation, duration anomaly re-render (`seed + 1`), WAV PCM16 encoding, PUT with retry
- `backend/app/tts/server.py` — the FastAPI app

**Why a path dependency on `backend/` rather than vendoring files**: one source of truth, no
copy to keep in sync, and uv locks it like any other dependency. The cost is that the image
also installs the backend's other dependencies (SQLAlchemy, boto3, ...), a few hundred MB that
is small next to torch and the model weights. If that ever matters, split `app/tts` into its
own package. When the backend dependencies change, `uv sync` here re-locks automatically;
commit the updated `uv.lock`.

## Run locally

```sh
cd tts-endpoint
uv sync
uv run uvicorn server_local:app --port 8100
# or
docker build -f tts-endpoint/Dockerfile -t kioku-tts-endpoint:dev .   # from the repo root
docker run --rm -p 8100:8100 kioku-tts-endpoint:dev
```

Backend settings: `TTS_ENDPOINT_KIND=local`, `TTS_ENDPOINT_URL=http://localhost:8100`.
Presigned URLs must be reachable from wherever the endpoint runs (inside Docker,
`localhost:9000` is not the host's MinIO).

## Environment

| Variable | Default | Meaning |
| --- | --- | --- |
| `TTS_ENGINE` | `fake` | Registry name of the engine |
| `TTS_ENGINE_MODULES` | — | Comma-separated modules to import so they register their engine |
| `TTS_DEVICE` | `cpu` | Passed to `engine.load` |
| `TTS_MIN_MS_PER_CHAR` / `TTS_MAX_MS_PER_CHAR` | `20` / `250` | Anomaly bounds on `duration_ms / len(text)` |
| `TTS_ENDPOINT_TOKEN` | — | If set, `/synth` requires `Authorization: Bearer <token>` (always set on Modal) |

## Tests

```sh
cd tts-endpoint && uv sync && uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest -q
```

The handler, protocol and clients are tested in `backend/tests` (unit + MinIO integration).

## TODO after the Phase 0 benchmark (M0 gate)

- Engine adapter (e.g. `backend/app/tts/vieneu.py`) registering itself in the registry.
- Real anomaly bounds: p1/p99 of `duration_ms / chars` from the benchmark.
- GPU image `Dockerfile.gpu`: CUDA base, torch, the adapter, **model weights baked in** (or a
  network volume) to shorten cold starts; `CMD ["python", "runpod_entry.py"]` for RunPod
  (install `runpod`), or finish `modal_entry.build_app()` for Modal.
- Platform config: max workers 1–2, idle timeout (keep-warm window), execution timeout 600 s,
  budget alerts; build and push to the registry.
