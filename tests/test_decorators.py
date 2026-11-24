"""Tests for @agent and @tool decorators."""

import asyncio
from unittest.mock import MagicMock

import pytest

from blocklog import agent, tool
from blocklog._global import set_client
from blocklog.client import BlocklogClient
from blocklog.config import BlocklogConfig


@pytest.fixture
def mock_client():
    """Fixture that provides a mock client and sets it as global."""
    config = BlocklogConfig(api_key="blk_test")
    client = BlocklogClient(config)
    # Mock the event method to avoid actual HTTP calls
    client.event = MagicMock()
    set_client(client)
    yield client
    # Clean up
    set_client(None)


def test_tool_decorator_sync(mock_client):
    """Test that @tool decorator works with sync functions."""

    @tool
    def my_function(x: int) -> int:
        return x * 2

    result = my_function(5)
    assert result == 10
    # Verify event was emitted
    assert mock_client.event.called


def test_tool_decorator_with_name(mock_client):
    """Test that @tool decorator accepts custom name."""

    @tool(name="custom-tool-name")
    def my_function(x: int) -> int:
        return x * 2

    result = my_function(5)
    assert result == 10
    assert mock_client.event.called


def test_tool_decorator_with_metadata(mock_client):
    """Test that @tool decorator accepts metadata."""

    @tool(tags=["external-api"], schema={"input": "int"})
    def my_function(x: int) -> int:
        return x * 2

    result = my_function(5)
    assert result == 10
    assert mock_client.event.called


def test_tool_decorator_async(mock_client):
    """Test that @tool decorator works with async functions."""

    @tool
    async def my_async_function(x: int) -> int:
        return x * 2

    result = asyncio.run(my_async_function(5))
    assert result == 10
    assert mock_client.event.called


def test_tool_decorator_error_handling(mock_client):
    """Test that @tool decorator handles errors correctly."""

    @tool
    def failing_function():
        raise ValueError("Test error")

    with pytest.raises(ValueError, match="Test error"):
        failing_function()

    # Verify error event was emitted
    assert mock_client.event.called


def test_agent_decorator_sync(mock_client):
    """Test that @agent decorator works with sync functions."""

    @agent(name="test-agent")
    def my_agent():
        return "agent result"

    result = my_agent()
    assert result == "agent result"
    # Verify agent events were emitted
    assert mock_client.event.call_count >= 2  # START and COMPLETE


def test_agent_decorator_with_options(mock_client):
    """Test that @agent decorator accepts options."""

    @agent(name="custom-agent", version="2.0", tags=["prod"])
    def my_agent():
        return "agent result"

    result = my_agent()
    assert result == "agent result"
    assert mock_client.event.called


def test_agent_decorator_async(mock_client):
    """Test that @agent decorator works with async functions."""

    @agent(name="async-agent")
    async def my_async_agent():
        return "async agent result"

    result = asyncio.run(my_async_agent())
    assert result == "async agent result"
    assert mock_client.event.call_count >= 2


def test_agent_decorator_error_handling(mock_client):
    """Test that @agent decorator handles errors correctly."""

    @agent(name="failing-agent")
    def failing_agent():
        raise RuntimeError("Agent error")

    with pytest.raises(RuntimeError, match="Agent error"):
        failing_agent()

    # Verify error event was emitted
    assert mock_client.event.call_count >= 2  # START and ERROR


def test_agent_decorator_class(mock_client):
    """Test that @agent decorator works with classes."""

    @agent(name="class-agent")
    class MyAgent:
        def run(self):
            return "class agent result"

    agent_instance = MyAgent()
    result = agent_instance.run()
    assert result == "class agent result"
    # Verify agent start event was emitted
    assert mock_client.event.called


def test_tool_without_agent_context(mock_client):
    """Test that @tool works without @agent context."""

    @tool
    def standalone_tool(x: int) -> int:
        return x * 2

    result = standalone_tool(5)
    assert result == 10
    assert mock_client.event.called


