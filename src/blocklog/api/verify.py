"""
blocklog.api.verify
~~~~~~~~~~~~~~~~~~~
Layer 2 client for cryptographic verification.

Available via ``client.verify.*``.

Backend endpoints
-----------------
- GET  /api/v1/verify/log/{log_id}
- GET  /api/v1/verify/batch/{batch_id}
- GET  /api/v1/decisions/{id}/verify
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from blocklog.async_client import AsyncBlocklogClient
    from blocklog.client import BlocklogClient


class VerifyClient:
    """Cryptographically verify logs, batches, and decisions.

    Every item recorded by Blocklog is cryptographically signed via Ed25519
    and hash-chained. These methods let you prove that a specific log entry
    or batch has not been tampered with since it was signed.

    Accessed as ``client.verify``.

    Examples
    --------
    >>> result = client.verify.log("log-uuid-here")
    >>> print(result["status"])   # "verified"
    >>> print(result["merkle_proof"])

    >>> result = client.verify.decision("dec-uuid-here")
    >>> print(result["status"])   # "verified"
    """

    def __init__(self, client: BlocklogClient) -> None:
        self._client = client

    def log(self, log_id: str) -> dict[str, Any]:
        """Verify a single log entry against its Merkle proof.

        Parameters
        ----------
        log_id:
            UUID of the log entry to verify.

        Returns
        -------
        dict
            Keys: ``status``, ``merkle_proof``, ``batch_proof``,
            ``details``.

        Raises
        ------
        NotFoundError
            No log with this id in your tenant (HTTP 404).
        ConflictError
            Verification ran and failed (HTTP 409): for example the stored
            payload no longer matches its hash, or the log is not sealed yet.
            The SDK leaves error bodies out of exceptions; ``GET
            /api/v1/logs/{log_id}/verify`` returns the reason.
        """
        return self._client.retry.run(
            lambda: self._client.transport.request("GET", f"/verify/log/{log_id}")
        )

    def batch(self, batch_id: str) -> dict[str, Any]:
        """Verify an entire batch against its Ed25519 signature.

        Parameters
        ----------
        batch_id:
            ID of the batch to verify.

        Returns
        -------
        dict
            Keys: ``status``, ``signature``, ``signed_at``,
            ``details``.

        Raises
        ------
        NotFoundError
            No batch with this id in your tenant (HTTP 404).
        ConflictError
            Verification ran and failed (HTTP 409), for example because a
            log in the batch no longer matches its committed hash.
        """
        return self._client.retry.run(
            lambda: self._client.transport.request("GET", f"/verify/batch/{batch_id}")
        )

    def decision(self, decision_id: str) -> dict[str, Any]:
        """Verify all evidence attached to a decision.

        Parameters
        ----------
        decision_id:
            UUID of the decision to verify.

        Returns
        -------
        dict
            Verification summary including Merkle and signature evidence.
        """
        return self._client.retry.run(
            lambda: self._client.transport.request(
                "GET", f"/decisions/{decision_id}/verify"
            )
        )


class AsyncVerifyClient:
    """Asynchronous verify operations."""

    def __init__(self, client: AsyncBlocklogClient) -> None:
        self._client = client

    async def log(self, log_id: str) -> dict[str, Any]:
        """Verify a single log entry against its Merkle proof.

        Raises ``NotFoundError`` (404) for an unknown id and ``ConflictError``
        (409) when verification ran and failed, as :meth:`VerifyClient.log`.
        """
        return await self._client._get(f'/verify/log/{log_id}')


    async def batch(self, batch_id: str) -> dict[str, Any]:
        """Verify an entire batch against its Ed25519 signature.

        Raises ``NotFoundError`` (404) for an unknown id and ``ConflictError``
        (409) when verification ran and failed.
        """
        return await self._client._get(f'/verify/batch/{batch_id}')


    async def decision(self, decision_id: str) -> dict[str, Any]:
        """Verify all evidence attached to a decision."""
        return await self._client._get(f'/decisions/{decision_id}/verify')
