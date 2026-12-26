"""
blocklog — Trust Infrastructure for AI Agents
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Verifiable Execution Evidence for Consequential AI Agent Actions.

Capture consequential agent actions, gate them with policy and human approval,
and keep signed, tamper-evident evidence that others can verify offline.

Quick start::

    import blocklog

    client = blocklog.init(api_key="blk_...")

    # A policy in customer_executed mode: Blocklog authorizes, you run the
    # action (at most once), and the reported outcome is signed as a
    # self-reported record. It proves what Blocklog authorized and what you
    # reported; it does not prove the action happened.
    result = client.execute_customer_action(
        processor="payments",
        action_type="refund",
        amount_minor=2500,
        currency="USD",
        destination="acct_customer_123",
        idempotency_key="refund-ord_987",
        run=lambda ctx: provider.refund("ord_987", idempotency_key=ctx.idempotency_key),
    )
    print(result.state, result.outcome, result.self_reported_record_id)
"""

from __future__ import annotations

from typing import TYPE_CHECKING

# ── Tier 2: Governance & Investigation ────────────────────────────────────────
from blocklog import approval

# ── Tier 1: Getting Started & Execution Evidence ──────────────────────────────
from blocklog._init_fn import health, init
from blocklog.decorators.agent import agent
from blocklog.decorators.tool import tool
from blocklog.exceptions import (
    AuthenticationError,
    AuthorizationError,
    BlocklogAuthError,
    BlocklogCommitError,
    BlocklogError,
    ConflictError,
    EventQueueError,
    NotFoundError,
    RateLimitError,
    ServerError,
    TransportError,
    ValidationError,
)
from blocklog.managers.decision import DecisionContext, decision
from blocklog.models.events import (
    AgentEvent,
    ConsequentialActionOutcome,
    ConsequentialActionRequest,
)
from blocklog.replay import replay
from blocklog.team_utils import (
    can_manage_members,
    can_manage_team,
    get_primary_team,
    is_team_admin,
    is_team_owner,
)

if TYPE_CHECKING:
    from blocklog.api.agents import (
        AgentRegistration,
        AgentSigningIdentity,
        RegisteredAgent,
    )
    from blocklog.api.receipt_verifier import ReceiptVerifier, verify_receipt_standalone
    from blocklog.customer_actions import (
        ActionNotPerformed,
        CustomerActionOutcome,
        CustomerActionResult,
    )
    from blocklog.self_reported import verify_self_reported_record
    from blocklog.signing.event_attestation import EventAttestationConfig


__version__ = "0.3.0"


def verify_receipt(receipt: dict | str, public_key: str | None = None):
    """Independently verify an execution receipt offline."""
    from blocklog._global import get_client

    client = get_client()
    return client.verify_receipt(receipt, public_key=public_key)


def execute_consequential_action(**kwargs):
    """Execute a consequential agent action through the global Blocklog client."""
    from blocklog._global import get_client

    return get_client().execute_consequential_action(**kwargs)


def execute_customer_action(**kwargs):
    """Run a customer-executed action at most once through the global client and report its outcome."""
    from blocklog._global import get_client

    return get_client().execute_customer_action(**kwargs)


__all__ = [
    # Tier 1 - Core & Execution Evidence
    "init",
    "health",
    "agent",
    "tool",
    "decision",
    "DecisionContext",
    "execute_consequential_action",
    "verify_receipt",
    "ReceiptVerifier",
    "verify_receipt_standalone",
    # Customer-executed actions and self-reported records
    "execute_customer_action",
    "ActionNotPerformed",
    "CustomerActionOutcome",
    "CustomerActionResult",
    "verify_self_reported_record",
    "AgentEvent",
    "ConsequentialActionRequest",
    "ConsequentialActionOutcome",
    # Tier 2 - Governance & Investigation
    "approval",
    "replay",
    # Exceptions
    "AgentRegistration",
    "RegisteredAgent",
    "AgentSigningIdentity",
    "BlocklogError",
    "EventQueueError",
    "EventAttestationConfig",
    "TransportError",
    "BlocklogCommitError",
    "BlocklogAuthError",
    "ValidationError",
    "AuthenticationError",
    "AuthorizationError",
    "NotFoundError",
    "ConflictError",
    "RateLimitError",
    "ServerError",
    "is_team_owner",
    "is_team_admin",
    "can_manage_team",
    "can_manage_members",
    "get_primary_team",
]


def __getattr__(name: str):
    if name in {"ReceiptVerifier", "verify_receipt_standalone"}:
        from blocklog.api import receipt_verifier

        return getattr(receipt_verifier, name)
    if name in {"ActionNotPerformed", "CustomerActionOutcome", "CustomerActionResult"}:
        from blocklog import customer_actions

        return getattr(customer_actions, name)
    if name == "verify_self_reported_record":
        from blocklog.self_reported import verify_self_reported_record

        return verify_self_reported_record
    if name in {"AgentRegistration", "AgentSigningIdentity", "RegisteredAgent"}:
        from blocklog.api import agents

        return getattr(agents, name)
    if name == "EventAttestationConfig":
        from blocklog.signing.event_attestation import EventAttestationConfig

        return EventAttestationConfig
    if name == "BlocklogClient":
        from blocklog.client import BlocklogClient

        return BlocklogClient
    if name == "AsyncBlocklogClient":
        from blocklog.async_client import AsyncBlocklogClient

        return AsyncBlocklogClient
    if name == "BlocklogConfig":
        from blocklog.config import BlocklogConfig

        return BlocklogConfig
    if name == "agent_session":
        from blocklog.context.managers import agent_session

        return agent_session
    if name == "get_context":
        from blocklog.context.vars import get_context

        return get_context
    if name == "set_context":
        from blocklog.context.vars import set_context

        return set_context
    raise AttributeError(f"module 'blocklog' has no attribute {name!r}")
