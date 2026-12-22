"""Managed runtime control plane. Use a fresh workspace operator session."""

import re
from typing import Any, Literal
from uuid import UUID

import httpx

Record = dict[str, Any]


class ManagedOperator:
    """No ambient credentials, redirects, cookie persistence or automatic retries."""

    def __init__(self, origin: str, session_token: str):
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
        if not session_token or any(c.isspace() for c in session_token):
            raise ValueError("Expected an operator session")
        self._base = str(url).rstrip("/") + "/api/v1/"
        self._token = session_token

    def _send(
        self, path: str, body: Record | None = None, *, post: bool = False
    ) -> Any:
        with httpx.Client(
            trust_env=False, timeout=90, follow_redirects=False
        ) as transport:
            result = transport.request(
                "POST" if post or body is not None else "GET",
                self._base
                + ("operations/" if path.split("/")[0] == "runbooks" else "managed/")
                + path,
                headers={"Authorization": "Bearer " + self._token},
                json=body,
            )
            result.raise_for_status()
            data = result.json()
            if isinstance(data, list) and all(isinstance(row, dict) for row in data):
                if "?" in path:
                    return data
            elif isinstance(data, dict) and "?" not in path:
                return data
            raise ValueError("Unexpected managed runtime response")

    def list(
        self,
        collection: Literal["deployments", "runs", "workers", "incidents"],
        limit: int = 50,
        offset: int = 0,
    ) -> list[Record]:
        if (
            collection not in ("deployments", "runs", "workers", "incidents")
            or not 1 <= limit <= 100
            or offset < 0
        ):
            raise ValueError("Invalid collection or page")
        return self._send(f"{collection}?limit={limit:d}&offset={offset:d}")

    def create(self, spec: Record) -> Record:
        return self._send("deployments", spec, post=True)

    def transition(
        self,
        deployment: UUID,
        action: Literal[
            "evaluate", "approve", "rollback", "shadow", "canary", "expand", "promote"
        ],
    ) -> Record:
        if action not in (
            "evaluate",
            "approve",
            "rollback",
            "shadow",
            "canary",
            "expand",
            "promote",
        ):
            raise ValueError("Invalid transition")
        return self._send(f"deployments/{UUID(str(deployment))}/{action}", post=True)

    def incident_decision(
        self,
        deployment: UUID,
        event: UUID,
        decision: Literal["approve", "withdraw", "execute"],
    ) -> Record:
        if decision not in ("approve", "withdraw", "execute"):
            raise ValueError("Invalid rollback decision")
        return self._send(
            f"incidents/{UUID(str(deployment))}/{UUID(str(event))}/{decision}",
            post=True,
        )

    def drain(self, worker: UUID) -> Record:
        return self._send(f"workers/{UUID(str(worker))}/drain", post=True)

    def start(
        self, deployment: UUID, idempotency_key: str, value: int, delay_seconds: int = 0
    ) -> Record:
        return self._send(
            "runs",
            {
                "deployment_id": str(UUID(str(deployment))),
                "idempotency_key": idempotency_key,
                "input": value,
                "delay_seconds": delay_seconds,
            },
        )

    def run(self, run: UUID) -> Record:
        return self._send(f"runs/{UUID(str(run))}")

    def evidence(self, run: UUID) -> Record:
        return self._send(f"runs/{UUID(str(run))}/evidence")

    def release_evidence(self, run: UUID) -> Record:
        return self._send(f"deployments/{UUID(str(run))}/evidence")

    def signal(self, run: UUID, step_id: str, event_id: str, value: int) -> Record:
        return self._send(
            f"runs/{UUID(str(run))}/signal",
            {"step_id": step_id, "event_id": event_id, "value": value},
        )

    def control(
        self, run: UUID, action: Literal["pause", "resume", "cancel", "retry"]
    ) -> Record:
        if action not in ("pause", "resume", "cancel", "retry"):
            raise ValueError("Invalid control")
        return self._send(f"runs/{UUID(str(run))}/{action}", post=True)

    def register_runbook(self, spec: Record) -> Record:
        return self._send("runbooks", spec, post=True)

    def runbook_decision(
        self,
        name: str,
        revision: int,
        event: UUID,
        action: Literal[
            "preview",
            "approve",
            "withdraw",
            "execute",
            "stop",
            "compensate",
            "reconcile",
        ],
    ) -> Record:
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", name)
            or type(revision) is not int
            or revision < 1
            or action
            not in (
                "preview",
                "approve",
                "withdraw",
                "execute",
                "stop",
                "compensate",
                "reconcile",
            )
        ):
            raise ValueError("Invalid runbook decision")
        return self._send(
            f"runbooks/{name}/decision",
            {"event": str(UUID(str(event))), "revision": revision, "action": action},
        )
