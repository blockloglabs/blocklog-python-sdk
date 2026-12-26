"""
Receipt Verifier Module

Provides standalone cryptographic verification for Blocklog execution receipts,
transparency checkpoints, and witness attestations.
Zero external server/network requirements — pure local verification.
"""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import importlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import ed25519

from blocklog.signing.canonical import canonical_encode, sha256_hex

_MAX_RECEIPT_JSON_BYTES = 16 * 1024 * 1024

_ATTACHED_FIELDS = {
    "metadata",
    "created_at",
    "updated_at",
    "merkle_root",
    "merkle_proof",
    "transparency_checkpoint",
    "transparency_proof",
    "witness_attestations",
    "counterparty_attestations",
}


# Proof fields that are unsigned but bound to the signed artifact and checked on their own.
_MERKLE_FIELDS = frozenset({"merkle_root", "merkle_proof"})
_TRANSPARENCY_FIELDS = frozenset({
    "transparency_checkpoint", "transparency_proof", "witness_attestations", "counterparty_attestations",
})
# Excluded from the signed bytes of receipts before version 1.0 (json_serialize_for_verification).
_LEGACY_UNSIGNED = frozenset({
    "metadata", "created_at", "updated_at", "signature_timestamp", "signer_identity", "signing_algorithm",
})


def unsigned_fields(receipt: dict[str, Any], *, checked: frozenset[str] = frozenset()) -> list[str]:
    """Top-level fields present in *receipt* that its signature does not cover.

    Fields in *checked* were verified separately (Merkle or transparency proofs
    bound to the signed artifact) and are not listed.
    """
    if receipt.get("version") == "1.0":
        excluded = frozenset(_ATTACHED_FIELDS | {"attestations"})
    else:
        excluded = _LEGACY_UNSIGNED
    return sorted(key for key in receipt if key in excluded and key not in checked)


def _warn_unsigned(result: VerificationResult, receipt: dict[str, Any], checked: frozenset[str]) -> None:
    fields = unsigned_fields(receipt, checked=checked)
    result.unsigned_fields = fields
    if fields:
        result.add_warning(
            "Not covered by the receipt signature: " + ", ".join(fields)
            + ". These values are not authenticated; do not rely on them."
        )


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate JSON key: {key!r}")
        obj[key] = value
    return obj


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def _signed_payload(receipt: dict[str, Any]) -> dict[str, Any]:
    payload = copy.deepcopy(
        {
            key: value
            for key, value in receipt.items()
            if key not in _ATTACHED_FIELDS and key not in {"signature", "attestations"}
        }
    )
    if isinstance(payload.get("signing"), dict):
        payload["signing"].pop("signature", None)
    return payload


def _merkle_digest(value: Any) -> bytes:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise ValueError("Merkle hashes must be SHA-256 hex digests")
    return bytes.fromhex(value)


def _verify_bound_merkle(
    receipt: dict[str, Any], proof: dict[str, Any], root: str
) -> None:
    artifact = {
        key: value for key, value in receipt.items() if key not in _ATTACHED_FIELDS
    }
    current = hashlib.sha256(b"\x00" + canonical_encode(artifact)).digest()
    if _merkle_digest(proof.get("leaf_hash")) != current:
        raise ValueError("Merkle leaf does not commit to the signed receipt")
    index, size = proof.get("leaf_index", 0), proof.get("tree_size", 1)
    if type(index) is not int or type(size) is not int or not 0 <= index < size:
        raise ValueError("Invalid Merkle leaf index or tree size")

    directions = []
    while size > 1:
        split = 1 << ((size - 1).bit_length() - 1)
        if index < split:
            directions.append("right")
            size = split
        else:
            directions.append("left")
            index -= split
            size -= split
    steps = proof.get("steps", proof.get("sibling_hashes", []))
    if not isinstance(steps, list) or len(steps) != len(directions):
        raise ValueError("Invalid Merkle proof path length")
    for direction, step in zip(reversed(directions), steps):
        if isinstance(step, dict):
            if step.get("position", step.get("direction")) != direction:
                raise ValueError("Invalid Merkle proof path direction")
            step = step.get("hash")
        sibling = _merkle_digest(step)
        children = current + sibling if direction == "right" else sibling + current
        current = hashlib.sha256(b"\x01" + children).digest()
    if current != _merkle_digest(root):
        raise ValueError("Merkle proof root mismatch")


