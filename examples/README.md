# Blocklog Python SDK Examples

This directory contains example scripts demonstrating Blocklog SDK functionality.

## Quick Start

```bash
pip install blocklog
export BLOCKLOG_API_KEY="blk_..."
python examples/01_quickstart.py
```

## Example Scripts

| File | Description | Lines |
|------|-------------|-------|
| `01_quickstart.py` | Basic quickstart guide | ~100 |
| `02_stock_trading_agent.py` | Stock trading demo | ~400 |
| `03_multi_agent_workflow.py` | Multi-agent orchestration | ~500 |
| `04_team_management.py` | Team and project management | ~150 |
| `05_phase1_features.py` | Agent registry and execution status |

## Agent registry and execution status

Run `05_phase1_features.py` with a user access token in `BLOCKLOG_ACCESS_TOKEN`
and an execution-scoped key in `BLOCKLOG_API_KEY`. Set
`BLOCKLOG_EXAMPLE_AGENT_ID` and `BLOCKLOG_EXAMPLE_EXECUTION_ID` to existing
resources visible to those credentials.

## Advanced Examples

See the `advanced/` subdirectory for more complex examples:
- LangChain integration
- LangGraph workflows
- Batch processing
- Custom hooks
- Error handling patterns

## Running Examples

```bash
# Set your API key
export BLOCKLOG_API_KEY="your_api_key_here"

# Run an example
python examples/01_quickstart.py

# Or with poetry
poetry run python examples/02_stock_trading_agent.py
```

## Getting Help

- Documentation: `docs/index.md`
- API Reference: `docs/api-reference.md`
- Quickstart: `docs/quickstart.md`
