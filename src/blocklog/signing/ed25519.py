"""
blocklog.signing.ed25519
~~~~~~~~~~~~~~~~~~~~~~~~
Authoritative Ed25519 asymmetric cryptographic signing and verification for Blocklog.

Conforms to RFC 8032 and the Blocklog protocol specification:
- Pure Ed25519 asymmetric key pairs for tamper-evident provenance and receipt signing.
- Strict key format validation (64-char hex, 32 raw bytes, base64, or PEM).
- No hard-coded fallback secrets or insecure default keys.
- Explicit HMAC-SHA256 support kept strictly isolated from asymmetric execution signing.
"""

from __future__ import annotations

import base64
import binascii
import hmac
from hashlib import sha256
from typing import Any

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from .canonical import canonical_encode


def _clean_key_string(key_str: str) -> str:
    cleaned = key_str.strip()
    if cleaned.lower().startswith("0x"):
        cleaned = cleaned[2:]
    return cleaned


def _decode_base64_32_bytes(cleaned: str) -> bytes | None:
    """Decode a base64 or URL-safe base64 string into exactly 32 raw bytes."""
    padding = "=" * (-len(cleaned) % 4)
    padded = cleaned + padding
    for altchars in (b"-_", None):
        try:
            decoded = (
                base64.b64decode(padded, altchars=altchars, validate=True)
                if altchars is not None
                else base64.b64decode(padded, validate=True)
            )
        except (binascii.Error, ValueError):
            continue
        if len(decoded) == 32:
            return decoded
    return None


def load_ed25519_private_key(
    key: str | bytes | ed25519.Ed25519PrivateKey,
) -> ed25519.Ed25519PrivateKey:
    """Validate and load an Ed25519 private key.

    Supported formats:
    - Existing cryptography.hazmat.primitives.asymmetric.ed25519.Ed25519PrivateKey instance
    - 64-character hexadecimal string (32-byte seed, with or without 0x prefix)
    - 32 raw bytes
    - Base64 / URL-safe base64 encoded 32-byte seed
    - PKCS#8 PEM encoded private key (e.g. -----BEGIN PRIVATE KEY-----)

    Raises
    ------
    ValueError
        If the key is missing, empty, or not a valid Ed25519 private key.
    """
    if key is None or (isinstance(key, (str, bytes)) and len(key) == 0):
        raise ValueError(
            "An Ed25519 private key must be provided. Hard-coded default signing keys are strictly prohibited."
        )

    if isinstance(key, ed25519.Ed25519PrivateKey):
        return key

    if isinstance(key, bytes):
        if len(key) == 32:
            return ed25519.Ed25519PrivateKey.from_private_bytes(key)
        # Check if bytes are ASCII hex
        if len(key) == 64:
            try:
                raw = bytes.fromhex(key.decode("ascii"))
                return ed25519.Ed25519PrivateKey.from_private_bytes(raw)
            except (ValueError, UnicodeDecodeError):
                pass
        # Check if bytes are PEM
        if b"BEGIN" in key:
            try:
                loaded = serialization.load_pem_private_key(key, password=None)
            except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
                raise ValueError(f"Failed to load PEM private key: {exc}") from exc
            if isinstance(loaded, ed25519.Ed25519PrivateKey):
                return loaded
            raise ValueError(
                f"PEM key is {type(loaded).__name__}, expected Ed25519PrivateKey."
            )
        raise ValueError(
            f"Invalid Ed25519 private key byte length: {len(key)} bytes (expected 32)."
        )

    if isinstance(key, str):
        cleaned = _clean_key_string(key)
        # PEM format
        if "BEGIN" in cleaned:
            try:
                loaded = serialization.load_pem_private_key(
                    cleaned.encode("utf-8"), password=None
                )
            except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
                raise ValueError(f"Failed to load PEM private key: {exc}") from exc
            if isinstance(loaded, ed25519.Ed25519PrivateKey):
                return loaded
            raise ValueError(
                f"PEM key is {type(loaded).__name__}, expected Ed25519PrivateKey."
            )

        # 64 hex characters -> 32 bytes
        if len(cleaned) == 64 and all(c in "0123456789abcdefABCDEF" for c in cleaned):
            try:
                return ed25519.Ed25519PrivateKey.from_private_bytes(
                    bytes.fromhex(cleaned)
                )
            except ValueError as exc:
                raise ValueError(f"Invalid hex Ed25519 private key: {exc}") from exc

        # Base64 decode attempt (32 bytes = 43 or 44 base64 chars)
        if len(cleaned) in (43, 44):
            decoded = _decode_base64_32_bytes(cleaned)
            if decoded is not None:
                return ed25519.Ed25519PrivateKey.from_private_bytes(decoded)

        raise ValueError(
            f"Invalid Ed25519 private key format. Expected 64-character hex, 32-byte raw bytes, base64, or PEM; received string of length {len(key)}."
        )

    raise ValueError(f"Unsupported key type: {type(key).__name__}")


