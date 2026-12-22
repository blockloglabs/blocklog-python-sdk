"""Registry-bound operational telemetry. Retain the instance sequence across retries."""
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from blocklog.async_client import AsyncBlocklogClient
    from blocklog.client import BlocklogClient


class OperationsClient:
    def __init__(self, client: "BlocklogClient"):
        self._client = client

    def heartbeat(self, report: dict[str, Any]) -> dict[str, Any]:
        return self._client._post("/operations/heartbeat", json=report)

    def status(self) -> dict[str, Any]:
        return self._client._get("/operations/self")


class AsyncOperationsClient:
    def __init__(self, client: "AsyncBlocklogClient"):
        self._client = client

    async def heartbeat(self, report: dict[str, Any]) -> dict[str, Any]:
        return await self._client._post("/operations/heartbeat", json=report)

    async def status(self) -> dict[str, Any]:
        return await self._client._get("/operations/self")


def claim_restart(client: "BlocklogClient", *, name: str, event: str, instance: str,
                  company_id: str, agent_id: str, credential_id: str, public_key_hex: str,
                  journal: str, restart) -> None:
    """One delivery. Use durable local storage and an operator-provided, fixed callback."""
    import json
    import sqlite3
    from datetime import datetime, timezone
    from uuid import UUID

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    if not journal or journal == ":memory:" or not callable(restart):
        raise ValueError("A durable command journal and restart callback are required")
    event = str(UUID(event))
    agent_id = str(UUID(agent_id))
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
    connection = sqlite3.connect(journal, timeout=3)
    try:
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("CREATE TABLE IF NOT EXISTS commands (id TEXT PRIMARY KEY, state TEXT NOT NULL)")
        with connection:
            connection.execute("INSERT INTO commands VALUES (?, 'uncertain')", (event,))
        artifact = client._post("/operations/claim", json={"name": name, "instance": instance, "event": event})
        raw = artifact["canonical_payload"].encode()
        key.verify(bytes.fromhex(artifact["signature_hex"]), raw)
        doc = json.loads(raw)
        payload = doc["payload"]
        op = payload["operation"]
        body = op["body"]
        spec = body["spec"]
        steps = spec["steps"]
        claimed = datetime.fromisoformat(body["claimed_at"])
        expires = datetime.fromisoformat(body["valid_until"])
        if (doc["company_id"] != company_id or doc["v"] != 1 or
                doc["record_type"] != "blocklog.runtime-control.v1" or
                doc["subject"]["agent_id"] != agent_id or payload["kind"] != "operations" or
                payload["code"] != "runbook" or op["previous"] != event or op["name"] != name or
                body["state"] != "claimed" or body["command_id"] != event or body["credential"] != credential_id or
                spec["agents"] != [agent_id] or len(steps) != 1 or steps[0]["action"] != "restart" or
                steps[0]["instance"] != instance or not claimed <= datetime.now(timezone.utc) < expires or
                (expires - claimed).total_seconds() > 30):
            raise ValueError("Rejected operational command")
        restart()
        with connection:
            connection.execute("UPDATE commands SET state='callback_returned' WHERE id=?", (event,))
    finally:
        connection.close()
