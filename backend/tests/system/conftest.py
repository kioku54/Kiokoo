"""Black-box system tests against a running Docker Compose stack (marker ``system``).

Not collected by a plain ``pytest`` run: they need the stack started by
``deploy/scripts/system-test.sh`` (``make test-system``), which sets ``KIOKU_SYSTEM_TESTS=1``
and the ``SYSTEST_*`` variables read by :class:`tests.system.harness.Config`.
"""

import os
from collections.abc import Iterator

import pytest

from tests.system.harness import Api, Config, SseStream, Stack, default_voice_id

if os.environ.get("KIOKU_SYSTEM_TESTS") != "1":
    collect_ignore_glob = ["test_*.py"]


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    here = os.path.dirname(__file__)
    for item in items:
        if str(item.fspath).startswith(here):
            item.add_marker(pytest.mark.system)


@pytest.fixture(scope="session")
def cfg() -> Config:
    return Config.from_env()


@pytest.fixture(scope="session")
def stack(cfg: Config) -> Stack:
    return Stack(cfg)


@pytest.fixture(scope="session")
def api(cfg: Config) -> Iterator[Api]:
    client = Api(cfg, device_name="system-test main")
    client.login()
    yield client
    client.close()


@pytest.fixture(scope="session")
def voice_id(api: Api) -> str:
    return default_voice_id(api)


@pytest.fixture
def sse(api: Api) -> Iterator[SseStream]:
    with SseStream(api) as stream:
        yield stream
