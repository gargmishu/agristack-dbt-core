"""Offline Mock Fixtures for Authoritative DPI Registries (Step 3.1).

Defines deterministic validation thresholds, simulated failure prefixes, and mock status
responses for identity, cadastral, social welfare, and payment rail services during offline
simulation.

Why deterministic offline mocks?
Under our Inside-Out development methodology, foundational external dependency boundaries
must be completely simulated in memory with zero network calls and predictable data structures.
This prevents dangling wire dependencies during Layer 4 state machine construction and
eliminates network latency during automated verification.

See: decisions/step3.1_foundational_mock_boundaries.md
See: roadmap.md (Phase 3 Step 3.1)
"""

from typing import Final, NamedTuple

from src.data_models.common import CropVerificationStatus, DisbursementFailureCode

__all__ = [
    "EXCLUDED_POLICY_PREFIX",
    "INELIGIBLE_CROP_PREFIX",
    "INVALID_LAND_RECORD_PREFIX",
    "INVALID_SURVEY_NUMBER",
    "MOCK_CADASTRAL_REGISTRY",
    "MOCK_CASE_REJECT_PREFIX",
    "MOCK_DCS_SEASON_SUMMARY_REGISTRY",
    "MOCK_DISTRICT_CANONICAL_MAP",
    "MOCK_FAIL_STAGE_NOTE",
    "MOCK_NOTIFIED_DISTRICTS",
    "MOCK_PAYMENT_FAILURE_REASON",
    "MOCK_PAYMENT_FAIL_TRIGGER",
    "MOCK_SURVEY_TO_CADASTRAL_PARCEL",
    "MOCK_VC_REVOKED_CREDENTIAL_IDS",
    "MOCK_VC_REVOKED_STATUS_LIST_MARKER",
    "MOCK_VC_SIGNING_SECRET",
    "MOCK_VC_TAMPERED_PROOF_MARKER",
    "MOCK_VC_TRUSTED_ISSUER_DIDS",
    "UNMET_WINDS_BLOCK_PREFIX",
    "UNVERIFIED_IDENTITY_PREFIX",
    "UNVERIFIED_IDENTITY_TOKEN_ZERO",
    "MockCadastralParcel",
    "MockDcsSeasonSummaryRecord",
]

UNVERIFIED_IDENTITY_TOKEN_ZERO: Final[str] = "0" * 64
UNVERIFIED_IDENTITY_PREFIX: Final[str] = "ffff0000"

INVALID_LAND_RECORD_PREFIX: Final[str] = "INVALID"
INVALID_SURVEY_NUMBER: Final[str] = "000/0"
INELIGIBLE_CROP_PREFIX: Final[str] = "INELIGIBLE_CROP"
EXCLUDED_POLICY_PREFIX: Final[str] = "EXCLUDED_POLICY"

UNMET_WINDS_BLOCK_PREFIX: Final[str] = "NO_CALAMITY_BLOCK"

MOCK_CASE_REJECT_PREFIX: Final[str] = "REJECT"
MOCK_FAIL_STAGE_NOTE: Final[str] = "fail_stage"

MOCK_PAYMENT_FAIL_TRIGGER: Final[str] = "FAIL"
MOCK_PAYMENT_FAILURE_REASON: Final[DisbursementFailureCode] = (
    DisbursementFailureCode.ERR_INSUFFICIENT_BANK_ACCOUNT_MAPPING
)

MOCK_VC_TRUSTED_ISSUER_DIDS: Final[frozenset[str]] = frozenset(
    {
        "did:web:farmer-registry.agristack.gov.in",
        "did:web:cadastral.agristack.gov.in",
        "did:web:inji.mosip.gov.in",
        "did:web:idif.gov.in",
    }
)
MOCK_VC_SIGNING_SECRET: Final[str] = "offline_sovereign_vc_verifier_mock_hmac_key_2026"  # noqa: S105
MOCK_VC_REVOKED_CREDENTIAL_IDS: Final[frozenset[str]] = frozenset(
    {
        "urn:uuid:vc-revoked-farmer-001",
        "urn:uuid:vc-revoked-land-001",
    }
)
MOCK_VC_REVOKED_STATUS_LIST_MARKER: Final[str] = "revoked"
MOCK_VC_TAMPERED_PROOF_MARKER: Final[str] = "tampered"


