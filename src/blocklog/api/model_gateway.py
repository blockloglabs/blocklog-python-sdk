"""Profile-scoped synchronous-response inference. Never resubmit an uncertain call."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from blocklog.exceptions import TransportError

if TYPE_CHECKING:
    from blocklog.async_client import AsyncBlocklogClient
    from blocklog.client import BlocklogClient


class ModelProfile(BaseModel):
    profile: str
    provider: str
    model: str
    region: str
    data_class: str
    operations: list[Literal["chat", "embed"]]
    streaming: bool
    max_output_tokens: int
    health: str
    in_flight: int | None = None
    estimated_microusd_today: int | None = None
    reserved_microusd: int | None = None
    daily_limit_microusd: int | None = None


class InferenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    request_id: UUID
    execution_id: str
    profile: str
    operation: Literal["chat", "embed"]
    input: str = Field(repr=False, min_length=1)
    max_output_tokens: int | None = None
    fallback_profiles: list[str] = Field(default_factory=list, max_length=2)


class ModelAttempt(BaseModel):
    request_id: UUID
    attempt: int
    profile: str
    provider: str
    model: str
    operation: Literal["chat", "embed"]
    state: str
    error: str | None = None
    estimated_microusd: int | None = None
    reserved_microusd: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: int | None = None


class InferenceResult(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    type: Literal["completed"]
    attempt: ModelAttempt
    output: str | list[float] = Field(repr=False)


def _history(request_id: UUID, data: object) -> list[ModelAttempt]:
    records = TypeAdapter(list[ModelAttempt]).validate_python(data)
    if not records or any(
        item.request_id != request_id or item.attempt != i for i, item in enumerate(records)
    ):
        raise TransportError("Unexpected model request history")
    return records


def _result(request: InferenceRequest, data: object) -> InferenceResult:
    result = InferenceResult.model_validate(data)
    item = result.attempt
    routes = [request.profile, *request.fallback_profiles]
    if (
        item.request_id != request.request_id
        or item.operation != request.operation
        or item.state != "completed"
        or not 0 <= item.attempt < len(routes)
        or routes[item.attempt] != item.profile
        or (request.operation == "chat") != isinstance(result.output, str)
    ):
        raise TransportError("Unexpected inference result")
    return result


class ModelGatewayClient:
    def __init__(self, client: BlocklogClient) -> None:
        self._client = client

    def list(self) -> list[ModelProfile]:
        return TypeAdapter(list[ModelProfile]).validate_python(self._client._get("/models"))

    def history(self, request_id: UUID | str) -> list[ModelAttempt]:
        identifier = UUID(str(request_id))
        return _history(identifier, self._client._get(f"/models/requests/{identifier}"))

    def infer(self, request: InferenceRequest) -> InferenceResult:
        data = self._client._post(
            "/models/inference", json=request.model_dump(mode="json", exclude_none=True)
        )
        return _result(request, data)


class AsyncModelGatewayClient:
    def __init__(self, client: AsyncBlocklogClient) -> None:
        self._client = client

    async def list(self) -> list[ModelProfile]:
        return TypeAdapter(list[ModelProfile]).validate_python(await self._client._get("/models"))

    async def history(self, request_id: UUID | str) -> list[ModelAttempt]:
        identifier = UUID(str(request_id))
        return _history(identifier, await self._client._get(f"/models/requests/{identifier}"))

    async def infer(self, request: InferenceRequest) -> InferenceResult:
        data = await self._client._post(
            "/models/inference", json=request.model_dump(mode="json", exclude_none=True)
        )
        return _result(request, data)
