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
    "MOCK_FAIL_STAGE_NOTE",
    "MOCK_PAYMENT_FAILURE_REASON",
    "MOCK_PAYMENT_FAIL_TRIGGER",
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
        village="Hadoli",
        owner_hmac_prefix="a1b2c3d4",
        is_entitled=True,
    ),
    "LAND-REC-2004": MockCadastralParcel(
        survey_number="45/1B",
        district="Karnal",
        taluka="Nilokheri",
        village="Sultanpur",
        owner_hmac_prefix="e5f60718",
        is_entitled=True,
    ),
    "LAND-REC-3006": MockCadastralParcel(
        survey_number="99/4C",
        district="Nashik",
        taluka="Dindori",
        village="Palkhed",
        owner_hmac_prefix="c9d8e7f6",
        is_entitled=False,
    ),
}

MOCK_DCS_SEASON_SUMMARY_REGISTRY: Final[dict[str, MockDcsSeasonSummaryRecord]] = {
    "DCS-PLOT-PADDY-101": MockDcsSeasonSummaryRecord(
        summary_id="UFSI-FSS-2026-PADDY-101",
        sown_crops=("PADDY", "RICE", "0101"),
        survey_status=CropVerificationStatus.VERIFIED,
        verification_confidence=0.96,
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
