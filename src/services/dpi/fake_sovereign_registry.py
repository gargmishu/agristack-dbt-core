"""Swappable Stateful Fake Sovereign DPI Registries for Realistic End-to-End Verification.

Provides drop-in Fake implementations of all six stateful sovereign DPI Protocols:
1. `FakeFarmerRegistryService` (`IdentityVerificationService`) — Farmer ID lookup + opt-in W3C VC.
2. `FakeLandRegistryService` (`LandRegistryService`) — strict parcel-to-owner HMAC binding,
   authoritative revenue jurisdiction (`taluka`, `village`), SDRF calculation, + opt-in W3C VC.
3. `FakeCropAndCalamityService` (`CropVerificationService`) — AgriStack Digital Crop Survey
   (DCS), WINDS block calamity trigger, and Girdawari >=33% crop-loss percentage verification.
4. `FakeSchemePolicyService` (`SchemePolicyService`) — state relief policy gazette lookup.
5. `FakeBeneficiaryRegistryService` (`BeneficiaryRegistryService`) — scheme enrollment plus
   NPCI APBS Aadhaar-bank DBT seeding pre-check.
6. `FakePaymentRailService` (`PaymentRailService`) — stateful in-memory NPCI APBS / PFMS
   clearing simulation recording initiated disbursements and configurable failure triggers.

Every service implements the exact same Protocol as its `Live*Service` counterpart so replacing
any fake registry with a real NIC / AgriStack UFSI / MOSIP / Data DHARA / OpenSPP endpoint is a
pure configuration/factory swap with zero orchestrator changes.

See: decisions/step3.1_foundational_mock_boundaries.md
See: decisions/step3.7_live_service_integration.md
See: decisions/step4.3_three_gate_governance_and_conversational_loops.md
"""

from __future__ import annotations

import hmac
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Final

from src.config.channel_settings import get_pepper_secret
from src.config.service_settings import (
    get_active_crop_season,
    get_enable_vc_proof_verification,
    get_sandbox_async_settlement,
)
from src.data_models.caseworker import CaseworkerCaseReviewPayload
from src.data_models.common import (
    CropVerificationSource,
    CropVerificationStatus,
    DisbursementFailureCode,
    DisbursementStatus,
)
from src.data_models.disbursement import DisbursementCallbackPayload
from src.data_models.dpi.verifiable_credential_proof import (
    SelectiveDisclosurePredicate,
    SelectiveDisclosureProofPayload,
    VerifiableCredentialVerifierProtocol,
)
from src.data_models.governance import (
    CropVerificationResult,
    GovernanceOutcomePayload,
    LandVerificationResult,
)
from src.domain.taxonomy import canonicalize_crop_key, canonicalize_district_key
from src.services.dpi.verifiable_credential_verifier import FakeVerifiableCredentialVerifier

logger = logging.getLogger(__name__)

__all__ = [
    "FakeBeneficiaryRegistryService",
    "FakeCropAndCalamityService",
    "FakeDcsCalamityRecord",
    "FakeFarmerRecord",
    "FakeFarmerRegistryService",
    "FakeLandParcelRecord",
    "FakeLandRegistryService",
    "FakePaymentRailService",
    "FakePolicyNotificationRecord",
    "FakeSchemePolicyService",
    "FakeSovereignRegistryStore",
    "build_default_fake_sovereign_registry_store",
    "tokenize_citizen_identifier",
]

_DEFAULT_AUTHORITATIVE_CONFIDENCE: Final[float] = 0.96
_PENDING_SURVEY_CONFIDENCE: Final[float] = 0.70
_DEFAULT_SDRF_RATE_PER_HA_INR: Final[float] = 17000.0
_DEFAULT_BUNDLE_AREA_HA: Final[float] = 1.4
_DEFAULT_BUNDLE_LOSS_PCT: Final[float] = 45.0


def tokenize_citizen_identifier(
    raw_identifier: str,
    pepper_secret: str | None = None,
) -> str:
    """Computes the exact RAM-only SHA-256 HMAC token matching ZeroTrustIdentityTokenizer."""
    resolved_pepper = pepper_secret or get_pepper_secret()
    return hmac.new(
        resolved_pepper.encode("utf-8"),
        raw_identifier.strip().encode("utf-8"),
        sha256,
    ).hexdigest()


@dataclass(frozen=True, kw_only=True)
class FakeFarmerRecord:
    """Seeded farmer profile in the Fake AgriStack Farmer Registry (Zero-PII token keyed)."""

    farmer_id: str
    display_label: str
    masked_mobile: str
    tokenized_citizen_id: str
    is_active_farmer: bool
    is_bank_dbt_seeded: bool
    enrolled_seasons: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class FakeLandParcelRecord:
    """Seeded cadastral parcel in the Fake State Land Registry with strict owner binding."""

    land_record_key: str
    survey_number: str
    district: str
    taluka: str
    village: str
    owner_tokenized_citizen_id: str
    owner_farmer_id: str
    is_entitled: bool
    land_area_hectares: float
    sdrf_rate_per_ha_inr: float

    @property
    def sdrf_relief_amount_inr(self) -> float:
        """Computes statutory MHA SDRF relief amount from area and rate."""
        return round(self.land_area_hectares * self.sdrf_rate_per_ha_inr, 2)


@dataclass(frozen=True, kw_only=True)
class FakeDcsCalamityRecord:
    """Seeded Digital Crop Survey + WINDS calamity + Girdawari crop-loss assessment record."""

    summary_id: str
    survey_number: str
    district: str
    taluka: str
    season: str
    sown_crops: tuple[str, ...]
    survey_status: CropVerificationStatus
    verification_confidence: float
    winds_weather_trigger_met: bool
    crop_loss_percentage: float | None


