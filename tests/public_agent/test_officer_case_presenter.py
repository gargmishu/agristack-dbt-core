"""Unit tests for OfficerCasePresenter (typed officer queue Zero-PII evidence hydration)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Final

import pytest

from src.data_models.caseworker import (
    CaseworkerCaseReviewPayload,
    CitizenClarificationPayload,
    PresentedOfficerCasePayload,
)
from src.data_models.common import (
    ApplicationIntent,
    CropVerificationStatus,
    DomainEntityKey,
    EscalationReasonCode,
)
from src.domain.taxonomy import EscalationReasonHint
from src.public_agent.officer_case_presenter import OfficerCasePresenter
from src.services.dpi import FakeSovereignRegistryStore
from src.services.persistence import LedgerPersistenceService

_OWNER_TOKEN: Final[str] = "a" * 64
_OTHER_TOKEN: Final[str] = "b" * 64


@pytest.fixture
def ledger_persistence() -> Iterator[LedgerPersistenceService]:
    """Provides a clean in-memory SQLite ledger disposed automatically after each test."""
    persistence = LedgerPersistenceService(database_url="sqlite:///:memory:")
    try:
        yield persistence
    finally:
        persistence.dispose()


@pytest.fixture
def seeded_registry_store() -> FakeSovereignRegistryStore:
    """Provides a FakeSovereignRegistryStore with one entitled parcel owned by _OWNER_TOKEN."""
    store = FakeSovereignRegistryStore()
    store.register_eligible_farmer_bundle(
        tokenized_citizen_id=_OWNER_TOKEN,
        farmer_id="AGRI-PRES-01",
        survey_number="45/1B",
        district="Karnal",
        crop_name="Wheat",
        taluka="Nilokheri",
        village="Taraori",
        land_area_hectares=2.0,
        sdrf_rate_per_ha_inr=17_000.0,
    )
    return store


def _seed_claim_metadata(
    persistence: LedgerPersistenceService,
    *,
    claim_id: str,
    metadata: dict[str, object],
    tokenized_citizen_id: str = _OWNER_TOKEN,
) -> None:
    """Seeds parent session, extraction turn, and UNDER_REVIEW claim row for presenter tests."""
    persistence.record_session_telemetry(
        session_id="sess-pres-01",
        tokenized_phone_hash=tokenized_citizen_id,
        ingress_channel="WHATSAPP",
        session_status="COMPLETED",
    )
    persistence.record_extraction_attempt(
        payload_id=f"ext-{claim_id}",
        session_id="sess-pres-01",
        raw_unstructured_text="Karnal Wheat 45/1B",
        extraction_confidence=0.92,
        processing_state="COMMITTED",
    )
    persistence.record_governance_decision(
        claim_id=claim_id,
        session_id="sess-pres-01",
        payload_id=f"ext-{claim_id}",
        tokenized_identity_hash=tokenized_citizen_id,
        application_status="UNDER_REVIEW",
        claimant_eligibility_status="REQUIRES_REVIEW",
        governance_action="ROUTE_FOR_MANUAL_REVIEW",
        governance_metadata={"active_season": "KHARIF-2026", **metadata},
        active_season="KHARIF-2026",
    )


def _build_review_case(
    *,
    claim_id: str | None = "claim-pres-01",
    tokenized_citizen_id: str = _OWNER_TOKEN,
    district: str = "Karnal",
    intent: ApplicationIntent = ApplicationIntent.APPLY_SUBSIDY,
    reason: EscalationReasonCode = EscalationReasonCode.POLICY_REVIEW_REQUIRED,
) -> CaseworkerCaseReviewPayload:
    """Builds a valid CaseworkerCaseReviewPayload fixture for presenter tests."""
    return CaseworkerCaseReviewPayload(
        escalation_case_id="SPP-CASE-2026-CPRES1111_2222AAAA",
        claim_id=claim_id,
        session_id="sess-pres-01",
        payload_id="ext-pres-01",
        tokenized_citizen_id=tokenized_citizen_id,
        application_intent=intent,
        escalation_reason=reason,
        unprocessed_input_content="Karnal Wheat 45/1B",
        extracted_entities={
            DomainEntityKey.DISTRICT: district,
            DomainEntityKey.CROP_NAME: "Wheat",
            DomainEntityKey.SURVEY_NUMBER: "45/1B",
        },
        staged_at=datetime.now(UTC),
    )


def test_presenter_hydrates_explicit_ledger_evidence_into_strict_payload(
    ledger_persistence: LedgerPersistenceService,
) -> None:
    """Verifies explicit persisted parcel evidence hydrates a typed PresentedOfficerCasePayload."""
    _seed_claim_metadata(
        ledger_persistence,
        claim_id="claim-pres-01",
        metadata={
            "verified_village": "Taraori (Karnal)",
            "verified_land_area_ha": 1.5,
            "verified_sdrf_amount_inr": 12750.0,
            "escalation_reason_hint": EscalationReasonHint.DCS_PENDING,
        },
    )
    presenter = OfficerCasePresenter(ledger_persistence_service=ledger_persistence)

    presented = presenter.present_staged_case(_build_review_case(claim_id="claim-pres-01"))

    expected_rainfed_sdrf = 12750.0
    assert isinstance(presented, PresentedOfficerCasePayload)
    assert presented.verified_village == "Taraori (Karnal)"
    assert presented.estimated_sdrf_amount_inr == expected_rainfed_sdrf
    assert presented.review_reason_label == "Digital Crop Survey Pending"
    assert presented.masked_farmer_id.startswith("AGRI-••••")


def test_presenter_suppresses_payout_on_missing_basis_even_when_area_and_store_exist(
    ledger_persistence: LedgerPersistenceService,
    seeded_registry_store: FakeSovereignRegistryStore,
) -> None:
    """Verifies MISSING_STATUTORY_PAYOUT_BASIS suppresses payout even if area/amount/store exist."""
    _seed_claim_metadata(
        ledger_persistence,
        claim_id="claim-pres-missing-basis",
        metadata={
            "verified_village": "Taraori (Karnal)",
            "verified_land_area_ha": 2.0,
            "verified_sdrf_amount_inr": 34_000.0,
            "escalation_reason_hint": EscalationReasonHint.MISSING_STATUTORY_PAYOUT_BASIS,
        },
    )
    presenter = OfficerCasePresenter(
        ledger_persistence_service=ledger_persistence,
        fake_registry_store=seeded_registry_store,
    )

    presented = presenter.present_staged_case(
        _build_review_case(claim_id="claim-pres-missing-basis")
    )

    expected_area_ha = 2.0
    assert presented.verified_village == "Taraori (Karnal)"
    assert presented.verified_land_area_ha == expected_area_ha
    assert presented.estimated_sdrf_amount_inr is None
    assert presented.review_reason_label == "Missing Statutory SDRF Payout Basis"


def test_presenter_uses_persisted_rate_so_above_ceiling_perennial_claim_stays_none(
    ledger_persistence: LedgerPersistenceService,
) -> None:
    """Verifies persisted perennial rate prevents irrigated-rate resurrection above ₹10L ceiling."""
    _seed_claim_metadata(
        ledger_persistence,
        claim_id="claim-pres-perennial-over-cap",
        metadata={
            "verified_village": "Taraori (Karnal)",
            "verified_land_area_ha": 50.0,
            "verified_sdrf_rate_per_ha_inr": 22_500.0,
            "escalation_reason_hint": EscalationReasonHint.DCS_PENDING,
        },
    )
    presenter = OfficerCasePresenter(ledger_persistence_service=ledger_persistence)

    presented = presenter.present_staged_case(
        _build_review_case(claim_id="claim-pres-perennial-over-cap")
    )

    expected_area_ha = 50.0
    assert presented.verified_land_area_ha == expected_area_ha
    assert presented.estimated_sdrf_amount_inr is None


def test_presenter_derives_area_sdrf_with_persisted_non_irrigated_rate(
    ledger_persistence: LedgerPersistenceService,
) -> None:
    """Verifies area-derived SDRF estimation applies persisted rainfed rate when amount omitted."""
    _seed_claim_metadata(
        ledger_persistence,
        claim_id="claim-pres-rainfed-area",
        metadata={
            "verified_village": "Taraori (Karnal)",
            "verified_land_area_ha": 2.0,
            "verified_sdrf_rate_per_ha_inr": 8_500.0,
        },
    )
    presenter = OfficerCasePresenter(ledger_persistence_service=ledger_persistence)

    presented = presenter.present_staged_case(
        _build_review_case(claim_id="claim-pres-rainfed-area")
    )

    expected_rainfed_sdrf = 17_000.0
    assert presented.estimated_sdrf_amount_inr == expected_rainfed_sdrf


def test_presenter_ignores_explicit_claim_id_owned_by_different_citizen(
    ledger_persistence: LedgerPersistenceService,
) -> None:
    """Verifies cross-citizen explicit claim_id never leaks another citizen's parcel metadata."""
    _seed_claim_metadata(
        ledger_persistence,
        claim_id="claim-pres-other-owner",
        tokenized_citizen_id=_OTHER_TOKEN,
        metadata={
            "verified_village": "Private Village (Karnal)",
            "verified_land_area_ha": 3.0,
            "verified_sdrf_amount_inr": 51_000.0,
        },
    )
    presenter = OfficerCasePresenter(ledger_persistence_service=ledger_persistence)

    presented = presenter.present_staged_case(
        _build_review_case(claim_id="claim-pres-other-owner", tokenized_citizen_id=_OWNER_TOKEN)
    )

    assert presented.verified_village is None
    assert presented.verified_land_area_ha is None
    assert presented.estimated_sdrf_amount_inr is None


