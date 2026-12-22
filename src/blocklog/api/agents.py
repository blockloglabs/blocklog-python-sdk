"""Agent registry resources authenticated with a user access token."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from blocklog.async_client import AsyncBlocklogClient
    from blocklog.client import BlocklogClient


class RegisteredAgent(BaseModel):
    id: UUID
    company_id: str
    name: str
    slug: str
    description: str | None
    source: str | None
    is_active: bool
    discovery_key: str | None = None
    owner_user_id: int | None = None
    version: str | None = None
    monitoring: dict[str, Any] = Field(default_factory=dict)
    agent_metadata: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class AgentRegistration(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    slug: str | None = None
    description: str | None = None
    source: str | None = None
    discovery_key: str | None = None
    owner_user_id: int | None = None
    version: str | None = None
    monitoring: dict[str, Any] | None = None
    agent_metadata: dict[str, Any] = Field(default_factory=dict)


class AgentSigningIdentity(BaseModel):
    id: UUID
    agent_id: UUID
    key_id: str
    key_type: str
    status: str
    created_at: datetime | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None


def _identity_list_params(status: str | None, limit: int, offset: int) -> dict[str, Any]:
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    if status is not None:
        params["status"] = status
    return params


def _identity_create_params(public_key_hex: str, expires_at: datetime | None) -> dict[str, str]:
    params = {"public_key_hex": public_key_hex}
    if expires_at is not None:
        if expires_at.utcoffset() is None:
            raise ValueError("Signing-key expiration requires a timezone")
        params["expires_at"] = expires_at.isoformat()
    return params


class AgentsClient:
    def __init__(self, client: BlocklogClient) -> None:
        self._client = client

    def list(self) -> list[RegisteredAgent]:
        """List agents visible to the configured user."""
        return [RegisteredAgent.model_validate(row) for row in self._client._get("/agents")]

    def get(self, agent_id: UUID | str) -> RegisteredAgent:
        """Read one agent by registry ID."""
        return RegisteredAgent.model_validate(self._client._get(f"/agents/{UUID(str(agent_id))}"))

    def register(self, agent: AgentRegistration) -> RegisteredAgent:
        """Register an agent using a company-admin access token."""
        payload = agent.model_dump(mode="json", exclude_none=True)
        return RegisteredAgent.model_validate(self._client._post("/agents", json=payload))


    def get_identity(self, agent_id: UUID | str) -> AgentSigningIdentity:
        """Read the agent's active event signing identity."""
        response = self._client._get(f"/agents/{UUID(str(agent_id))}/identity")
        return AgentSigningIdentity.model_validate(response)

    def list_identities(
        self, agent_id: UUID | str, *, status: str | None = None, limit: int = 100, offset: int = 0,
    ) -> list[AgentSigningIdentity]:
        """List event signing identities, including historical keys."""
        rows = self._client._get(
            f"/agents/{UUID(str(agent_id))}/identities",
            params=_identity_list_params(status, limit, offset),
        )
        return [AgentSigningIdentity.model_validate(row) for row in rows]

    def create_identity(
        self, agent_id: UUID | str, *, public_key_hex: str, expires_at: datetime | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AgentSigningIdentity:
        """Register an operator-held Ed25519 key using an administrator session."""
        response = self._client._post(
            f"/agents/{UUID(str(agent_id))}/identity", json=metadata,
            params=_identity_create_params(public_key_hex, expires_at),
        )
        return AgentSigningIdentity.model_validate(response)

    def rotate_key(
        self, agent_id: UUID | str, *, new_public_key_hex: str, reuse_old: bool = False,
    ) -> AgentSigningIdentity:
        """Rotate the event signing key once. Keeping the old key active is opt-in."""
        response = self._client._post(
            f"/agents/{UUID(str(agent_id))}/identity/rotate",
            params={"new_public_key_hex": new_public_key_hex, "reuse_old": reuse_old},
        )
        return AgentSigningIdentity.model_validate(response["new_identity"])

    def revoke_identity(self, agent_id: UUID | str, *, reason: str | None = None) -> None:
        """Revoke the active event signing key using an administrator session."""
        params = {"reason": reason} if reason is not None else None
        self._client._post(f"/agents/{UUID(str(agent_id))}/identity/revoke", params=params)


class AsyncAgentsClient:
    def __init__(self, client: AsyncBlocklogClient) -> None:
        self._client = client

    async def list(self) -> list[RegisteredAgent]:
        """List agents visible to the configured user."""
        return [RegisteredAgent.model_validate(row) for row in await self._client._get("/agents")]

    async def get(self, agent_id: UUID | str) -> RegisteredAgent:
        """Read one agent by registry ID."""
        response = await self._client._get(f"/agents/{UUID(str(agent_id))}")
        return RegisteredAgent.model_validate(response)

    async def register(self, agent: AgentRegistration) -> RegisteredAgent:
        """Register an agent using a company-admin access token."""
        payload = agent.model_dump(mode="json", exclude_none=True)
        return RegisteredAgent.model_validate(await self._client._post("/agents", json=payload))


    async def get_identity(self, agent_id: UUID | str) -> AgentSigningIdentity:
        """Read the agent's active event signing identity."""
        response = await self._client._get(f"/agents/{UUID(str(agent_id))}/identity")
        return AgentSigningIdentity.model_validate(response)

    async def list_identities(
        self, agent_id: UUID | str, *, status: str | None = None, limit: int = 100, offset: int = 0,
    ) -> list[AgentSigningIdentity]:
        """List event signing identities, including historical keys."""
        rows = await self._client._get(
            f"/agents/{UUID(str(agent_id))}/identities",
            params=_identity_list_params(status, limit, offset),
        )
        return [AgentSigningIdentity.model_validate(row) for row in rows]

    async def create_identity(
        self, agent_id: UUID | str, *, public_key_hex: str, expires_at: datetime | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AgentSigningIdentity:
        """Register an operator-held Ed25519 key using an administrator session."""
        response = await self._client._post(
            f"/agents/{UUID(str(agent_id))}/identity", json=metadata,
            params=_identity_create_params(public_key_hex, expires_at),
        )
        return AgentSigningIdentity.model_validate(response)

    async def rotate_key(
        self, agent_id: UUID | str, *, new_public_key_hex: str, reuse_old: bool = False,
    ) -> AgentSigningIdentity:
        """Rotate the event signing key once. Keeping the old key active is opt-in."""
        response = await self._client._post(
            f"/agents/{UUID(str(agent_id))}/identity/rotate",
            params={"new_public_key_hex": new_public_key_hex, "reuse_old": reuse_old},
        )
        return AgentSigningIdentity.model_validate(response["new_identity"])

    async def revoke_identity(self, agent_id: UUID | str, *, reason: str | None = None) -> None:
        """Revoke the active event signing key using an administrator session."""
        params = {"reason": reason} if reason is not None else None
        await self._client._post(f"/agents/{UUID(str(agent_id))}/identity/revoke", params=params)