@dataclass(frozen=True, kw_only=True)
class FakePolicyNotificationRecord:
    """Seeded State Disaster Relief Gazette policy notification."""

    gazette_id: str
    district: str
    season: str
    covered_crops: tuple[str, ...]
    sdrf_rate_per_ha_inr: float
    is_active: bool = True


class FakeSovereignRegistryStore:
    """In-memory relational store backing all 6 swappable Fake Sovereign DPI services."""

    def __init__(self) -> None:
        """Initializes empty Fake Sovereign Registry tables."""
        self._farmers_by_token: dict[str, FakeFarmerRecord] = {}
        self._parcels_by_key: dict[str, FakeLandParcelRecord] = {}
        self._parcels_by_survey: dict[str, FakeLandParcelRecord] = {}
        self._parcels_by_district_survey: dict[tuple[str, str], FakeLandParcelRecord] = {}
        self._dcs_by_survey_season: dict[tuple[str, str], FakeDcsCalamityRecord] = {}
        self._policies_by_district_season: dict[tuple[str, str], FakePolicyNotificationRecord] = {}
        self._dry_winds_blocks: set[str] = set()
        self._payment_failure_triggers: dict[str, DisbursementFailureCode] = {}
        self._disbursements: list[DisbursementCallbackPayload] = []

    @property
    def disbursements(self) -> tuple[DisbursementCallbackPayload, ...]:
        """Returns an immutable snapshot of all disbursements initiated on the fake payment rail."""
        return tuple(self._disbursements)

    def register_farmer(self, farmer_record: FakeFarmerRecord) -> None:
        """Registers or updates a farmer profile keyed by 64-hex HMAC token."""
        self._farmers_by_token[farmer_record.tokenized_citizen_id.lower()] = farmer_record

    def register_parcel(self, parcel_record: FakeLandParcelRecord) -> None:
        """Registers a cadastral parcel indexed by internal key, survey, and (district, survey)."""
        normalized_key = parcel_record.land_record_key.strip().upper()
        normalized_survey = parcel_record.survey_number.strip().upper()
        canonical_district = self._canonicalize_district(parcel_record.district)
        self._parcels_by_key[normalized_key] = parcel_record
        self._parcels_by_survey[normalized_survey] = parcel_record
        self._parcels_by_district_survey[(canonical_district, normalized_survey)] = parcel_record

    def register_dcs_record(self, dcs_record: FakeDcsCalamityRecord) -> None:
        """Registers a seasonal Digital Crop Survey & calamity loss assessment record."""
        key = (dcs_record.survey_number.strip().upper(), dcs_record.season.strip().upper())
        self._dcs_by_survey_season[key] = dcs_record

    def register_policy(self, policy_record: FakePolicyNotificationRecord) -> None:
        """Registers an active State Relief Policy Gazette notification."""
        canonical_district = self._canonicalize_district(policy_record.district)
        key = (canonical_district, policy_record.season.strip().upper())
        self._policies_by_district_season[key] = policy_record

    def register_eligible_farmer_bundle(  # noqa: PLR0913
        self,
        *,
        tokenized_citizen_id: str,
        farmer_id: str,
        survey_number: str,
        district: str,
        crop_name: str,
        land_record_key: str | None = None,
        taluka: str = "Sadar",
        village: str = "Rampur",
        season: str | None = None,
        crop_loss_percentage: float | None = _DEFAULT_BUNDLE_LOSS_PCT,
        winds_weather_trigger_met: bool = True,
        survey_status: CropVerificationStatus = CropVerificationStatus.VERIFIED,
        verification_confidence: float = _DEFAULT_AUTHORITATIVE_CONFIDENCE,
        is_bank_dbt_seeded: bool = True,
        is_active_farmer: bool = True,
        is_entitled: bool = True,
        land_area_hectares: float = _DEFAULT_BUNDLE_AREA_HA,
        sdrf_rate_per_ha_inr: float = _DEFAULT_SDRF_RATE_PER_HA_INR,
    ) -> None:
        """Seeds a cohesive farmer, owned parcel, DCS calamity record, and active policy."""
        resolved_season = (season or get_active_crop_season()).strip().upper()
        resolved_land_key = (land_record_key or survey_number).strip().upper()
        normalized_crop = crop_name.strip().upper()
        self.register_farmer(
            FakeFarmerRecord(
                farmer_id=farmer_id,
                display_label=f"Seeded Farmer {farmer_id} ({district})",
                masked_mobile="XXXXXX0000",
                tokenized_citizen_id=tokenized_citizen_id,
                is_active_farmer=is_active_farmer,
                is_bank_dbt_seeded=is_bank_dbt_seeded,
                enrolled_seasons=(resolved_season, "KHARIF-2026", "RABI-2026"),
            )
        )
        self.register_parcel(
            FakeLandParcelRecord(
                land_record_key=resolved_land_key,
                survey_number=survey_number.strip(),
                district=district.strip(),
                taluka=taluka,
                village=village,
                owner_tokenized_citizen_id=tokenized_citizen_id,
                owner_farmer_id=farmer_id,
                is_entitled=is_entitled,
                land_area_hectares=land_area_hectares,
                sdrf_rate_per_ha_inr=sdrf_rate_per_ha_inr,
            )
        )
        self.register_dcs_record(
            FakeDcsCalamityRecord(
                summary_id=f"UFSI-FSS-{resolved_season}-{farmer_id}",
                survey_number=survey_number.strip(),
                district=district.strip(),
                taluka=taluka,
                season=resolved_season,
                sown_crops=(normalized_crop,),
                survey_status=survey_status,
                verification_confidence=verification_confidence,
                winds_weather_trigger_met=winds_weather_trigger_met,
                crop_loss_percentage=crop_loss_percentage,
            )
        )
        existing_policy = self.lookup_policy(district, resolved_season)
        covered_crops = (
            tuple(dict.fromkeys((*existing_policy.covered_crops, normalized_crop)))
            if existing_policy is not None
            else (normalized_crop,)
        )
        self.register_policy(
            FakePolicyNotificationRecord(
                gazette_id=(
                    existing_policy.gazette_id
                    if existing_policy is not None
                    else f"SDRF-{resolved_season}-{self._canonicalize_district(district).upper()}"
                ),
                district=district.strip(),
                season=resolved_season,
                covered_crops=covered_crops,
                sdrf_rate_per_ha_inr=sdrf_rate_per_ha_inr,
                is_active=True,
            )
        )

    def mark_winds_block_dry(self, block_lgd_code: str) -> None:
        """Marks a revenue block/taluka as having NO active WINDS weather calamity trigger."""
        self._dry_winds_blocks.add(block_lgd_code.strip().upper())

    def is_winds_block_dry(self, block_lgd_code: str) -> bool:
        """Returns True if the given block/taluka is explicitly registered without calamity."""
        return block_lgd_code.strip().upper() in self._dry_winds_blocks

    def mark_payment_failure_txn(
        self,
        txn_id_or_substring: str,
        reason_code: DisbursementFailureCode = (
            DisbursementFailureCode.ERR_INSUFFICIENT_BANK_ACCOUNT_MAPPING
        ),
    ) -> None:
        """Registers a transaction ID or substring that should fail on the fake payment rail."""
        self._payment_failure_triggers[txn_id_or_substring.strip().upper()] = reason_code

    def lookup_payment_failure_reason(self, txn_id: str) -> DisbursementFailureCode | None:
        """Returns configured payment failure reason code if txn_id matches a registered failure."""
        normalized_txn = txn_id.strip().upper()
        for trigger, reason_code in self._payment_failure_triggers.items():
            if trigger in normalized_txn:
                return reason_code
        return None

    def record_disbursement(self, callback: DisbursementCallbackPayload) -> None:
        """Appends an initiated disbursement callback to the in-memory payment rail ledger."""
        self._disbursements.append(callback)

    def lookup_farmer(self, tokenized_citizen_id: str) -> FakeFarmerRecord | None:
        """Looks up a registered farmer by 64-hex HMAC token."""
        return self._farmers_by_token.get(tokenized_citizen_id.strip().lower())

    def lookup_parcel(
        self,
        land_record_id: str,
        *,
        district: str | None = None,
    ) -> FakeLandParcelRecord | None:
        """Looks up a cadastral parcel by internal land key or citizen Khasra/Survey number."""
        normalized_key = land_record_id.strip().upper()
        by_key = self._parcels_by_key.get(normalized_key)
        if by_key is not None:
            return by_key
        if district is not None and district.strip():
            canonical_district = self._canonicalize_district(district)
            by_district_survey = self._parcels_by_district_survey.get(
                (canonical_district, normalized_key)
            )
            if by_district_survey is not None:
                return by_district_survey
        return self._parcels_by_survey.get(normalized_key)

    def lookup_entitled_parcel_for_citizen(
        self,
        land_record_id: str,
        *,
        tokenized_citizen_id: str,
        district: str | None = None,
    ) -> FakeLandParcelRecord | None:
        """Returns an entitled parcel strictly when owned by tokenized_citizen_id and district."""
        parcel = self.lookup_parcel(land_record_id, district=district)
        if parcel is None or not parcel.is_entitled:
            return None
        if (
            parcel.owner_tokenized_citizen_id.strip().lower()
            != tokenized_citizen_id.strip().lower()
        ):
            return None
        if (
            district is not None
            and district.strip()
            and self._canonicalize_district(parcel.district)
            != self._canonicalize_district(district)
        ):
            return None
        return parcel

    def lookup_dcs_record(
        self,
        land_record_id: str,
        season: str,
    ) -> FakeDcsCalamityRecord | None:
        """Looks up a seasonal DCS & calamity loss record for a parcel."""
        parcel = self.lookup_parcel(land_record_id)
        survey_key = (
            parcel.survey_number.strip().upper()
            if parcel is not None
            else land_record_id.strip().upper()
        )
        return self._dcs_by_survey_season.get((survey_key, season.strip().upper()))

    def lookup_policy(self, district: str, season: str) -> FakePolicyNotificationRecord | None:
        """Looks up a state policy notification for a canonical district and season."""
        canonical_district = self._canonicalize_district(district)
        return self._policies_by_district_season.get((canonical_district, season.strip().upper()))

    def describe_public_sandbox_roster(self) -> dict[str, object]:
        """Exports a Zero-PII structured directory of all seeded fake registries for debugging."""
        farmers = [
            {
                "farmer_id": record.farmer_id,
                "display_label": record.display_label,
                "masked_mobile": record.masked_mobile,
                "token_prefix": record.tokenized_citizen_id[:12],
                "is_active_farmer": record.is_active_farmer,
                "is_bank_dbt_seeded": record.is_bank_dbt_seeded,
                "enrolled_seasons": list(record.enrolled_seasons),
            }
            for record in self._farmers_by_token.values()
        ]
        parcels = [
            {
                "land_record_key": parcel.land_record_key,
                "survey_number": parcel.survey_number,
                "district": parcel.district,
                "taluka": parcel.taluka,
                "village": parcel.village,
                "owner_farmer_id": parcel.owner_farmer_id,
                "owner_token_prefix": parcel.owner_tokenized_citizen_id[:12],
                "is_entitled": parcel.is_entitled,
                "land_area_hectares": parcel.land_area_hectares,
                "sdrf_relief_amount_inr": parcel.sdrf_relief_amount_inr,
            }
            for parcel in self._parcels_by_survey.values()
        ]
        dcs_records = [
            {
                "summary_id": dcs.summary_id,
                "survey_number": dcs.survey_number,
                "district": dcs.district,
                "taluka": dcs.taluka,
                "season": dcs.season,
                "sown_crops": list(dcs.sown_crops),
                "survey_status": str(dcs.survey_status),
                "winds_weather_trigger_met": dcs.winds_weather_trigger_met,
                "crop_loss_percentage": dcs.crop_loss_percentage,
            }
            for dcs in self._dcs_by_survey_season.values()
        ]
        policies = [
            {
                "gazette_id": policy.gazette_id,
                "district": policy.district,
                "season": policy.season,
                "covered_crops": list(policy.covered_crops),
                "sdrf_rate_per_ha_inr": policy.sdrf_rate_per_ha_inr,
                "is_active": policy.is_active,
            }
            for policy in self._policies_by_district_season.values()
        ]
        return {
            "mode": "FAKE_SOVEREIGN_REGISTRY",
            "farmers": farmers,
            "parcels": parcels,
            "dcs_calamity_records": dcs_records,
            "policy_gazette": policies,
            "disbursements_recorded": len(self._disbursements),
        }

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    @staticmethod
    def _canonicalize_district(district: str) -> str:
        """Normalizes Latin or Devanagari district names to lowercase canonical keys."""
        return canonicalize_district_key(district)