@pytest.mark.parametrize(
    ("metadata", "intent", "reason", "expected_label"),
    [
        (
            {"escalation_reason_hint": EscalationReasonHint.DCS_PENDING},
            ApplicationIntent.APPLY_SUBSIDY,
            EscalationReasonCode.POLICY_REVIEW_REQUIRED,
            "Digital Crop Survey Pending",
        ),
        (
            {"crop_verification_status": str(CropVerificationStatus.PENDING_SURVEY)},
            ApplicationIntent.APPLY_SUBSIDY,
            EscalationReasonCode.POLICY_REVIEW_REQUIRED,
            "Digital Crop Survey Pending",
        ),
        (
            {"escalation_reason_hint": EscalationReasonHint.DCS_DISPUTED},
            ApplicationIntent.APPLY_SUBSIDY,
            EscalationReasonCode.POLICY_REVIEW_REQUIRED,
            "Digital Crop Survey Disputed",
        ),
        (
            {"crop_verification_status": str(CropVerificationStatus.DISPUTED)},
            ApplicationIntent.APPLY_SUBSIDY,
            EscalationReasonCode.POLICY_REVIEW_REQUIRED,
            "Digital Crop Survey Disputed",
        ),
        (
            {"escalation_reason_hint": EscalationReasonHint.MISSING_STATUTORY_PAYOUT_BASIS},
            ApplicationIntent.APPLY_SUBSIDY,
            EscalationReasonCode.POLICY_REVIEW_REQUIRED,
            "Missing Statutory SDRF Payout Basis",
        ),
        (
            {},
            ApplicationIntent.SUBMIT_APPEAL,
            EscalationReasonCode.POLICY_REVIEW_REQUIRED,
            "Citizen Grievance Appeal",
        ),
        (
            {},
            ApplicationIntent.APPLY_SUBSIDY,
            EscalationReasonCode.POLICY_REVIEW_REQUIRED,
            "Officer Verification Required",
        ),
        (
            {},
            ApplicationIntent.APPLY_SUBSIDY,
            EscalationReasonCode.MISSING_MANDATORY_ENTITIES,
            "Missing Land/Crop Details",
        ),
        (
            {},
            ApplicationIntent.APPLY_SUBSIDY,
            EscalationReasonCode.LOW_AI_CONFIDENCE,
            "Low Extraction Confidence",
        ),
        (
            {},
            ApplicationIntent.APPLY_SUBSIDY,
            EscalationReasonCode.ADVERSARIAL_ATTEMPT_FLAGGED,
            "Security Firewall Review",
        ),
    ],
)
def test_presenter_resolves_all_review_reason_labels(
    ledger_persistence: LedgerPersistenceService,
    metadata: dict[str, object],
    intent: ApplicationIntent,
    reason: EscalationReasonCode,
    expected_label: str,
) -> None:
    """Verifies every DCS status, escalation hint, appeal intent, and EscalationReasonCode label."""
    _seed_claim_metadata(
        ledger_persistence,
        claim_id="claim-pres-label",
        metadata=metadata,
    )
    presenter = OfficerCasePresenter(ledger_persistence_service=ledger_persistence)

    presented = presenter.present_staged_case(
        _build_review_case(claim_id="claim-pres-label", intent=intent, reason=reason)
    )

    assert presented.review_reason_label == expected_label


