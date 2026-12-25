"""Login, refresh rotation, reuse detection, logout, devices and push token (diagram 08)."""

import uuid

from tests.system.harness import Api, Config, error_code, expect


def test_edge_basics(api: Api) -> None:
    """Caddy in front: health, security headers, internal endpoints hidden, auth required."""
    resp = api.http.get("https://api.localhost/healthz")
    expect(resp, 200)
    assert resp.headers["strict-transport-security"].startswith("max-age=")
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert "server" not in resp.headers
    assert api.http.get("https://api.localhost/metrics").status_code == 404
    assert api.http.get("https://api.localhost/openapi.json").status_code == 404
    resp = api.http.get("https://api.localhost/api/v1/books")
    assert resp.status_code == 401
    assert error_code(resp) is not None


def test_login_refresh_rotation_reuse_and_logout(cfg: Config) -> None:
    phone = Api(cfg, device_name="Pixel 8 (system test)")
    try:
        pair1 = phone.login()
        assert pair1["token_type"] == "bearer"
        assert pair1["expires_in"] > 0
        device_id = pair1["device_id"]

        devices = phone.ok("GET", "/devices")
        me = next(d for d in devices if d["id"] == device_id)
        assert me["is_current"] is True
        assert me["name"] == "Pixel 8 (system test)"
        assert me["has_push_token"] is False

        # Rotation: a new pair for the same device; the old refresh token stops working.
        old_refresh = pair1["refresh_token"]
        pair2 = phone.refresh()
        assert pair2["device_id"] == device_id
        assert pair2["refresh_token"] != old_refresh
        expect(phone.get("/devices"), 200)

        # Reuse of the rotated-out token: 401 and the whole device is revoked.
        reuse = phone.request(
            "POST", "/auth/refresh", json={"refresh_token": old_refresh}, auth=False
        )
        assert reuse.status_code == 401
        latest = phone.request(
            "POST", "/auth/refresh", json={"refresh_token": pair2["refresh_token"]}, auth=False
        )
        assert latest.status_code == 401, "device must be revoked after refresh-token reuse"

        # Log in again (new device), then log out: its refresh token is dead.
        pair3 = phone.login()
        assert pair3["device_id"] != device_id
        logout = phone.request("POST", "/auth/logout")
        assert logout.status_code == 204
        after = phone.request(
            "POST", "/auth/refresh", json={"refresh_token": pair3["refresh_token"]}, auth=False
        )
        assert after.status_code == 401
    finally:
        phone.close()


def test_wrong_password_is_generic_401(cfg: Config) -> None:
    client = Api(cfg)
    try:
        resp = client.request(
            "POST",
            "/auth/login",
            json={"username": cfg.username, "password": "wrong-password-123", "device_name": "x"},
            auth=False,
        )
        assert resp.status_code == 401
        assert error_code(resp) == "invalid_credentials"
    finally:
        client.close()


def test_push_token_and_device_revoke(api: Api, cfg: Config) -> None:
    token = f"fcm-{uuid.uuid4()}"
    resp = api.put(f"/devices/{api.device_id}/push-token", json={"push_token": token})
    assert resp.status_code == 204
    me = next(d for d in api.ok("GET", "/devices") if d["id"] == api.device_id)
    assert me["has_push_token"] is True

    # The same FCM token registered by another device moves there (one install, one row).
    other = Api(cfg, device_name="iPad (system test)")
    try:
        other.login()
        resp = other.put(f"/devices/{other.device_id}/push-token", json={"push_token": token})
        assert resp.status_code == 204
        me = next(d for d in api.ok("GET", "/devices") if d["id"] == api.device_id)
        assert me["has_push_token"] is False

        # Revoke the other device from this one: it can no longer refresh.
        assert api.delete(f"/devices/{other.device_id}").status_code == 204
        ids = {d["id"] for d in api.ok("GET", "/devices")}
        assert other.device_id not in ids
        resp = other.request(
            "POST", "/auth/refresh", json={"refresh_token": other.refresh_token}, auth=False
        )
        assert resp.status_code == 401
    finally:
        other.close()

    # Unknown device: 404; clearing the token with null works.
    assert (
        api.put(f"/devices/{uuid.uuid4()}/push-token", json={"push_token": "x"}).status_code == 404
    )
    resp = api.put(f"/devices/{api.device_id}/push-token", json={"push_token": None})
    assert resp.status_code == 204
