"""Phase 5: examples and docs must not report an unknown verification result
as verified.

examples/02_stock_trading_agent.py printed
``result.get('status', 'verified')``: a response without a status (an error
body, or an older server) was shown as verified.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERIFIED_DEFAULT = re.compile(r"""\.get\(\s*['"](status|verified)['"]\s*,\s*(['"]verified['"]|True)\s*\)""", re.IGNORECASE)


def test_no_sample_defaults_verification_to_verified():
    offenders = [
        f"{path.relative_to(ROOT)}:{number}"
        for path in [*ROOT.glob("examples/**/*.py"), *ROOT.glob("docs/**/*.md"), ROOT / "README.md"]
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if VERIFIED_DEFAULT.search(line)
    ]
    assert offenders == []