class FakeFarmerRegistryService:
    """Swappable Fake AgriStack Farmer Registry (`IdentityVerificationService` Protocol)."""

    def __init__(
        self,
        store: FakeSovereignRegistryStore | None = None,
        *,
        vc_verifier: VerifiableCredentialVerifierProtocol | None = None,
        enable_vc_verification: bool | None = None,
    ) -> None:
        """Initializes the Fake Farmer Registry backed by a shared registry store."""
        self._store = store if store is not None else build_default_fake_sovereign_registry_store()
        self._vc_verifier = vc_verifier
        self._enable_vc_verification = enable_vc_verification

    async def verify_identity_token(
        self,
        tokenized_citizen_id: str,
        *,
        vc_proof: SelectiveDisclosureProofPayload | None = None,
    ) -> bool:
        """Verifies farmer identity via opt-in W3C VC proof or seeded Farmer Registry lookup."""
        if not tokenized_citizen_id.strip():
            return False

        if vc_proof is not None and self._is_vc_verification_enabled():
            verifier = self._vc_verifier or FakeVerifiableCredentialVerifier()
            verification_result = await verifier.verify_predicate_proof(
                proof=vc_proof,
                expected_predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
                expected_subject_token=tokenized_citizen_id,
            )
            return verification_result.is_valid

        farmer_record = self._store.lookup_farmer(tokenized_citizen_id)
        return farmer_record is not None and farmer_record.is_active_farmer

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    def _is_vc_verification_enabled(self) -> bool:
        """Resolves whether opt-in VC selective-disclosure proof verification is active."""
        if self._enable_vc_verification is not None:
            return self._enable_vc_verification
        if self._vc_verifier is not None:
            return True
        return get_enable_vc_proof_verification()


