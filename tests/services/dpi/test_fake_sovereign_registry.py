"""Unit tests for swappable Fake Sovereign DPI Registries."""

from typing import Final

import pytest

from src.config import DEV_DEFAULT_PEPPER_SECRET
from src.data_models.common import CropVerificationStatus
from src.gateway.zero_trust_identity_tokenizer import ZeroTrustIdentityTokenizer
from src.services.dpi.fake_sovereign_registry import (
    FakeBeneficiaryRegistryService,
    FakeCropAndCalamityService,
    FakeFarmerRegistryService,
    FakeLandRegistryService,
    FakeSchemePolicyService,
    build_default_fake_sovereign_registry_store,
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
