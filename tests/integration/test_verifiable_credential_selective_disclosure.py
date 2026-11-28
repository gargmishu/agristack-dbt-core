"""Integration tests for Opt-In W3C Verifiable Credential Gate-3 Flow & Zero SQL VC Persistence.

Verifies end-to-end across ClaimOrchestrator, ClaimAdjudicator, FakeFarmerRegistryService,
FakeLandRegistryService, and SQLite LedgerPersistenceService that:
1. Valid selective-disclosure proofs (`is_verified_adult_farmer` + `is_entitled_to_land_parcel`)
   approve eligible claims without exposing raw VC identity or 7/12 land title attributes.
2. Expired, revoked, and tampered proofs fail closed to `AUTO_REJECT` with deterministic
   statutory reason codes (`IDENTITY_NOT_VERIFIED` / `LAND_RECORD_NOT_FOUND`).
3. Post-run full SQLite table scan confirms ZERO VC credential IDs, issuer DIDs, cryptographic
   proof values, or raw VC attributes are persisted to disk.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

import pytest

from src.data_models.common import (
    ApplicationIntent,
    ChannelType,
    DomainEntityKey,
    GovernanceAction,
    LanguageLocale,
    PayloadType,
    RejectionReasonCode,
    StructureLevel,
)
from src.data_models.dpi import SelectiveDisclosurePredicate
from src.data_models.governance import ExtractedEntityPayload
from src.data_models.public_agent import PublicAgentStandardizedIntakePayload
from src.orchestrator import ClaimAdjudicator, ClaimOrchestrator
from src.services.dpi import (
    FakeFarmerRegistryService,
    FakeLandRegistryService,
    FakeSovereignRegistryStore,
    FakeVerifiableCredentialVerifier,
    build_fake_selective_disclosure_proof,
)
from src.services.persistence import LedgerPersistenceService

_FARMER_HMAC_DIGEST: Final[str] = "a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"
_SURVEY_NUMBER: Final[str] = "LAND-REC-1002"


def _build_intake_and_entities(
    session_id: str,
) -> tuple[PublicAgentStandardizedIntakePayload, ExtractedEntityPayload]:
    intake = PublicAgentStandardizedIntakePayload(
        session_id=session_id,
        tokenized_citizen_id=_FARMER_HMAC_DIGEST,
        channel_type=ChannelType.WHATSAPP,
        payload_type=PayloadType.TEXT,
        structure_level=StructureLevel.FREE_TEXT,
        language_locale=LanguageLocale.HINDI,
        unprocessed_input_content="District Karnal, Wheat crop damaged, survey LAND-REC-1002",
        received_at=datetime.now(UTC),
    )
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.96,
        domain_entities={
            DomainEntityKey.DISTRICT: "Karnal",
            DomainEntityKey.CROP_NAME: "Wheat",
            DomainEntityKey.SURVEY_NUMBER: _SURVEY_NUMBER,
        },
        is_adversarial_attempt=False,
        is_structured_menu_bypass=False,
    )
    return intake, extracted


def _build_vc_orchestrator(
    database_path: Path,
) -> tuple[ClaimOrchestrator, LedgerPersistenceService]:
    store = FakeSovereignRegistryStore()
    store.register_eligible_farmer_bundle(
        tokenized_citizen_id=_FARMER_HMAC_DIGEST,
        farmer_id="AGRI-VC-9001",
        survey_number=_SURVEY_NUMBER,
        district="Karnal",
        crop_name="Wheat",
        season="KHARIF-2026",
    )
    verifier = FakeVerifiableCredentialVerifier()
    adjudicator = ClaimAdjudicator(
        identity_service=FakeFarmerRegistryService(store, vc_verifier=verifier),
        land_service=FakeLandRegistryService(store, vc_verifier=verifier),
        fake_registry_store=store,
    )
    persistence = LedgerPersistenceService(database_url=f"sqlite:///{database_path}")
    orchestrator = ClaimOrchestrator(
        claim_adjudicator=adjudicator,
        ledger_persistence_service=persistence,
        fake_registry_store=store,
    )
    return orchestrator, persistence


@pytest.mark.asyncio
async def test_vc_selective_disclosure_approves_valid_proofs_and_persists_zero_vc_data(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "vc_zero_persistence.db"
    orchestrator, persistence = _build_vc_orchestrator(database_path)
    identity_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_FARMER_HMAC_DIGEST,
        predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
        credential_id="urn:uuid:vc-ephemeral-farmer-9001",
        issuer_did="did:web:inji.mosip.gov.in",
    )
    land_proof = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_FARMER_HMAC_DIGEST,
        predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
        scoped_land_record_id=_SURVEY_NUMBER,
        credential_id="urn:uuid:vc-ephemeral-land-9002",
        issuer_did="did:web:cadastral.agristack.gov.in",
    )
    intake, extracted = _build_intake_and_entities("sess-vc-valid-001")

    try:
        result = await orchestrator.execute_orchestration_cycle(
            intake=intake,
            extracted_entities=extracted,
            active_season="KHARIF-2026",
            identity_vc_proof=identity_proof,
            land_vc_proof=land_proof,
        )
        assert result.governance_outcome.governance_action == GovernanceAction.AUTO_APPROVE
    finally:
        persistence.dispose()

    # Audit every cell across every SQLite table: zero VC proof blobs, DIDs, or credential URNs
    forbidden_vc_markers = (
        identity_proof.credential_id,
        land_proof.credential_id,
        identity_proof.issuer_did,
        land_proof.issuer_did,
        identity_proof.proof_value,
        land_proof.proof_value,
        "is_verified_adult_farmer",
        "is_entitled_to_land_parcel",
        "DataIntegrityProof",
    )
    connection = sqlite3.connect(str(database_path))
    try:
        tables = [
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        assert len(tables) > 0
        for table_name in tables:
            rows = connection.execute(f'SELECT * FROM "{table_name}"').fetchall()  # noqa: S608
            for row in rows:
                row_text = " ".join(str(cell) for cell in row if cell is not None)
                for marker in forbidden_vc_markers:
                    assert marker not in row_text, (
                        f"VC proof marker '{marker}' leaked into SQLite table '{table_name}'"
                    )
    finally:
        connection.close()


@pytest.mark.asyncio
async def test_vc_selective_disclosure_rejects_expired_revoked_and_tampered_proofs(
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC)
    database_path = tmp_path / "vc_rejections.db"
    orchestrator, persistence = _build_vc_orchestrator(database_path)
    valid_identity = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_FARMER_HMAC_DIGEST,
        predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
    )
    valid_land = build_fake_selective_disclosure_proof(
        subject_tokenized_id=_FARMER_HMAC_DIGEST,
        predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
        scoped_land_record_id=_SURVEY_NUMBER,
    )

    try:
        # 1. Expired identity VC -> AUTO_REJECT (IDENTITY_NOT_VERIFIED)
        expired_identity = build_fake_selective_disclosure_proof(
            subject_tokenized_id=_FARMER_HMAC_DIGEST,
            predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
            issued_at=now - timedelta(days=20),
            expires_at=now - timedelta(seconds=30),
        )
        intake_1, extracted_1 = _build_intake_and_entities("sess-vc-expired-001")
        result_expired = await orchestrator.execute_orchestration_cycle(
            intake=intake_1,
            extracted_entities=extracted_1,
            active_season="KHARIF-2026",
            identity_vc_proof=expired_identity,
            land_vc_proof=valid_land,
        )
        assert result_expired.governance_outcome.governance_action == GovernanceAction.AUTO_REJECT
        assert (
            result_expired.governance_outcome.rejection_reason
            == RejectionReasonCode.IDENTITY_NOT_VERIFIED
        )

        # 2. Revoked land VC -> AUTO_REJECT (LAND_RECORD_NOT_FOUND)
        revoked_land = build_fake_selective_disclosure_proof(
            subject_tokenized_id=_FARMER_HMAC_DIGEST,
            predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
            scoped_land_record_id=_SURVEY_NUMBER,
            credential_id="urn:uuid:vc-revoked-land-001",
        )
        intake_2, extracted_2 = _build_intake_and_entities("sess-vc-revoked-002")
        result_revoked = await orchestrator.execute_orchestration_cycle(
            intake=intake_2,
            extracted_entities=extracted_2,
            active_season="KHARIF-2026",
            identity_vc_proof=valid_identity,
            land_vc_proof=revoked_land,
        )
        assert result_revoked.governance_outcome.governance_action == GovernanceAction.AUTO_REJECT
        assert (
            result_revoked.governance_outcome.rejection_reason
            == RejectionReasonCode.LAND_RECORD_NOT_FOUND
        )

        # 3. Tampered identity VC -> AUTO_REJECT (IDENTITY_NOT_VERIFIED)
        tampered_identity = build_fake_selective_disclosure_proof(
            subject_tokenized_id=_FARMER_HMAC_DIGEST,
            predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
            tampered=True,
        )
        intake_3, extracted_3 = _build_intake_and_entities("sess-vc-tampered-003")
        result_tampered = await orchestrator.execute_orchestration_cycle(
            intake=intake_3,
            extracted_entities=extracted_3,
            active_season="KHARIF-2026",
            identity_vc_proof=tampered_identity,
            land_vc_proof=valid_land,
        )
        assert result_tampered.governance_outcome.governance_action == GovernanceAction.AUTO_REJECT
        assert (
            result_tampered.governance_outcome.rejection_reason
            == RejectionReasonCode.IDENTITY_NOT_VERIFIED
        )
    finally:
        persistence.dispose()
