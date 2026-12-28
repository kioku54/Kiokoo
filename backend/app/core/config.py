"""Application settings loaded from environment variables and Docker secrets.

Precedence (highest first): init kwargs, environment variables, `.env` file,
files in the secrets directory (`/run/secrets/<field_name>`), field defaults.
"""

import json
from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network, ip_network
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

SECRETS_DIR = "/run/secrets"


DEV_INSECURE_SECRET = "dev-insecure-change-me"
MIN_PROD_SECRET_LEN = 32


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Missing directory is fine (local dev); pydantic-settings only warns.
        secrets_dir=SECRETS_DIR if Path(SECRETS_DIR).is_dir() else None,
    )

    environment: Literal["dev", "test", "prod"] = "dev"

    # Dev only: browser origins allowed to call the API cross-origin (the Flutter web/desktop
    # app on `flutter run -d chrome`, e.g. http://localhost:5173). CORS_ALLOW_ORIGINS takes a
    # comma-separated list or a JSON list. Ignored (with a warning) unless environment=dev:
    # in production the app is native and the API needs no CORS.
    cors_allow_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)

    database_url: str = "postgresql+psycopg://audiobook:audiobook@localhost:5432/audiobook"

    # Internal endpoint is used for all object I/O from inside the Docker network.
    s3_internal_endpoint: str = "http://localhost:9000"
    # Public endpoint is used only to sign presigned URLs: the signature covers the host.
    s3_public_endpoint: str = "http://localhost:9000"
    s3_access_key: str = "minioadmin"
    s3_secret_key: SecretStr = SecretStr("minioadmin")
    s3_bucket: str = "audiobook"
    s3_region: str = "us-east-1"

    jwt_secret: SecretStr = SecretStr(DEV_INSECURE_SECRET)
    # Encrypts TOTP secrets at rest (Fernet key derived from it); any high-entropy string,
    # e.g. `openssl rand -base64 32`. Changing it makes stored TOTP secrets unreadable.
    totp_encryption_key: SecretStr = SecretStr(DEV_INSECURE_SECRET)
    access_token_ttl_s: int = 15 * 60
    refresh_token_ttl_days: int = 30
    # G4: once an IP has `login_max_failures` failed logins within the window, further
    # attempts get 429 until the oldest of them leaves the window.
    login_max_failures: int = 5
    login_window_s: int = 15 * 60
    # Peers whose X-Forwarded-For is honoured (Caddy on the Docker network).
    trusted_proxies: list[IPv4Network | IPv6Network] = Field(
        default_factory=lambda: [
            ip_network(n)
            for n in (
                "172.16.0.0/12",
                "10.0.0.0/8",
                "192.168.0.0/16",
                "127.0.0.1/32",
                "::1/128",
            )
        ]
    )

    # Explicit ffmpeg binary; unset means PATH, then the imageio-ffmpeg wheel (dev/tests).
    ffmpeg_path: str | None = None

    # TTS endpoint (worker-tts). See app.dispatch.client.make_endpoint_client:
    #   local:     tts-endpoint/server_local.py, url like http://localhost:8100
    #   runpod:    url https://api.runpod.ai/v2/<endpoint_id>, api key = RunPod API key
    #   modal:     url of the Modal web endpoint, api key = bearer token checked by the app
    #   inprocess: run the handler inside this process (fake engine in tests/dev; every engine)
    tts_endpoint_kind: Literal["local", "runpod", "modal", "inprocess"] = "local"
    tts_endpoint_url: str = "http://localhost:8100"
    tts_endpoint_api_key: SecretStr | None = None
    tts_request_timeout_s: float = 600.0
    # Engines that always run inside the dispatcher process, whatever tts_endpoint_kind says:
    # hosted APIs need no GPU endpoint (see app.dispatch.client.RoutingClient).
    tts_inprocess_engines: list[str] = Field(default_factory=lambda: ["elevenlabs"])
    # Provider credits billed per character of text_tts, for the estimate shown before a book
    # is confirmed. Engines not listed cost nothing (self-hosted).
    tts_credits_per_char: dict[str, float] = Field(default_factory=lambda: {"elevenlabs": 0.4})

    # --- ElevenLabs (app.tts.elevenlabs) -----------------------------------------------------
    # API key from ELEVENLABS_API_KEY or the secret file /run/secrets/elevenlabs_api_key;
    # unset or empty = not configured (renders with an ElevenLabs voice fail with auth_failed).
    elevenlabs_api_key: SecretStr | None = None
    elevenlabs_base_url: str = "https://api.elevenlabs.io"
    # Parallel requests per dispatcher process; the Starter plan allows 3 at a time.
    elevenlabs_max_concurrency: int = Field(default=3, ge=1)
    elevenlabs_timeout_s: float = 120.0  # one request (~12 s for 576 chars on eleven_v4)
    # Attempts per text on 429/5xx/network errors (Retry-After honoured, capped below).
    elevenlabs_max_attempts: int = Field(default=5, ge=1)
    elevenlabs_max_retry_wait_s: float = 30.0
    # Recently rendered audio kept in memory so a retried batch never pays twice for a text.
    elevenlabs_cache_mb: int = Field(default=64, ge=0)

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

    # --- Assembly and push (M1.8b) ---------------------------------------------------------
    audio_sample_rate: int = 24_000  # assembly / encode rate of chapter audio
    assemble_download_concurrency: int = 16  # parallel segment WAV downloads per chapter
    assemble_speed_ewma_alpha: float = 0.2  # settings["assemble.speed"], used for ETA

    # --- Parsing and resegmenting (M1.5b) ------------------------------------------------
    segment_max_chars: int = 200  # engine limit on text_tts per segment (from M0)
    # Silences after a segment, by kind (defaults = textnorm PauseConfig defaults).
    pause_heading_ms: int = 800
    pause_paragraph_end_ms: int = 600
    pause_sentence_ms: int = 250
    pause_intro_ms: int = 1000
    pause_scene_break_ms: int = 1200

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
    tts_engine_versions: dict[str, str] = Field(
        default_factory=lambda: {"fake": "1", "elevenlabs": "1"}
    )
    voice_preview_text: str = (
        "Xin chào, đây là giọng đọc mẫu. Chúc bạn có những giờ phút nghe sách thật thú vị."
    )

    # --- Push notifications (M1.11) ------------------------------------------------------
    # Firebase service-account JSON. Unset: the Docker secret file FCM_SECRET_FILE is used if
    # present, otherwise pushes are only logged (NoopSender).
    fcm_credentials_path: Path | None = None
    # G4 housekeeping: delete login_attempts older than a day, once per interval.
    login_attempts_prune_interval_s: float = 24 * 3600.0

    # --- Books API (M1.9b) ---
    max_upload_bytes: int = 200 * 1024 * 1024  # same limit as Caddy on media.<domain>
    max_cover_bytes: int = 10 * 1024 * 1024
    presign_ttl_s: int = 3600  # presigned PUT (upload) and GET (audio, covers) URLs

    # --- ISBN lookup (M3.6): suggest-only metadata from Open Library -------------------------
    # Empty base URL = lookups disabled (the endpoint answers 503 isbn_lookup_disabled).
    isbn_lookup_base_url: str = "https://openlibrary.org"
    isbn_lookup_covers_url: str = "https://covers.openlibrary.org"
    isbn_lookup_timeout_s: float = Field(default=5.0, gt=0)
    isbn_lookup_cache_ttl_s: float = 24 * 3600.0  # found and not-found answers; errors: never
    isbn_lookup_cache_size: int = Field(default=1024, ge=0)

    # --- SSE and ETA (M1.10) ---------------------------------------------------------------
    # Synthesis speed used when neither the (engine, voice_key) nor the engine has stats yet.
    eta_default_chars_per_sec: float = 60.0
    # Speech rate used to turn characters into expected audio seconds (assembly time).
    eta_speech_chars_per_sec: float = 14.0
    # The endpoint counts as scaled to zero after this long without a request: add cold start.
    eta_endpoint_idle_after_s: float = 300.0
    # Cold start added then; the measured request overhead is used when it is larger.
    eta_cold_start_s: float = 60.0
    sse_heartbeat_s: float = 15.0  # `: ping` comment on idle SSE connections
    sse_client_queue_size: int = 256  # per client; oldest `progress` dropped when full
    eta_event_min_interval_s: float = 5.0  # server-side `eta` recompute, at most this often
    # Also recompute on a timer while clients are connected: catches queue changes that send
    # no event (prioritize, pause/resume, cancel from the Processing actions).
    eta_poll_interval_s: float = 15.0

    @field_validator("cors_allow_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        """Accept ``a,b`` as well as ``["a", "b"]`` (env vars are not JSON-decoded here)."""
        if isinstance(value, str):
            raw = value.strip()
            if raw.startswith("["):
                return json.loads(raw)
            return [o.strip() for o in raw.split(",") if o.strip()]
        return value

    @field_validator("tts_endpoint_api_key", "elevenlabs_api_key", mode="before")
    @classmethod
    def _empty_optional_secret_is_none(cls, value: object) -> object:
        """An empty placeholder secret file means "not configured", not an empty key."""
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        if isinstance(raw, str) and not raw.strip():
            return None
        return value

    @model_validator(mode="after")
    def _refuse_weak_secrets_in_prod(self) -> "Settings":
        """The server is exposed to the Internet: never run prod with dev or short secrets."""
        if self.environment != "prod":
            return self
        for name in ("jwt_secret", "totp_encryption_key", "s3_secret_key"):
            value = getattr(self, name).get_secret_value()
            if value in (DEV_INSECURE_SECRET, "minioadmin") or len(value) < MIN_PROD_SECRET_LEN:
                raise ValueError(
                    f"{name} must be set to a random value of at least "
                    f"{MIN_PROD_SECRET_LEN} characters when environment=prod"
                )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
