"""Unit tests for swappable Fake Sovereign DPI Registries."""

from datetime import UTC, datetime
from typing import Final

import pytest

from src.config import DEV_DEFAULT_PEPPER_SECRET
from src.data_models.common import (
    CropVerificationStatus,
    DisbursementFailureCode,
    DisbursementStatus,
    EligibilityStatus,
    GovernanceAction,
)
from src.data_models.governance import GovernanceOutcomePayload
from src.gateway.zero_trust_identity_tokenizer import ZeroTrustIdentityTokenizer
from src.services.dpi.fake_sovereign_registry import (
    FakeBeneficiaryRegistryService,
    FakeCropAndCalamityService,
    FakeFarmerRegistryService,
    FakeLandRegistryService,
    FakePaymentRailService,
    FakeSchemePolicyService,
    FakeSovereignRegistryStore,
    build_default_fake_sovereign_registry_store,
    tokenize_citizen_identifier,
)

EXPECTED_SANGRUR_SDRF_INR: Final[float] = 23800.0
EXPECTED_SEEDED_FARMER_COUNT: Final[int] = 5


@pytest.mark.asyncio
async def test_fake_farmer_and_land_registries_enforce_registration_and_owner_binding() -> None:
    """Verifies unregistered phones fail identity and wrong-owner phones fail parcel binding."""
    store = build_default_fake_sovereign_registry_store(
        pepper_secret=DEV_DEFAULT_PEPPER_SECRET,
        active_season="KHARIF-2026",
    )
    tokenizer = ZeroTrustIdentityTokenizer(pepper_key=DEV_DEFAULT_PEPPER_SECRET)
    harpreet_token = tokenizer.tokenize_id("+919812044102")
    rajesh_token = tokenizer.tokenize_id("+919812044103")
    unregistered_token = tokenizer.tokenize_id("+919812044199")

    farmer_service = FakeFarmerRegistryService(store)
    land_service = FakeLandRegistryService(store)

    assert await farmer_service.verify_identity_token(harpreet_token) is True
    assert await farmer_service.verify_identity_token(unregistered_token) is False

    owner_match = await land_service.resolve_land_record(
        harpreet_token, "104/2", district="Sangrur"
    )
    assert owner_match.is_entitled is True
    assert owner_match.owner_verified is True
    assert owner_match.taluka == "Sunam"
    assert owner_match.sdrf_relief_amount_inr == EXPECTED_SANGRUR_SDRF_INR

    wrong_owner = await land_service.resolve_land_record(rajesh_token, "104/2", district="Sangrur")
    assert wrong_owner.is_entitled is False
    assert wrong_owner.owner_verified is False
    assert wrong_owner.failure_reason is not None
    assert "OWNER_MISMATCH" in wrong_owner.failure_reason


@pytest.mark.asyncio
async def test_fake_dcs_policy_and_bank_seeding_enforce_loss_and_beneficiary_gates() -> None:
    """Verifies DCS crop loss %, policy gazette, and NPCI bank DBT seeding pre-check."""
    store = build_default_fake_sovereign_registry_store(
        pepper_secret=DEV_DEFAULT_PEPPER_SECRET,
        active_season="KHARIF-2026",
    )
    tokenizer = ZeroTrustIdentityTokenizer(pepper_key=DEV_DEFAULT_PEPPER_SECRET)
    harpreet_token = tokenizer.tokenize_id("+919812044102")
    vikram_token = tokenizer.tokenize_id("+919812044105")
    kavita_token = tokenizer.tokenize_id("+919812044106")

    crop_service = FakeCropAndCalamityService(store)
    policy_service = FakeSchemePolicyService(store)
    beneficiary_service = FakeBeneficiaryRegistryService(store)

    sangrur_dcs = await crop_service.verify_crop_cultivation(
        harpreet_token, "104/2", "Rice", "KHARIF-2026", "Sunam"
    )
    assert sangrur_dcs.survey_status == CropVerificationStatus.VERIFIED
    assert sangrur_dcs.winds_weather_trigger_met is True
    assert sangrur_dcs.meets_sdrf_loss_threshold is True

    nashik_dcs = await crop_service.verify_crop_cultivation(
        vikram_token, "99/4C", "Onion", "KHARIF-2026", "Dindori"
    )
    assert nashik_dcs.meets_sdrf_loss_threshold is False

    assert (
        await policy_service.verify_scheme_policy_coverage("Sangrur", "Rice", "KHARIF-2026") is True
    )
    assert (
        await policy_service.verify_scheme_policy_coverage("Barnala", "Wheat", "KHARIF-2026")
        is False
    )

    assert (
        await beneficiary_service.query_beneficiary_eligibility(harpreet_token, "KHARIF-2026")
        is True
    )
    assert (
        await beneficiary_service.query_beneficiary_eligibility(kavita_token, "KHARIF-2026")
        is False
    )

    roster = store.describe_public_sandbox_roster()
    assert "+919812044102" not in str(roster)
    farmers_roster = roster["farmers"]
    assert isinstance(farmers_roster, list)
    assert len(farmers_roster) == EXPECTED_SEEDED_FARMER_COUNT
    assert roster["disbursements_recorded"] == 0


