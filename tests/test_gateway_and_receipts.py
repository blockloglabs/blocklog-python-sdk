"""
Tests for Python SDK Execution Gateway, Consequential Action, and Receipt Verification.
"""

import copy
import hashlib
import json
from unittest.mock import MagicMock

import pytest

from blocklog.api.receipt_verification import ReceiptVerificationClient
from blocklog.api.receipt_verifier import ReceiptVerifier
from blocklog.client import BlocklogClient
from blocklog.config import BlocklogConfig
from blocklog.signing.canonical import canonical_encode, sha256_hex
from blocklog.signing.ed25519 import generate_keypair, sign_ed25519


@pytest.fixture
def keypair():
    return generate_keypair()


@pytest.fixture
def mock_client():
    config = BlocklogConfig(api_key="blk_test", signing_key="a1" * 32)
    client = BlocklogClient(config)
    return client


def test_receipt_verifier_authoritative_valid_and_tamper(keypair):
    priv_hex, pub_hex = keypair
    receipt_id = "rec_test_123"
    exec_id = "exec_test_456"

    # Construct an authoritative v1.0 receipt artifact
    artifact = {
        "version": "1.0",
        "receipt_id": receipt_id,
        "execution_id": exec_id,
        "realm": {"company_id": "test-company"},
        "policy": {"policy_id": "pol_1", "policy_version": 1, "policy_hash": "aa" * 32},
        "authorization": {"decision": "AUTHORIZED", "execution_token_id": "tok_1"},
        "execution": {
            "execution_id": exec_id,
            "status": "SUCCEEDED",
            "action_type": "financial.payment.refund",
            "target_resource": "acct_target",
            "adapter_id": "financial.simulated.v1",
            "action_fingerprint": "fp_123",
            "started_at": "2026-11-02T12:00:00Z",
            "completed_at": "2026-11-02T12:00:01Z",
            "outcome_source": "adapter_verified",
            "output_hash": "bb" * 32,
            "evidence_refs": ["simulated://ref_1"],
        },
        "commitments": {
            "execution_commitment": "11" * 32,
            "input_commitment": "22" * 32,
            "decision_commitment": "33" * 32,
            "action_commitment": "44" * 32,
            "outcome_commitment": "55" * 32,
        },
        "outcome": {"status": "succeeded", "source": "adapter_verified"},
        "proofs": {
            "merkle_inclusion": {"status": "external_bundle"},
            "transparency_checkpoint": {"status": "external_bundle"},
            "witness_quorum": {"status": "external_bundle"},
        },
        "integrity": {},
        "signing": {
            "signer_key_id": f"blocklog:execution:{pub_hex[:16]}",
            "algorithm": "ed25519",
        },
    }

    # Set canonical hash & sign
    artifact["integrity"]["canonical_serialization_hash"] = sha256_hex(
        canonical_encode(artifact)
    )
    sig = sign_ed25519(artifact, priv_hex)
    artifact["signing"]["signature"] = sig

    # 1. Independent Offline Verification with public key
    verifier = ReceiptVerifier(public_key=pub_hex)
    result = verifier.verify_receipt(artifact)
    assert result.successful is True
    assert result.receipt_id == receipt_id

    assert ReceiptVerificationClient(pub_hex).verify_receipt(json.dumps(artifact))[
        "successful"
    ]
    unconfigured = ReceiptVerifier()
    assert unconfigured.verify_receipt(artifact, public_key=pub_hex).successful
    assert not unconfigured.verify_receipt(artifact).successful
    assert ReceiptVerificationClient().verify_integrity(json.dumps(artifact))[
        "successful"
    ]

    decorated = copy.deepcopy(artifact)
    leaf = hashlib.sha256(b"\x00" + canonical_encode(artifact)).digest()
    sibling = b"\x12" * 32
    decorated["merkle_root"] = hashlib.sha256(b"\x01" + sibling + leaf).hexdigest()
    decorated["merkle_proof"] = {
        "leaf_hash": leaf.hex(),
        "leaf_index": 1,
        "tree_size": 2,
        "sibling_hashes": [sibling.hex()],
    }
    assert not verifier.verify_receipt(
        {**artifact, "merkle_root": decorated["merkle_root"]}
    ).successful
    assert not verifier.verify_receipt({**artifact, "merkle_proof": {}}).successful
    assert verifier.verify_receipt(decorated).successful
    assert not verifier.verify_merkle_proof(
        decorated, expected_merkle_root="00" * 32
    ).successful

    # 2. Tamper execution_id -> must fail
    tampered_exec = copy.deepcopy(artifact)
    tampered_exec["execution_id"] = "exec_altered"
    res_tampered_exec = verifier.verify_receipt(tampered_exec)
    assert res_tampered_exec.successful is False

    # 3. Tamper outcome status -> must fail
    tampered_status = copy.deepcopy(artifact)
    tampered_status["execution"]["status"] = "FAILED"
    res_tampered_status = verifier.verify_receipt(tampered_status)
    assert res_tampered_status.successful is False

    # 4. Tamper signature -> must fail
    tampered_sig = copy.deepcopy(artifact)
    tampered_sig["signing"]["signature"] = "00" * 64
    res_tampered_sig = verifier.verify_receipt(tampered_sig)
    assert res_tampered_sig.successful is False

    # 5. Tamper commitments -> must fail
    tampered_commit = copy.deepcopy(artifact)
    tampered_commit["commitments"]["outcome_commitment"] = "99" * 32
    res_tampered_commit = verifier.verify_receipt(tampered_commit)
    assert res_tampered_commit.successful is False


