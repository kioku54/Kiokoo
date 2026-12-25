"""Contract checks over *every* mounted route (not a hand-maintained list).

* every route has an explicit, unique ``operation_id`` and lives under ``/api/v1``;
* every route except login/refresh requires a Bearer token (checked by calling it);
* every route documents its error responses with the ``ErrorBody`` model, and every error
  status the route can raise (found by walking the route's call graph for ``raise`` of a
  ``DomainError`` subclass or an ``ApiError`` helper) is documented.
"""

import ast
import importlib
import inspect
import pkgutil
import textwrap
import types
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute

import app as app_pkg
from app.api import errors as api_errors
from app.api import routers as routers_pkg
from app.core import errors as domain_errors
from app.main import API_PREFIX

pytestmark = pytest.mark.integration

PUBLIC_OPERATIONS = {"auth_login", "auth_refresh"}
HTTP_METHODS = {"get", "post", "put", "patch", "delete"}
ERROR_BODY_REF = "#/components/schemas/ErrorBody"


def _router_routes() -> list[APIRoute]:
    """Every ``APIRoute`` declared by a module in ``app.api.routers`` (as declared, so the
    path lacks ``API_PREFIX``)."""
    routes: list[APIRoute] = []
    for info in pkgutil.iter_modules(routers_pkg.__path__):
        module = importlib.import_module(f"{routers_pkg.__name__}.{info.name}")
        router = getattr(module, "router", None)
        if router is not None:
            routes.extend(r for r in router.routes if isinstance(r, APIRoute))
    return routes


def api_routes(app: FastAPI) -> list[APIRoute]:
    """Declared routes that are actually mounted in ``app`` (matched via the OpenAPI spec)."""
    mounted = {
        op["operationId"]
        for item in app.openapi()["paths"].values()
        for method, op in item.items()
        if method in HTTP_METHODS
    }
    return [r for r in _router_routes() if r.operation_id in mounted]


def test_every_route_has_explicit_unique_operation_id(app: FastAPI) -> None:
    declared = _router_routes()
    missing = [f"{sorted(r.methods or ())} {r.path}" for r in declared if not r.operation_id]
    assert not missing, f"routes without an explicit operation_id: {missing}"
    ids = [r.operation_id or "" for r in declared]
    assert len(ids) == len(set(ids)), sorted({i for i in ids if ids.count(i) > 1})

    spec = app.openapi()
    spec_ids = [
        op["operationId"]
        for item in spec["paths"].values()
        for method, op in item.items()
        if method in HTTP_METHODS
    ]
    # Every declared router is mounted, nothing else is, and only under the API prefix.
    assert sorted(spec_ids) == sorted(ids)
    assert all(p.startswith(API_PREFIX) for p in spec["paths"])


def _fill_path(path: str) -> str:
    out = path
    while "{" in out:
        start = out.index("{")
        end = out.index("}", start)
        out = out[:start] + str(uuid.uuid4()) + out[end + 1 :]
    return out.removeprefix(API_PREFIX)


def _protected_requests(app: FastAPI) -> Iterator[tuple[str, str, str]]:
    for path, item in app.openapi()["paths"].items():
        for method, op in item.items():
            if method in HTTP_METHODS and op["operationId"] not in PUBLIC_OPERATIONS:
                yield op["operationId"], method.upper(), _fill_path(path)


async def test_every_non_public_route_requires_a_token(
    app: FastAPI, anon: httpx.AsyncClient
) -> None:
    checked = 0
    for op, method, path in _protected_requests(app):
        # Bodies are irrelevant: authentication runs before body validation would matter, and
        # a 422 here would mean the body is validated before the caller is authenticated.
        resp = await anon.request(method, path, json={}, params={"book_id": str(uuid.uuid4())})
        assert resp.status_code == 401, f"{op}: {resp.status_code} {resp.text}"
        assert resp.json()["error"]["code"] == "not_authenticated", op
        assert resp.headers.get("www-authenticate") == "Bearer", op
        checked += 1
    assert checked >= 30  # sanity: the walk actually found the feature routes


async def test_garbage_token_is_rejected_everywhere(app: FastAPI, anon: httpx.AsyncClient) -> None:
    headers = {"Authorization": "Bearer not-a-jwt"}
    for op, method, path in _protected_requests(app):
        resp = await anon.request(
            method, path, json={}, params={"book_id": str(uuid.uuid4())}, headers=headers
        )
        assert resp.status_code == 401, f"{op}: {resp.status_code} {resp.text}"
        assert resp.json()["error"]["code"] == "invalid_token", op