class MockCadastralParcel(NamedTuple):
    """Immutable cadastral plot entity for offline AgriStack land registry simulations.

    Represents a verified agricultural parcel with geographic boundaries and crop
    entitlement.

    Attributes:
        survey_number: Cadastral survey/khasra plot number (e.g., '124/2A').
        district: District administrative jurisdiction.
        taluka: Sub-district / tehsil administrative jurisdiction.
        village: Village revenue boundary.
        owner_hmac_prefix: Hexadecimal prefix matching citizen identity HMAC token.
        is_entitled: Boolean indicating whether plot is entitled for direct subsidy
        benefits.

    See: decisions/step3.1_foundational_mock_boundaries.md (Section 3.2)
    """

    survey_number: str
    district: str
    taluka: str
    village: str
    owner_hmac_prefix: str
    is_entitled: bool
    land_area_hectares: float = 1.5
    sdrf_relief_amount_inr: float = 15000.0
    sdrf_rate_per_ha_inr: float = 17000.0


class MockDcsSeasonSummaryRecord(NamedTuple):
    """Immutable offline AgriStack Digital Crop Survey (`UFSI` / `OpenG2P FARMER_SEASON_SUMMARY`).

    Simulates plot-level ground-truth crop survey records enumerated under sovereign state
    Digital Crop Survey protocols.
    """

    summary_id: str
    sown_crops: tuple[str, ...]
    survey_status: CropVerificationStatus
    verification_confidence: float


MOCK_CADASTRAL_REGISTRY: Final[dict[str, MockCadastralParcel]] = {
    "LAND-REC-1002": MockCadastralParcel(
        survey_number="124/2A",
        district="Pune",
        taluka="Haveli",
        village="Uruli Kanchan",
        owner_hmac_prefix="a1b2c3d4",
        is_entitled=True,
        land_area_hectares=1.2,
        sdrf_relief_amount_inr=20400.0,
        sdrf_rate_per_ha_inr=17000.0,
    ),
    "LAND-REC-2004": MockCadastralParcel(
        survey_number="45/1B",
        district="Karnal",
        taluka="Nilokheri",
        village="Sultanpur",
        owner_hmac_prefix="e5f60718",
        is_entitled=True,
        land_area_hectares=1.5,
        sdrf_relief_amount_inr=25500.0,
        sdrf_rate_per_ha_inr=17000.0,
    ),
    "LAND-REC-2202": MockCadastralParcel(
        survey_number="202/1B",
        district="Karnal",
        taluka="Nilokheri",
        village="Sultanpur",
        owner_hmac_prefix="e5f60718",
        is_entitled=True,
        land_area_hectares=1.3,
        sdrf_relief_amount_inr=22100.0,
        sdrf_rate_per_ha_inr=17000.0,
    ),
    "LAND-REC-3006": MockCadastralParcel(
        survey_number="99/4C",
        district="Nashik",
        taluka="Dindori",
        village="Palkhed",
        owner_hmac_prefix="c9d8e7f6",
        is_entitled=False,
        land_area_hectares=1.0,
        sdrf_relief_amount_inr=17000.0,
        sdrf_rate_per_ha_inr=17000.0,
    ),
    "LAND-REC-4008": MockCadastralParcel(
        survey_number="104/2",
        district="Sangrur",
        taluka="Sunam",
        village="Chhajli",
        owner_hmac_prefix="b4d2e901",
        is_entitled=True,
        land_area_hectares=1.4,
        sdrf_relief_amount_inr=23800.0,
        sdrf_rate_per_ha_inr=17000.0,
    ),
    "DCS-PLOT-PADDY-101": MockCadastralParcel(
        survey_number="DCS-PLOT-PADDY-101",
        district="Karnal",
        taluka="Nilokheri",
        village="Sultanpur",
        owner_hmac_prefix="e5f60718",
        is_entitled=True,
        land_area_hectares=1.5,
        sdrf_relief_amount_inr=25500.0,
        sdrf_rate_per_ha_inr=17000.0,
    ),
    "DCS-PLOT-PENDING-202": MockCadastralParcel(
        survey_number="DCS-PLOT-PENDING-202",
        district="Karnal",
        taluka="Nilokheri",
        village="Sultanpur",
        owner_hmac_prefix="e5f60718",
        is_entitled=True,
        land_area_hectares=1.3,
        sdrf_relief_amount_inr=22100.0,
        sdrf_rate_per_ha_inr=17000.0,
    ),
    "DCS-PLOT-DISPUTED-303": MockCadastralParcel(
        survey_number="DCS-PLOT-DISPUTED-303",
        district="Pune",
        taluka="Haveli",
        village="Uruli Kanchan",
        owner_hmac_prefix="a1b2c3d4",
        is_entitled=True,
        land_area_hectares=1.2,
        sdrf_relief_amount_inr=20400.0,
        sdrf_rate_per_ha_inr=17000.0,
    ),
    "DCS-PLOT-LOWCONF-404": MockCadastralParcel(
        survey_number="DCS-PLOT-LOWCONF-404",
        district="Sangrur",
        taluka="Sunam",
        village="Chhajli",
        owner_hmac_prefix="b4d2e901",
        is_entitled=True,
        land_area_hectares=1.4,
        sdrf_relief_amount_inr=23800.0,
        sdrf_rate_per_ha_inr=17000.0,
    ),
}

