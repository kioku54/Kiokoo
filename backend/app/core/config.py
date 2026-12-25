"""Application settings loaded from environment variables and Docker secrets.

Precedence (highest first): init kwargs, environment variables, `.env` file,
files in the secrets directory (`/run/secrets/<field_name>`), field defaults.
"""

from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network, ip_network
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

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
    #   inprocess: run the handler inside this process with the fake engine (tests, dev)
    tts_endpoint_kind: Literal["local", "runpod", "modal", "inprocess"] = "local"
    tts_endpoint_url: str = "http://localhost:8100"
    tts_endpoint_api_key: SecretStr | None = None
    tts_request_timeout_s: float = 600.0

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