def test_presenter_fallback_hydrates_authorized_owner_parcel(
    ledger_persistence: LedgerPersistenceService,
    seeded_registry_store: FakeSovereignRegistryStore,
) -> None:
    """Verifies offline store fallback succeeds for an entitled owner matching ticket district."""
    presenter = OfficerCasePresenter(
        ledger_persistence_service=ledger_persistence,
        fake_registry_store=seeded_registry_store,
    )

    presented = presenter.present_staged_case(_build_review_case(claim_id=None))

    expected_sdrf_inr = 34_000.0
    assert presented.verified_village == "Taraori (Nilokheri)"
    assert presented.estimated_sdrf_amount_inr == expected_sdrf_inr


@pytest.mark.parametrize(
    ("citizen_token", "district"),
    [
        (_OTHER_TOKEN, "Karnal"),
        (_OWNER_TOKEN, "Pune"),
    ],
)
def test_presenter_fallback_blocks_unauthorized_citizen_or_district(
    ledger_persistence: LedgerPersistenceService,
    seeded_registry_store: FakeSovereignRegistryStore,
    citizen_token: str,
    district: str,
) -> None:
    """Verifies fallback parcel hydration returns None for wrong citizen or wrong district."""
    presenter = OfficerCasePresenter(
        ledger_persistence_service=ledger_persistence,
        fake_registry_store=seeded_registry_store,
    )

    presented = presenter.present_staged_case(
        _build_review_case(claim_id=None, tokenized_citizen_id=citizen_token, district=district)
    )

    assert presented.verified_village is None
    assert presented.estimated_sdrf_amount_inr is None


