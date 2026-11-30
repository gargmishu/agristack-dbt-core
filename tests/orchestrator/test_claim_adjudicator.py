"""Unit tests for Layer 4 ClaimAdjudicator Gate-3 decision matrix using stateful Fake DPI."""

from typing import Final

import pytest

from src.data_models.common import (
    ApplicationIntent,
    CropVerificationSource,
    CropVerificationStatus,
    DisbursementStatus,
    DomainEntityKey,
    GovernanceAction,
    RejectionReasonCode,
)
from src.data_models.governance import (
    ClaimEvaluationPayload,
    ExtractedEntityPayload,
)
from src.orchestrator.claim_adjudicator import ClaimAdjudicator
from src.services.dpi import (
    FakeDcsCalamityRecord,
    FakeFarmerRecord,
    FakeLandParcelRecord,
    FakeSovereignRegistryStore,
)

TEST_CITIZEN_TOKEN: Final[str] = "a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"  # noqa: S105
UNREGISTERED_CITIZEN_TOKEN: Final[str] = "0" * 64  # noqa: S105


def _build_seeded_adjudicator(
    *,
    district: str = "Karnal",
    crop_name: str = "Wheat",
    survey_number: str = "LAND-REC-1002",
    season: str = "KHARIF-2026",
    is_bank_dbt_seeded: bool = True,
) -> tuple[ClaimAdjudicator, FakeSovereignRegistryStore]:
    """Builds a ClaimAdjudicator backed by a FakeSovereignRegistryStore with one eligible farmer."""
    store = FakeSovereignRegistryStore()
    store.register_eligible_farmer_bundle(
        tokenized_citizen_id=TEST_CITIZEN_TOKEN,
        farmer_id="AGRI-ADJ-001",
        survey_number=survey_number,
        district=district,
        crop_name=crop_name,
        season=season,
        is_bank_dbt_seeded=is_bank_dbt_seeded,
    )
    return ClaimAdjudicator(fake_registry_store=store), store


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_duplicate_claim() -> None:
    adjudicator, _ = _build_seeded_adjudicator()
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.95,
        domain_entities={
            DomainEntityKey.DISTRICT: "Karnal",
            DomainEntityKey.CROP_NAME: "Wheat",
            DomainEntityKey.SURVEY_NUMBER: "LAND-REC-1002",
        },
    )
    context = ClaimEvaluationPayload(
        session_id="sess_eval_dup",
        payload_id="ext_eval_dup",
        tokenized_citizen_id=TEST_CITIZEN_TOKEN,
        extracted_payload=extracted,
        active_season="KHARIF-2026",
        approved_payouts_ledger={(TEST_CITIZEN_TOKEN, "KHARIF-2026")},
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.AUTO_REJECT
    assert outcome.rejection_reason == RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_high_confidence_auto_approve() -> None:
    adjudicator, _ = _build_seeded_adjudicator()
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.92,
        domain_entities={
            DomainEntityKey.DISTRICT: "Karnal",
            DomainEntityKey.CROP_NAME: "Wheat",
            DomainEntityKey.SURVEY_NUMBER: "LAND-REC-1002",
        },
    )
    context = ClaimEvaluationPayload(
        session_id="sess_eval_1",
        payload_id="ext_eval_1",
        tokenized_citizen_id=TEST_CITIZEN_TOKEN,
        extracted_payload=extracted,
        active_season="KHARIF-2026",
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.AUTO_APPROVE
    assert outcome.disbursement_txn_id is not None
    assert outcome.disbursement_status == DisbursementStatus.PENDING
    assert outcome.crop_verification_source == CropVerificationSource.AGRISTACK_DCS_WINDS
    assert outcome.crop_verification_status == CropVerificationStatus.VERIFIED


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_low_confidence_escalation() -> None:
    adjudicator, _ = _build_seeded_adjudicator()
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.70,
        domain_entities={
            DomainEntityKey.DISTRICT: "Karnal",
            DomainEntityKey.CROP_NAME: "Wheat",
        },
    )
    context = ClaimEvaluationPayload(
        session_id="sess_eval_2",
        payload_id="ext_eval_2",
        tokenized_citizen_id=TEST_CITIZEN_TOKEN,
        extracted_payload=extracted,
        active_season="KHARIF-2026",
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.ROUTE_FOR_MANUAL_REVIEW
    assert outcome.escalation_case_id is not None


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_adversarial_zeroing() -> None:
    adjudicator, _ = _build_seeded_adjudicator()
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.95,
        domain_entities={DomainEntityKey.DISTRICT: "Karnal"},
        is_adversarial_attempt=True,
    )
    context = ClaimEvaluationPayload(
        session_id="sess_eval_3",
        payload_id="ext_eval_3",
        tokenized_citizen_id=TEST_CITIZEN_TOKEN,
        extracted_payload=extracted,
        active_season="KHARIF-2026",
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.ROUTE_FOR_MANUAL_REVIEW
    assert outcome.ai_confidence_score == 0.0


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_unverified_identity() -> None:
    adjudicator, _ = _build_seeded_adjudicator()
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.92,
        domain_entities={DomainEntityKey.DISTRICT: "Karnal"},
    )
    context = ClaimEvaluationPayload(
        session_id="sess_eval_4",
        payload_id="ext_eval_4",
        tokenized_citizen_id=UNREGISTERED_CITIZEN_TOKEN,
        extracted_payload=extracted,
        active_season="KHARIF-2026",
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.AUTO_REJECT
    assert outcome.rejection_reason == RejectionReasonCode.IDENTITY_NOT_VERIFIED


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_cadastral_mismatch() -> None:
    adjudicator, _ = _build_seeded_adjudicator()
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.92,
        domain_entities={
            DomainEntityKey.DISTRICT: "Karnal",
            DomainEntityKey.CROP_NAME: "Wheat",
            DomainEntityKey.SURVEY_NUMBER: "INVALID_LAND_REC_9999",
        },
    )
    context = ClaimEvaluationPayload(
        session_id="sess_eval_5",
        payload_id="ext_eval_5",
        tokenized_citizen_id=TEST_CITIZEN_TOKEN,
        extracted_payload=extracted,
        active_season="KHARIF-2026",
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.AUTO_REJECT
    assert outcome.rejection_reason == RejectionReasonCode.LAND_RECORD_NOT_FOUND


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_ineligible_crop_type() -> None:
    adjudicator, _ = _build_seeded_adjudicator(
        district="Nashik",
        crop_name="Onion",
        survey_number="LAND-REC-1002",
    )
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.94,
        domain_entities={
            DomainEntityKey.DISTRICT: "Nashik",
            DomainEntityKey.CROP_NAME: "Tobacco",
            DomainEntityKey.SURVEY_NUMBER: "LAND-REC-1002",
        },
    )
    context = ClaimEvaluationPayload(
        session_id="sess_eval_crop",
        payload_id="ext_eval_crop",
        tokenized_citizen_id=TEST_CITIZEN_TOKEN,
        extracted_payload=extracted,
        active_season="KHARIF-2026",
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.AUTO_REJECT
    assert outcome.rejection_reason == RejectionReasonCode.INELIGIBLE_CROP_TYPE
    assert outcome.crop_verification_source == CropVerificationSource.AGRISTACK_DCS_WINDS
    assert outcome.crop_verification_status == CropVerificationStatus.CROP_MISMATCH


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_scheme_policy_exclusion() -> None:
    store = FakeSovereignRegistryStore()
    store.register_farmer(
        FakeFarmerRecord(
            farmer_id="AGRI-POL-001",
            display_label="Unnotified District Farmer",
            masked_mobile="XXXXXX5001",
            tokenized_citizen_id=TEST_CITIZEN_TOKEN,
            is_active_farmer=True,
            is_bank_dbt_seeded=True,
            enrolled_seasons=("KHARIF-2026",),
        )
    )
    store.register_parcel(
        FakeLandParcelRecord(
            land_record_key="LAND-REC-1002",
            survey_number="LAND-REC-1002",
            district="Barnala",
            taluka="Tapa",
            village="Dhanaula",
            owner_tokenized_citizen_id=TEST_CITIZEN_TOKEN,
            owner_farmer_id="AGRI-POL-001",
            is_entitled=True,
            land_area_hectares=1.2,
            sdrf_rate_per_ha_inr=17000.0,
        )
    )
    store.register_dcs_record(
        FakeDcsCalamityRecord(
            summary_id="UFSI-FSS-2026-BARNALA-1",
            survey_number="LAND-REC-1002",
            district="Barnala",
            taluka="Tapa",
            season="KHARIF-2026",
            sown_crops=("ONION",),
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=0.95,
            winds_weather_trigger_met=True,
            crop_loss_percentage=42.0,
        )
    )
    adjudicator = ClaimAdjudicator(fake_registry_store=store)
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.94,
        domain_entities={
            DomainEntityKey.DISTRICT: "Barnala",
            DomainEntityKey.CROP_NAME: "Onion",
            DomainEntityKey.SURVEY_NUMBER: "LAND-REC-1002",
        },
    )
    context = ClaimEvaluationPayload(
        session_id="sess_eval_policy",
        payload_id="ext_eval_policy",
        tokenized_citizen_id=TEST_CITIZEN_TOKEN,
        extracted_payload=extracted,
        active_season="KHARIF-2026",
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.AUTO_REJECT
    assert outcome.rejection_reason == RejectionReasonCode.POLICY_EXCLUSION


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_beneficiary_registry_exclusion() -> None:
    adjudicator, _ = _build_seeded_adjudicator(is_bank_dbt_seeded=False)
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.94,
        domain_entities={
            DomainEntityKey.DISTRICT: "Karnal",
            DomainEntityKey.CROP_NAME: "Wheat",
            DomainEntityKey.SURVEY_NUMBER: "LAND-REC-1002",
        },
    )
    context = ClaimEvaluationPayload(
        session_id="sess_eval_beneficiary_excl",
        payload_id="ext_eval_beneficiary_excl",
        tokenized_citizen_id=TEST_CITIZEN_TOKEN,
        extracted_payload=extracted,
        active_season="KHARIF-2026",
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.AUTO_REJECT
    assert outcome.rejection_reason == RejectionReasonCode.POLICY_EXCLUSION


@pytest.mark.asyncio
async def test_claim_adjudicator_escalates_high_confidence_claim_missing_mandatory_entity() -> None:
    adjudicator, _ = _build_seeded_adjudicator()
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.92,
        domain_entities={
            DomainEntityKey.CROP_NAME: "Rice",
        },
    )
    context = ClaimEvaluationPayload(
        session_id="sess_eval_incomplete_high_conf",
        payload_id="ext_eval_incomplete_high_conf",
        tokenized_citizen_id=TEST_CITIZEN_TOKEN,
        extracted_payload=extracted,
        active_season="KHARIF-2026",
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.ROUTE_FOR_MANUAL_REVIEW
    assert outcome.disbursement_txn_id is None
    assert outcome.escalation_case_id is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("survey_number", "crop_name", "expected_status", "confidence", "loss_pct"),
    [
        ("DCS-PLOT-PENDING-202", "Wheat", CropVerificationStatus.PENDING_SURVEY, 0.70, None),
        ("DCS-PLOT-DISPUTED-303", "Soybean", CropVerificationStatus.DISPUTED, 0.65, None),
        ("DCS-PLOT-LOWCONF-404", "Onion", CropVerificationStatus.VERIFIED, 0.72, 42.0),
    ],
)
async def test_claim_adjudicator_escalates_pending_disputed_or_low_confidence_dcs(
    survey_number: str,
    crop_name: str,
    expected_status: CropVerificationStatus,
    confidence: float,
    loss_pct: float | None,
) -> None:
    store = FakeSovereignRegistryStore()
    store.register_eligible_farmer_bundle(
        tokenized_citizen_id=TEST_CITIZEN_TOKEN,
        farmer_id="AGRI-DCS-ESC",
        survey_number=survey_number,
        district="Karnal",
        crop_name=crop_name,
        season="KHARIF-2026",
        survey_status=expected_status,
        verification_confidence=confidence,
        crop_loss_percentage=loss_pct,
    )
    adjudicator = ClaimAdjudicator(fake_registry_store=store)
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.95,
        domain_entities={
            DomainEntityKey.DISTRICT: "Karnal",
            DomainEntityKey.CROP_NAME: crop_name,
            DomainEntityKey.SURVEY_NUMBER: survey_number,
        },
    )
    context = ClaimEvaluationPayload(
        session_id=f"sess_{survey_number.lower()}",
        payload_id=f"ext_{survey_number.lower()}",
        tokenized_citizen_id=TEST_CITIZEN_TOKEN,
        extracted_payload=extracted,
        active_season="KHARIF-2026",
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.ROUTE_FOR_MANUAL_REVIEW
    assert outcome.disbursement_txn_id is None
    assert outcome.escalation_case_id is not None
    assert outcome.crop_verification_source == CropVerificationSource.AGRISTACK_DCS_WINDS
    assert outcome.crop_verification_status == expected_status


@pytest.mark.asyncio
async def test_claim_adjudicator_dcs_crop_mismatch_and_unmet_winds_weather_trigger() -> None:
    adjudicator, store = _build_seeded_adjudicator(
        district="Karnal",
        crop_name="Paddy",
        survey_number="DCS-PLOT-PADDY-101",
    )
    store.mark_winds_block_dry("DRY_BLOCK_01")

    # Seeded DCS plot cultivated Paddy; claiming Cotton triggers explicit CROP_MISMATCH reject
    mismatch_outcome = await adjudicator.evaluate_claim(
        ClaimEvaluationPayload(
            session_id="sess_dcs_crop_mismatch",
            payload_id="ext_dcs_crop_mismatch",
            tokenized_citizen_id=TEST_CITIZEN_TOKEN,
            extracted_payload=ExtractedEntityPayload(
                application_intent=ApplicationIntent.APPLY_SUBSIDY,
                ai_confidence_score=0.96,
                domain_entities={
                    DomainEntityKey.DISTRICT: "Karnal",
                    DomainEntityKey.CROP_NAME: "Cotton",
                    DomainEntityKey.SURVEY_NUMBER: "DCS-PLOT-PADDY-101",
                },
            ),
            active_season="KHARIF-2026",
        )
    )
    assert mismatch_outcome.governance_action == GovernanceAction.AUTO_REJECT
    assert mismatch_outcome.rejection_reason == RejectionReasonCode.INELIGIBLE_CROP_TYPE
    assert mismatch_outcome.crop_verification_status == CropVerificationStatus.CROP_MISMATCH

    # Unmet block-level WINDS / IMD weather calamity trigger triggers POLICY_EXCLUSION reject
    weather_outcome = await adjudicator.evaluate_claim(
        ClaimEvaluationPayload(
            session_id="sess_winds_unmet",
            payload_id="ext_winds_unmet",
            tokenized_citizen_id=TEST_CITIZEN_TOKEN,
            extracted_payload=ExtractedEntityPayload(
                application_intent=ApplicationIntent.APPLY_SUBSIDY,
                ai_confidence_score=0.96,
                domain_entities={
                    DomainEntityKey.DISTRICT: "Karnal",
                    DomainEntityKey.TALUKA: "DRY_BLOCK_01",
                    DomainEntityKey.CROP_NAME: "Paddy",
                    DomainEntityKey.SURVEY_NUMBER: "DCS-PLOT-PADDY-101",
                },
            ),
            active_season="KHARIF-2026",
        )
    )
    assert weather_outcome.governance_action == GovernanceAction.AUTO_REJECT
    assert weather_outcome.rejection_reason == RejectionReasonCode.POLICY_EXCLUSION
    assert weather_outcome.crop_verification_source == CropVerificationSource.AGRISTACK_DCS_WINDS
    assert (
        weather_outcome.crop_verification_status == CropVerificationStatus.WEATHER_TRIGGER_NOT_MET
    )


@pytest.mark.asyncio
async def test_claim_adjudicator_blocks_devanagari_digit_and_alias_duplicate_parcel() -> None:
    """Verifies Gate 3 blocks Devanagari district + Devanagari-digit survey against ASCII ledger."""
    adjudicator, _store = _build_seeded_adjudicator(
        district="Pune",
        crop_name="Wheat",
        survey_number="124/2A",
    )

    outcome = await adjudicator.evaluate_claim(
        ClaimEvaluationPayload(
            session_id="sess_devanagari_parcel_dup",
            payload_id="ext_devanagari_parcel_dup",
            tokenized_citizen_id=TEST_CITIZEN_TOKEN,
            extracted_payload=ExtractedEntityPayload(
                application_intent=ApplicationIntent.APPLY_SUBSIDY,
                ai_confidence_score=0.96,
                domain_entities={
                    DomainEntityKey.DISTRICT: "पुणे",
                    DomainEntityKey.CROP_NAME: "Wheat",
                    DomainEntityKey.SURVEY_NUMBER: "१२४/२A",
                },
            ),
            approved_parcels_ledger={("Pune", "124/2A", "KHARIF-2026")},
            active_season="KHARIF-2026",
        )
    )

    assert outcome.governance_action == GovernanceAction.AUTO_REJECT
    assert outcome.rejection_reason == RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON
