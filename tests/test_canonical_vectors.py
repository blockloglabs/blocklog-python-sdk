"""Shared canonical JSON v1 corpus; the Python encoder is the reference profile."""
import json
from pathlib import Path

import pytest

from blocklog.signing.canonical import canonical_encode

VECTORS = json.loads((Path(__file__).parent / "canonical-v1-vectors.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("vector", VECTORS, ids=[v["id"] for v in VECTORS])
def test_shared_canonical_vector(vector):
    if vector["expected"] is None:
        with pytest.raises(ValueError):
            canonical_encode(json.loads(vector["json"]))
    else:
        assert canonical_encode(json.loads(vector["json"])).decode("utf-8") == vector["expected"]
