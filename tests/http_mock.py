"""Minimal HTTP mocking for httpx and httpx2.

Patches the real transports (below `Client.send`, so the proxy hook still runs),
and serves the same routes to clients of either library. Unmatched requests fail
instead of reaching the network.
"""

from __future__ import annotations

import dataclasses
import importlib
from collections.abc import Iterator
from typing import Any

import pytest


@dataclasses.dataclass(frozen=True)
class Call:
    request: Any
    response: Any


class CallList(list):
    @property
    def last(self) -> Call:
        return self[-1]


class Route:
    def __init__(self, method: str, url: str) -> None:
        self.method = method.upper()
        self.url = url
        self.calls = CallList()
        self._return_value: Any = None
        self._side_effect: Iterator[Any] | None = None

    def mock(self, return_value: Any = None, side_effect: Any = None) -> Route:
        self._return_value = return_value
        self._side_effect = iter(side_effect) if side_effect is not None else None
        return self

    @property
    def called(self) -> bool:
        return bool(self.calls)

    @property
    def call_count(self) -> int:
        return len(self.calls)

    def matches(self, request: Any) -> bool:
        return request.method == self.method and str(request.url.copy_with(query=None)) == self.url

    def respond(self, module: Any, request: Any) -> Any:
        result = next(self._side_effect) if self._side_effect is not None else self._return_value
        if isinstance(result, BaseException):
            self.calls.append(Call(request, None))
            raise result
        if result is None:
            result = module.Response(200)
        # Build a fresh response in the transport's own library, so a route mocked with
        # `httpx.Response` also serves httpx2 clients (and can be served more than once).
        response = module.Response(
            status_code=result.status_code,
            headers=list(result.headers.multi_items()),
            content=result.content,
            request=request,
        )
        self.calls.append(Call(request, response))
        return response


class HTTPMock:
    def __init__(self) -> None:
        self.routes: list[Route] = []

    def route(self, method: str, url: str) -> Route:
        route = Route(method, url)
        self.routes.append(route)
        return route

    def get(self, url: str) -> Route:
        return self.route("GET", url)

    def post(self, url: str) -> Route:
        return self.route("POST", url)

    def handle(self, module: Any, request: Any) -> Any:
        # Last matching route wins, so a test can override a fixture's route.
        for route in reversed(self.routes):
            if route.matches(request):
                return route.respond(module, request)
        raise AssertionError(f"Unmocked request: {request.method} {request.url}")


HTTP_MODULES = ("httpx", "httpx2")


@pytest.fixture(name="http_mock")
def http_mock_fixture(monkeypatch) -> HTTPMock:
    mock = HTTPMock()
    for name in HTTP_MODULES:
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue

        def handle_request(self: Any, request: Any, _module: Any = module) -> Any:
            request.read()
            return mock.handle(_module, request)

        async def handle_async_request(self: Any, request: Any, _module: Any = module) -> Any:
            await request.aread()
            return mock.handle(_module, request)

        monkeypatch.setattr(module.HTTPTransport, "handle_request", handle_request)
        monkeypatch.setattr(module.AsyncHTTPTransport, "handle_async_request", handle_async_request)
    return mock