class FakeLandRegistryService:
    """Swappable Fake Cadastral Land Registry enforcing strict parcel-to-owner HMAC binding."""

    def __init__(
        self,
        store: FakeSovereignRegistryStore | None = None,
        *,
        vc_verifier: VerifiableCredentialVerifierProtocol | None = None,
        enable_vc_verification: bool | None = None,
    ) -> None:
        """Initializes the Fake Cadastral Land Registry backed by a shared registry store."""
        self._store = store if store is not None else build_default_fake_sovereign_registry_store()
        self._vc_verifier = vc_verifier
        self._enable_vc_verification = enable_vc_verification

    async def verify_land_record(
        self,
        tokenized_citizen_id: str,
        land_record_id: str,
        *,
        district: str | None = None,
        vc_proof: SelectiveDisclosureProofPayload | None = None,
    ) -> bool:
        """Returns True when parcel exists, matches district, is entitled, and owner matches."""
        resolution = await self.resolve_land_record(
            tokenized_citizen_id,
            land_record_id,
            district=district,
            vc_proof=vc_proof,
        )
        return resolution.is_entitled

    async def resolve_land_record(
        self,
        tokenized_citizen_id: str,
        land_record_id: str,
        *,
        district: str | None = None,
        vc_proof: SelectiveDisclosureProofPayload | None = None,
    ) -> LandVerificationResult:
        """Resolves parcel jurisdiction, owner-binding check, area, and statutory SDRF amount."""
        cleaned_record = land_record_id.strip()
        if not cleaned_record:
            return LandVerificationResult(
                is_entitled=False,
                owner_verified=False,
                land_record_id="UNSPECIFIED",
                failure_reason="EMPTY_LAND_RECORD_ID",
            )

        if vc_proof is not None and self._is_vc_verification_enabled():
            return await self._resolve_land_record_via_vc(
                tokenized_citizen_id=tokenized_citizen_id,
                cleaned_record=cleaned_record,
                district=district,
                vc_proof=vc_proof,
            )

        parcel = self._store.lookup_parcel(cleaned_record, district=district)
        if parcel is None:
            return LandVerificationResult(
                is_entitled=False,
                owner_verified=False,
                land_record_id=cleaned_record,
                district=district.strip() if district and district.strip() else None,
                failure_reason="PARCEL_NOT_FOUND",
            )

        owner_matches = hmac.compare_digest(
            tokenized_citizen_id.strip().lower(),
            parcel.owner_tokenized_citizen_id.strip().lower(),
        )
        failure_reason: str | None = None
        if (
            district is not None
            and district.strip()
            and self._canonicalize_district(district)
            != self._canonicalize_district(parcel.district)
        ):
            failure_reason = "DISTRICT_MISMATCH"
        elif not owner_matches:
            failure_reason = (
                f"OWNER_MISMATCH (registered to {parcel.owner_farmer_id}; caller token mismatch)"
            )
        elif not parcel.is_entitled:
            failure_reason = "PARCEL_NOT_ENTITLED"

        if failure_reason is not None:
            return LandVerificationResult(
                is_entitled=False,
                owner_verified=owner_matches,
                land_record_id=cleaned_record,
                citizen_survey_number=parcel.survey_number,
                district=parcel.district,
                taluka=parcel.taluka,
                village=parcel.village,
                failure_reason=failure_reason,
            )

        return LandVerificationResult(
            is_entitled=True,
            owner_verified=True,
            land_record_id=cleaned_record,
            citizen_survey_number=parcel.survey_number,
            district=parcel.district,
            taluka=parcel.taluka,
            village=parcel.village,
            land_area_hectares=parcel.land_area_hectares,
            sdrf_relief_amount_inr=parcel.sdrf_relief_amount_inr,
            sdrf_rate_per_ha_inr=parcel.sdrf_rate_per_ha_inr,
        )

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    async def _resolve_land_record_via_vc(
        self,
        *,
        tokenized_citizen_id: str,
        cleaned_record: str,
        district: str | None,
        vc_proof: SelectiveDisclosureProofPayload,
    ) -> LandVerificationResult:
        """Evaluates an opt-in W3C VC selective-disclosure proof for parcel entitlement."""
        verifier = self._vc_verifier or FakeVerifiableCredentialVerifier()
        verification_result = await verifier.verify_predicate_proof(
            proof=vc_proof,
            expected_predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
            expected_subject_token=tokenized_citizen_id,
            expected_land_record_id=cleaned_record,
        )
        if not verification_result.is_valid:
            return LandVerificationResult(
                is_entitled=False,
                owner_verified=False,
                land_record_id=cleaned_record,
                district=district.strip() if district and district.strip() else None,
                failure_reason=f"VC_PROOF_{verification_result.status}",
            )
        parcel_for_vc = self._store.lookup_parcel(cleaned_record, district=district)
        if parcel_for_vc is None:
            return LandVerificationResult(
                is_entitled=True,
                owner_verified=True,
                land_record_id=cleaned_record,
                citizen_survey_number=cleaned_record,
                district=district.strip() if district and district.strip() else None,
            )
        return LandVerificationResult(
            is_entitled=True,
            owner_verified=True,
            land_record_id=cleaned_record,
            citizen_survey_number=parcel_for_vc.survey_number,
            district=parcel_for_vc.district,
            taluka=parcel_for_vc.taluka,
            village=parcel_for_vc.village,
            land_area_hectares=parcel_for_vc.land_area_hectares,
            sdrf_relief_amount_inr=parcel_for_vc.sdrf_relief_amount_inr,
            sdrf_rate_per_ha_inr=parcel_for_vc.sdrf_rate_per_ha_inr,
        )

    def _is_vc_verification_enabled(self) -> bool:
        """Resolves whether opt-in VC selective-disclosure proof verification is active."""
        if self._enable_vc_verification is not None:
            return self._enable_vc_verification
        if self._vc_verifier is not None:
            return True
        return get_enable_vc_proof_verification()

    @staticmethod
    def _canonicalize_district(district: str) -> str:
        """Normalizes Latin or Devanagari district names to lowercase canonical keys."""
        return canonicalize_district_key(district)


