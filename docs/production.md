# Production Best Practices

Deploying Blocklog to production requires securing your API keys, managing secrets, and ensuring sensitive data is not leaked.

## Environment Variables and Secrets

Never hardcode your `BLOCKLOG_API_KEY` or `BLOCKLOG_SDK_SIGNING_KEY` directly in your Python code.

1. **API Key:** Use the `BLOCKLOG_API_KEY` environment variable.
2. **Signing Key:** If you are enabling cryptographic guarantees, use the `BLOCKLOG_SDK_SIGNING_KEY` environment variable to securely load your Ed25519 private key.

```bash
# Example .env or CI/CD secrets configuration
export BLOCKLOG_API_KEY="blk_live_..."
export BLOCKLOG_SDK_SIGNING_KEY="ed25519_..."
```

By doing this, your initialization code remains clean and environment-agnostic:
```python
import blocklog

# Automatically picks up environment variables
blocklog.init()
```

## PII Redaction and Middleware Hooks

If your agents process Personally Identifiable Information (PII) or secrets, you must prevent them from being sent to Blocklog.

You can use the `.add_hook()` method on the BlocklogClient to define a middleware that sanitizes every outbound event payload.

```python
import blocklog

client = blocklog.init()


def pii_redactor(payload: dict) -> dict:
    """A middleware hook to redact sensitive keys."""
    # Example logic: redact any value in the payload that might be a password
    if "data" in payload and isinstance(payload["data"], dict):
        if "password" in payload["data"]:
            payload["data"]["password"] = "[REDACTED]"

    return payload


# Register the hook
client.add_hook(pii_redactor)
```

## Retry and Timeout Configuration

In production, ensure your network operations are tuned to your infrastructure's requirements. If your agents run in strict serverless environments (like AWS Lambda or Vercel Edge functions), you might need to lower timeouts to prevent hanging functions.

```python
blocklog.init(
    timeout=5.0,  # Fail fast instead of waiting 10s
    max_retries=1,  # Reduce retries to prevent blocking lambda execution
)
```

## Deployment Recommendations

- **Serverless/Lambda**: Be aware that background buffer flushing might be suspended when a lambda goes to sleep. Explicitly call `client.flush()` at the end of your handler if necessary to ensure all events are sent before the environment is frozen.
- **Docker/Kubernetes**: Set `BLOCKLOG_BATCH_SIZE=100` and let the background buffering handle ingestion seamlessly.

## Local telemetry delivery

Use `event()` or `record_event()` for an immediate submission. Use `enqueue()`
to keep a stable serialized event until the configured batch threshold, and call
`flush()` at controlled checkpoints and before closing a worker.

```python
from blocklog import BlocklogClient, BlocklogConfig

config = BlocklogConfig(
    event_queue_path="/var/lib/my-agent/blocklog.sqlite3",
    event_redact_fields={"authorization", "api_key", "messages"},
)
with BlocklogClient(config) as client:
    client.enqueue("custom.agent_ready", {"environment": "production"})
    client.flush()
```

The SDK creates a private immediate parent directory when its parent already
exists. Existing spools and directories must be private and worker-owned.
The in-memory queue is the default. SQLite commits each enqueue and can replay
after restart. Default SQLite payloads are plaintext. For sensitive telemetry,
set `event_queue_encryption_key` to an externally managed Fernet key. Use
a new spool when changing its protection mode. Store backups and keys separately.

Set `event_queue_agent_scope=True` on a new encrypted spool to recover after
agent API-key rotation. Call `bind_event_queue()` with a currently authorized
agent API key before access. Bindings use the backend tenant, registered agent,
environment, and endpoint. Reopen with the replacement key and bind again
before flushing. The old signing identity is a separate trust decision for
already signed records. Default credential-bound spools require their original
credential.

The default queue holds at most 1,000 records and 16 MiB of encoded payload.
SQLite indexes, pages and journals use additional disk space. SQLite retains
high-water allocations for reuse. The filesystem should enforce the operational
disk quota. The SQLite worker can return a queue error after 250 ms of lock
contention. Multiple local processes can read and submit the same pending record.
Every replay carries the original event key and encoded content. Backend
deduplication is scoped to the tenant and applies during its retention window.
A response acknowledges every record in the submitted batch before the
client removes it. An interrupted request, invalid acknowledgment, or cancellation
can cause a retry to reach the server after it has already accepted the event.
An async SQLite transaction may finish committing after its waiter is cancelled.

If SQLite cannot commit an enqueue because the spool volume is full, the SDK
raises `EventQueueError`. Free space before retrying the failed event. On a
disposable full volume, a restarted client recovered and flushed the earlier
encrypted event after space was freed.

A full queue raises `EventQueueError`. Flush retries occur when the caller invokes
`flush()` again or a later successful enqueue triggers a threshold flush.
When the backend refuses a batch because of one event (409 for a reused
idempotency key, 400 or 422 for invalid data, 413), the client resends that
batch one event at a time with the same keys. Events already stored deduplicate,
the others are delivered, and the refused event moves to the dead-letter queue
with the reason (`rejected: 409: ...`). Network, 5xx, 429 and authentication
errors never dead-letter events; they stay queued. Opt-in
`event_queue_retention_seconds` quarantines expired rows and keeps them within
the quota. Inspect counts with `queue_health()`, reasons with `dead_letters()`,
and use `requeue_dead_letter()` or `discard_dead_letter()` as appropriate. A logical discard does not securely erase disk blocks or backups.
A corrupt record stops delivery pending operator recovery. Queued events are
flushed every `flush_interval` seconds (default 2) from a background thread or
task. Create a new client after forking; a forked child never delivers or
closes its parent's queue. `close()`, `aclose()` and the context managers stop
the timer and deliver queued events for at most `close_timeout` seconds (default
5) before closing the HTTP pool. They return `{"ok", "pending", "error"}` and log
a warning when events remain: a SQLite spool keeps them for the next client; an
in-memory queue loses them when the process exits.

The field filter replaces exact, case-sensitive names recursively in event
`data` and `agent_metadata`, after middleware and before signing or queueing.
Select those fields for each integration and use a hook for application-specific
collection rules. Receipt verification operates on the server-issued signed
artifact and is independent of these telemetry filters.

## Execution and verification boundaries

Gateway authorization, token verification, and token consumption precede managed
dispatch. A submitted action can still be pending, rejected, cancelled, or
ambiguous at the provider. Query the backend execution state for the worker
outcome. Issue a receipt when the backend declares the execution eligible.
Verify the receipt against independently distributed trust material. The
independent verifier supports additional witness and counterparty trust profiles.

The legacy SDK envelope signing option currently uses a different wire contract
from backend client attestation. Use the separate authoritative execution
receipt workflow for independently verifiable production evidence.
