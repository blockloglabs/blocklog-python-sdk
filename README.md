<div align="center">
  <h1>Official Python SDK for Blocklog</h1>
  <p><strong>Run AI agents in production.</strong></p>

  [![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
  ![CI](https://github.com/blockloglabs/blocklog-python-sdk/actions/workflows/ci.yml/badge.svg)
  [![PyPI Version](https://img.shields.io/pypi/v/blocklog)](https://pypi.org/project/blocklog/)
  [![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
  [![Documentation](https://img.shields.io/badge/docs-available-blue.svg)](docs/index.md)
</div>

---

Connect Python agents to Blocklog to register agents, record runtime activity, submit governed actions, and verify execution evidence offline. The SDK works alongside your application and its agent framework.

## Features

- **Verifiable Execution Evidence**: Capture consequential agent actions, issue authoritative cryptographic receipts, and export verifiable proof bundles (`CAPTURE → PROVE → VERIFY`).
- **Cryptographic Verification**: Ed25519 asymmetric execution receipt signing, RFC 6962 Merkle tree proofs, and standalone offline receipt verification without calling back to the backend.
- **Execution Governance**: Pre-flight authorization tokens, human-in-the-loop (HITL) approval gates, and deterministic token consumption.
- **Operations**: Discover registered agents, query execution and incident records, and deliver telemetry with bounded local buffering.
- **Integrations**: Auto-instrumentation for LangChain, LangGraph, OpenAI, and LiteLLM.

---

## Installation

The SDK requires **Python 3.10+**.
The LangChain, LangGraph and LiteLLM extras require Python 3.11+: on 3.10
they install nothing.

### pip

```bash
pip install blocklog
```

*(Optional)* Install with all integrations (LangChain, LangGraph, OpenAI, LiteLLM):

```bash
pip install blocklog[all]
```

### uv

```bash
uv pip install blocklog
```

### poetry

```bash
poetry add blocklog
```

---

## Submit a protected action

Set `BLOCKLOG_BASE_URL` ending in `/api/v1` and an agent-bound `BLOCKLOG_API_KEY`. Use a Control-enabled workspace with a matching policy and a trusted adapter for the named processor. Replace these example identifiers with the configured action.

```python
from blocklog import BlocklogClient

client = BlocklogClient.from_env()
result = client.execute_consequential_action(
    processor="internal-support", action_type="access.request",
    subject_reference="ticket-42", destination="reporting",
    idempotency_key="ticket-42-access-v1",
)
print(result["status"], result.get("execution_id"))
if result["status"] == "SUBMITTED":
    print(client.executions.get(result["execution_id"]).status)
```

Consumption queues a worker action. Local callbacks and consequential tool decorators fail closed to prevent duplicate effects. Migrate the provider call to a trusted adapter. Check the execution before retrying. Use a permitted operator credential to issue and export an eligible terminal receipt. Verify it separately with independently pinned keys and the standalone verifier.

For advanced tracing, Blocklog provides decorators (`@blocklog.agent`, `@blocklog.tool`) to automatically capture inputs and outputs within a shared execution context.

---

## Buffered telemetry and runtime controls

Both clients support explicit lifecycle management, bounded telemetry batching, an
optional SQLite spool, and agent registry access. See [the production guide](docs/production.md)
for delivery guarantees, permission requirements, and recovery.

## Authentication

Blocklog primarily authenticates using API Keys for server-to-server communication. For user-specific or dashboard actions, an Access Token is used.

### API Keys (Server-to-Server)

API keys are required to record logs, decisions, and traces. Set it via environment variable:

```bash
export BLOCKLOG_API_KEY="blk_..."
```

Then instantiate the client:

```python
from blocklog import BlocklogClient

# Automatically loads from BLOCKLOG_API_KEY
client = BlocklogClient()
```

### Access Tokens (User Context)

If you are interacting with team management or dashboard APIs on behalf of a specific user, provide an access token:

```python
client.set_access_token("user_access_token_here")
```

---

## Examples

### Human-in-the-Loop (HITL) Approval

When a policy requires a person, authorization returns an `approval_id` and no token. A
workspace owner or admin approves the request in the dashboard with a passkey. The agent
then sends the same action again with that ID.

```python
action = dict(
    processor="internal_ledger",
    action_type="write",
    amount_minor=1_500_000,
    currency="USD",
    idempotency_key="trade-42",
    subject_reference="account-7",
)
result = client.execution_gateway.authorize(**action)

# Later, after the reviewer approves:
result = client.execution_gateway.authorize(**action, approval_id=result["approval_id"])
```

### Cryptographic Verification

Verify that an agent's decision and its underlying evidence have not been tampered with.

```python
verification = client.verify.decision("dec_abc123")

if verification["status"] == "verified":
    print("Decision integrity mathematically proven.")
else:
    print("WARNING: Tampering detected!")
```

### Incident Management

Create an incident based on an anomalous trace and assign it to an investigator.

```python
incident = client.incidents.create(
    title="Unexpected SELL order for AAPL", trace_id="trace-xyz", severity="high"
)

incident.assign("alice@fund.com", notes="Please investigate this immediately.")
incident.resolve(summary="False positive - corrected upstream model weights.")
```

### Export Compliance Evidence

Generate a SOC2 compliance report scoped to a specific AI trace.

```python
report = client.compliance.generate(trace_id="trace-xyz", framework="SOC2")

# Create a secure shareable link valid for 24 hours
link = client.compliance.share(report["id"], expires_in=86400)
print(f"Compliance report available at: {link['share_url']}")
```

---

## SDK Architecture

The SDK is organized into intuitive, domain-specific resource layers accessible directly from the `BlocklogClient`:

- `client.decisions`: Manage AI decision records and evidence timelines.
- `client.approval`: Human-in-the-Loop (HITL) workflow management.
- `client.incidents`: Incident response lifecycle (assign, annotate, resolve).
- `client.replay`: Forensic replay sessions and root-cause analysis.
- `client.compliance`: Compliance dashboard and report generation.
- `client.verify`: Cryptographic verification of logs and batches.
- `client.traces`: Query trace and session execution paths.
- `client.teams`: Manage organizations, users, and SLA rules.
- `client.auth`: User signups and authentication flows.

For modern asynchronous applications (e.g., FastAPI), use `AsyncBlocklogClient` which provides the exact same architecture but with `async/await` semantics.

---

## Error Handling

The SDK raises specific typed exceptions (inheriting from `BlocklogError`) mapped to underlying HTTP status codes, allowing you to gracefully handle failures.

```python
from blocklog.exceptions import (
    BlocklogError,
    AuthenticationError,
    RateLimitError,
    ValidationError,
)

try:
    client.decisions.get("invalid_id")
except AuthenticationError:
    print("Invalid API Key provided.")
except RateLimitError:
    print("Throttled by Blocklog backend. Backing off.")
except ValidationError as e:
    print(f"Malformed request data: {e}")
except BlocklogError as e:
    print(f"An unexpected error occurred: {e}")
```

---

## Configuration

You can customize the SDK's behavior using the `BlocklogConfig` object or via environment variables:

| Environment Variable | Description | Default |
|----------------------|-------------|---------|
| `BLOCKLOG_API_KEY` | Your Blocklog API key | `""` |
| `BLOCKLOG_BASE_URL` | API base URL | `https://api.blocklogsecurity.com/api/v1` |
| `BLOCKLOG_TIMEOUT` | Request timeout in seconds | `10` |
| `BLOCKLOG_MAX_RETRIES` | Max exponential backoff retries | `3` |
| `BLOCKLOG_BATCH_SIZE` | Telemetry event batch size | `100` |
| `BLOCKLOG_FLUSH_INTERVAL` | Batch flush interval in seconds | `2` |
| `BLOCKLOG_SDK_SIGNING_KEY` | Optional seed key for Ed25519 signing | `""` |

---

## Why Use the Python SDK?

While you could interact with the Blocklog API using raw HTTP requests, the SDK provides significant developer experience improvements:

1. **Context Propagation**: Leveraging `contextvars`, the SDK automatically propagates `trace_id` and `session_id` across your application boundaries without passing variables manually.
2. **Background Batching**: High-volume telemetry (logs, tool inputs) are safely buffered in-memory and asynchronously flushed to prevent blocking your application's critical path.
3. **Resilience**: Built-in exponential backoff and automatic retry logic for transient network failures.
4. **Auto-Instrumentation**: One-line integrations to automatically trace LangChain, LangGraph, OpenAI SDK, and LiteLLM executions.
5. **Ed25519 Signing**: The SDK handles the cryptographic signing of payloads natively when `BLOCKLOG_SDK_SIGNING_KEY` is provided.

---

## API Coverage

The SDK implements comprehensive support for the Blocklog REST API:

- ✅ **Decisions** (`create`, `list`, `get`, `timeline`, `evidence`)
- ✅ **Approvals** (`request`, `reject`, `escalate`, `audit_trail`)
- ✅ **Incidents** (`create`, `assign`, `resolve`, `close`, `report`, `annotate`)
- ✅ **Forensics & Replay** (`create`, `timeline`, `root_cause`, `causal_graph`, `counterfactual`, `compare`)
- ✅ **Compliance** (`generate`, `list`, `dashboard`, `share`, `export`)
- ✅ **Verification** (`log`, `batch`, `decision`)
- ✅ **Teams & Auth** (`signup`, `login`, `teams.list`, `teams.update`)

---

## Development & Testing

We welcome contributions to the Blocklog Python SDK!

1. Clone the repository.
2. Install the package in editable mode with development dependencies:

```bash
pip install -e ".[dev]"
```

3. Run the test suite using `pytest`:

```bash
pytest tests/ -v
```

---

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

## Provider reconciliation

Use `client.executions.reconciliation(execution_id)` with a workspace owner or admin API key.
Keep operator credentials outside agents. The read-only endpoint
`GET /api/v1/executions/{execution_id}/reconciliation` reports dispatch and
recovery separately. An agent key gets HTTP 403. A missing execution or
dispatch gets HTTP 404.

Check `execution_status` for the outcome. A `resolved` lookup can report
failure or interruption. Neither `not_required` nor a provider handoff
establishes success. While `pending` or `looking_up`, allow recovery to
continue. Escalate `manual_review` to an operator with access to provider
records. Never repeat an action because its outcome is unknown.

### Governed model calls

Use the same registered agent credential that created the active execution. Keep the UUID for history lookup after a timeout. The sync and async APIs use identical request types.

```python
from uuid import uuid4
from blocklog.api.model_gateway import InferenceRequest

routes = client.models.list()
request = InferenceRequest(request_id=uuid4(), execution_id=execution_id,
                           profile="local-embed", operation="embed", input="Synthetic text")
result = client.models.infer(request)
attempts = client.models.history(request.request_id)
```

The operator must configure the profile. Calls use complete responses. With an async client, await each method. No fallback is requested unless you pass fallback_profiles. Inspect history before taking any action after an uncertain response.