@pytest.mark.asyncio
async def test_fake_registry_bundle_seeding_winds_dry_block_and_payment_rail_ledger() -> None:
    """Verifies convenience bundle seeding, dry-block overrides, and stateful FakePaymentRail."""
    store = FakeSovereignRegistryStore()
    citizen_token = tokenize_citizen_identifier("+919812099111", DEV_DEFAULT_PEPPER_SECRET)
    store.register_eligible_farmer_bundle(
        tokenized_citizen_id=citizen_token,
        farmer_id="AGRI-BUNDLE-111",
        survey_number="77/3B",
        district="Karnal",
        crop_name="Wheat",
        season="KHARIF-2026",
    )
    store.mark_winds_block_dry("DRY-TALUKA-9")
    store.mark_payment_failure_txn(
        "TXN-2026-ERR-99",
        DisbursementFailureCode.INVALID_IFSC,
    )

    crop_service = FakeCropAndCalamityService(store)
    dry_result = await crop_service.verify_crop_cultivation(
        citizen_token, "77/3B", "Wheat", "KHARIF-2026", "DRY-TALUKA-9"
    )
    assert dry_result.survey_status == CropVerificationStatus.WEATHER_TRIGGER_NOT_MET
    assert dry_result.winds_weather_trigger_met is False

    payment_service = FakePaymentRailService(store)
    success_callback = await payment_service.initiate_disbursement(
        GovernanceOutcomePayload(
            session_id="sess-pay-1",
            payload_id="ext-pay-1",
            ai_confidence_score=0.96,
            eligibility_status=EligibilityStatus.ELIGIBLE,
            governance_action=GovernanceAction.AUTO_APPROVE,
            disbursement_txn_id="TXN-2026-111222",
            disbursement_status=DisbursementStatus.PENDING,
            evaluated_at=datetime.now(UTC),
        )
    )
    assert success_callback is not None
    assert success_callback.disbursement_status == DisbursementStatus.SUCCESS

    failed_callback = await payment_service.initiate_disbursement(
        GovernanceOutcomePayload(
            session_id="sess-pay-2",
            payload_id="ext-pay-2",
            ai_confidence_score=0.96,
            eligibility_status=EligibilityStatus.ELIGIBLE,
            governance_action=GovernanceAction.AUTO_APPROVE,
            disbursement_txn_id="TXN-2026-ERR-99",
            disbursement_status=DisbursementStatus.PENDING,
            evaluated_at=datetime.now(UTC),
        )
    )
    assert failed_callback is not None
    assert failed_callback.disbursement_status == DisbursementStatus.FAILED
    assert failed_callback.failure_reason_code == DisbursementFailureCode.INVALID_IFSC
    assert store.describe_public_sandbox_roster()["disbursements_recorded"] == len(
        store.disbursements
    )
    assert len(store.disbursements) == 2  # noqa: PLR2004


def test_lookup_entitled_parcel_for_citizen_enforces_entitlement_owner_and_district() -> None:
    """Verifies lookup_entitled_parcel_for_citizen enforces owner, entitlement, and district."""
    store = FakeSovereignRegistryStore()
    owner_token = tokenize_citizen_identifier("+919812099111", DEV_DEFAULT_PEPPER_SECRET)
    other_token = tokenize_citizen_identifier("+919812099222", DEV_DEFAULT_PEPPER_SECRET)
    store.register_eligible_farmer_bundle(
        tokenized_citizen_id=owner_token,
        farmer_id="AGRI-AUTH-01",
        survey_number="77/3B",
        district="Karnal",
        crop_name="Wheat",
        season="KHARIF-2026",
        is_entitled=True,
    )
    store.register_eligible_farmer_bundle(
        tokenized_citizen_id=owner_token,
        farmer_id="AGRI-AUTH-01",
        survey_number="77/9Z",
        district="Karnal",
        crop_name="Wheat",
        season="KHARIF-2026",
        is_entitled=False,
    )

    authorized = store.lookup_entitled_parcel_for_citizen(
        "77/3B",
        tokenized_citizen_id=owner_token.upper(),
        district="करनाल",
    )
    assert authorized is not None
    assert authorized.survey_number == "77/3B"
    assert (
        store.lookup_entitled_parcel_for_citizen(
            "77/3B", tokenized_citizen_id=other_token, district="Karnal"
        )
        is None
    )
    assert (
        store.lookup_entitled_parcel_for_citizen(
            "77/3B", tokenized_citizen_id=owner_token, district="Pune"
        )
        is None
    )
    assert (
        store.lookup_entitled_parcel_for_citizen(
            "77/9Z", tokenized_citizen_id=owner_token, district="Karnal"
        )
        is None
    )
