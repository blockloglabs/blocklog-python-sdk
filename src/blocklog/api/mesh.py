"""Agent Mesh control plane. Use a fresh workspace agent API key."""

from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx

Record = dict[str, Any]


class MeshClient:
    """No ambient credentials, redirects, cookie persistence or automatic retries."""

    def __init__(self, origin: str, agent_key: str):
        url = httpx.URL(origin)
        local = url.scheme == "http" and url.host in {"127.0.0.1", "::1"}
        if (
            not url.host
            or url.userinfo
            or url.raw_path != b"/"
            or url.fragment
            or not (url.scheme == "https" or local)
        ):
            raise ValueError("Expected an HTTPS origin or loopback address")
        if not agent_key.startswith("bl_") or any(c.isspace() for c in agent_key):
            raise ValueError("Expected an agent API key")
        self._base = str(url).rstrip("/") + "/api/v1/mesh/"
        self._token = agent_key

    def _send(
        self, path: str, body: Record | None = None, *, post: bool = False
    ) -> Any:
        with httpx.Client(
            trust_env=False, timeout=90, follow_redirects=False
        ) as transport:
            result = transport.request(
                "POST" if post or body is not None else "GET",
                self._base + path,
                headers={"X-API-Key": self._token},
                json=body,
            )
            result.raise_for_status()
            data = result.json()
            if isinstance(data, list) and all(isinstance(row, dict) for row in data):
                if "?" in path:
                    return data
            elif isinstance(data, dict):
                return data
            raise ValueError("Unexpected agent mesh response")

    def register(self, body: Record) -> Record:
        return self._send("agents", body)

    def capability(self, identifier: UUID, body: Record) -> Record:
        return self._send(f"agents/{UUID(str(identifier))}/capabilities", body)

    def endpoint(self, identifier: UUID, body: Record) -> Record:
        return self._send(f"agents/{UUID(str(identifier))}/endpoints", body)

    def heartbeat(self, identifier: UUID, body: Record) -> Record:
        return self._send(f"agents/{UUID(str(identifier))}/heartbeat", body)

    def message(self, body: Record) -> Record:
        return self._send("messages", body)

    def acknowledge(self, identifier: UUID) -> Record:
        return self._send(f"messages/{UUID(str(identifier))}/ack", post=True)

    def delegate(self, body: Record) -> Record:
        return self._send("delegations", body)

    def task(self, identifier: UUID) -> Record:
        return self._send(f"tasks/{UUID(str(identifier))}")

    def cancel(self, identifier: UUID) -> Record:
        return self._send(f"tasks/{UUID(str(identifier))}/cancel", post=True)

    def evidence(self, identifier: UUID) -> Record:
        return self._send(f"evidence?task_id={UUID(str(identifier))}")

    def grant(self, body: Record) -> Record:
        return self._send("context/grants", body)

    def context(self, identifier: UUID) -> Record:
        return self._send(f"context/grants/{UUID(str(identifier))}")

    def messages(self, identifier: UUID) -> Record:
        return self._send(f"conversations/{UUID(str(identifier))}/messages")

    def discover(self, capability: str, *, version: str | None = None) -> Record:
        query = f"discovery?capability={quote(capability, safe='')}"
        if version is not None:
            query += f"&capability_version={quote(version, safe='')}"
        return self._send(query)
