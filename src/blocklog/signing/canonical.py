"""
blocklog.signing.canonical
~~~~~~~~~~~~~~~~~~~~~~~~~~
Canonical JSON encoding and hashing according to the Blocklog protocol specification.
Zero external dependencies, RFC 8785 and Unicode NFC conformant.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from typing import Any


def nfc_normalize(obj: Any) -> Any:
    """Recursively apply Unicode NFC normalization to all string values."""
    if isinstance(obj, str):
        return unicodedata.normalize("NFC", obj)
    if isinstance(obj, dict):
        normalized = {}
        for key, value in obj.items():
            if not isinstance(key, str):
                raise TypeError("Canonical JSON object keys must be strings")
            normalized_key = nfc_normalize(key)
            if normalized_key in normalized:
                raise ValueError(
                    "Canonical JSON contains duplicate keys after NFC normalization"
                )
            normalized[normalized_key] = nfc_normalize(value)
        return normalized
    if isinstance(obj, list):
        return [nfc_normalize(item) for item in obj]
    return obj


def canonical_encode(obj: Any) -> bytes:
    """Produce canonical UTF-8 bytes for a JSON-serializable structure.

    Rules:
    - Recursively NFC-normalized strings
    - Sorted keys by UTF-8 byte order
    - Compact separators (',', ':')
    - Explicit null preserved
    - Empty collections preserved
    """
    normalized = nfc_normalize(obj)
    canonical_str = json.dumps(
        normalized,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return canonical_str.encode("utf-8")


def canonical_json(payload: dict | Any) -> bytes:
    """Backward-compatible alias for canonical_encode."""
    return canonical_encode(payload)


def sha256_hex(data: bytes | str) -> str:
    """Compute SHA-256 hex string."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()
