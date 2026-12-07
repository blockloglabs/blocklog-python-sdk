"""
Executions API Module

Provides high-level interface for managing agent executions with full lifecycle tracking.
"""

from __future__ import annotations

import builtins
from datetime import datetime
from typing import Any
from urllib.parse import quote

from blocklog.models.execution import Execution, ExecutionStep


class ExecutionsAPI:
    """Client for execution management API."""

    def __init__(self, client):
        self._client = client

    def create(
        self,
        execution_id: str,
        agent_id: str | None = None,
        agent_version: str | None = None,
        principal_id: str | None = None,
        principal_type: str | None = None,
        authority_chain: dict[str, Any] | None = None,
        policy_id: str | None = None,
        policy_version: int | None = None,
        context: dict[str, Any] | None = None,
        context_provenance: dict[str, Any] | None = None,
        timeout_at: datetime | None = None,
        action_type: str | None = None,
        target_resource: str | None = None,
        adapter_id: str | None = None,
        *,
        agent_key: str | None = None,
        environment: str | None = None,
    ) -> Execution:
        """
        Create a new execution record.

        Args:
            execution_id: External facing execution ID
            agent_id: Agent performing the execution
            agent_version: Version of the agent
            principal_id: User or agent that initiated the execution
            principal_type: Type of principal ('user', 'agent')
            authority_chain: Delegation chain information
            policy_id: Policy governing this execution
            policy_version: Policy version at time of execution
            context: Execution context (input data)
            context_provenance: Where context came from
            timeout_at: Optional timeout for execution

        Returns:
            Execution: Created execution record
        """
        response = self._client._post(
            "/executions/",
            json={
                "execution_id": execution_id,
                "agent_id": agent_id,
                "agent_version": agent_version,
                **({"agent_key": agent_key} if agent_key is not None else {}),
                **({"environment": environment} if environment is not None else {}),
                "principal_id": principal_id,
                "principal_type": principal_type,
                "authority_chain": authority_chain,
                "policy_id": policy_id,
                "policy_version": policy_version,
                "context": context or {},
                "context_provenance": context_provenance or {},
                "timeout_at": timeout_at.isoformat() if timeout_at else None,
                "action_type": action_type,
                "target_resource": target_resource,
                "adapter_id": adapter_id,
            },
        )
        return Execution(**response)

    def get(self, execution_id: str) -> Execution:
        """
        Get execution by external ID.

        Args:
            execution_id: External facing execution ID

        Returns:
            Execution: Execution record
        """
        response = self._client._get(f"/executions/{execution_id}")
        return Execution(**response)

    def list(
        self,
        agent_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Execution]:
        """
        List executions with optional filters.

        Args:
            agent_id: Optional agent filter
            status: Optional status filter
            limit: Maximum results
            offset: Pagination offset

        Returns:
            List of Execution records
        """
        params: dict[str, int | str] = {"limit": limit, "offset": offset}
        if agent_id:
            params["agent_id"] = agent_id
        if status:
            params["status"] = status

        response = self._client._get("/executions", params=params)
        return [Execution(**e) for e in response.get("executions", [])]

    def update_status(
        self,
        execution_id: str,
        new_status: str,
        completed_at: datetime | None = None,
        *,
        retry_count: int | None = None,
    ) -> Execution:
        """
        Update execution status.

        Args:
            execution_id: External facing execution ID
            new_status: Target status
            completed_at: Optional completion timestamp

        Returns:
            Execution: Updated execution record
        """
        json_data = {"new_status": new_status}
        if retry_count is not None:
            json_data["retry_count"] = retry_count
        if completed_at:
            json_data["completed_at"] = completed_at.isoformat()

        response = self._client._post(
            f"/executions/{execution_id}/status",
            json=json_data,
        )
        return Execution(**response)

    def record_step(
        self,
        execution_id: str,
        sequence: int,
        actor_id: str,
        actor_type: str = "agent",
        step_type: str | None = None,
        action: str | None = None,
        input_hash: str | None = None,
        input_metadata: dict[str, Any] | None = None,
        output_hash: str | None = None,
        output_metadata: dict[str, Any] | None = None,
        status: str = "PENDING",
        error_message: str | None = None,
        error_code: str | None = None,
        evidence_path: dict[str, Any] | None = None,
        signature: str | None = None,
    ) -> ExecutionStep:
        """
        Record an execution step.

        Args:
            execution_id: External facing execution ID
            sequence: Step sequence number
            actor_id: Agent or user ID that performed the step
            actor_type: Type of actor ('agent', 'user')
            step_type: Type of step
            action: Action performed
            input_hash: SHA-256 hash of input
            input_metadata: Structured input metadata
            output_hash: SHA-256 hash of output
            output_metadata: Structured output metadata
            status: Step status
            error_message: Error message if failed
            error_code: Error code if failed
            evidence_path: Causal relationships
            signature: Optional signature

        Returns:
            ExecutionStep: Created step record
        """
        json_data = {
            "sequence": sequence,
            "actor_id": actor_id,
            "actor_type": actor_type,
            "step_type": step_type,
            "action": action,
            "input_hash": input_hash,
            "input_metadata": input_metadata or {},
            "output_hash": output_hash,
            "output_metadata": output_metadata or {},
            "status": status,
            "error_message": error_message,
            "error_code": error_code,
            "evidence_path": evidence_path or {},
            "signature": signature,
        }

        response = self._client._post(
            f"/executions/{execution_id}/steps",
            json=json_data,
        )
        return ExecutionStep(**response)

    def issue_receipt(self, execution_id: str) -> dict[str, Any]:
        """Issue (or return) the one authoritative receipt for a terminal execution."""
        return self._client._post(f"/receipts/executions/{execution_id}/issue")

    def export_receipt(self, receipt_id: str) -> dict[str, Any]:
        """Download an authoritative receipt artifact for offline verification."""
        return self._client._get(f"/receipts/{receipt_id}/export")

    def get_steps(self, execution_id: str) -> builtins.list[ExecutionStep]:
        """
        Get all steps for an execution.

        Args:
            execution_id: External facing execution ID

        Returns:
            List of ExecutionStep records
        """
        response = self._client._get(f"/executions/{execution_id}/steps")
        return [ExecutionStep(**s) for s in response.get("steps", [])]


    def record_model_usage(
        self, execution_id: str, *, call_id: str, occurred_at: datetime, provider: str, model: str,
        input_tokens: int | None = None, output_tokens: int | None = None, cached_tokens: int | None = None,
        reasoning_tokens: int | None = None, actual_microusd: int | None = None,
    ) -> dict[str, Any]:
        """Record one model call. Reuse the call ID and timestamp on retries."""
        if occurred_at.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone")
        return self._client._post(f"/executions/{quote(execution_id, safe='')}/usage", json={
            "call_id": call_id, "occurred_at": occurred_at.isoformat(), "provider": provider, "model": model,
            "input_tokens": input_tokens, "output_tokens": output_tokens, "cached_tokens": cached_tokens,
            "reasoning_tokens": reasoning_tokens, "actual_microusd": actual_microusd,
        })


    def evaluations(self, execution_id: str) -> list[dict[str, Any]]:
        """Read up to 50 recent evaluation jobs and their signed results."""
        return self._client._get(f"/executions/{quote(execution_id, safe='')}/evaluations")

    def runtime_status(self, execution_id: str) -> dict[str, Any]:
        """Read a stop signal before starting work or between cancellable operations."""
        return self._client._get(f"/executions/{quote(execution_id, safe='')}/runtime")

    def runtime_checkpoint(
        self, execution_id: str, *, operation_id: str, tool: str, destination: str | None = None,
        retry: bool = False, reserve_tokens: int | None = None, reserve_microusd: int | None = None,
        reserve_resource_units: int | None = None,
    ) -> dict[str, Any]:
        """Reserve a tool step before running it. Act only upon an allowed response."""
        return self._client._post(f"/executions/{quote(execution_id, safe='')}/runtime/checkpoints", json={
            "operation_id": operation_id, "tool": tool, "destination": destination, "retry": retry,
            "reserve_tokens": reserve_tokens, "reserve_microusd": reserve_microusd,
            "reserve_resource_units": reserve_resource_units,
        })

    def request_stop(self, execution_id: str, *, reason: str) -> dict[str, Any]:
        """Request cooperative stop or cancel a gateway operation before handoff."""
        return self._client._post(f"/executions/{quote(execution_id, safe='')}/runtime/cancel", json={"reason": reason})