def test_execute_consequential_action_flow(mock_client, keypair):
    priv_hex, pub_hex = keypair

    # Mock gateway responses for unit testing the SDK glue
    mock_auth_res = {
        "token": "signed.execution.token.jwt",
        "token_id": "tok_123",
        "execution_id": "exec_abc789",
        "outcome": {
            "decision": "APPROVED",
            "risk_score": 15,
            "risk_level": "LOW",
        },
    }
    mock_client.execution_gateway.authorize = MagicMock(return_value=mock_auth_res)
    mock_client.execution_gateway.verify = MagicMock(
        return_value={"authorized": True, "execution_id": "exec_abc789"}
    )
    mock_client.execution_gateway.consume = MagicMock(
        return_value={
            "token_consumed": True,
            "newly_consumed": True,
            "token_id": "tok_123",
        }
    )

    # Build simulated receipt
    receipt_artifact = {
        "version": "1.0",
        "receipt_id": "rec_golden_123",
        "execution_id": "exec_abc789",
        "realm": {"company_id": "test-company"},
        "policy": {"policy_id": "pol_1", "policy_version": 1, "policy_hash": "aa" * 32},
        "authorization": {"decision": "APPROVED", "execution_token_id": "tok_123"},
        "execution": {
            "execution_id": "exec_abc789",
            "status": "SUCCEEDED",
            "action_type": "financial.payment.refund",
            "target_resource": "acct_dest_1",
            "adapter_id": "financial.simulated.v1",
            "action_fingerprint": "fp_abc",
            "started_at": "2026-11-02T12:00:00Z",
            "completed_at": "2026-11-02T12:00:01Z",
            "outcome_source": "adapter_verified",
            "output_hash": "bb" * 32,
            "evidence_refs": ["simulated://ref_1"],
        },
        "commitments": {
            "execution_commitment": "11" * 32,
            "input_commitment": "22" * 32,
            "decision_commitment": "33" * 32,
            "action_commitment": "44" * 32,
            "outcome_commitment": "55" * 32,
        },
        "outcome": {"status": "succeeded", "source": "adapter_verified"},
        "proofs": {
            "merkle_inclusion": {"status": "external_bundle"},
            "transparency_checkpoint": {"status": "external_bundle"},
            "witness_quorum": {"status": "external_bundle"},
        },
        "integrity": {},
        "signing": {
            "signer_key_id": f"blocklog:execution:{pub_hex[:16]}",
            "algorithm": "ed25519",
        },
    }
    receipt_artifact["integrity"]["canonical_serialization_hash"] = sha256_hex(
        canonical_encode(receipt_artifact)
    )
    receipt_artifact["signing"]["signature"] = sign_ed25519(receipt_artifact, priv_hex)

    mock_client.execution_gateway.record_outcome = MagicMock(
        return_value={
            "execution_id": "exec_abc789",
            "status": "SUCCEEDED",
            "receipt": receipt_artifact,
        }
    )

    # Call execute_consequential_action
    outcome = mock_client.execute_consequential_action(
        processor="financial.simulated.v1",
        action_type="financial.payment.refund",
        amount_minor=5000,
        currency="USD",
        destination="acct_dest_1",
        public_key=pub_hex,
    )

    assert outcome["executed"] is True
    assert outcome["status"] == "SUCCEEDED"
    assert outcome["execution_id"] == "exec_abc789"
    assert outcome["receipt_id"] == "rec_golden_123"
    assert outcome["verified"] is True
    assert outcome["token_consumed"] is True
    assert (
        mock_client.execution_gateway.record_outcome.call_args.kwargs["outcome_source"]
        == "TENANT_REPORTED"
    )

    action = MagicMock()
    mock_client.execution_gateway.consume.return_value["newly_consumed"] = False
    replay = mock_client.execute_consequential_action(
        processor="financial.simulated.v1",
        action_type="financial.payment.refund",
        action_fn=action,
    )
    assert replay["status"] == "CONSUMPTION_NOT_CONFIRMED"
    action.assert_not_called()


