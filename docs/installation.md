# Installation

## Requirements

Python 3.10 or newer. The LangChain, LangGraph and LiteLLM extras require
Python 3.11 or newer: on 3.10 they install nothing.

## Install

```bash
pip install blocklog
```

## Verify

```python
import blocklog

print(blocklog.__version__)  # 0.3.0
```

## Development

```bash
git clone https://github.com/blockloglabs/blocklog-python.git
cd blocklog-python
pip install -e ".[dev]"
```