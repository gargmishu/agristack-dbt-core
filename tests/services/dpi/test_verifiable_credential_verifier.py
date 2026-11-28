"""Unit tests for Fake & Live W3C Verifiable Credential selective-disclosure verifiers."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Final

import httpx
import pytest

from src.data_models.dpi import (
    SelectiveDisclosurePredicate,
    VerifiableCredentialVerificationStatus,
    VerifiableCredentialVerifierProtocol,
)
from src.errors.service_errors import (
    ServiceConfigurationError,
    ServiceResponsePayloadError,
)
from src.services.dpi import (
    FakeVerifiableCredentialVerifier,
    LiveVerifiableCredentialVerifier,
    build_fake_selective_disclosure_proof,
    create_verifiable_credential_verifier,
)

_CITIZEN_HMAC_DIGEST: Final[str] = (
    "a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"
)
_OTHER_CITIZEN_HMAC_DIGEST: Final[str] = (
    "b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5ea1"
)


@pytest.mark.asyncio
async def test_fake_vc_verifier_accepts_valid_identity_and_land_proofs() -> None:
    verifier = FakeVerifiableCredentialVerifier()
    assert isinstance(verifier, VerifiableCredentialVerifierProtocol)

    identity_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_CITIZEN_HMAC_DIGEST,
        predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
    )
    identity_result = await verifier.verify_predicate_proof(
        proof=identity_proof,
        expected_predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        expected_subject_token=_CITIZEN_HMAC_DIGEST,
    )
    assert identity_result.is_valid is True
    assert identity_result.status == VerifiableCredentialVerificationStatus.VALID

    land_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_CITIZEN_HMAC_DIGEST,
        predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
        scoped_land_record_id="LAND-REC-1002",
        issuer_did="did:web:cadastral.agristack.gov.in",
    )
    land_result = await verifier.verify_predicate_proof(
        proof=land_proof,
        expected_predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
        expected_subject_token=_CITIZEN_HMAC_DIGEST,
        expected_land_record_id="LAND-REC-1002",
    )
    assert land_result.is_valid is True
    assert land_result.status == VerifiableCredentialVerificationStatus.VALID


@pytest.mark.asyncio
async def test_fake_vc_verifier_rejects_expired_revoked_and_tampered_proofs() -> None:
    now = datetime.now(UTC)
    verifier = FakeVerifiableCredentialVerifier(clock=lambda: now)

    expired_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_CITIZEN_HMAC_DIGEST,
        predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        issued_at=now - timedelta(days=30),
        expires_at=now - timedelta(minutes=1),
    )
    expired_result = await verifier.verify_predicate_proof(
        proof=expired_proof,
        expected_predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        expected_subject_token=_CITIZEN_HMAC_DIGEST,
    )
    assert expired_result.is_valid is False
    assert expired_result.status == VerifiableCredentialVerificationStatus.EXPIRED

    revoked_by_id_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_CITIZEN_HMAC_DIGEST,
        predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        credential_id="urn:uuid:vc-revoked-farmer-001",
    )
    revoked_id_result = await verifier.verify_predicate_proof(
        proof=revoked_by_id_proof,
        expected_predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        expected_subject_token=_CITIZEN_HMAC_DIGEST,
    )
    assert revoked_id_result.is_valid is False
    assert revoked_id_result.status == VerifiableCredentialVerificationStatus.REVOKED

    # Stateful runtime revocation updates the fake verifier's revocation registry
    dynamic_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_CITIZEN_HMAC_DIGEST,
        predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        credential_id="urn:uuid:vc-dynamic-revoke-77",
    )
    verifier.revoke_credential("urn:uuid:vc-dynamic-revoke-77")
    dynamic_revoked = await verifier.verify_predicate_proof(
        proof=dynamic_proof,
        expected_predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        expected_subject_token=_CITIZEN_HMAC_DIGEST,
    )
    assert dynamic_revoked.is_valid is False
    assert dynamic_revoked.status == VerifiableCredentialVerificationStatus.REVOKED

    revoked_status_list_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_CITIZEN_HMAC_DIGEST,
        predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
        scoped_land_record_id="LAND-REC-1002",
        status_list_id="https://status.agristack.gov.in/lists/2026#revoked-entry-42",
    )
    revoked_list_result = await verifier.verify_predicate_proof(
        proof=revoked_status_list_proof,
        expected_predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
        expected_subject_token=_CITIZEN_HMAC_DIGEST,
        expected_land_record_id="LAND-REC-1002",
    )
    assert revoked_list_result.is_valid is False
    assert revoked_list_result.status == VerifiableCredentialVerificationStatus.REVOKED

    tampered_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_CITIZEN_HMAC_DIGEST,
        predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        tampered=True,
    )
    tampered_result = await verifier.verify_predicate_proof(
        proof=tampered_proof,
        expected_predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        expected_subject_token=_CITIZEN_HMAC_DIGEST,
    )
    assert tampered_result.is_valid is False
    assert tampered_result.status == VerifiableCredentialVerificationStatus.TAMPERED

    valid_land_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_CITIZEN_HMAC_DIGEST,
        predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
        scoped_land_record_id="LAND-REC-1002",
    )
    altered_land_proof = valid_land_proof.model_copy(
        update={"scoped_land_record_id": "LAND-REC-9999"}
    )
    altered_result = await verifier.verify_predicate_proof(
        proof=altered_land_proof,
        expected_predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
        expected_subject_token=_CITIZEN_HMAC_DIGEST,
        expected_land_record_id="LAND-REC-9999",
    )
    assert altered_result.is_valid is False
    assert altered_result.status == VerifiableCredentialVerificationStatus.TAMPERED


@pytest.mark.asyncio
async def test_fake_vc_verifier_rejects_untrusted_issuer_subject_and_parcel_mismatch() -> None:
    verifier = FakeVerifiableCredentialVerifier()

    untrusted_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_CITIZEN_HMAC_DIGEST,
        predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        issuer_did="did:web:rogue-issuer.example",
    )
    untrusted_result = await verifier.verify_predicate_proof(
        proof=untrusted_proof,
        expected_predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        expected_subject_token=_CITIZEN_HMAC_DIGEST,
    )
    assert untrusted_result.is_valid is False
    assert untrusted_result.status == VerifiableCredentialVerificationStatus.UNTRUSTED_ISSUER

    # Registering a state issuer DID dynamically allows verification
    verifier.register_trusted_issuer("did:web:punjab.agristack.gov.in")
    state_issuer_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_CITIZEN_HMAC_DIGEST,
        predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        issuer_did="did:web:punjab.agristack.gov.in",
    )
    state_result = await verifier.verify_predicate_proof(
        proof=state_issuer_proof,
        expected_predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        expected_subject_token=_CITIZEN_HMAC_DIGEST,
    )
    assert state_result.is_valid is True

    valid_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_CITIZEN_HMAC_DIGEST,
        predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
        scoped_land_record_id="LAND-REC-1002",
    )
    wrong_subject = await verifier.verify_predicate_proof(
        proof=valid_proof,
        expected_predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
        expected_subject_token=_OTHER_CITIZEN_HMAC_DIGEST,
        expected_land_record_id="LAND-REC-1002",
    )
    assert wrong_subject.is_valid is False
    assert wrong_subject.status == VerifiableCredentialVerificationStatus.SUBJECT_MISMATCH

    wrong_parcel = await verifier.verify_predicate_proof(
        proof=valid_proof,
        expected_predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
        expected_subject_token=_CITIZEN_HMAC_DIGEST,
        expected_land_record_id="LAND-REC-2004",
    )
    assert wrong_parcel.is_valid is False
    assert wrong_parcel.status == VerifiableCredentialVerificationStatus.PREDICATE_MISMATCH


@pytest.mark.asyncio
async def test_live_vc_verifier_success_and_schema_error_and_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_CITIZEN_HMAC_DIGEST,
        predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
    )

    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer vc_live_token"
        assert str(request.url) == "https://inji-verify.mosip.gov.in/v1/vc/verify"
        body = json.loads(request.content.decode("utf-8"))
        assert body["expected_predicate"] == "is_verified_adult_farmer"
        assert body["expected_subject_token"] == _CITIZEN_HMAC_DIGEST
        return httpx.Response(
            HTTPStatus.OK,
            json={
                "is_valid": True,
                "status": "VALID",
                "verified_predicate": "is_verified_adult_farmer",
                "issuer_did": "did:web:inji.mosip.gov.in",
                "verified_at": datetime.now(UTC).isoformat(),
            },
        )

    live_verifier = LiveVerifiableCredentialVerifier(
        endpoint_url="https://inji-verify.mosip.gov.in",
        api_key="vc_live_token",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)),
    )
    verified = await live_verifier.verify_predicate_proof(
        proof=proof,
        expected_predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        expected_subject_token=_CITIZEN_HMAC_DIGEST,
    )
    assert verified.is_valid is True
    assert verified.status == VerifiableCredentialVerificationStatus.VALID

    bad_schema_verifier = LiveVerifiableCredentialVerifier(
        endpoint_url="https://inji-verify.mosip.gov.in",
        api_key="vc_live_token",
        http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(HTTPStatus.OK, json={"unexpected": True})
            )
        ),
    )
    with pytest.raises(ServiceResponsePayloadError, match="violated schema"):
        await bad_schema_verifier.verify_predicate_proof(
            proof=proof,
            expected_predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
            expected_subject_token=_CITIZEN_HMAC_DIGEST,
        )

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("VC_VERIFIER_API_ENDPOINT", raising=False)
    monkeypatch.delenv("VC_VERIFIER_API_KEY", raising=False)
    assert isinstance(create_verifiable_credential_verifier(), FakeVerifiableCredentialVerifier)

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENABLE_VC_PROOF_VERIFICATION", "true")
    with pytest.raises(ServiceConfigurationError, match="VC_VERIFIER_API_ENDPOINT"):
        create_verifiable_credential_verifier()

    monkeypatch.setenv("VC_VERIFIER_API_ENDPOINT", "https://inji-verify.mosip.gov.in")
    monkeypatch.setenv("VC_VERIFIER_API_KEY", "prod_vc_key")
    assert isinstance(create_verifiable_credential_verifier(), LiveVerifiableCredentialVerifier)
