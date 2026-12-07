"""
Comprehensive cryptographic signing and security remediation tests for Python SDK.

Validates:
- Authoritative Ed25519 digital signing
- Strict rejection of default/hard-coded keys
- Key format validation (hex, bytes, base64, PEM)
- Key generation and provisioning
- Tamper detection
- Strict separation of HMAC-SHA256
- Canonical JSON and NFC normalization
"""

import base64
import json
import os
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from blocklog.signing.canonical import canonical_encode
from blocklog.signing.ed25519 import (
    generate_keypair,
    hash_sign,
    load_ed25519_private_key,
    load_ed25519_public_key,
    sign_ed25519,
    sign_hmac_sha256,
    verify_ed25519,
)


def test_generate_keypair_returns_valid_hex_keys():
    priv_hex, pub_hex = generate_keypair()
    assert len(priv_hex) == 64
    assert len(pub_hex) == 64
    assert all(c in "0123456789abcdef" for c in priv_hex)
    assert all(c in "0123456789abcdef" for c in pub_hex)

    # Validate that keys can be loaded
    priv = load_ed25519_private_key(priv_hex)
    pub = load_ed25519_public_key(pub_hex)
    assert priv is not None
    assert pub is not None


def test_load_ed25519_private_key_formats():
    priv_hex, _pub_hex = generate_keypair()
    raw_bytes = bytes.fromhex(priv_hex)
    b64_str = base64.b64encode(raw_bytes).decode("ascii")
    priv_obj = ed25519.Ed25519PrivateKey.from_private_bytes(raw_bytes)
    pem_bytes = priv_obj.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pem_str = pem_bytes.decode("ascii")

    # 1. Hex
    k1 = load_ed25519_private_key(priv_hex)
    # 2. Hex with 0x prefix
    k2 = load_ed25519_private_key(f"0x{priv_hex}")
    # 3. Raw 32 bytes
    k3 = load_ed25519_private_key(raw_bytes)
    # 4. Base64
    k4 = load_ed25519_private_key(b64_str)
    # 5. PEM bytes & str
    k5 = load_ed25519_private_key(pem_bytes)
    k6 = load_ed25519_private_key(pem_str)
    # 6. Existing object
    k7 = load_ed25519_private_key(priv_obj)

    # All should sign identically
    msg = {"test": "payload", "amount": 100}
    sig1 = sign_ed25519(msg, k1)
    sig2 = sign_ed25519(msg, k2)
    sig3 = sign_ed25519(msg, k3)
    sig4 = sign_ed25519(msg, k4)
    sig5 = sign_ed25519(msg, k5)
    sig6 = sign_ed25519(msg, k6)
    sig7 = sign_ed25519(msg, k7)

    assert sig1 == sig2 == sig3 == sig4 == sig5 == sig6 == sig7
    assert len(sig1) == 128  # 64-byte Ed25519 signature in hex


def test_rejection_of_missing_or_default_keys():
    """Verify that empty or None keys raise ValueError and never fall back to insecure defaults."""
    with pytest.raises(
        ValueError, match="Hard-coded default signing keys are strictly prohibited"
    ):
        load_ed25519_private_key(None)

    with pytest.raises(
        ValueError, match="Hard-coded default signing keys are strictly prohibited"
    ):
        load_ed25519_private_key("")

    with pytest.raises(
        ValueError, match="Hard-coded default signing keys are strictly prohibited"
    ):
        hash_sign({"data": 123}, private_key=None)

    with pytest.raises(
        ValueError, match="Hard-coded default signing keys are strictly prohibited"
    ):
        hash_sign({"data": 123}, private_key="")


def test_rejection_of_malformed_keys():
    """Verify malformed keys are rejected with clear error messages."""
    with pytest.raises(ValueError, match="Invalid Ed25519 private key format"):
        load_ed25519_private_key("short_key")

    with pytest.raises(ValueError, match="Invalid Ed25519 private key format"):
        load_ed25519_private_key("g" * 64)  # non-hex chars

    with pytest.raises(ValueError, match="Invalid Ed25519 private key byte length"):
        load_ed25519_private_key(b"too_short")


def test_ed25519_sign_and_verify_roundtrip():
    priv_hex, pub_hex = generate_keypair()
    payload = {
        "event_type": "consequential.refund",
        "action": "refund",
        "amount": 5000,
        "currency": "USD",
        "timestamp": "2026-11-02T12:00:00Z",
    }

    sig_hex = sign_ed25519(payload, priv_hex)
    assert len(sig_hex) == 128

    # Independent verification
    is_valid = verify_ed25519(payload, sig_hex, pub_hex)
    assert is_valid is True


def test_ed25519_tamper_detection():
    priv_hex, pub_hex = generate_keypair()
    payload = {"account": "acct_123", "amount": 1000, "status": "APPROVED"}
    sig_hex = sign_ed25519(payload, priv_hex)

    # 1. Tamper payload field
    tampered_payload = {"account": "acct_123", "amount": 9999, "status": "APPROVED"}
    assert verify_ed25519(tampered_payload, sig_hex, pub_hex) is False

    # 2. Tamper status
    tampered_status = {"account": "acct_123", "amount": 1000, "status": "DENIED"}
    assert verify_ed25519(tampered_status, sig_hex, pub_hex) is False

    # 3. Tamper signature bytes
    corrupt_sig = "ff" + sig_hex[2:]
    assert verify_ed25519(payload, corrupt_sig, pub_hex) is False

    # 4. Different public key
    _, other_pub = generate_keypair()
    assert verify_ed25519(payload, sig_hex, other_pub) is False


def test_canonical_json_determinism_and_nfc():
    # Different key ordering
    dict_a = {"z": 1, "a": 2, "m": {"c": 3, "b": 4}}
    dict_b = {"a": 2, "m": {"b": 4, "c": 3}, "z": 1}

    bytes_a = canonical_encode(dict_a)
    bytes_b = canonical_encode(dict_b)

    assert bytes_a == bytes_b
    assert bytes_a == b'{"a":2,"m":{"b":4,"c":3},"z":1}'

    # Unicode NFC normalization
    # Composed: e with acute (\u00e9) vs Decomposed: e + combining acute (\u0065\u0301)
    str_composed = {"name": "\u00e9l\u00e8ve"}
    str_decomposed = {"name": "\u0065\u0301l\u00e8ve"}

    assert canonical_encode(str_composed) == canonical_encode(str_decomposed)


def test_workspace_canonical_vectors():
    path = os.environ.get("BLOCKLOG_CONFORMANCE_VECTORS")
    if not path:
        pytest.skip("set BLOCKLOG_CONFORMANCE_VECTORS to run workspace vectors")
    vectors = json.loads(Path(path).read_text(encoding="utf-8"))
    for vector in vectors:
        if vector["id"] == "malformed-json":
            with pytest.raises(json.JSONDecodeError):
                json.loads(vector["json"])
            continue
        payload = json.loads(vector["json"])
        if vector["expected"] is None:
            with pytest.raises(ValueError, match="duplicate keys"):
                canonical_encode(payload)
        else:
            assert canonical_encode(payload).decode("utf-8") == vector["expected"], vector["id"]


def test_hmac_sha256_strict_separation():
    """Verify HMAC is explicitly isolated and requires a secret key."""
    payload = {"internal": "event"}
    secret = "internal_auth_secret_key"

    sig = sign_hmac_sha256(payload, secret)
    assert len(sig) == 64  # SHA-256 hex is 64 chars

    with pytest.raises(ValueError, match="A secret key must be provided"):
        sign_hmac_sha256(payload, "")

    # hash_sign allows selecting hmac-sha256 explicitly
    sig2 = hash_sign(payload, private_key=secret, algorithm="hmac-sha256")
    assert sig == sig2


def test_canonical_json_rejects_non_string_keys_with_type_error():
    """Verify non-string dictionary keys raise TypeError."""
    with pytest.raises(TypeError, match="Canonical JSON object keys must be strings"):
        canonical_encode({1: "value"})

    with pytest.raises(TypeError, match="Canonical JSON object keys must be strings"):
        canonical_encode({"nested": {42: "value"}})


def test_rejection_of_invalid_base64_and_non_ed25519_keys():
    """Verify invalid base64, wrong-length keys, and non-Ed25519 PEM keys are rejected."""
    # 44-char invalid base64 (non-base64 characters)
    with pytest.raises(ValueError, match="Invalid Ed25519 private key format"):
        load_ed25519_private_key("!" * 44)

    with pytest.raises(ValueError, match="Invalid Ed25519 public key format"):
        load_ed25519_public_key("!" * 44)

    # URL-safe base64 32-byte keys should load cleanly
    priv_hex, pub_hex = generate_keypair()
    priv_urlsafe = (
        base64.urlsafe_b64encode(bytes.fromhex(priv_hex)).decode("ascii").rstrip("=")
    )
    pub_urlsafe = (
        base64.urlsafe_b64encode(bytes.fromhex(pub_hex)).decode("ascii").rstrip("=")
    )
    assert load_ed25519_private_key(priv_urlsafe) is not None
    assert load_ed25519_public_key(pub_urlsafe) is not None

    # RSA PEM key must be rejected as non-Ed25519
    from cryptography.hazmat.primitives.asymmetric import rsa

    rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_priv_pem = rsa_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    rsa_pub_pem = rsa_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    with pytest.raises(ValueError, match="expected Ed25519PrivateKey"):
        load_ed25519_private_key(rsa_priv_pem)
    with pytest.raises(ValueError, match="expected Ed25519PublicKey"):
        load_ed25519_public_key(rsa_pub_pem)
