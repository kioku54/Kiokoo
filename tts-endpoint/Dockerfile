# Local/dev TTS endpoint: server_local.py with the fake engine (CPU, no model).
# Build from the repo root, because the endpoint depends on backend/ by path:
#   docker build -f tts-endpoint/Dockerfile -t kioku-tts-endpoint:dev .
#   docker run --rm -p 8100:8100 kioku-tts-endpoint:dev
# The GPU image with the real model baked in is a TODO (see README.md).
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /bin/

# libsndfile1: runtime lib for soundfile (WAV encoding).
RUN apt-get update \
    && apt-get install -y --no-install-recommends libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    TTS_ENGINE=fake \
    TTS_DEVICE=cpu \
    LOG_JSON=1

WORKDIR /src
COPY backend/pyproject.toml backend/uv.lock backend/
COPY backend/app backend/app
COPY tts-endpoint/ tts-endpoint/

WORKDIR /src/tts-endpoint
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --no-dev --no-editable

RUN useradd --system --uid 10001 --create-home app
USER app

EXPOSE 8100
CMD ["uvicorn", "server_local:app", "--host", "0.0.0.0", "--port", "8100"]
