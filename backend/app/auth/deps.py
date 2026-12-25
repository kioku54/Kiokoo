"""FastAPI dependencies: the authenticated device and the real client IP."""

from ipaddress import IPv4Address, IPv6Address, ip_address
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import DbSession
from app.api.errors import unauthorized
from app.auth import tokens
from app.core.config import Settings, get_settings
from app.models import Device

_bearer = HTTPBearer(auto_error=False, description="Access token from /auth/login")

type IPAddress = IPv4Address | IPv6Address


def _parse_ip(value: str) -> IPAddress | None:
    try:
        return ip_address(value.strip())
    except ValueError:
        return None


def resolve_client_ip(peer: str | None, forwarded_for: str | None, settings: Settings) -> str:
    """Client IP, using ``X-Forwarded-For`` only when the direct peer is a trusted proxy.

    The header is read right to left, skipping trusted proxies: the first other address is
    the one our own proxy saw, everything left of it is client-controlled.
    """
    peer_ip = _parse_ip(peer) if peer else None
    if peer_ip is None:
        return peer or "0.0.0.0"

    def trusted(ip: IPAddress) -> bool:
        return any(ip in net for net in settings.trusted_proxies)

    if not forwarded_for or not trusted(peer_ip):
        return str(peer_ip)
    client = peer_ip
    for part in reversed(forwarded_for.split(",")):
        hop = _parse_ip(part)
        if hop is None:
            break
        client = hop
        if not trusted(hop):
            break
    return str(client)


def client_ip(request: Request, settings: Annotated[Settings, Depends(get_settings)]) -> str:
    peer = request.client.host if request.client else None
    return resolve_client_ip(peer, request.headers.get("x-forwarded-for"), settings)


async def current_device(
    session: DbSession,
    settings: Annotated[Settings, Depends(get_settings)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Device:
    """The device behind the Bearer access token; 401 when missing, invalid or revoked."""
    if credentials is None:
        raise unauthorized("not_authenticated", "authentication required")
    try:
        claims = tokens.decode_access_token(
            credentials.credentials, secret=settings.jwt_secret.get_secret_value()
        )
    except tokens.InvalidTokenError:
        raise unauthorized("invalid_token", "invalid or expired token") from None
    device = await _active_device(session, claims)
    if device is None:
        raise unauthorized("invalid_token", "invalid or expired token")
    return device


async def _active_device(session: AsyncSession, claims: tokens.AccessClaims) -> Device | None:
    device = await session.get(Device, claims.device_id)
    if device is None or device.revoked_at is not None or device.user_id != claims.user_id:
        return None
    return device


CurrentDevice = Annotated[Device, Depends(current_device)]
ClientIp = Annotated[str, Depends(client_ip)]
