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


@lru_cache
def get_settings() -> Settings:
    return Settings()