@pytest.mark.parametrize("corrupted_area", [-5.0, 0.0, 999.0])
def test_presenter_degrades_corrupted_legacy_area_to_none_without_validation_error(
    ledger_persistence: LedgerPersistenceService,
    corrupted_area: float,
) -> None:
    """Verifies out-of-range legacy verified_land_area_ha degrades cleanly to None."""
    _seed_claim_metadata(
        ledger_persistence,
        claim_id="claim-pres-bad-area",
        metadata={
            "verified_village": "Taraori (Karnal)",
            "verified_land_area_ha": corrupted_area,
        },
    )
    presenter = OfficerCasePresenter(ledger_persistence_service=ledger_persistence)

    presented = presenter.present_staged_case(_build_review_case(claim_id="claim-pres-bad-area"))

    assert presented.verified_village == "Taraori (Karnal)"
    assert presented.verified_land_area_ha is None
    assert presented.estimated_sdrf_amount_inr is None


def test_presenter_forwards_clarification_history_and_coerces_crop_verification_status(
    ledger_persistence: LedgerPersistenceService,
) -> None:
    """Verifies PresentedOfficerCasePayload preserves clarifications and CropVerificationStatus."""
    clarification = CitizenClarificationPayload(
        text="East boundary confirmed near canal.",
        received_at=datetime.now(UTC),
    )
    case_with_clarification = _build_review_case(claim_id="claim-pres-clarif").model_copy(
        update={"clarification_history": [clarification]}
    )
    _seed_claim_metadata(
        ledger_persistence,
        claim_id="claim-pres-clarif",
        metadata={"crop_verification_status": "  disputed  "},
    )
    presenter = OfficerCasePresenter(ledger_persistence_service=ledger_persistence)

    presented = presenter.present_staged_case(case_with_clarification)

    assert len(presented.clarification_history) == 1
    assert presented.clarification_history[0].text == "East boundary confirmed near canal."
    assert presented.review_reason_label == "Digital Crop Survey Disputed"
    assert CropVerificationStatus.coerce("  pending_survey ") == (
        CropVerificationStatus.PENDING_SURVEY
    )
    assert CropVerificationStatus.coerce("UNKNOWN_STATUS") is None
    assert CropVerificationStatus.coerce(None) is None


def test_presenter_suppresses_payout_when_unavailable_sentinel_has_in_bounds_area(
    ledger_persistence: LedgerPersistenceService,
    seeded_registry_store: FakeSovereignRegistryStore,
) -> None:
    """Verifies sdrf_payout_basis_unavailable=True suppresses payout despite in-bounds area."""
    _seed_claim_metadata(
        ledger_persistence,
        claim_id="claim-pres-sentinel-colliding",
        metadata={
            "verified_village": "Taraori (Karnal)",
            "verified_land_area_ha": 2.0,
            "sdrf_payout_basis_unavailable": True,
            "escalation_reason_hint": EscalationReasonHint.DCS_PENDING,
        },
    )
    presenter = OfficerCasePresenter(
        ledger_persistence_service=ledger_persistence,
        fake_registry_store=seeded_registry_store,
    )

    presented = presenter.present_staged_case(
        _build_review_case(claim_id="claim-pres-sentinel-colliding")
    )

    expected_area_ha = 2.0
    assert presented.verified_land_area_ha == expected_area_ha
    assert presented.estimated_sdrf_amount_inr is None
    assert presented.review_reason_label == "Digital Crop Survey Pending"


