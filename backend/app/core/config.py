"""Application settings loaded from environment variables and Docker secrets.

Precedence (highest first): init kwargs, environment variables, `.env` file,
files in the secrets directory (`/run/secrets/<field_name>`), field defaults.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

SECRETS_DIR = "/run/secrets"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Missing directory is fine (local dev); pydantic-settings only warns.
        secrets_dir=SECRETS_DIR if Path(SECRETS_DIR).is_dir() else None,
    )

    environment: Literal["dev", "test", "prod"] = "dev"

    database_url: str = "postgresql+psycopg://audiobook:audiobook@localhost:5432/audiobook"

    # Internal endpoint is used for all object I/O from inside the Docker network.
    s3_internal_endpoint: str = "http://localhost:9000"
    # Public endpoint is used only to sign presigned URLs: the signature covers the host.
    s3_public_endpoint: str = "http://localhost:9000"
    s3_access_key: str = "minioadmin"
    s3_secret_key: SecretStr = SecretStr("minioadmin")
    s3_bucket: str = "audiobook"
    s3_region: str = "us-east-1"

    jwt_secret: SecretStr = SecretStr("dev-insecure-change-me")

    # Explicit ffmpeg binary; unset means PATH, then the imageio-ffmpeg wheel (dev/tests).
    ffmpeg_path: str | None = None

    # TTS endpoint (worker-tts). See app.dispatch.client.make_endpoint_client:
    #   local:     tts-endpoint/server_local.py, url like http://localhost:8100
    #   runpod:    url https://api.runpod.ai/v2/<endpoint_id>, api key = RunPod API key
    #   modal:     url of the Modal web endpoint, api key = bearer token checked by the app
    #   inprocess: run the handler inside this process with the fake engine (tests, dev)
    tts_endpoint_kind: Literal["local", "runpod", "modal", "inprocess"] = "local"
    tts_endpoint_url: str = "http://localhost:8100"
    tts_endpoint_api_key: SecretStr | None = None
    tts_request_timeout_s: float = 600.0

    # --- Job queue and worker runtime (architecture §7, M1.3) ---------------------------
    job_max_attempts: int = 3
    job_backoff_base_s: float = 30.0  # retry n waits base * 2**(n-1)
    job_heartbeat_interval_s: float = 30.0
    job_stale_after_s: float = 120.0  # reaper requeues running jobs without a heartbeat
    worker_idle_poll_min_s: float = 0.5
    worker_idle_poll_max_s: float = 5.0
    worker_shutdown_grace_s: float = 30.0  # then in-flight handlers are cancelled
    worker_metrics_port: int = 9100  # 0 disables the /metrics endpoint
    # Periodic tasks (G12), run by the `worker` role under advisory locks.
    reaper_interval_s: float = 30.0
    upload_cleanup_interval_s: float = 3600.0
    upload_abandon_after_s: float = 24 * 3600.0
    orphan_sweep_interval_s: float = 7 * 24 * 3600.0
    orphan_sweep_min_age_s: float = 24 * 3600.0  # never touch objects younger than this
    orphan_sweep_dry_run: bool = True  # log only, until the sweep is trusted
    queue_metrics_interval_s: float = 15.0

    # --- Dispatcher (M1.7) ----------------------------------------------------------------
    tts_batch_size: int = 32  # segments per endpoint request
    tts_max_inflight: int = 1  # concurrent requests per job (match the endpoint's max workers)
    tts_head_concurrency: int = 16  # parallel HEADs when looking for cached segments
    tts_segment_max_attempts: int = 3  # then the segment becomes silence (G7)
    tts_progress_min_interval_s: float = 2.0  # progress events per book, at most one per this
    # Endpoint unavailable or timing out: retry inside the job with backoff, then fail it.
    tts_backoff_min_s: float = 5.0
    tts_backoff_max_s: float = 60.0
    tts_unavailable_max_wait_s: float = 600.0
    # Engine version pinned for new renders and voice previews (the VM never loads engines).
    tts_engine_versions: dict[str, str] = {"fake": "1"}
    voice_preview_text: str = (
        "Xin chào, đây là giọng đọc mẫu. Chúc bạn có những giờ phút nghe sách thật thú vị."
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
