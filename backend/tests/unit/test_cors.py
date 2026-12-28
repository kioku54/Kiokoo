"""Dev-only CORS (``cors_allow_origins``): on in dev, absent otherwise, prod ignores it."""

from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

import app.main as app_main
from app.core.config import Settings
from app.main import API_PREFIX, _install_dev_cors, create_app  # pyright: ignore[reportPrivateUsage]

ORIGIN = "http://localhost:5173"
PROD_SECRETS = {name: "x" * 40 for name in ("jwt_secret", "totp_encryption_key", "s3_secret_key")}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("ENVIRONMENT", "CORS_ALLOW_ORIGINS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # no stray .env


def _settings(**overrides: object) -> Settings:
    return Settings(**{"_env_file": None, **overrides})  # pyright: ignore[reportArgumentType]


async def _preflight(app: FastAPI, path: str = f"{API_PREFIX}/books") -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        return await c.options(
            path,
            headers={
                "Origin": ORIGIN,
                "Access-Control-Request-Method": "PUT",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )


async def _simple_get(app: FastAPI, origin: str = ORIGIN) -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        return await c.get("/healthz", headers={"Origin": origin})


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", []),
        (ORIGIN, [ORIGIN]),
        (f" {ORIGIN} , http://127.0.0.1:8080 ,", [ORIGIN, "http://127.0.0.1:8080"]),
        (f'["{ORIGIN}", "http://127.0.0.1:8080"]', [ORIGIN, "http://127.0.0.1:8080"]),
    ],
)
def test_origins_from_env(monkeypatch: pytest.MonkeyPatch, raw: str, expected: list[str]) -> None:
    monkeypatch.setenv("CORS_ALLOW_ORIGINS", raw)
    assert _settings().cors_allow_origins == expected


def test_default_is_no_origins() -> None:
    assert _settings().cors_allow_origins == []


async def test_dev_with_origins_answers_preflight_and_simple_requests() -> None:
    app = create_app(_settings(environment="dev", cors_allow_origins=[ORIGIN]))
    resp = await _preflight(app)
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == ORIGIN
    assert "PUT" in resp.headers["access-control-allow-methods"]
    allowed = resp.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed and "content-type" in allowed
    assert "access-control-allow-credentials" not in resp.headers

    resp = await _simple_get(app)
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == ORIGIN
    exposed = resp.headers["access-control-expose-headers"].lower()
    assert "retry-after" in exposed and "x-request-id" in exposed


async def test_dev_refuses_unlisted_origin() -> None:
    app = create_app(_settings(environment="dev", cors_allow_origins=[ORIGIN]))
    resp = await _simple_get(app, origin="https://evil.example")
    assert "access-control-allow-origin" not in resp.headers
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        resp = await c.options(
            f"{API_PREFIX}/books",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
        )
    assert resp.status_code == 400


async def test_dev_without_origins_has_no_cors() -> None:
    app = create_app(_settings(environment="dev"))
    resp = await _simple_get(app)
    assert "access-control-allow-origin" not in resp.headers
    assert (await _preflight(app)).status_code == 405


@pytest.mark.parametrize("environment", ["prod", "test"])
async def test_origins_are_ignored_outside_dev(environment: str) -> None:
    settings = _settings(environment=environment, cors_allow_origins=[ORIGIN], **PROD_SECRETS)
    app = create_app(settings)
    resp = await _simple_get(app)
    assert "access-control-allow-origin" not in resp.headers
    assert "access-control-allow-origin" not in (await _preflight(app)).headers


def test_ignored_origins_are_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    warnings: list[tuple[str, dict[str, object]]] = []

    class _Log:
        def warning(self, event: str, **kw: object) -> None:
            warnings.append((event, kw))

        def info(self, event: str, **kw: object) -> None:
            raise AssertionError(f"unexpected info log {event}")

    monkeypatch.setattr(app_main, "log", _Log())
    settings = _settings(environment="prod", cors_allow_origins=[ORIGIN], **PROD_SECRETS)
    app = FastAPI()
    _install_dev_cors(app, settings)
    assert warnings == [("cors_ignored_outside_dev", {"environment": "prod", "origins": [ORIGIN]})]
    assert app.user_middleware == []
