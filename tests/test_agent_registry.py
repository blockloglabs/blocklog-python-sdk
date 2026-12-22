from unittest.mock import AsyncMock, Mock
from uuid import UUID

import pytest

from blocklog import AgentRegistration, AsyncBlocklogClient, BlocklogClient
from blocklog.exceptions import TransportError

AGENT_ID = UUID("cd2b6547-b015-4992-a0d6-22b5aeafe62c")
AGENT = {
    "id": str(AGENT_ID), "company_id": "tenant", "name": "Support",
    "slug": "support", "description": None, "source": None,
    "is_active": True, "agent_metadata": {},
    "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z",
}


def test_sync_agent_registry(monkeypatch):
    with BlocklogClient(access_token="user-token") as client:
        request = Mock(side_effect=[AGENT, [AGENT], AGENT])
        monkeypatch.setattr(client.transport, "request", request)
        assert client.agents.register(AgentRegistration(name="Support")).id == AGENT_ID
        request.assert_called_once_with(
            "POST", "/agents", json={"name": "Support", "agent_metadata": {}}, params=None,
        )
        assert client.agents.list()[0].id == AGENT_ID
        assert client.agents.get(AGENT_ID).slug == "support"
        request.assert_called_with("GET", f"/agents/{AGENT_ID}", params=None)


@pytest.mark.asyncio
async def test_async_agent_registry_never_retries_ambiguous_registration(monkeypatch):
    async with AsyncBlocklogClient(access_token="user-token") as client:
        error = TransportError("connection interrupted")
        error.retryable = True
        request = AsyncMock(side_effect=[AGENT, [AGENT], error])
        monkeypatch.setattr(client.transport, "request", request)
        assert (await client.agents.get(AGENT_ID)).id == AGENT_ID
        assert (await client.agents.list())[0].id == AGENT_ID
        with pytest.raises(TransportError):
            await client.agents.register(AgentRegistration(name="Support"))
        assert request.await_count == 3


@pytest.mark.asyncio
async def test_signing_identity_rotation_uses_public_key_and_never_retries(monkeypatch):
    from datetime import datetime

    identity = {
        "id": str(AGENT_ID), "agent_id": str(AGENT_ID), "key_id": "signer",
        "key_type": "ed25519", "status": "ACTIVE",
    }
    async with AsyncBlocklogClient(access_token="administrator") as client:
        request = AsyncMock(side_effect=[identity, {"new_identity": identity}, [identity]])
        monkeypatch.setattr(client.transport, "request", request)
        with pytest.raises(ValueError, match="timezone"):
            await client.agents.create_identity(AGENT_ID, public_key_hex="fixture", expires_at=datetime(2027, 1, 1))
        request.assert_not_awaited()
        created = await client.agents.create_identity(AGENT_ID, public_key_hex="public-fixture")
        assert created.key_id == "signer"
        assert request.await_args.kwargs["params"] == {"public_key_hex": "public-fixture"}
        rotated = await client.agents.rotate_key(AGENT_ID, new_public_key_hex="another-public-key")
        assert rotated == created
        assert request.await_args.kwargs["params"] == {
            "new_public_key_hex": "another-public-key", "reuse_old": False,
        }
        assert await client.agents.list_identities(AGENT_ID, limit=10) == [created]
