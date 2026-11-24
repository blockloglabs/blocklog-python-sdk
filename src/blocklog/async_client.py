from __future__ import annotations

from typing import Any

from typing_extensions import Self

from blocklog.api.auth import AsyncAuthClient
from blocklog.api.teams import AsyncTeamsClient
from blocklog.client import _BaseBlocklogClient
from blocklog.config import BlocklogConfig
from blocklog.models.responses import IngestResponse
from blocklog.transport.httpx_async import AsyncTransport


class AsyncBlocklogClient(_BaseBlocklogClient):
    """Asynchronous Blocklog client using ``AsyncTransport`` and async API sub-clients."""

    def __init__(self, config: BlocklogConfig | None = None, **kwargs: Any) -> None:
        super().__init__(config, **kwargs)
        self.transport = AsyncTransport(
            base_url=self.config.base_url,
            api_key=self.config.api_key,
            access_token=self.config.access_token,
            timeout=self.config.timeout,
            debug=self.config.debug,
        )
        self.teams = AsyncTeamsClient(self)
        self.auth = AsyncAuthClient(self)

    @classmethod
    def from_env(cls) -> AsyncBlocklogClient:
        """Create an async client configured entirely from environment variables."""
        return cls(BlocklogConfig.from_env())

    def set_access_token(self, token: str) -> AsyncBlocklogClient:
        self.transport.set_access_token(token)
        self.config.access_token = token
        return self

    def add_hook(self, hook: Any) -> AsyncBlocklogClient:
        """Register a middleware hook applied to every outbound event payload."""
        self.hooks.append(hook)
        return self

    async def event(
        self, event_type: str, payload: dict[str, Any], **kwargs: Any
    ) -> IngestResponse:
        envelope = self._build_event(event_type=event_type, payload=payload, **kwargs)
        result = await self.transport.request(
            "POST", "/logs", json=self._serialize(envelope)
        )
        return IngestResponse.model_validate(result)

    async def record_event(
        self, event_type: str, payload: dict[str, Any], **kwargs: Any
    ) -> IngestResponse:
        """Record one backend-supported log event asynchronously."""
        if not event_type:
            raise ValueError("event_type is required")
        if not isinstance(payload, dict):
            raise TypeError("payload must be a dictionary")
        return await self.event(event_type, payload, **kwargs)

    async def enqueue(
        self, event_type: str, payload: dict[str, Any], **kwargs: Any
    ) -> Any:
        """Enqueue an event for batched async delivery."""
        envelope = self._build_event(event_type=event_type, payload=payload, **kwargs)
        batch = self.buffer.add(envelope)
        if batch:
            return await self.flush(batch=batch)
        return None

    async def flush(self, *, batch: Any = None) -> Any:
        batch = batch or self.buffer.flush()
        if not batch:
            return {"ingested": 0, "log_ids": []}
        payload = {"logs": [self._serialize(item) for item in batch]}
        return await self.transport.request("POST", "/logs/batch", json=payload)

    async def aclose(self) -> None:
        """Close the underlying async HTTP transport."""
        await self.transport.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()