def test_receipt_verifier_rejects_malformed_signatures_and_keys(keypair):
    priv_hex, pub_hex = keypair
    verifier = ReceiptVerifier(public_key=pub_hex)

    valid_receipt = {
        "version": "1.0",
        "receipt_id": "rec_malformed_test",
        "execution_id": "exec_1",
        "integrity": {},
        "signing": {"algorithm": "ed25519"},
    }
    valid_receipt["integrity"]["canonical_serialization_hash"] = sha256_hex(
        canonical_encode(valid_receipt)
    )
    valid_receipt["signing"]["signature"] = sign_ed25519(valid_receipt, priv_hex)

    # 1. Invalid base64 characters in signature
    bad_b64 = copy.deepcopy(valid_receipt)
    bad_b64["signing"]["signature"] = "not!valid!base64!"
    res = verifier.verify_receipt(bad_b64)
    assert res.successful is False
    assert any("Invalid signature" in e for e in res.errors)

    # 2. Wrong signature length
    short_sig = copy.deepcopy(valid_receipt)
    short_sig["signing"]["signature"] = "ab" * 32
    res = verifier.verify_receipt(short_sig)
    assert res.successful is False
    assert any("Invalid signature length" in e for e in res.errors)

    # 3. Non-string/bytes signature type
    int_sig = copy.deepcopy(valid_receipt)
    int_sig["signing"]["signature"] = 12345
    res = verifier.verify_receipt(int_sig)
    assert res.successful is False
    assert any("Invalid signature encoding" in e for e in res.errors)

    # 4. Invalid public key passed at verification time
    res = verifier.verify_signature(valid_receipt, public_key="not_a_valid_key")
    assert res.successful is False
    assert any("Invalid Ed25519 public key" in e for e in res.errors)

    # 5. Non-dict receipt must fail cleanly
    assert verifier.verify_receipt("not-a-dict").successful is False  # type: ignore[arg-type]
    assert verifier.verify_signature("not-a-dict").successful is False  # type: ignore[arg-type]

    # 6. Malformed non-string merkle_root or empty expected_merkle_root must fail cleanly
    bad_merkle = copy.deepcopy(valid_receipt)
    bad_merkle["merkle_root"] = 12345
    bad_merkle["merkle_proof"] = {"leaf_hash": "00" * 32}
    res_merkle = verifier.verify_merkle_proof(bad_merkle)
    assert res_merkle.successful is False
    assert any("merkle_root" in e for e in res_merkle.errors)

    res_empty_root = verifier.verify_merkle_proof(bad_merkle, expected_merkle_root="")
    assert res_empty_root.successful is False
    assert any("merkle_root" in e for e in res_empty_root.errors)


def test_execute_consequential_action_records_callback_failure(mock_client):
    mock_client.execution_gateway.authorize = MagicMock(
        return_value={
            "token": "tok_jwt",
            "execution_id": "exec_fail_1",
            "outcome": {"decision": "APPROVED"},
        }
    )
    mock_client.execution_gateway.verify = MagicMock(
        return_value={"authorized": True, "execution_id": "exec_fail_1"}
    )
    mock_client.execution_gateway.consume = MagicMock(
        return_value={"newly_consumed": True}
    )
    mock_client.execution_gateway.record_outcome = MagicMock(
        return_value={"execution_id": "exec_fail_1", "status": "FAILED"}
    )

    def failing_action():
        raise RuntimeError("downstream payment processor error")

    outcome = mock_client.execute_consequential_action(
        processor="financial.simulated.v1",
        action_type="financial.payment.refund",
        action_fn=failing_action,
    )
    assert outcome["executed"] is False
    assert outcome["status"] == "FAILED"
    record_kwargs = mock_client.execution_gateway.record_outcome.call_args.kwargs
    assert record_kwargs["status"] == "FAILED"
    assert record_kwargs["error"] == {
        "message": "downstream payment processor error",
        "type": "RuntimeError",
    }
