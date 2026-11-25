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
from src.services.dpi.dpi_mock_fixtures import (
    EXCLUDED_POLICY_PREFIX,
    INELIGIBLE_CROP_PREFIX,
    UNMET_WINDS_BLOCK_PREFIX,
    UNVERIFIED_IDENTITY_PREFIX,
)

MOCK_CITIZEN_TOKEN: Final[str] = "a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e"  # noqa: S105


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_duplicate_claim() -> None:
    adjudicator = ClaimAdjudicator()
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
        tokenized_citizen_id=MOCK_CITIZEN_TOKEN,
        extracted_payload=extracted,
        active_season="KHARIF-2026",
        approved_payouts_ledger={(MOCK_CITIZEN_TOKEN, "KHARIF-2026")},
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.AUTO_REJECT
    assert outcome.rejection_reason == RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_high_confidence_auto_approve() -> None:
    adjudicator = ClaimAdjudicator()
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
        tokenized_citizen_id=MOCK_CITIZEN_TOKEN,
        extracted_payload=extracted,
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.AUTO_APPROVE
    assert outcome.disbursement_txn_id is not None
    assert outcome.disbursement_status == DisbursementStatus.PENDING
    assert outcome.crop_verification_source == CropVerificationSource.AGRISTACK_DCS
    assert outcome.crop_verification_status == CropVerificationStatus.VERIFIED


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_low_confidence_escalation() -> None:
    adjudicator = ClaimAdjudicator()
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
        tokenized_citizen_id=MOCK_CITIZEN_TOKEN,
        extracted_payload=extracted,
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.ROUTE_FOR_MANUAL_REVIEW
    assert outcome.escalation_case_id is not None


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_adversarial_zeroing() -> None:
    adjudicator = ClaimAdjudicator()
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.95,
        domain_entities={DomainEntityKey.DISTRICT: "Karnal"},
        is_adversarial_attempt=True,
    )
    context = ClaimEvaluationPayload(
        session_id="sess_eval_3",
        payload_id="ext_eval_3",
        tokenized_citizen_id=MOCK_CITIZEN_TOKEN,
        extracted_payload=extracted,
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.ROUTE_FOR_MANUAL_REVIEW
    assert outcome.ai_confidence_score == 0.0


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_unverified_identity() -> None:
    adjudicator = ClaimAdjudicator()
    unverified_token = UNVERIFIED_IDENTITY_PREFIX + "a" * (64 - len(UNVERIFIED_IDENTITY_PREFIX))
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.92,
        domain_entities={DomainEntityKey.DISTRICT: "Karnal"},
    )
    context = ClaimEvaluationPayload(
        session_id="sess_eval_4",
        payload_id="ext_eval_4",
        tokenized_citizen_id=unverified_token,
        extracted_payload=extracted,
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.AUTO_REJECT
    assert outcome.rejection_reason == RejectionReasonCode.IDENTITY_NOT_VERIFIED


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_cadastral_mismatch() -> None:
    adjudicator = ClaimAdjudicator()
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
        tokenized_citizen_id=MOCK_CITIZEN_TOKEN,
        extracted_payload=extracted,
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.AUTO_REJECT
    assert outcome.rejection_reason == RejectionReasonCode.LAND_RECORD_NOT_FOUND


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_ineligible_crop_type() -> None:
    adjudicator = ClaimAdjudicator()
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.94,
        domain_entities={
            DomainEntityKey.DISTRICT: "Nashik",
            DomainEntityKey.CROP_NAME: f"{INELIGIBLE_CROP_PREFIX}_TOBACCO",
            DomainEntityKey.SURVEY_NUMBER: "LAND-REC-1002",
        },
    )
    context = ClaimEvaluationPayload(
        session_id="sess_eval_crop",
        payload_id="ext_eval_crop",
        tokenized_citizen_id=MOCK_CITIZEN_TOKEN,
        extracted_payload=extracted,
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.AUTO_REJECT
    assert outcome.rejection_reason == RejectionReasonCode.INELIGIBLE_CROP_TYPE
    assert outcome.crop_verification_source == CropVerificationSource.AGRISTACK_DCS
    assert outcome.crop_verification_status == CropVerificationStatus.CROP_MISMATCH


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_scheme_policy_exclusion() -> None:
    adjudicator = ClaimAdjudicator()
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.94,
        domain_entities={
            DomainEntityKey.DISTRICT: f"{EXCLUDED_POLICY_PREFIX}_NASHIK",
            DomainEntityKey.CROP_NAME: "Onion",
            DomainEntityKey.SURVEY_NUMBER: "LAND-REC-1002",
        },
    )
    context = ClaimEvaluationPayload(
        session_id="sess_eval_policy",
        payload_id="ext_eval_policy",
        tokenized_citizen_id=MOCK_CITIZEN_TOKEN,
        extracted_payload=extracted,
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.AUTO_REJECT
    assert outcome.rejection_reason == RejectionReasonCode.POLICY_EXCLUSION


@pytest.mark.asyncio
async def test_claim_adjudicator_evaluate_claim_beneficiary_registry_exclusion() -> None:
    adjudicator = ClaimAdjudicator()
    extracted = ExtractedEntityPayload(
        application_intent=ApplicationIntent.APPLY_SUBSIDY,
        ai_confidence_score=0.94,
        domain_entities={
            DomainEntityKey.DISTRICT: "Karnal",
            DomainEntityKey.CROP_NAME: "Wheat",
            DomainEntityKey.SURVEY_NUMBER: "LAND-REC-1002",
            DomainEntityKey.SUBSIDY_SCHEME_ID: f"{EXCLUDED_POLICY_PREFIX}_SCHEME_2026",
        },
    )
    context = ClaimEvaluationPayload(
        session_id="sess_eval_beneficiary_excl",
        payload_id="ext_eval_beneficiary_excl",
        tokenized_citizen_id=MOCK_CITIZEN_TOKEN,
        extracted_payload=extracted,
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.AUTO_REJECT
    assert outcome.rejection_reason == RejectionReasonCode.POLICY_EXCLUSION


@pytest.mark.asyncio
async def test_claim_adjudicator_escalates_high_confidence_claim_missing_mandatory_entity() -> None:
    adjudicator = ClaimAdjudicator()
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
        tokenized_citizen_id=MOCK_CITIZEN_TOKEN,
        extracted_payload=extracted,
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.ROUTE_FOR_MANUAL_REVIEW
    assert outcome.disbursement_txn_id is None
    assert outcome.escalation_case_id is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("survey_number", "crop_name", "expected_status"),
    [
        ("DCS-PLOT-PENDING-202", "Wheat", CropVerificationStatus.PENDING_SURVEY),
        ("DCS-PLOT-DISPUTED-303", "Soybean", CropVerificationStatus.DISPUTED),
        ("DCS-PLOT-LOWCONF-404", "Onion", CropVerificationStatus.VERIFIED),
    ],
)
async def test_claim_adjudicator_escalates_pending_disputed_or_low_confidence_dcs(
    survey_number: str,
    crop_name: str,
    expected_status: CropVerificationStatus,
) -> None:
    adjudicator = ClaimAdjudicator()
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
        tokenized_citizen_id=MOCK_CITIZEN_TOKEN,
        extracted_payload=extracted,
    )

    outcome = await adjudicator.evaluate_claim(context)
    assert outcome.governance_action == GovernanceAction.ROUTE_FOR_MANUAL_REVIEW
    assert outcome.disbursement_txn_id is None
    assert outcome.escalation_case_id is not None
    assert outcome.crop_verification_source == CropVerificationSource.AGRISTACK_DCS
    assert outcome.crop_verification_status == expected_status