class FakeCropAndCalamityService:
    """Swappable Fake AgriStack DCS + WINDS Calamity + Girdawari >=33% Loss Service."""

    def __init__(self, store: FakeSovereignRegistryStore | None = None) -> None:
        """Initializes the Fake DCS & Calamity service backed by a shared registry store."""
        self._store = store if store is not None else build_default_fake_sovereign_registry_store()

    async def verify_crop_cultivation(
        self,
        tokenized_citizen_id: str,
        land_record_id: str,
        crop_name: str,
        active_season: str | None = None,
        block_lgd_code: str | None = None,
    ) -> CropVerificationResult:
        """Evaluates seasonal DCS sown crop, WINDS block weather trigger, and Girdawari loss %."""
        _ = tokenized_citizen_id
        resolved_season = (active_season or get_active_crop_season()).strip().upper()
        cleaned_plot = land_record_id.strip()
        cleaned_crop = crop_name.strip()

        dcs_record = self._store.lookup_dcs_record(cleaned_plot, resolved_season)
        if dcs_record is None:
            return CropVerificationResult(
                is_crop_verified=False,
                survey_status=CropVerificationStatus.PENDING_SURVEY,
                verification_confidence=_PENDING_SURVEY_CONFIDENCE,
                verification_source=CropVerificationSource.AGRISTACK_DCS_WINDS,
                land_record_id=cleaned_plot or "UNSPECIFIED_PLOT",
                crop_code_or_name=cleaned_crop or "UNSPECIFIED_CROP",
                season=resolved_season,
                dcs_farmer_season_summary_id=f"UFSI-DCS-PENDING-{cleaned_plot}",
                winds_weather_trigger_met=None,
                crop_loss_percentage=None,
            )

        if dcs_record.survey_status.requires_human_escalation:
            return CropVerificationResult(
                is_crop_verified=False,
                survey_status=dcs_record.survey_status,
                verification_confidence=dcs_record.verification_confidence,
                verification_source=CropVerificationSource.AGRISTACK_DCS_WINDS,
                land_record_id=dcs_record.survey_number,
                crop_code_or_name=cleaned_crop,
                season=resolved_season,
                dcs_farmer_season_summary_id=dcs_record.summary_id,
                winds_weather_trigger_met=dcs_record.winds_weather_trigger_met,
                crop_loss_percentage=dcs_record.crop_loss_percentage,
            )

        canonical_claimed_crop = canonicalize_crop_key(cleaned_crop)
        canonical_sown_crops = {canonicalize_crop_key(entry) for entry in dcs_record.sown_crops}
        if not cleaned_crop or (
            cleaned_crop.upper() not in dcs_record.sown_crops
            and canonical_claimed_crop not in canonical_sown_crops
        ):
            return CropVerificationResult(
                is_crop_verified=False,
                survey_status=CropVerificationStatus.CROP_MISMATCH,
                verification_confidence=1.0,
                verification_source=CropVerificationSource.AGRISTACK_DCS_WINDS,
                land_record_id=dcs_record.survey_number,
                crop_code_or_name=cleaned_crop or "UNSPECIFIED_CROP",
                season=resolved_season,
                dcs_farmer_season_summary_id=dcs_record.summary_id,
                winds_weather_trigger_met=dcs_record.winds_weather_trigger_met,
                crop_loss_percentage=dcs_record.crop_loss_percentage,
            )

        effective_winds_met = dcs_record.winds_weather_trigger_met
        if block_lgd_code and self._store.is_winds_block_dry(block_lgd_code):
            effective_winds_met = False

        if not effective_winds_met:
            return CropVerificationResult(
                is_crop_verified=False,
                survey_status=CropVerificationStatus.WEATHER_TRIGGER_NOT_MET,
                verification_confidence=1.0,
                verification_source=CropVerificationSource.AGRISTACK_DCS_WINDS,
                land_record_id=dcs_record.survey_number,
                crop_code_or_name=cleaned_crop,
                season=resolved_season,
                dcs_farmer_season_summary_id=dcs_record.summary_id,
                winds_weather_trigger_met=False,
                crop_loss_percentage=dcs_record.crop_loss_percentage,
            )

        return CropVerificationResult(
            is_crop_verified=True,
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=dcs_record.verification_confidence,
            verification_source=CropVerificationSource.AGRISTACK_DCS_WINDS,
            land_record_id=dcs_record.survey_number,
            crop_code_or_name=cleaned_crop,
            season=resolved_season,
            dcs_farmer_season_summary_id=dcs_record.summary_id,
            winds_weather_trigger_met=True,
            crop_loss_percentage=dcs_record.crop_loss_percentage,
        )


class FakeSchemePolicyService:
    """Swappable Fake State Disaster Relief Policy Gazette (`SchemePolicyService` Protocol)."""

    def __init__(self, store: FakeSovereignRegistryStore | None = None) -> None:
        """Initializes the Fake Policy Gazette service backed by a shared registry store."""
        self._store = store if store is not None else build_default_fake_sovereign_registry_store()

    async def verify_scheme_policy_coverage(
        self,
        district: str,
        crop_name: str,
        active_season: str | None = None,
    ) -> bool:
        """Checks whether (district, crop, season) is covered in an active policy gazette."""
        resolved_season = (active_season or get_active_crop_season()).strip().upper()
        policy_record = self._store.lookup_policy(district, resolved_season)
        if policy_record is None or not policy_record.is_active:
            return False

        canonical_crop = canonicalize_crop_key(crop_name)
        covered_canonical = {canonicalize_crop_key(item) for item in policy_record.covered_crops}
        return (
            crop_name.strip().upper() in policy_record.covered_crops
            or canonical_crop in covered_canonical
        )


class FakeBeneficiaryRegistryService:
    """Swappable Fake OpenSPP + NPCI APBS Bank-DBT Seeding Pre-Check Service."""

    def __init__(self, store: FakeSovereignRegistryStore | None = None) -> None:
        """Initializes the Fake Beneficiary Registry backed by a shared registry store."""
        self._store = store if store is not None else build_default_fake_sovereign_registry_store()

    async def verify_incident_ticket_eligibility(
        self,
        case_review: CaseworkerCaseReviewPayload,
    ) -> bool:
        """Verifies beneficiary eligibility for an escalated caseworker ticket."""
        return await self.query_beneficiary_eligibility(
            case_review.tokenized_citizen_id,
            get_active_crop_season(),
        )

    async def query_beneficiary_eligibility(
        self,
        tokenized_citizen_id: str,
        scheme_id: str,
    ) -> bool:
        """Verifies farmer enrollment in the season AND active NPCI APBS bank-DBT seeding."""
        farmer_record = self._store.lookup_farmer(tokenized_citizen_id)
        if farmer_record is None or not farmer_record.is_active_farmer:
            return False
        if not farmer_record.is_bank_dbt_seeded:
            return False
        normalized_scheme = scheme_id.strip().upper()
        if not normalized_scheme:
            return False
        return (
            normalized_scheme in farmer_record.enrolled_seasons
            or normalized_scheme == "APPLY_SUBSIDY"
        )


