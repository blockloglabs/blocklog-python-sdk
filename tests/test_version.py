"""The runtime version must match the packaged version that release tags are checked against."""
import re
from pathlib import Path

import blocklog


def test_runtime_version_matches_pyproject():
    pyproject = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
    declared = re.search(r'^version = "([^"]+)"$', pyproject, re.MULTILINE).group(1)
    assert blocklog.__version__ == declared
