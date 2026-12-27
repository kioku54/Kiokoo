from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.storage import Storage


def make_settings(secrets_dir: Path | None = None, **overrides: object) -> Settings:
    # `_secrets_dir` is a pydantic-settings init kwarg that type checkers don't see.
    return Settings(**{"_secrets_dir": secrets_dir, **overrides})


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Don't let the developer's shell or a local .env leak into these tests.
    for name in ("DATABASE_URL", "S3_PUBLIC_ENDPOINT", "JWT_SECRET", "ENVIRONMENT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


def test_defaults() -> None:
    s = make_settings()
    assert s.s3_bucket == "audiobook"
    assert s.s3_region == "us-east-1"
    assert s.environment == "dev"
    assert s.database_url.startswith("postgresql+psycopg://")


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("S3_PUBLIC_ENDPOINT", "https://media.example.com")
    monkeypatch.setenv("ENVIRONMENT", "prod")
    for name in ("JWT_SECRET", "TOTP_ENCRYPTION_KEY", "S3_SECRET_KEY"):
        monkeypatch.setenv(name, "x" * 40)
    s = make_settings()
    assert s.s3_public_endpoint == "https://media.example.com"
    assert s.environment == "prod"


def test_reads_docker_secrets(tmp_path: Path) -> None:
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "jwt_secret").write_text("from-secret-file\n")
    (secrets / "database_url").write_text("postgresql+psycopg://u:p@db/audiobook")

    s = make_settings(secrets)

    assert s.jwt_secret.get_secret_value() == "from-secret-file"
    assert s.database_url == "postgresql+psycopg://u:p@db/audiobook"


def test_env_takes_precedence_over_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "jwt_secret").write_text("from-secret-file")
    monkeypatch.setenv("JWT_SECRET", "from-env")

    assert make_settings(secrets).jwt_secret.get_secret_value() == "from-env"


def test_presign_uses_public_endpoint() -> None:
    storage = Storage.from_settings(
        make_settings(
            s3_internal_endpoint="http://minio:9000",
            s3_public_endpoint="https://media.example.com",
        )
    )

    get_url = storage.presign_get("books/b/audio.m4a")
    put_url = storage.presign_put("books/b/source.epub", checksum_sha256_b64="AAAA")

    assert get_url.startswith("https://media.example.com/audiobook/books/b/audio.m4a?")
    assert put_url.startswith("https://media.example.com/audiobook/books/b/source.epub?")
    assert "x-amz-checksum-sha256" in put_url  # listed in X-Amz-SignedHeaders
    assert storage.internal.meta.endpoint_url == "http://minio:9000"


def test_prod_refuses_dev_and_short_secrets():
    import pytest
    from pydantic import ValidationError

    from app.core.config import Settings

    strong = "x" * 40
    ok = {"jwt_secret": strong, "totp_encryption_key": strong, "s3_secret_key": strong}
    Settings(environment="prod", **ok)  # pyright: ignore[reportArgumentType]
    for name in ok:
        weak = {**ok, name: "dev-insecure-change-me"}
        with pytest.raises(ValidationError, match=name):
            Settings(environment="prod", **weak)  # pyright: ignore[reportArgumentType]
        short = {**ok, name: "short"}
        with pytest.raises(ValidationError, match=name):
            Settings(environment="prod", **short)  # pyright: ignore[reportArgumentType]
    Settings(environment="dev")  # defaults are fine outside prod


def test_empty_optional_secret_is_none() -> None:
    from app.core.config import Settings

    assert Settings(tts_endpoint_api_key="").tts_endpoint_api_key is None  # pyright: ignore[reportArgumentType]
    assert Settings(tts_endpoint_api_key="  \n").tts_endpoint_api_key is None  # pyright: ignore[reportArgumentType]
    key = Settings(tts_endpoint_api_key="k").tts_endpoint_api_key  # pyright: ignore[reportArgumentType]
    assert key is not None and key.get_secret_value() == "k"


def test_docs_disabled_in_prod(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic import SecretStr

    from app.core import config
    from app.main import create_app

    strong = "x" * 40
    strong_secret = SecretStr(strong)
    prod = config.Settings(
        environment="prod",
        jwt_secret=strong_secret,
        totp_encryption_key=strong_secret,
        s3_secret_key=strong_secret,
    )
    monkeypatch.setattr("app.main.get_settings", lambda: prod)
    app = create_app()
    assert app.openapi_url is None and app.docs_url is None


# --- ElevenLabs -------------------------------------------------------------------------------


def test_elevenlabs_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    s = make_settings()
    assert s.elevenlabs_api_key is None
    assert s.elevenlabs_base_url == "https://api.elevenlabs.io"
    assert (s.elevenlabs_max_concurrency, s.elevenlabs_timeout_s) == (3, 120.0)
    assert s.tts_engine_versions == {"fake": "1", "elevenlabs": "1"}
    assert s.tts_inprocess_engines == ["elevenlabs"]
    assert s.tts_credits_per_char == {"elevenlabs": 0.4}


def test_elevenlabs_key_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_from_env")
    key = make_settings().elevenlabs_api_key
    assert key is not None and key.get_secret_value() == "sk_from_env"
    assert "sk_from_env" not in repr(make_settings())


def test_elevenlabs_key_from_dotenv_with_spaces_around_equals(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The developer's backend/.env writes `ELEVENLABS_API_KEY = <value>`.
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    (tmp_path / ".env").write_text("FOO=1\nELEVENLABS_API_KEY = sk_dotenv_value\n")
    key = make_settings().elevenlabs_api_key  # cwd is tmp_path (autouse fixture)
    assert key is not None and key.get_secret_value() == "sk_dotenv_value"


def test_elevenlabs_key_from_secret_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "elevenlabs_api_key").write_text("sk_from_file\n")
    key = make_settings(secrets).elevenlabs_api_key
    assert key is not None and key.get_secret_value() == "sk_from_file"

    (secrets / "elevenlabs_api_key").write_text("")  # gen-secrets.sh --placeholders
    assert make_settings(secrets).elevenlabs_api_key is None