class FakePaymentRailService:
    """Swappable stateful Fake NPCI APBS / PFMS payment clearing rail."""

    def __init__(self, store: FakeSovereignRegistryStore | None = None) -> None:
        """Initializes the Fake Payment Rail backed by a shared registry store."""
        self._store = store if store is not None else build_default_fake_sovereign_registry_store()

    async def initiate_disbursement(
        self,
        outcome: GovernanceOutcomePayload,
    ) -> DisbursementCallbackPayload | None:
        """Simulates NPCI/PFMS clearing and records the disbursement in the fake store."""
        if outcome.disbursement_txn_id is None:
            logger.debug(
                "Skipping payment clearing for session=%s: disbursement_txn_id is None",
                outcome.session_id,
            )
            return None

        txn_id = str(outcome.disbursement_txn_id)
        failure_reason = self._store.lookup_payment_failure_reason(txn_id)
        if failure_reason is not None:
            status = DisbursementStatus.FAILED
            bank_reference_id = f"NPCI-REJ-{txn_id[-6:]}"
            logger.warning(
                "Fake payment clearing failed for session=%s, txn=%s, reason=%s",
                outcome.session_id,
                txn_id,
                failure_reason,
            )
        elif get_sandbox_async_settlement():
            status = DisbursementStatus.PENDING
            bank_reference_id = f"NPCI-QUEUED-{txn_id[-6:]}"
        else:
            status = DisbursementStatus.SUCCESS
            bank_reference_id = f"NPCI-UTR-{txn_id[-6:]}"

        callback = DisbursementCallbackPayload(
            disbursement_txn_id=outcome.disbursement_txn_id,
            bank_reference_id=bank_reference_id,
            disbursement_status=status,
            cleared_at=datetime.now(UTC),
            failure_reason_code=failure_reason,
        )
        self._store.record_disbursement(callback)
        return callback


