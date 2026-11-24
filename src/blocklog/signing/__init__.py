"""
blocklog.signing
~~~~~~~~~~~~~~~~
Authoritative signing and canonical serialization primitives for Blocklog.
"""

from blocklog.signing.canonical import canonical_encode, canonical_json, sha256_hex
from blocklog.signing.ed25519 import (
    generate_keypair,
    hash_sign,
    load_ed25519_private_key,
    load_ed25519_public_key,
    pseudo_sign,
    sign_ed25519,
    sign_hmac_sha256,
    verify_ed25519,
)

__all__ = [
    "canonical_encode",
    "canonical_json",
    "generate_keypair",
    "hash_sign",
    "load_ed25519_private_key",
    "load_ed25519_public_key",
    "pseudo_sign",
    "sha256_hex",
    "sign_ed25519",
    "sign_hmac_sha256",
    "verify_ed25519",
]
