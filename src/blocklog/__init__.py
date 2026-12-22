"""
blocklog — Trust Infrastructure for AI Agents
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Verifiable Execution Evidence for Consequential AI Agent Actions.

Capture consequential execution events, generate cryptographically signed
tamper-evident execution receipts, and enable external parties to independently
verify evidence offline.

Three core pillars:
1. CAPTURE — Record consequential agent actions and evidence.
2. PROVE   — Generate signed, tamper-evident execution receipts.
3. VERIFY  — Independently validate execution evidence.

Quick start::

    import blocklog

    client = blocklog.init(api_key="blk_...")

    # Execute and evidence a consequential action
    outcome = client.execute_consequential_action(
        processor="financial.simulated.v1",
        action_type="financial.payment.refund",
        amount_minor=2500,
        currency="USD",
        destination="acct_customer_123",
        subject_reference="agent:refund-assistant",
        context={"order_id": "ord_987", "reason": "damaged_goods"},
    )
    print(outcome["status"], outcome.get("execution_id"))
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
    from blocklog.signing.event_attestation import EventAttestationConfig


__version__ = "0.2.6"


def verify_receipt(receipt: dict | str, public_key: str | None = None):
    """Independently verify an execution receipt offline."""
    from blocklog._global import get_client

    client = get_client()
    return client.verify_receipt(receipt, public_key=public_key)


def execute_consequential_action(**kwargs):
    """Execute a consequential agent action through the global Blocklog client."""
    from blocklog._global import get_client

    return get_client().execute_consequential_action(**kwargs)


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
