"""Signed self-reported records (blocklog-self-reported-record/1.0).

A self-reported record is Blocklog's signed statement of what it authorized
for a customer-executed action and what the customer then reported about it.
It is NOT an authoritative execution receipt: Blocklog did not run or observe
the action, so the record proves what was authorized and what was reported,
never that the action happened.

The format is deliberately separate from receipts:

* ``record_type`` is ``blocklog-self-reported-record/1.0``; receipts carry
  ``version`` instead, and each verifier refuses the other's documents.
* The signature covers ``SIGNING_DOMAIN`` followed by the canonical JSON of
  every field except ``signature``. Receipts are signed over canonical JSON
  alone, so neither signature can ever be valid for the other format.
* ``authoritative`` and ``outcome_independently_verified`` are signed and must
  be ``false``; ``meaning`` is signed and must be exactly ``MEANING``.
* Amounts and versions are decimal strings, so every language reads the same
  value (no 53-bit integer limits).

This module mirrors ``verifier.self_reported`` from blocklog-verifier and is
tested against the same shared vectors (tests/self-reported-record-v1-vectors.json).
"""
from __future__ import annotations

import base64
import re
from collections.abc import Mapping
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from blocklog.signing.canonical import canonical_encode

RECORD_TYPE = "blocklog-self-reported-record/1.0"
SIGNING_DOMAIN = (RECORD_TYPE + "\n").encode("utf-8")
MEANING = "Proves what Blocklog authorized and what the customer reported. Does not prove the action happened."

KINDS = ("OUTCOME", "LATE_OUTCOME")
OUTCOMES = ("SUCCEEDED", "FAILED", "CANCELLED", "OUTCOME_UNKNOWN")
SOURCES = ("SELF_REPORTED", "NOT_REPORTED")
NOT_REPORTED_REASON = "not reported"

