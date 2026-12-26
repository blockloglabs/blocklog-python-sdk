"""Self-reported records: the shared cross-language vectors and separation from receipts."""
import copy
import hashlib
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

import blocklog
from blocklog.api.receipt_verifier import ReceiptVerifier
from blocklog.self_reported import (
    MEANING,
    RECORD_TYPE,
    SIGNING_DOMAIN,
    sign_self_reported_record,
    signing_bytes,
    trust_roots_from_jwks,
    verify_self_reported_record,
)

VECTORS = json.loads((Path(__file__).parent / "self-reported-record-v1-vectors.json").read_text(encoding="utf-8"))
ROOTS = VECTORS["trust_roots"]
BY_ID = {vector["id"]: vector for vector in VECTORS["vectors"]}


def test_format_constants_match_the_shared_vectors():
    assert RECORD_TYPE == VECTORS["format"] == "blocklog-self-reported-record/1.0"
    assert SIGNING_DOMAIN.decode() == VECTORS["signing_domain"]
    assert MEANING == VECTORS["meaning"] == (
        "Proves what Blocklog authorized and what the customer reported. Does not prove the action happened."
    )


@pytest.mark.parametrize("vector", VECTORS["vectors"], ids=lambda v: v["id"])
def test_shared_vectors(vector):
    result = verify_self_reported_record(vector["document"], ROOTS)
    assert result["signature_status"] == vector["expected"]["signature_status"], result["errors"]
    assert result["signature_valid"] is vector["expected"]["signature_valid"]
    assert result["authoritative"] is False
    assert result["outcome_independently_verified"] is False
    assert result["meaning"] == MEANING
    if "signing_bytes_sha256" in vector:
        assert hashlib.sha256(signing_bytes(vector["document"])).hexdigest() == vector["signing_bytes_sha256"]


def test_the_vectors_cover_the_required_cases():
    required = {"non-ascii-nfc", "non-ascii-nfd-input", "large-amount", "tampered-outcome", "tampered-amount",
                "wrong-key", "swapped-record-type", "receipt-document"}
    assert required <= set(BY_ID)


def test_package_exports_the_offline_verifier():
    assert blocklog.verify_self_reported_record is verify_self_reported_record
    result = blocklog.verify_self_reported_record(BY_ID["on-time-self-report"]["document"], ROOTS)
    assert result["signature_valid"] is True


def test_a_record_signed_here_verifies_and_tampering_is_caught():
    key = ed25519.Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    public_hex = key.public_key().public_bytes_raw().hex()
    body = copy.deepcopy(BY_ID["on-time-self-report"]["document"])
    body.pop("signature")
    body["signer_key_id"] = f"blocklog:execution:{public_hex[:16]}"
    record = sign_self_reported_record(body, key)
    roots = {body["signer_key_id"]: public_hex}
    assert verify_self_reported_record(record, roots)["signature_status"] == "valid"
    record["report"]["outcome"] = "FAILED"
    assert verify_self_reported_record(record, roots)["signature_status"] == "invalid"


def test_trust_roots_from_jwks_keep_revocation():
    key = ed25519.Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
    x = key.public_key().public_bytes_raw()
    import base64

    jwk = {"kty": "OKP", "crv": "Ed25519", "kid": "blocklog:execution:k", "status": "revoked",
           "x": base64.urlsafe_b64encode(x).decode().rstrip("=")}
    roots = trust_roots_from_jwks({"keys": [jwk]})
    assert roots["blocklog:execution:k"]["status"] == "revoked"
    assert roots["blocklog:execution:k"]["public_key"] == x.hex()


def test_the_receipt_verifier_rejects_a_self_reported_record():
    record = BY_ID["on-time-self-report"]["document"]
    public_key = next(iter(ROOTS.values()))["public_key"]
    result = ReceiptVerifier(public_key=public_key).verify_receipt(copy.deepcopy(record))
    assert result.successful is False
    assert any("self-reported record" in error and "not an authoritative receipt" in error
               for error in result.errors), result.errors


def test_the_record_verifier_rejects_a_receipt():
    result = verify_self_reported_record(BY_ID["receipt-document"]["document"], ROOTS)
    assert result["signature_status"] == "wrong_record_type"
    assert result["authoritative"] is False


def test_no_document_can_claim_to_be_authoritative():
    result = verify_self_reported_record(BY_ID["signed-authoritative-claim"]["document"], ROOTS)
    assert result["signature_status"] == "malformed"
    assert result["authoritative"] is False