def load_ed25519_public_key(
    key: str | bytes | ed25519.Ed25519PublicKey,
) -> ed25519.Ed25519PublicKey:
    """Validate and load an Ed25519 public key.

    Supported formats:
    - Existing cryptography.hazmat.primitives.asymmetric.ed25519.Ed25519PublicKey instance
    - 64-character hexadecimal string (32-byte public key)
    - 32 raw bytes
    - Base64 / URL-safe base64 encoded 32-byte public key
    - SubjectPublicKeyInfo PEM format (-----BEGIN PUBLIC KEY-----)
    """
    if key is None or (isinstance(key, (str, bytes)) and len(key) == 0):
        raise ValueError("An Ed25519 public key must be provided.")

    if isinstance(key, ed25519.Ed25519PublicKey):
        return key

    if isinstance(key, bytes):
        if len(key) == 32:
            return ed25519.Ed25519PublicKey.from_public_bytes(key)
        if b"BEGIN" in key:
            try:
                loaded = serialization.load_pem_public_key(key)
            except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
                raise ValueError(f"Failed to load PEM public key: {exc}") from exc
            if isinstance(loaded, ed25519.Ed25519PublicKey):
                return loaded
            raise ValueError(
                f"PEM key is {type(loaded).__name__}, expected Ed25519PublicKey."
            )
        raise ValueError(
            f"Invalid Ed25519 public key byte length: {len(key)} bytes (expected 32)."
        )

    if isinstance(key, str):
        cleaned = _clean_key_string(key)
        if "BEGIN" in cleaned:
            try:
                loaded = serialization.load_pem_public_key(cleaned.encode("utf-8"))
            except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
                raise ValueError(f"Failed to load PEM public key: {exc}") from exc
            if isinstance(loaded, ed25519.Ed25519PublicKey):
                return loaded
            raise ValueError(
                f"PEM key is {type(loaded).__name__}, expected Ed25519PublicKey."
            )

        if len(cleaned) == 64 and all(c in "0123456789abcdefABCDEF" for c in cleaned):
            try:
                return ed25519.Ed25519PublicKey.from_public_bytes(
                    bytes.fromhex(cleaned)
                )
            except ValueError as exc:
                raise ValueError(f"Invalid hex Ed25519 public key: {exc}") from exc

        if len(cleaned) in (43, 44):
            decoded = _decode_base64_32_bytes(cleaned)
            if decoded is not None:
                return ed25519.Ed25519PublicKey.from_public_bytes(decoded)

        raise ValueError(
            f"Invalid Ed25519 public key format. Expected 64-character hex, 32-byte raw bytes, base64, or PEM; received string of length {len(key)}."
        )

    raise ValueError(f"Unsupported key type: {type(key).__name__}")


def generate_keypair() -> tuple[str, str]:
    """Generate a fresh Ed25519 keypair for secure provisioning.

    Returns
    -------
    tuple[str, str]
        (private_key_hex, public_key_hex), both 64-character lowercase hex strings.
    """
    private_key = ed25519.Ed25519PrivateKey.generate()
    priv_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return priv_bytes.hex(), pub_bytes.hex()