@pytest.mark.parametrize(
    ("corrupted_key", "corrupted_value"),
    [
        ("verified_sdrf_amount_inr", 10**400),
        ("verified_sdrf_amount_inr", True),
        ("verified_sdrf_amount_inr", "corrupted-amount"),
        ("verified_sdrf_rate_per_ha_inr", 10**400),
        ("verified_sdrf_rate_per_ha_inr", False),
        ("verified_sdrf_rate_per_ha_inr", "corrupted-rate"),
    ],
)
def test_presenter_fails_closed_when_persisted_sdrf_amount_or_rate_is_uncoercible(
    ledger_persistence: LedgerPersistenceService,
    seeded_registry_store: FakeSovereignRegistryStore,
    corrupted_key: str,
    corrupted_value: object,
) -> None:
    """Verifies corrupted persisted SDRF amount/rate fails closed rather than defaulting to 17k."""
    _seed_claim_metadata(
        ledger_persistence,
        claim_id="claim-pres-corrupt-sdrf",
        metadata={
            "verified_village": "Taraori (Karnal)",
            "verified_land_area_ha": 2.0,
            corrupted_key: corrupted_value,
        },
    )
    presenter = OfficerCasePresenter(
        ledger_persistence_service=ledger_persistence,
        fake_registry_store=seeded_registry_store,
    )

    presented = presenter.present_staged_case(
        _build_review_case(claim_id="claim-pres-corrupt-sdrf")
    )

    expected_area_ha = 2.0
    assert presented.verified_village == "Taraori (Karnal)"
    assert presented.verified_land_area_ha == expected_area_ha
    assert presented.estimated_sdrf_amount_inr is None


@pytest.mark.parametrize(
    "metadata_without_village",
    [
        {"verified_sdrf_amount_inr": 1_500_000.0},
        {"verified_sdrf_amount_inr": 0.0},
        {"verified_sdrf_amount_inr": -500.0},
        {"verified_sdrf_rate_per_ha_inr": 200_000.0},
        {"verified_sdrf_rate_per_ha_inr": "bad-rate"},
        {"verified_land_area_ha": 999.0},
        {"verified_land_area_ha": 0.0},
        {"verified_land_area_ha": -5.0},
        {"verified_land_area_ha": "bad-area"},
        {"verified_land_area_ha": 10**400},
        {"verified_land_area_ha": True},
        {
            "verified_sdrf_amount_inr": 12_750.0,
            "verified_sdrf_rate_per_ha_inr": 200_000.0,
        },
        {
            "verified_sdrf_amount_inr": 12_750.0,
            "verified_sdrf_rate_per_ha_inr": "bad-rate",
        },
        {
            "verified_sdrf_amount_inr": 12_750.0,
            "verified_land_area_ha": 999.0,
        },
        {
            "verified_sdrf_amount_inr": 12_750.0,
            "verified_land_area_ha": "bad-area",
        },
    ],
)
def test_presenter_corrupted_or_out_of_bounds_basis_without_village_never_falls_back(
    ledger_persistence: LedgerPersistenceService,
    seeded_registry_store: FakeSovereignRegistryStore,
    metadata_without_village: dict[str, object],
) -> None:
    """Verifies corrupted/out-of-bounds persisted basis fails closed without registry fallback."""
    _seed_claim_metadata(
        ledger_persistence,
        claim_id="claim-pres-corrupt-no-village",
        metadata=metadata_without_village,
    )
    presenter = OfficerCasePresenter(
        ledger_persistence_service=ledger_persistence,
        fake_registry_store=seeded_registry_store,
    )

    presented = presenter.present_staged_case(
        _build_review_case(claim_id="claim-pres-corrupt-no-village")
    )

    assert presented.verified_village is None
    assert presented.verified_land_area_ha is None
    assert presented.estimated_sdrf_amount_inr is None
