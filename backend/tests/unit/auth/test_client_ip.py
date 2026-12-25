import pytest

from app.auth.deps import resolve_client_ip
from app.core.config import Settings

SETTINGS = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


@pytest.mark.parametrize(
    ("peer", "xff", "expected"),
    [
        # No header: the peer.
        ("203.0.113.9", None, "203.0.113.9"),
        # Untrusted peer: header ignored (spoofing attempt).
        ("203.0.113.9", "198.51.100.1", "203.0.113.9"),
        # Trusted proxy (Caddy on the Docker network): the client it saw.
        ("172.18.0.5", "198.51.100.1", "198.51.100.1"),
        # Client-supplied entries left of what Caddy appended are ignored.
        ("172.18.0.5", "1.2.3.4, 198.51.100.1", "198.51.100.1"),
        # Trusted hops are skipped from the right.
        ("127.0.0.1", "198.51.100.1, 10.0.0.2", "198.51.100.1"),
        # Garbage in the header: stop at the last valid hop.
        ("172.18.0.5", "evil, 198.51.100.1", "198.51.100.1"),
        ("172.18.0.5", "not-an-ip", "172.18.0.5"),
        # IPv6.
        ("::1", "2001:db8::1", "2001:db8::1"),
        ("2001:db8::2", "198.51.100.1", "2001:db8::2"),
        # 192.168/16 is trusted by default (Docker may allocate compose networks there).
        ("192.168.1.10", "198.51.100.1", "198.51.100.1"),
        # A peer that is not an IP (unix socket, test client): never trust the header.
        ("testclient", "198.51.100.1", "testclient"),
        (None, "198.51.100.1", "0.0.0.0"),
    ],
)
def test_resolve_client_ip(peer: str | None, xff: str | None, expected: str) -> None:
    assert resolve_client_ip(peer, xff, SETTINGS) == expected