@dataclass
class VerificationResult:
    """Result of receipt verification."""

    successful: bool = False
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    receipt_id: str | None = None
    verified_at: str | None = None
    checks: list[dict[str, Any]] = field(default_factory=list)
    # Fields present in the receipt that the signature does not cover.
    unsigned_fields: list[str] = field(default_factory=list)

    def add_error(self, message: str) -> VerificationResult:
        self.errors.append(message)
        self.successful = False
        return self

    def add_warning(self, message: str) -> VerificationResult:
        self.warnings.append(message)
        return self

    def add_check(
        self, name: str, passed: bool, detail: str | None = None
    ) -> VerificationResult:
        self.checks.append({"name": name, "passed": passed, "detail": detail})
        if not passed:
            self.successful = False
            self.errors.append(detail or f"Check '{name}' failed")
        return self

    def to_dict(self) -> dict[str, Any]:
        return {
            "successful": self.successful,
            "errors": self.errors,
            "warnings": self.warnings,
            "receipt_id": self.receipt_id,
            "verified_at": self.verified_at,
            "checks": self.checks,
            "unsigned_fields": self.unsigned_fields,
        }


def _decode_key_or_sig(val: str | bytes) -> bytes:
    if isinstance(val, bytes):
        return val
    if not isinstance(val, str):
        raise TypeError(f"Expected string or bytes, got {type(val).__name__}")
    clean = val.strip()
    if clean.lower().startswith("0x"):
        clean = clean[2:]
    if len(clean) in (64, 128) and all(c in "0123456789abcdefABCDEF" for c in clean):
        return bytes.fromhex(clean)
    padding = "=" * (-len(clean) % 4)
    padded = clean + padding
    try:
        return base64.b64decode(padded, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        return base64.b64decode(padded, validate=True)


class ReceiptVerifier:
    """Standalone receipt verifier for independent cryptographic verification.

    This verifier validates:
    - Canonical serialization hash integrity (SHA-256)
    - Ed25519 asymmetric digital signatures
    - RFC 6962 Merkle tree inclusion proofs
    - Transparency checkpoints and witness attestations

    Requires only:
    - The receipt JSON / dictionary
    - The public key (hex, base64, or resolved from trust roots)
    """

    def __init__(self, public_key: str | None = None):
        self.public_key = public_key
        self._pk_bytes: bytes | None = None
        if public_key:
            self._pk_bytes = self._decode_public_key(public_key)

    def _decode_public_key(self, public_key: str) -> bytes:
        try:
            raw = _decode_key_or_sig(public_key)
            if len(raw) != 32:
                raise ValueError(
                    f"Expected 32-byte Ed25519 public key, got {len(raw)} bytes"
                )
            return raw
        except (binascii.Error, ValueError, TypeError) as exc:
            raise ValueError(f"Invalid Ed25519 public key: {exc}") from exc

    def verify_canonical_hash(self, receipt_data: dict[str, Any]) -> VerificationResult:
        """Verify that the receipt's canonical serialization hash matches SHA-256."""
        if not isinstance(receipt_data, dict):
            return VerificationResult().add_error("Receipt must be an object")
        result = VerificationResult(receipt_id=receipt_data.get("receipt_id"))
        stored_hash = receipt_data.get("canonical_serialization_hash") or (
            receipt_data.get("integrity", {}).get("canonical_serialization_hash")
            if isinstance(receipt_data.get("integrity"), dict)
            else None
        )
        if not isinstance(stored_hash, str) or not stored_hash:
            return result.add_error("Missing canonical_serialization_hash field")

        try:
            if receipt_data.get("version") == "1.0" and isinstance(
                receipt_data.get("integrity"), dict
            ):
                copy_art = _signed_payload(receipt_data)
                copy_art.get("integrity", {}).pop("canonical_serialization_hash", None)
                copy_art.pop("canonical_serialization_hash", None)
                computed_hash = sha256_hex(canonical_encode(copy_art))
            else:
                canonical_json_str = json_serialize_for_verification(receipt_data)
                computed_hash = hashlib.sha256(
                    canonical_json_str.encode("utf-8")
                ).hexdigest()
        except (TypeError, ValueError) as exc:
            return result.add_error(f"Invalid canonical receipt structure: {exc}")

        if computed_hash.lower() != stored_hash.lower():
            result.successful = False
            result.add_error(
                f"Canonical hash mismatch: stored={stored_hash}, computed={computed_hash}"
            )
        else:
            result.successful = True

        result.verified_at = (
            datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        )
        return result

    def verify_signature(
        self, receipt_data: dict[str, Any], *, public_key: str | None = None
    ) -> VerificationResult:
        """Verify Ed25519 signature over canonical receipt bytes."""
        if not isinstance(receipt_data, dict):
            return VerificationResult().add_error("Receipt must be an object")
        result = VerificationResult(receipt_id=receipt_data.get("receipt_id"))

        try:
            pub_bytes = (
                self._decode_public_key(public_key)
                if public_key is not None
                else self._pk_bytes
            )
        except ValueError as exc:
            return result.add_error(str(exc))

        if pub_bytes is None:
            return result.add_error(
                "No Ed25519 public key available for signature verification"
            )

        # Determine signature
        sig_raw = None
        if isinstance(receipt_data.get("signing"), dict):
            if receipt_data["signing"].get("algorithm", "ed25519") != "ed25519":
                return result.add_error("Unsupported signing algorithm")
            sig_raw = receipt_data["signing"].get("signature")
        if not sig_raw:
            sig_raw = receipt_data.get("signature")
        if not sig_raw:
            return result.add_error("Missing signature field in receipt")

        try:
            sig_bytes = _decode_key_or_sig(sig_raw)
            if len(sig_bytes) != 64:
                return result.add_error(
                    f"Invalid signature length: {len(sig_bytes)} bytes (expected 64)"
                )
        except (binascii.Error, ValueError, TypeError) as exc:
            return result.add_error(f"Invalid signature encoding: {exc}")

        # Compute message bytes
        try:
            if receipt_data.get("version") == "1.0":
                message = canonical_encode(_signed_payload(receipt_data))
            else:
                canonical_str = json_serialize_for_verification(
                    receipt_data, include_signing=False
                )
                message = canonical_str.encode("utf-8")
        except (TypeError, ValueError) as exc:
            return result.add_error(
                f"Invalid receipt payload for signature verification: {exc}"
            )

        try:
            verifying_key = ed25519.Ed25519PublicKey.from_public_bytes(pub_bytes)
            verifying_key.verify(sig_bytes, message)
            result.successful = True
        except InvalidSignature:
            result.successful = False
            result.add_error(
                "Ed25519 signature verification failed (signature mismatch)"
            )
        except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
            result.successful = False
            result.add_error(f"Ed25519 signature verification error: {exc}")

        result.verified_at = (
            datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        )
        return result

    def verify_merkle_proof(
        self, receipt_data: dict[str, Any], expected_merkle_root: str | None = None
    ) -> VerificationResult:
        """Verify RFC 6962 Merkle inclusion proof for the receipt."""
        if not isinstance(receipt_data, dict):
            return VerificationResult().add_error("Receipt must be an object")
        result = VerificationResult(receipt_id=receipt_data.get("receipt_id"))
        merkle_proof = receipt_data.get("merkle_proof", {})
        merkle_root = receipt_data.get("merkle_root")

        if "merkle_proof" not in receipt_data:
            if merkle_root is not None or expected_merkle_root is not None:
                return result.add_error(
                    "Missing Merkle inclusion proof for the supplied root"
                )
            result.successful = True
            return result.add_warning("No Merkle proof included in receipt")

        if not isinstance(merkle_proof, dict) or not merkle_proof:
            return result.add_error("Merkle proof must be a nonempty object")

        target_root = (
            expected_merkle_root if expected_merkle_root is not None else merkle_root
        )
        if not isinstance(target_root, str) or not target_root:
            return result.add_error("Missing or invalid merkle_root field")
        if receipt_data.get("version") == "1.0" and (
            "leaf_hash" in merkle_proof or merkle_proof.get("proof_type") == "rfc6962"
        ):
            try:
                _verify_bound_merkle(receipt_data, merkle_proof, target_root)
            except (TypeError, ValueError) as exc:
                return result.add_error(str(exc))
            result.successful = True
            result.verified_at = (
                datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            )
            return result

        canonical_str = json_serialize_for_verification(receipt_data)
        receipt_hash = hashlib.sha256(canonical_str.encode("utf-8")).hexdigest()
        current_hash = receipt_hash.encode()

        steps = merkle_proof.get("steps", [])
        if not isinstance(steps, list):
            return result.add_error("Merkle proof steps must be an array")
        for i, step in enumerate(steps):
            if not isinstance(step, dict):
                return result.add_error(f"Invalid Merkle proof step {i}")
            direction = step.get("direction")
            hash_value = step.get("hash")
            if (
                not isinstance(direction, str)
                or not isinstance(hash_value, str)
                or not hash_value
            ):
                return result.add_error(f"Invalid Merkle proof step {i}")
            if direction == "left":
                combined = hashlib.sha256(hash_value.encode() + current_hash).digest()
            elif direction == "right":
                combined = hashlib.sha256(current_hash + hash_value.encode()).digest()
            else:
                return result.add_error(f"Invalid Merkle proof direction: {direction}")
            current_hash = combined

        final_hash_hex = current_hash.hex()
        if final_hash_hex != target_root:
            result.successful = False
            result.add_error(
                f"Merkle proof verification failed: final hash {final_hash_hex} != root {target_root}"
            )
        else:
            result.successful = True

        result.verified_at = (
            datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        )
        return result

    def verify_receipt(
        self,
        receipt_data: dict[str, Any],
        verify_signature: bool = True,
        verify_merkle: bool = True,
        public_key: str | None = None,
    ) -> VerificationResult:
        """Perform complete cryptographic verification of an execution receipt."""
        if not isinstance(receipt_data, dict):
            return VerificationResult().add_error("Receipt must be an object")
        if "record_type" in receipt_data:
            # Receipts carry no record_type; a self-reported record is never a receipt.
            return VerificationResult().add_error(
                f"This is a {receipt_data.get('record_type')!s} self-reported record, not an authoritative "
                "receipt; verify it with blocklog.verify_self_reported_record"
            )

        if (
            verify_signature
            and verify_merkle
            and any(
                receipt_data.get(field)
                for field in (
                    "transparency_proof",
                    "transparency_checkpoint",
                    "witness_attestations",
                    "counterparty_attestations",
                )
            )
        ):
            try:
                verifier_core = importlib.import_module("verifier.core")
            except ImportError:
                return VerificationResult(
                    receipt_id=receipt_data.get("receipt_id")
                ).add_error(
                    "Install blocklog-verifier to validate transparency and attestation data"
                )
            standalone_cls = getattr(verifier_core, "StandaloneReceiptVerifier", None)
            if standalone_cls is None:
                return VerificationResult(
                    receipt_id=receipt_data.get("receipt_id")
                ).add_error(
                    "Install blocklog-verifier to validate transparency and attestation data"
                )
            verifier = standalone_cls(
                default_public_key=public_key
                if public_key is not None
                else self.public_key
            )
            s_res = verifier.verify(receipt_data)
            standalone = VerificationResult(
                successful=s_res.verified,
                receipt_id=s_res.receipt_id,
                verified_at=s_res.verified_at,
                errors=s_res.errors,
                warnings=list(s_res.warnings),
                checks=[
                    {"name": c.name, "passed": c.passed, "detail": c.detail}
                    for c in s_res.checks
                ],
            )
            _warn_unsigned(standalone, receipt_data, _MERKLE_FIELDS | _TRANSPARENCY_FIELDS)
            return standalone

        # Fallback to direct checks
        result = VerificationResult(
            receipt_id=receipt_data.get("receipt_id"), successful=True
        )

        # 1. Canonical hash integrity
        hash_res = self.verify_canonical_hash(receipt_data)
        if not hash_res.successful:
            result.successful = False
            result.errors.extend(hash_res.errors)

        # 2. Digital signature
        if verify_signature:
            sig_res = self.verify_signature(receipt_data, public_key=public_key)
            if not sig_res.successful:
                result.successful = False
                result.errors.extend(sig_res.errors)

        # 3. Merkle proof
        checked: frozenset[str] = frozenset()
        if verify_merkle and (
            "merkle_proof" in receipt_data or "merkle_root" in receipt_data
        ):
            merkle_res = self.verify_merkle_proof(receipt_data)
            if not merkle_res.successful:
                result.successful = False
                result.errors.extend(merkle_res.errors)
            checked = _MERKLE_FIELDS

        # 4. Say which fields the signature leaves unauthenticated.
        _warn_unsigned(result, receipt_data, checked)

        result.verified_at = (
            datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        )
        return result

    def verify_receipt_json(self, receipt_json: str, **kwargs) -> VerificationResult:
        if not isinstance(receipt_json, str):
            return VerificationResult().add_error("Receipt JSON must be a string")
        try:
            if (
                len(receipt_json) > _MAX_RECEIPT_JSON_BYTES
                or len(receipt_json.encode("utf-8")) > _MAX_RECEIPT_JSON_BYTES
            ):
                return VerificationResult().add_error("Receipt JSON exceeds the 16 MiB limit")
            data = json.loads(
                receipt_json,
                object_pairs_hook=_unique_object,
                parse_constant=_reject_json_constant,
            )
            if isinstance(data, dict) and ("bundle_version" in data or "receipt" in data):
                if data.get("bundle_version") != "blocklog-receipt-bundle/1.0":
                    return VerificationResult().add_error("Unsupported receipt bundle version")
                data = data.get("receipt")
            return self.verify_receipt(data, **kwargs)
        except (TypeError, ValueError, RecursionError) as exc:
            return VerificationResult().add_error(f"Invalid JSON: {exc}")


def verify_receipt_standalone(
    receipt_json: str,
    public_key: str | None = None,
    verify_signature: bool = True,
    verify_merkle: bool = True,
) -> dict[str, Any]:
    return (
        ReceiptVerifier()
        .verify_receipt_json(
            receipt_json,
            public_key=public_key,
            verify_signature=verify_signature,
            verify_merkle=verify_merkle,
        )
        .to_dict()
    )


def verify_receipt_file(
    filepath: str,
    public_key: str | None = None,
    verify_signature: bool = True,
    verify_merkle: bool = True,
) -> dict[str, Any]:
    with open(filepath, "rb") as receipt:
        encoded = receipt.read(_MAX_RECEIPT_JSON_BYTES + 1)
    if len(encoded) > _MAX_RECEIPT_JSON_BYTES:
        return VerificationResult().add_error("Receipt JSON exceeds the 16 MiB limit").to_dict()
    try:
        receipt_json = encoded.decode("utf-8")
    except UnicodeDecodeError:
        return VerificationResult().add_error("Receipt file must contain UTF-8 JSON").to_dict()
    return verify_receipt_standalone(
        receipt_json,
        public_key=public_key,
        verify_signature=verify_signature,
        verify_merkle=verify_merkle,
    )


def json_serialize_for_verification(
    receipt_data: dict[str, Any], include_signing: bool = True
) -> str:
    canonical = dict(receipt_data)
    canonical.pop("metadata", None)
    canonical.pop("created_at", None)
    canonical.pop("updated_at", None)
    if not include_signing:
        canonical.pop("signature", None)
        canonical.pop("signature_timestamp", None)
        canonical.pop("signer_identity", None)
        canonical.pop("signing_algorithm", None)
        if isinstance(canonical.get("signing"), dict):
            canonical["signing"] = {
                k: v for k, v in canonical["signing"].items() if k != "signature"
            }
    return json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