MOCK_SURVEY_TO_CADASTRAL_PARCEL: Final[dict[str, MockCadastralParcel]] = {
    parcel.survey_number.strip().upper(): parcel for parcel in MOCK_CADASTRAL_REGISTRY.values()
}

MOCK_DISTRICT_CANONICAL_MAP: Final[dict[str, str]] = {
    "sangrur": "sangrur",
    "संगरूर": "sangrur",
    "karnal": "karnal",
    "करनाल": "karnal",
    "pune": "pune",
    "पुणे": "pune",
    "nashik": "nashik",
    "नाशिक": "nashik",
    "barabanki": "barabanki",
    "बाराबंकी": "barabanki",
}

MOCK_NOTIFIED_DISTRICTS: Final[frozenset[str]] = frozenset(MOCK_DISTRICT_CANONICAL_MAP)

MOCK_DCS_SEASON_SUMMARY_REGISTRY: Final[dict[str, MockDcsSeasonSummaryRecord]] = {
    "104/2": MockDcsSeasonSummaryRecord(
        summary_id="UFSI-FSS-2026-SANGRUR-104-2",
        sown_crops=("RICE", "PADDY", "WHEAT", "0101"),
        survey_status=CropVerificationStatus.VERIFIED,
        verification_confidence=0.96,
    ),
    "45/1B": MockDcsSeasonSummaryRecord(
        summary_id="UFSI-FSS-2026-KARNAL-45-1B",
        sown_crops=("WHEAT", "RICE", "PADDY", "0101"),
        survey_status=CropVerificationStatus.VERIFIED,
        verification_confidence=0.96,
    ),
    "124/2A": MockDcsSeasonSummaryRecord(
        summary_id="UFSI-FSS-2026-PUNE-124-2A",
        sown_crops=("WHEAT", "RICE", "PADDY", "ONION", "SUGARCANE", "0101", "0701"),
        survey_status=CropVerificationStatus.VERIFIED,
        verification_confidence=0.96,
    ),
    "DCS-PLOT-PADDY-101": MockDcsSeasonSummaryRecord(
        summary_id="UFSI-FSS-2026-PADDY-101",
        sown_crops=("PADDY", "RICE", "0101"),
        survey_status=CropVerificationStatus.VERIFIED,
        verification_confidence=0.96,
    ),
    "202/1B": MockDcsSeasonSummaryRecord(
        summary_id="UFSI-FSS-2026-KARNAL-202-1B",
        sown_crops=("PADDY", "RICE", "WHEAT"),
        survey_status=CropVerificationStatus.PENDING_SURVEY,
        verification_confidence=0.70,
    ),
    "DCS-PLOT-PENDING-202": MockDcsSeasonSummaryRecord(
        summary_id="UFSI-FSS-2026-PENDING-202",
        sown_crops=("PADDY", "WHEAT"),
        survey_status=CropVerificationStatus.PENDING_SURVEY,
        verification_confidence=0.70,
    ),
    "DCS-PLOT-DISPUTED-303": MockDcsSeasonSummaryRecord(
        summary_id="UFSI-FSS-2026-DISPUTED-303",
        sown_crops=("COTTON", "SOYBEAN"),
        survey_status=CropVerificationStatus.DISPUTED,
        verification_confidence=0.65,
    ),
    "DCS-PLOT-LOWCONF-404": MockDcsSeasonSummaryRecord(
        summary_id="UFSI-FSS-2026-LOWCONF-404",
        sown_crops=("WHEAT", "ONION", "PADDY"),
        survey_status=CropVerificationStatus.VERIFIED,
        verification_confidence=0.78,
    ),
}