_TOP = frozenset({
    "record_type", "record_id", "kind", "meaning", "authoritative", "outcome_independently_verified",
    "workspace_id", "execution_id", "action", "authorization", "report", "issued_at", "signer_key_id", "signature",
})
_ACTION = frozenset({"action_type", "processor", "amount_minor", "currency", "destination"})
_AUTHORIZATION = frozenset({
    "policy_id", "policy_version", "policy_digest", "decision", "approval", "token_id", "token_consumed_at",
})
_APPROVAL = frozenset({"approval_id", "proof_hash"})
_REPORT = frozenset({
    "outcome", "outcome_source", "reason", "reporter", "reported_at", "external_reference", "evidence_hash",
    "late", "report_deadline", "related_record_id",
})
_REPORTER = frozenset({"key_id", "registry_agent_id"})
_DIGITS = re.compile(r"^(0|[1-9][0-9]*)$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_SIGNATURE = re.compile(r"^[0-9a-f]{128}$")

SIGNATURE_STATUSES = ("valid", "invalid", "unknown_key", "revoked_key", "malformed", "wrong_record_type")


def _public_key_bytes(value: Any) -> bytes:
    if isinstance(value, bytes):
        raw = value
    else:
        text = str(value).strip()
        if len(text) == 64 and all(c in "0123456789abcdefABCDEF" for c in text):
            raw = bytes.fromhex(text)
        else:
            raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if len(raw) != 32:
        raise ValueError(f"Ed25519 public keys are 32 bytes, got {len(raw)}")
    return raw


def _signature_valid(public_key: Any, signature: bytes, message: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(_public_key_bytes(public_key)).verify(signature, message)
        return True
    except InvalidSignature:
        return False


def signing_bytes(record: Mapping[str, Any]) -> bytes:
    """The exact bytes the signature covers: the domain, then canonical JSON of all fields but ``signature``."""
    return SIGNING_DOMAIN + canonical_encode({key: value for key, value in record.items() if key != "signature"})


def sign_self_reported_record(body: Mapping[str, Any], private_key: Any) -> dict[str, Any]:
    """Return ``body`` with its ``signature``. ``private_key`` is an Ed25519 private key object."""
    unsigned = {key: value for key, value in body.items() if key != "signature"}
    problems = _schema_problems({**unsigned, "signature": "0" * 128})
    if problems:
        raise ValueError("Self-reported record is malformed: " + "; ".join(problems))
    return {**unsigned, "signature": private_key.sign(signing_bytes(unsigned)).hex()}


def trust_roots_from_jwks(jwks: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    """Trust roots from Blocklog's published key set (/.well-known/blocklog-keys.json)."""
    roots: dict[str, dict[str, str]] = {}
    for key in jwks.get("keys") or []:
        if key.get("kty") != "OKP" or key.get("crv") != "Ed25519" or not isinstance(key.get("kid"), str):
            continue
        raw = base64.urlsafe_b64decode(key["x"] + "=" * (-len(key["x"]) % 4))
        roots[key["kid"]] = {"public_key": raw.hex(), "status": key.get("status", "active")}
    return roots


def _string(value: Any, *, nullable: bool = False) -> bool:
    if value is None:
        return nullable
    return isinstance(value, str) and value.strip() != ""


def _keys(name: str, value: Any, expected: frozenset, problems: list[str]) -> bool:
    if not isinstance(value, dict):
        problems.append(f"{name} must be an object")
        return False
    if set(value) != expected:
        missing, extra = sorted(expected - set(value)), sorted(set(value) - expected)
        problems.append(f"{name} fields differ from the format (missing {missing}, unexpected {extra})")
        return False
    return True


def _schema_problems(record: Any) -> list[str]:
    problems: list[str] = []
    if not _keys("record", record, _TOP, problems):
        return problems
    if record["meaning"] != MEANING:
        problems.append("meaning must be the fixed statement of what the record proves")
    if record["authoritative"] is not False:
        problems.append("authoritative must be false: a self-reported record is never an authoritative receipt")
    if record["outcome_independently_verified"] is not False:
        problems.append("outcome_independently_verified must be false")
    if record["kind"] not in KINDS:
        problems.append(f"kind must be one of {', '.join(KINDS)}")
    for field in ("record_id", "workspace_id", "execution_id", "issued_at", "signer_key_id"):
        if not _string(record[field]):
            problems.append(f"{field} must be a non-empty string")
    if not isinstance(record["signature"], str) or not _SIGNATURE.match(record["signature"]):
        problems.append("signature must be 128 lower-case hex characters")

    action = record["action"]
    if _keys("action", action, _ACTION, problems):
        for field in ("action_type", "processor", "currency"):
            if not _string(action[field]):
                problems.append(f"action.{field} must be a non-empty string")
        if not isinstance(action["amount_minor"], str) or not _DIGITS.match(action["amount_minor"]):
            problems.append("action.amount_minor must be a decimal string")
        if not _string(action["destination"], nullable=True):
            problems.append("action.destination must be a string or null")

    authorization = record["authorization"]
    if _keys("authorization", authorization, _AUTHORIZATION, problems):
        for field in ("policy_id", "token_id", "token_consumed_at"):
            if not _string(authorization[field]):
                problems.append(f"authorization.{field} must be a non-empty string")
        if not isinstance(authorization["policy_version"], str) or not _DIGITS.match(authorization["policy_version"]):
            problems.append("authorization.policy_version must be a decimal string")
        if not isinstance(authorization["policy_digest"], str) or not _DIGEST.match(authorization["policy_digest"]):
            problems.append("authorization.policy_digest must be a SHA-256 hex digest")
        if authorization["decision"] != "APPROVED":
            problems.append("authorization.decision must be APPROVED")
        approval = authorization["approval"]
        if (approval is not None and _keys("authorization.approval", approval, _APPROVAL, problems)
                and not all(_string(approval[field]) for field in _APPROVAL)):
            problems.append("authorization.approval fields must be non-empty strings")

    report = record["report"]
    if _keys("report", report, _REPORT, problems):
        if report["outcome"] not in OUTCOMES:
            problems.append(f"report.outcome must be one of {', '.join(OUTCOMES)}")
        if report["outcome_source"] not in SOURCES:
            problems.append(f"report.outcome_source must be one of {', '.join(SOURCES)}")
        if not isinstance(report["late"], bool):
            problems.append("report.late must be a boolean")
        if not _string(report["report_deadline"]):
            problems.append("report.report_deadline must be a non-empty string")
        for field in ("external_reference", "reported_at", "related_record_id", "reason"):
            if not _string(report[field], nullable=True):
                problems.append(f"report.{field} must be a string or null")
        if report["evidence_hash"] is not None and (
            not isinstance(report["evidence_hash"], str) or not _DIGEST.match(report["evidence_hash"])
        ):
            problems.append("report.evidence_hash must be a SHA-256 hex digest or null")
        reporter = report["reporter"]
        if (reporter is not None and _keys("report.reporter", reporter, _REPORTER, problems)
                and (not _string(reporter["key_id"]) or not _string(reporter["registry_agent_id"], nullable=True))):
            problems.append("report.reporter must name the reporting key")
        if report["outcome_source"] == "NOT_REPORTED":
            if (report["outcome"] != "OUTCOME_UNKNOWN" or report["reason"] != NOT_REPORTED_REASON
                    or reporter is not None or report["reported_at"] is not None
                    or report["external_reference"] is not None or report["evidence_hash"] is not None):
                problems.append("a not-reported record is OUTCOME_UNKNOWN, reason 'not reported', with no report")
        elif report["outcome_source"] == "SELF_REPORTED" and (
                reporter is None or report["reported_at"] is None or report["reason"] is not None):
            problems.append("a self-reported record names its reporter and report time")
        if record["kind"] == "LATE_OUTCOME":
            if report["late"] is not True or report["outcome_source"] != "SELF_REPORTED" or not report["related_record_id"]:
                problems.append("a late record is a late self-report linked to the record it follows")
        elif record["kind"] == "OUTCOME" and (report["late"] is not False or report["related_record_id"] is not None):
            problems.append("an on-time record is not late and links to no other record")
    return problems


def _result(record: Any, status: str, errors: list[str], warnings: list[str] | None = None) -> dict[str, Any]:
    summary = record if isinstance(record, dict) else {}
    report = summary.get("report") if isinstance(summary.get("report"), dict) else {}
    typed = status != "wrong_record_type"
    return {
        "record_type": RECORD_TYPE,
        "signature_status": status,
        "signature_valid": status == "valid",
        # Always false, whatever the document says: Blocklog did not run or observe the action.
        "authoritative": False,
        "outcome_independently_verified": False,
        "meaning": MEANING,
        "kind": summary.get("kind") if typed else None,
        "workspace_id": summary.get("workspace_id") if typed else None,
        "execution_id": summary.get("execution_id") if typed else None,
        "outcome": report.get("outcome") if typed else None,
        "outcome_source": report.get("outcome_source") if typed else None,
        "late": report.get("late") if typed else None,
        "signer_key_id": summary.get("signer_key_id") if typed else None,
        "errors": errors,
        "warnings": warnings or [],
    }


def verify_self_reported_record(record: Any, trust_roots: Mapping[str, Any]) -> dict[str, Any]:
    """Verify a self-reported record offline against independently obtained trust roots.

    ``trust_roots`` maps a key ID to a public key (hex or base64) or to
    ``{"public_key": ..., "status": "active" | "deprecated" | "revoked"}``.
    A valid signature shows Blocklog issued the record unchanged; it never
    shows the reported outcome is true.
    """
    if not isinstance(record, dict) or record.get("record_type") != RECORD_TYPE:
        found = record.get("record_type") or record.get("version") if isinstance(record, dict) else None
        hint = " (authoritative receipts are verified with the receipt verifier)" if isinstance(record, dict) and "version" in record else ""
        return _result(record, "wrong_record_type", [f"Not a {RECORD_TYPE} document: found {found!r}{hint}"])
    problems = _schema_problems(record)
    if problems:
        return _result(record, "malformed", problems)

    root = trust_roots.get(record["signer_key_id"])
    if root is None:
        return _result(record, "unknown_key", [f"Signer {record['signer_key_id']!r} is not a trusted key"])
    if isinstance(root, Mapping):
        public_key, key_status = root.get("public_key"), root.get("status", "active")
    else:
        public_key = getattr(root, "public_key", root)
        key_status = getattr(root, "status", "active")
    if key_status == "revoked":
        return _result(record, "revoked_key", [f"Signer {record['signer_key_id']!r} is revoked"])
    try:
        valid = _signature_valid(public_key, bytes.fromhex(record["signature"]), signing_bytes(record))
    except (TypeError, ValueError) as exc:
        return _result(record, "malformed", [f"Signature or key cannot be read: {exc}"])
    if not valid:
        return _result(record, "invalid", ["Signature does not match the record: it was altered or signed by another key"])
    warnings = [f"Signer {record['signer_key_id']!r} is deprecated"] if key_status == "deprecated" else []
    return _result(record, "valid", [], warnings)