def sign_ed25519(
    payload: dict[str, Any] | bytes | str,
    private_key: str | bytes | ed25519.Ed25519PrivateKey,
    key_id: str | None = None,
) -> str:
    """Generate an authoritative Ed25519 digital signature over canonical payload bytes.

    Parameters
    ----------
    payload:
        Dictionary, JSON string, or bytes to sign. Dictionaries are canonically
        serialized with NFC normalization and sorted keys.
    private_key:
        The Ed25519 private key (hex, bytes, base64, or PEM).
    key_id:
        Optional key identifier for key rotation tracking.

    Returns
    -------
    str
        Hexadecimal-encoded Ed25519 signature (128 characters / 64 bytes).
    """
    priv = load_ed25519_private_key(private_key)
    if isinstance(payload, bytes):
        message = payload
    elif isinstance(payload, str):
        message = payload.encode("utf-8")
    else:
        message = canonical_encode(payload)

    signature = priv.sign(message)
    return signature.hex()


def verify_ed25519(
    payload: dict[str, Any] | bytes | str,
    signature: str | bytes,
    public_key: str | bytes | ed25519.Ed25519PublicKey,
) -> bool:
    """Independently verify an Ed25519 digital signature over canonical payload bytes.

    Parameters
    ----------
    payload:
        The payload that was signed.
    signature:
        Hex-encoded string or raw 64-byte signature.
    public_key:
        The Ed25519 public key.

    Returns
    -------
    bool
        True if the signature is cryptographically valid, False otherwise.
    """
    pub = load_ed25519_public_key(public_key)
    if isinstance(payload, bytes):
        message = payload
    elif isinstance(payload, str):
        message = payload.encode("utf-8")
    else:
        message = canonical_encode(payload)

    if isinstance(signature, str):
        clean_sig = _clean_key_string(signature)
        if len(clean_sig) == 128:
            sig_bytes = bytes.fromhex(clean_sig)
        else:
            padding = "=" * (-len(clean_sig) % 4)
            sig_bytes = base64.b64decode(clean_sig + padding)
    else:
        sig_bytes = signature

    if len(sig_bytes) != 64:
        raise ValueError(
            f"Invalid Ed25519 signature length: {len(sig_bytes)} bytes (expected 64)."
        )

    try:
        pub.verify(sig_bytes, message)
        return True
    except InvalidSignature:
        return False


def sign_hmac_sha256(
    payload: dict[str, Any] | bytes | str, secret_key: str | bytes
) -> str:
    """Generate an HMAC-SHA256 signature for internal symmetric authentication.

    Note: Kept explicitly separate from asymmetric Ed25519 receipt signing.
    Requires an explicit non-empty secret key.
    """
    if not secret_key:
        raise ValueError("A secret key must be provided for HMAC-SHA256 signing.")
    key_bytes = (
        secret_key.encode("utf-8") if isinstance(secret_key, str) else secret_key
    )
    if isinstance(payload, bytes):
        message = payload
    elif isinstance(payload, str):
        message = payload.encode("utf-8")
    else:
        message = canonical_encode(payload)
    return hmac.new(key_bytes, message, sha256).hexdigest()


def hash_sign(
    payload: dict,
    private_key: str | bytes | None = None,
    algorithm: str = "ed25519",
    key_id: str | None = None,
) -> str:
    """Canonical signing interface for Blocklog payloads.

    Defaults to Ed25519 asymmetric digital signatures.
    Strictly forbids hard-coded default keys.
    """
    if private_key is None or (
        isinstance(private_key, (str, bytes)) and len(private_key) == 0
    ):
        raise ValueError(
            "A private signing key must be explicitly provided. Hard-coded default signing keys are strictly prohibited."
        )

    norm_alg = algorithm.lower().strip()
    if norm_alg in ("ed25519", "ed25519-sha512"):
        return sign_ed25519(payload, private_key, key_id=key_id)
    elif norm_alg in ("hmac-sha256", "hmac"):
        return sign_hmac_sha256(payload, private_key)
    else:
        raise ValueError(
            f"Unsupported signing algorithm: {algorithm}. Supported algorithms: ed25519, hmac-sha256."
        )


pseudo_sign = hash_sign  # backward compat alias