def test_agent_context_propagation(mock_client):
    """Test that @agent context propagates to @tool calls."""

    @tool
    def helper_tool(x: int) -> int:
        return x * 2

    @agent(name="parent-agent")
    def parent_agent():
        return helper_tool(5)

    result = parent_agent()
    assert result == 10
    # Both agent and tool events should be emitted
    assert mock_client.event.call_count >= 3  # AGENT_START, TOOL_CALL, AGENT_COMPLETE


def test_decorator_no_args_syntax(mock_client):
    """Test that decorators work without parentheses."""

    @agent
    def simple_agent():
        return "result"

    @tool
    def simple_tool(x: int) -> int:
        return x * 2

    assert simple_agent() == "result"
    assert simple_tool(5) == 10


def test_consequential_tool_fails_closed_on_gateway_errors_and_denials(mock_client):
    """Consequential @tool must never execute locally when gateway fails or denies."""
    from blocklog.exceptions import AuthorizationError, TransportError

    executed_locally = []

    @tool(
        consequential=True,
        processor="financial.simulated.v1",
        action_type="financial.payment.refund",
    )
    def transfer_funds(amount_minor: int) -> dict:
        executed_locally.append(amount_minor)
        return {"transferred": amount_minor}

    # 1. Network / gateway transport failure -> must raise and not execute locally
    mock_client.execute_consequential_action = MagicMock(
        side_effect=TransportError("gateway unreachable")
    )
    with pytest.raises(TransportError, match="gateway unreachable"):
        transfer_funds(amount_minor=5000)
    assert executed_locally == []

    # 2. Authorization denial -> must raise AuthorizationError and not execute locally
    mock_client.execute_consequential_action = MagicMock(
        return_value={"executed": False, "status": "DENIED", "output": None}
    )
    with pytest.raises(AuthorizationError, match="DENIED"):
        transfer_funds(amount_minor=5000)
    assert executed_locally == []

    # 3. Expired / invalid token verification failure -> must raise AuthorizationError
    mock_client.execute_consequential_action = MagicMock(
        return_value={
            "executed": False,
            "status": "VERIFICATION_FAILED",
            "output": None,
        }
    )
    with pytest.raises(AuthorizationError, match="VERIFICATION_FAILED"):
        transfer_funds(amount_minor=5000)
    assert executed_locally == []

    # 4. Unconfigured global client -> must raise and not execute locally
    set_client(None)
    with pytest.raises(RuntimeError, match="Blocklog API key not configured"):
        transfer_funds(amount_minor=5000)
    assert executed_locally == []


def test_consequential_async_tool_fails_closed(mock_client):
    """Async @tool(consequential=True) must fail closed rather than bypassing gateway."""
    from blocklog.exceptions import AuthorizationError

    executed_locally = []

    @tool(consequential=True)
    async def async_transfer(amount_minor: int) -> dict:
        executed_locally.append(amount_minor)
        return {"transferred": amount_minor}

    with pytest.raises(AuthorizationError, match="async @tool"):
        asyncio.run(async_transfer(amount_minor=1000))
    assert executed_locally == []


def test_agent_decorator_class_inheritance_and_custom_constructor(mock_client):
    """Verify @agent on classes preserves custom __init__ args, metadata, and subclassing."""

    @agent(name="base-agent")
    class BaseAgent:
        def __init__(self, model: str, *, temperature: float = 0.0) -> None:
            """Base constructor docstring."""
            self.model = model
            self.temperature = temperature

        def run(self) -> str:
            return f"{self.model}:{self.temperature}"

    class ChildAgent(BaseAgent):
        def __init__(self, model: str, role: str) -> None:
            super().__init__(model, temperature=0.5)
            self.role = role

    base = BaseAgent("gpt-4o", temperature=0.2)
    assert base.model == "gpt-4o"
    assert base.temperature == 0.2
    assert base.run() == "gpt-4o:0.2"
    assert BaseAgent.__init__.__doc__ == "Base constructor docstring."

    child = ChildAgent("claude", "analyst")
    assert child.model == "claude"
    assert child.temperature == 0.5
    assert child.role == "analyst"
    assert mock_client.event.call_count >= 2
