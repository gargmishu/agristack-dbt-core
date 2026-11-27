"""Unit tests for W3C Verifiable Credential selective-disclosure Pydantic v2 contracts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Final

import pytest
from pydantic import ValidationError

from src.data_models.dpi import (
    SelectiveDisclosurePredicate,
    SelectiveDisclosureProofPayload,
    VerifiableCredentialFormat,
    VerifiableCredentialVerificationResult,
    VerifiableCredentialVerificationStatus,
)

_SAMPLE_CITIZEN_TOKEN: Final[str] = "a1b2c3d4" * 8
_SAMPLE_PROOF_VALUE: Final[str] = "zMockProof" + "f" * 64


def test_selective_disclosure_proof_accepts_valid_identity_and_land_predicates() -> None:
    now = datetime.now(UTC)
    identity_proof = SelectiveDisclosureProofPayload(
        credential_id="urn:uuid:vc-farmer-001",
        issuer_did="did:web:inji.mosip.gov.in",
        subject_tokenized_id=_SAMPLE_CITIZEN_TOKEN,
        credential_format=VerifiableCredentialFormat.MOSIP_INJI_VC,
        disclosed_predicates={SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER: True},
        proof_type="DataIntegrityProof",
        verification_method="did:web:inji.mosip.gov.in#key-1",
        proof_value=_SAMPLE_PROOF_VALUE,
        issued_at=now - timedelta(hours=1),
        expires_at=now + timedelta(days=30),
    )
    assert (
        identity_proof.disclosed_predicates[SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER]
        is True
    )

    land_proof = SelectiveDisclosureProofPayload(
        credential_id="urn:uuid:vc-land-001",
        issuer_did="did:web:cadastral.agristack.gov.in",
        subject_tokenized_id=_SAMPLE_CITIZEN_TOKEN,
        credential_format=VerifiableCredentialFormat.SD_JWT_VC,
        disclosed_predicates={SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL: True},
        scoped_land_record_id="LAND-REC-1002",
        proof_type="sd-jwt+kb",
        verification_method="did:web:cadastral.agristack.gov.in#key-2",
        proof_value=_SAMPLE_PROOF_VALUE,
        issued_at=now - timedelta(hours=1),
        expires_at=now + timedelta(days=30),
    )
    assert land_proof.scoped_land_record_id == "LAND-REC-1002"


def test_selective_disclosure_proof_structurally_forbids_raw_pii_and_extra_attributes() -> None:
    now = datetime.now(UTC)
    base_fields = {
        "credential_id": "urn:uuid:vc-farmer-002",
        "issuer_did": "did:web:inji.mosip.gov.in",
        "subject_tokenized_id": _SAMPLE_CITIZEN_TOKEN,
        "disclosed_predicates": {SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER: True},
        "proof_type": "DataIntegrityProof",
        "verification_method": "did:web:inji.mosip.gov.in#key-1",
        "proof_value": _SAMPLE_PROOF_VALUE,
        "issued_at": now - timedelta(hours=1),
        "expires_at": now + timedelta(days=30),
    }

    # Extra PII fields (farmer name, father's name, caste, full 7/12 title) strictly rejected
    with pytest.raises(ValidationError):
        SelectiveDisclosureProofPayload.model_validate(
            {
                **base_fields,
                "farmer_name": "Ramesh Kumar",
                "fathers_name": "Suresh Kumar",
                "caste": "General",
                "full_7_12_title": "Village Hadoli Khata 12",
            }
        )

    # Unknown predicate key strictly rejected
    with pytest.raises(ValidationError):
        SelectiveDisclosureProofPayload.model_validate(
            {**base_fields, "disclosed_predicates": {"farmer_name": True}}
        )

    # Cleartext Aadhaar or phone embedded inside credential_id strictly rejected
    with pytest.raises(ValidationError, match="Cleartext PII pattern"):
        SelectiveDisclosureProofPayload.model_validate(
            {**base_fields, "credential_id": "urn:vc:aadhaar:4123-5678-9012"}
        )

    with pytest.raises(ValidationError, match="Cleartext PII pattern"):
        SelectiveDisclosureProofPayload.model_validate(
            {**base_fields, "credential_id": "urn:vc:phone:+919876543210"}
        )


def test_selective_disclosure_proof_enforces_land_scope_issuer_and_timestamps() -> None:
    now = datetime.now(UTC)
    with pytest.raises(ValidationError, match="scoped_land_record_id is required"):
        SelectiveDisclosureProofPayload(
            credential_id="urn:uuid:vc-land-missing-scope",
            issuer_did="did:web:cadastral.agristack.gov.in",
            subject_tokenized_id=_SAMPLE_CITIZEN_TOKEN,
            disclosed_predicates={SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL: True},
            proof_type="DataIntegrityProof",
            verification_method="did:web:cadastral.agristack.gov.in#key-1",
            proof_value=_SAMPLE_PROOF_VALUE,
            issued_at=now - timedelta(hours=1),
            expires_at=now + timedelta(days=10),
        )

    with pytest.raises(ValidationError, match="issuer_did must start with"):
        SelectiveDisclosureProofPayload(
            credential_id="urn:uuid:vc-bad-issuer",
            issuer_did="http://insecure.example.com",
            subject_tokenized_id=_SAMPLE_CITIZEN_TOKEN,
            disclosed_predicates={SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER: True},
            proof_type="DataIntegrityProof",
            verification_method="did:web:inji.mosip.gov.in#key-1",
            proof_value=_SAMPLE_PROOF_VALUE,
            issued_at=now - timedelta(hours=1),
            expires_at=now + timedelta(days=10),
        )

    with pytest.raises(ValidationError, match="expires_at must be strictly later"):
        SelectiveDisclosureProofPayload(
            credential_id="urn:uuid:vc-bad-window",
            issuer_did="did:web:inji.mosip.gov.in",
            subject_tokenized_id=_SAMPLE_CITIZEN_TOKEN,
            disclosed_predicates={SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER: True},
            proof_type="DataIntegrityProof",
            verification_method="did:web:inji.mosip.gov.in#key-1",
            proof_value=_SAMPLE_PROOF_VALUE,
            issued_at=now,
            expires_at=now - timedelta(seconds=10),
        )


def test_verification_result_enforces_status_boolean_consistency() -> None:
    now = datetime.now(UTC)
    valid_result = VerifiableCredentialVerificationResult(
        is_valid=True,
        status=VerifiableCredentialVerificationStatus.VALID,
        verified_predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        issuer_did="did:web:inji.mosip.gov.in",
        verified_at=now,
    )
    assert valid_result.is_valid is True

    with pytest.raises(ValidationError, match="inconsistent with status"):
        VerifiableCredentialVerificationResult(
            is_valid=True,
            status=VerifiableCredentialVerificationStatus.REVOKED,
            verified_predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
            issuer_did="did:web:inji.mosip.gov.in",
            verified_at=now,
        )
