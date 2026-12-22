# Contributing to Blocklog Python SDK

Thank you for contributing to the **Blocklog Python SDK** (`blocklog`).

## Prerequisites

- Python `3.10+`
- `ruff`, `pytest`, `build`, `twine`

## Local Verification

Run these checks from `sdk/blocklog-python/` before opening a pull request:

```bash
pip install -e ".[dev]"
ruff check src/
python scripts/check_api_contract.py scripts/backend_route_snapshot.json
pytest tests/ -v
python -m build
twine check --strict dist/*
```

## Guidelines

- Keep `src/blocklog/py.typed` intact and maintain strict type annotations.
- Update `scripts/backend_route_snapshot.json` and `docs/api-reference.md` when adding or modifying API endpoints.
