from __future__ import annotations

import asyncio
from typing import Any, Protocol

from blocklog.exceptions import TransportError, map_http_error

from .auth import build_headers


class _AsyncClientProtocol(Protocol):
    async def request(
        self,
        method: str,
        url: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any: ...

    async def aclose(self) -> None: ...


class _RequestsSessionProtocol(Protocol):
    def request(
        self,
        method: str,
        url: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> Any: ...

    def close(self) -> None: ...


class _HttpxAsyncModuleProtocol(Protocol):
    def AsyncClient(self, *, timeout: float) -> _AsyncClientProtocol: ...


class _RequestsModuleProtocol(Protocol):
    def Session(self) -> _RequestsSessionProtocol: ...


httpx: _HttpxAsyncModuleProtocol | None
requests: _RequestsModuleProtocol | None

try:
    import httpx as _httpx
except ModuleNotFoundError:  # pragma: no cover - exercised in local fallback mode
    httpx = None
    try:
        import requests as _requests
    except ModuleNotFoundError:
        requests = None
    else:
        requests = _requests
else:
    httpx = _httpx
    requests = None


class AsyncTransport:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str = "",
        access_token: str = "",
        timeout: float,
        debug: bool = False,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.access_token = access_token
        self.timeout = timeout
        self.debug = debug
        self.client: _AsyncClientProtocol | None = (
            httpx.AsyncClient(timeout=timeout) if httpx is not None else None
        )
        self.requests_session: _RequestsSessionProtocol | None = (
            requests.Session() if requests is not None else None
        )
        if self.client is None and self.requests_session is None:
            raise TransportError(
                "No HTTP transport available. Install 'httpx' (recommended) or 'requests'."
            )

    def set_access_token(self, token: str) -> None:
        self.access_token = token

    async def aclose(self) -> None:
        if self.client is not None:
            await self.client.aclose()
        if self.requests_session is not None:
            await asyncio.to_thread(self.requests_session.close)

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: dict | None = None,
        params: dict | None = None,
        headers: dict[str, str] | None = None,
        skip_auth: bool = False,
        token_override: str | None = None,
    ):
        request_headers = build_headers(
            api_key=self.api_key,
            access_token=token_override or self.access_token,
            extra=headers,
            skip_auth=skip_auth,
        )
        clean_path = path if path.startswith("/") else f"/{path}"
        if clean_path.startswith("/api/v1/"):
            clean_path = clean_path[7:]
        elif clean_path == "/api/v1":
            clean_path = ""
        url = f"{self.base_url}{clean_path}"

        if self.client is not None:
            response = await self.client.request(
                method,
                url,
                json=json,
                params=params,
                headers=request_headers,
            )
        elif self.requests_session is not None:
            response = await asyncio.to_thread(
                self.requests_session.request,
                method,
                url,
                json=json,
                params=params,
                headers=request_headers,
                timeout=self.timeout,
            )
        else:
            raise TransportError(
                "No HTTP transport available. Install 'httpx' (recommended) or 'requests'."
            )
        status_code = getattr(response, "status_code", 0)
        ok = getattr(response, "is_success", None)
        if ok is None:
            ok = getattr(response, "ok", False)
        if not ok:
            message = response.text or f"HTTP Error {status_code}"
            raise map_http_error(status_code, message)
        if status_code == 204:
            return None
        try:
            return response.json()
        except Exception as exc:
            raise TransportError("Response was not valid JSON") from exc