def test_public_routes_are_exactly_login_and_refresh(app: FastAPI) -> None:
    from app.auth.deps import current_device

    def depends_on_auth(route: APIRoute) -> bool:
        stack = list(route.dependant.dependencies)
        while stack:
            dep = stack.pop()
            if dep.call is current_device or getattr(dep.call, "__name__", "") == "sse_device":
                return True
            stack.extend(dep.dependencies)
        return False

    public = {r.operation_id for r in api_routes(app) if not depends_on_auth(r)}
    assert public == PUBLIC_OPERATIONS


def test_error_responses_use_the_error_body_model(app: FastAPI) -> None:
    spec = app.openapi()
    for path, item in spec["paths"].items():
        for method, op in item.items():
            for status, resp in op.get("responses", {}).items():
                if int(status) < 400:
                    continue
                schema = resp["content"]["application/json"]["schema"]
                assert schema == {"$ref": ERROR_BODY_REF}, (method, path, status)
            if op["operationId"] not in PUBLIC_OPERATIONS:
                assert "401" in op["responses"], (method, path)


# ---- Raised-vs-documented statuses ----------------------------------------------------------

_HELPER_STATUS: dict[str, int] = {
    "unauthorized": 401,
    "not_found": 404,
    "too_many_requests": 429,
}


def _domain_status(obj: Any) -> int | None:
    if isinstance(obj, type) and issubclass(obj, domain_errors.DomainError):
        return obj.status_code
    return None


def _resolve(expr: ast.expr, scope: dict[str, Any]) -> Any:
    if isinstance(expr, ast.Name):
        return scope.get(expr.id)
    if isinstance(expr, ast.Attribute):
        base = _resolve(expr.value, scope)
        if base is None:
            return None
        return getattr(base, expr.attr, None)
    return None


def _is_app_function(obj: Any) -> bool:
    module = getattr(obj, "__module__", "") or ""
    return (
        isinstance(obj, types.FunctionType)
        and module.startswith(app_pkg.__name__ + ".")
        and not module.startswith("app.api.errors")
    )


def _raised_statuses(fn: Callable[..., Any], seen: set[Callable[..., Any]], depth: int) -> set[int]:
    """Statuses of errors ``fn`` (or an app function it calls, transitively) can raise.

    Errors caught by a ``try`` in the same function are not subtracted: the walk is
    conservative, so a route that converts an error must still document what it re-raises.
    """
    if fn in seen or depth > 6:
        return set()
    seen.add(fn)
    try:
        source = textwrap.dedent(inspect.getsource(fn))
    except (OSError, TypeError):
        return set()
    scope = dict(fn.__globals__)
    statuses: set[int] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
            call = node.exc
            target = _resolve(call.func, scope)
            status = _domain_status(target)
            if status is not None:
                statuses.add(status)
            elif target is api_errors.ApiError and call.args:
                first = call.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, int):
                    statuses.add(first.value)
            elif isinstance(call.func, ast.Name) and call.func.id in _HELPER_STATUS:
                statuses.add(_HELPER_STATUS[call.func.id])
        elif isinstance(node, ast.Call):
            target = _resolve(node.func, scope)
            if _is_app_function(target):
                statuses |= _raised_statuses(target, seen, depth + 1)
    return statuses


async def test_validation_error_matches_the_documented_schema(anon: httpx.AsyncClient) -> None:
    resp = await anon.post("/auth/login", json={"username": 1})
    assert resp.status_code == 422
    body = api_errors.ErrorBody.model_validate(resp.json())
    assert body.error.code == "validation_error"
    assert body.error.details


def _documented_statuses(app: FastAPI) -> dict[str, set[int]]:
    return {
        op["operationId"]: {int(s) for s in op["responses"]}
        for item in app.openapi()["paths"].values()
        for method, op in item.items()
        if method in HTTP_METHODS
    }


def test_every_raised_error_status_is_documented(app: FastAPI) -> None:
    problems: list[str] = []
    spec_statuses = _documented_statuses(app)
    for route in api_routes(app):
        documented = spec_statuses[route.operation_id or ""]
        raised = _raised_statuses(route.endpoint, set(), 0)
        # Dependencies (e.g. current_device → 401) are documented by the 401 check above.
        undocumented = raised - documented
        if undocumented:
            problems.append(f"{route.operation_id}: raises {sorted(undocumented)} undocumented")
    assert not problems, "\n".join(problems)


def test_raised_status_walk_finds_known_errors(app: FastAPI) -> None:
    """Guard against the walk silently finding nothing (which would make the test vacuous)."""
    by_op = {r.operation_id: r for r in api_routes(app)}
    assert 404 in _raised_statuses(by_op["books_get"].endpoint, set(), 0)
    assert 409 in _raised_statuses(by_op["books_confirm"].endpoint, set(), 0)
    assert {401, 429} <= _raised_statuses(by_op["auth_login"].endpoint, set(), 0)
    assert 501 in _raised_statuses(by_op["voices_create"].endpoint, set(), 0)