@pytest.mark.asyncio
async def test_claim_adjudicator_dcs_crop_mismatch_and_unmet_winds_weather_trigger() -> None:
    adjudicator = ClaimAdjudicator()

    # Seeded DCS plot cultivated Paddy; claiming Cotton triggers explicit CROP_MISMATCH reject
    mismatch_outcome = await adjudicator.evaluate_claim(
        ClaimEvaluationPayload(
            session_id="sess_dcs_crop_mismatch",
            payload_id="ext_dcs_crop_mismatch",
            tokenized_citizen_id=MOCK_CITIZEN_TOKEN,
            extracted_payload=ExtractedEntityPayload(
                application_intent=ApplicationIntent.APPLY_SUBSIDY,
                ai_confidence_score=0.96,
                domain_entities={
                    DomainEntityKey.DISTRICT: "Karnal",
                    DomainEntityKey.CROP_NAME: "Cotton",
                    DomainEntityKey.SURVEY_NUMBER: "DCS-PLOT-PADDY-101",
                },
            ),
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
            tokenized_citizen_id=MOCK_CITIZEN_TOKEN,
            extracted_payload=ExtractedEntityPayload(
                application_intent=ApplicationIntent.APPLY_SUBSIDY,
                ai_confidence_score=0.96,
                domain_entities={
                    DomainEntityKey.DISTRICT: "Karnal",
                    DomainEntityKey.TALUKA: f"{UNMET_WINDS_BLOCK_PREFIX}_01",
                    DomainEntityKey.CROP_NAME: "Paddy",
                    DomainEntityKey.SURVEY_NUMBER: "DCS-PLOT-PADDY-101",
                },
            ),
        )
    )
    assert weather_outcome.governance_action == GovernanceAction.AUTO_REJECT
    assert weather_outcome.rejection_reason == RejectionReasonCode.POLICY_EXCLUSION
    assert weather_outcome.crop_verification_source == CropVerificationSource.AGRISTACK_DCS_WINDS
    assert (
        weather_outcome.crop_verification_status == CropVerificationStatus.WEATHER_TRIGGER_NOT_MET
    )