def build_default_fake_sovereign_registry_store(
    *,
    pepper_secret: str | None = None,
    active_season: str | None = None,
) -> FakeSovereignRegistryStore:
    """Constructs the seeded Fake Sovereign Registry store using RAM-only HMAC tokenization."""
    resolved_pepper = pepper_secret or get_pepper_secret()
    resolved_season = (active_season or get_active_crop_season()).strip().upper()
    store = FakeSovereignRegistryStore()

    harpreet_token = tokenize_citizen_identifier("+919812044102", resolved_pepper)
    rajesh_token = tokenize_citizen_identifier("+919812044103", resolved_pepper)
    sunita_token = tokenize_citizen_identifier("+919812044104", resolved_pepper)
    vikram_token = tokenize_citizen_identifier("+919812044105", resolved_pepper)
    kavita_token = tokenize_citizen_identifier("+919812044106", resolved_pepper)

    for farmer in (
        FakeFarmerRecord(
            farmer_id="AGRI-PB-4102",
            display_label="Harpreet Singh (Sangrur, Punjab)",
            masked_mobile="XXXXXX4102",
            tokenized_citizen_id=harpreet_token,
            is_active_farmer=True,
            is_bank_dbt_seeded=True,
            enrolled_seasons=(resolved_season, "KHARIF-2026", "RABI-2026"),
        ),
        FakeFarmerRecord(
            farmer_id="AGRI-HR-4103",
            display_label="Rajesh Kumar (Karnal, Haryana)",
            masked_mobile="XXXXXX4103",
            tokenized_citizen_id=rajesh_token,
            is_active_farmer=True,
            is_bank_dbt_seeded=True,
            enrolled_seasons=(resolved_season, "KHARIF-2026", "RABI-2026"),
        ),
        FakeFarmerRecord(
            farmer_id="AGRI-MH-4104",
            display_label="Sunita Deshmukh (Pune, Maharashtra)",
            masked_mobile="XXXXXX4104",
            tokenized_citizen_id=sunita_token,
            is_active_farmer=True,
            is_bank_dbt_seeded=True,
            enrolled_seasons=(resolved_season, "KHARIF-2026", "RABI-2026"),
        ),
        FakeFarmerRecord(
            farmer_id="AGRI-MH-4105",
            display_label="Vikram Patil (Nashik, Maharashtra — 18% loss)",
            masked_mobile="XXXXXX4105",
            tokenized_citizen_id=vikram_token,
            is_active_farmer=True,
            is_bank_dbt_seeded=True,
            enrolled_seasons=(resolved_season, "KHARIF-2026", "RABI-2026"),
        ),
        FakeFarmerRecord(
            farmer_id="AGRI-HR-4106",
            display_label="Kavita Devi (Karnal — Bank DBT Unseeded)",
            masked_mobile="XXXXXX4106",
            tokenized_citizen_id=kavita_token,
            is_active_farmer=True,
            is_bank_dbt_seeded=False,
            enrolled_seasons=(resolved_season, "KHARIF-2026", "RABI-2026"),
        ),
    ):
        store.register_farmer(farmer)

    for parcel in (
        FakeLandParcelRecord(
            land_record_key="LAND-REC-4008",
            survey_number="104/2",
            district="Sangrur",
            taluka="Sunam",
            village="Chhajli",
            owner_tokenized_citizen_id=harpreet_token,
            owner_farmer_id="AGRI-PB-4102",
            is_entitled=True,
            land_area_hectares=1.4,
            sdrf_rate_per_ha_inr=17000.0,
        ),
        FakeLandParcelRecord(
            land_record_key="LAND-REC-2004",
            survey_number="45/1B",
            district="Karnal",
            taluka="Nilokheri",
            village="Sultanpur",
            owner_tokenized_citizen_id=rajesh_token,
            owner_farmer_id="AGRI-HR-4103",
            is_entitled=True,
            land_area_hectares=1.5,
            sdrf_rate_per_ha_inr=17000.0,
        ),
        FakeLandParcelRecord(
            land_record_key="LAND-REC-2202",
            survey_number="202/1B",
            district="Karnal",
            taluka="Nilokheri",
            village="Sultanpur",
            owner_tokenized_citizen_id=rajesh_token,
            owner_farmer_id="AGRI-HR-4103",
            is_entitled=True,
            land_area_hectares=1.3,
            sdrf_rate_per_ha_inr=17000.0,
        ),
        FakeLandParcelRecord(
            land_record_key="LAND-REC-1002",
            survey_number="124/2A",
            district="Pune",
            taluka="Haveli",
            village="Uruli Kanchan",
            owner_tokenized_citizen_id=sunita_token,
            owner_farmer_id="AGRI-MH-4104",
            is_entitled=True,
            land_area_hectares=1.2,
            sdrf_rate_per_ha_inr=17000.0,
        ),
        FakeLandParcelRecord(
            land_record_key="LAND-REC-3006",
            survey_number="99/4C",
            district="Nashik",
            taluka="Dindori",
            village="Palkhed",
            owner_tokenized_citizen_id=vikram_token,
            owner_farmer_id="AGRI-MH-4105",
            is_entitled=True,
            land_area_hectares=1.0,
            sdrf_rate_per_ha_inr=17000.0,
        ),
        FakeLandParcelRecord(
            land_record_key="LAND-REC-2088",
            survey_number="88/3A",
            district="Karnal",
            taluka="Nilokheri",
            village="Sultanpur",
            owner_tokenized_citizen_id=kavita_token,
            owner_farmer_id="AGRI-HR-4106",
            is_entitled=True,
            land_area_hectares=1.0,
            sdrf_rate_per_ha_inr=17000.0,
        ),
    ):
        store.register_parcel(parcel)

    for dcs_record in (
        FakeDcsCalamityRecord(
            summary_id="UFSI-FSS-2026-SANGRUR-104-2",
            survey_number="104/2",
            district="Sangrur",
            taluka="Sunam",
            season=resolved_season,
            sown_crops=("RICE", "PADDY", "0101"),
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=_DEFAULT_AUTHORITATIVE_CONFIDENCE,
            winds_weather_trigger_met=True,
            crop_loss_percentage=48.0,
        ),
        FakeDcsCalamityRecord(
            summary_id="UFSI-FSS-2026-KARNAL-45-1B",
            survey_number="45/1B",
            district="Karnal",
            taluka="Nilokheri",
            season=resolved_season,
            sown_crops=("WHEAT", "RICE", "PADDY", "0101"),
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=_DEFAULT_AUTHORITATIVE_CONFIDENCE,
            winds_weather_trigger_met=True,
            crop_loss_percentage=42.0,
        ),
        FakeDcsCalamityRecord(
            summary_id="UFSI-FSS-2026-KARNAL-202-1B",
            survey_number="202/1B",
            district="Karnal",
            taluka="Nilokheri",
            season=resolved_season,
            sown_crops=("PADDY", "RICE", "WHEAT"),
            survey_status=CropVerificationStatus.PENDING_SURVEY,
            verification_confidence=_PENDING_SURVEY_CONFIDENCE,
            winds_weather_trigger_met=True,
            crop_loss_percentage=None,
        ),
        FakeDcsCalamityRecord(
            summary_id="UFSI-FSS-2026-PUNE-124-2A",
            survey_number="124/2A",
            district="Pune",
            taluka="Haveli",
            season=resolved_season,
            sown_crops=("ONION", "SUGARCANE", "PADDY", "RICE", "WHEAT", "0101", "0701"),
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=_DEFAULT_AUTHORITATIVE_CONFIDENCE,
            winds_weather_trigger_met=True,
            crop_loss_percentage=55.0,
        ),
        FakeDcsCalamityRecord(
            summary_id="UFSI-FSS-2026-NASHIK-99-4C",
            survey_number="99/4C",
            district="Nashik",
            taluka="Dindori",
            season=resolved_season,
            sown_crops=("ONION", "GRAPES"),
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=_DEFAULT_AUTHORITATIVE_CONFIDENCE,
            winds_weather_trigger_met=True,
            crop_loss_percentage=18.0,
        ),
        FakeDcsCalamityRecord(
            summary_id="UFSI-FSS-2026-KARNAL-88-3A",
            survey_number="88/3A",
            district="Karnal",
            taluka="Nilokheri",
            season=resolved_season,
            sown_crops=("PADDY", "RICE"),
            survey_status=CropVerificationStatus.VERIFIED,
            verification_confidence=_DEFAULT_AUTHORITATIVE_CONFIDENCE,
            winds_weather_trigger_met=True,
            crop_loss_percentage=40.0,
        ),
    ):
        store.register_dcs_record(dcs_record)

    for policy in (
        FakePolicyNotificationRecord(
            gazette_id="PB-SDRF-2026-041",
            district="Sangrur",
            season=resolved_season,
            covered_crops=("PADDY", "RICE", "COTTON", "MAIZE"),
            sdrf_rate_per_ha_inr=17000.0,
        ),
        FakePolicyNotificationRecord(
            gazette_id="HR-SDRF-2026-019",
            district="Karnal",
            season=resolved_season,
            covered_crops=("PADDY", "RICE", "WHEAT", "COTTON", "SUGARCANE"),
            sdrf_rate_per_ha_inr=17000.0,
        ),
        FakePolicyNotificationRecord(
            gazette_id="MH-SDRF-2026-088",
            district="Pune",
            season=resolved_season,
            covered_crops=("ONION", "SUGARCANE", "PADDY", "RICE", "SOYBEAN", "WHEAT"),
            sdrf_rate_per_ha_inr=17000.0,
        ),
        FakePolicyNotificationRecord(
            gazette_id="MH-SDRF-2026-089",
            district="Nashik",
            season=resolved_season,
            covered_crops=("ONION", "SOYBEAN", "MAIZE"),
            sdrf_rate_per_ha_inr=17000.0,
        ),
    ):
        store.register_policy(policy)

    return store
