"""Shared constrained field type annotations across domain payloads.

See: decisions/step2.0_canonical_domain_schemas.md#40-shared--reusable-validation-rules
See: decisions/step0.3_zero_trust_tokenization.md
"""

import math
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Final

from pydantic import AfterValidator, BeforeValidator, Field

from src.data_models.common.enums import DomainEntityKey
from src.domain.taxonomy import (
    CROP_SEASON_REGEX,
    MAX_LAND_AREA_HECTARES,
    MAX_SDRF_APPROVAL_AMOUNT_INR,
    MAX_SDRF_RATE_PER_HA_INR,
    normalize_required_claim_id,
)

__all__ = [
    "MAX_AUDIO_DURATION_SECONDS",
    "MAX_LAND_AREA_HECTARES",
    "MAX_SDRF_APPROVAL_AMOUNT_INR",
    "MAX_SDRF_RATE_PER_HA_INR",
    "AiConfidenceScore",
    "AudioDurationSeconds",
    "ChannelMessageId",
    "ClaimId",
    "CropSeason",
    "DisbursementTxnId",
    "DomainEntities",
    "EscalationCaseId",
    "ExtractionPayloadId",
    "HmacCitizenToken",
    "PhoneNumberE164",
    "PositiveSdrfAmountInr",
    "SdrfApprovalAmountInr",
    "SdrfRatePerHectareInr",
    "SessionId",
    "UnprocessedInputContent",
    "UtcTimestamp",
    "VerifiedLandAreaHectares",
    "validate_claim_id",
    "validate_domain_entities_scalars",
    "validate_non_boolean_numeric",
    "validate_utc_freshness",
]

# Audio duration ceiling (10 minutes) preventing ASR OOM and SLM context truncation.
MAX_AUDIO_DURATION_SECONDS: Final[int] = 600


def validate_non_boolean_numeric(raw_value: object) -> object:
    """Rejects JSON/Python booleans before Pydantic int/float coercion on numeric fields."""
    if isinstance(raw_value, bool):
        raise ValueError("Constrained numeric fields cannot accept boolean values.")
    return raw_value


SdrfApprovalAmountInr = Annotated[
    float,
    BeforeValidator(validate_non_boolean_numeric),
    Field(
        ge=0.0,
        le=MAX_SDRF_APPROVAL_AMOUNT_INR,
        description="Statutory bounded SDRF relief approval amount in INR",
    ),
]
PositiveSdrfAmountInr = Annotated[
    float,
    BeforeValidator(validate_non_boolean_numeric),
    Field(
        gt=0.0,
        le=MAX_SDRF_APPROVAL_AMOUNT_INR,
        description="Positive statutory bounded SDRF relief amount in INR",
    ),
]
VerifiedLandAreaHectares = Annotated[
    float,
    BeforeValidator(validate_non_boolean_numeric),
    Field(
        gt=0.0,
        le=MAX_LAND_AREA_HECTARES,
        description="Verified cultivable parcel area in hectares",
    ),
]
SdrfRatePerHectareInr = Annotated[
    float,
    BeforeValidator(validate_non_boolean_numeric),
    Field(
        gt=0.0,
        le=MAX_SDRF_RATE_PER_HA_INR,
        description="Applicable statutory MHA SDRF rate per hectare in INR",
    ),
]

# Allow 5 seconds of clock skew between edge connectors and core services to handle
# minor network latency and NTP drift while preventing replay attacks and future-dated payloads.
_MAX_CLOCK_SKEW_SECONDS: Final[float] = 5.0

# Session ID entropy bounds (8 to 128 chars):
# - min=8: Entropy floor (8 alphanumeric chars ≈ 48 bits) preventing brute-force guessing.
# - max=128: Hard ceiling covering long carrier UUIDs (e.g. Meta wamid, SIP Call-ID) while
#   rejecting oversized injections.
SessionId = Annotated[
    str,
    Field(
        min_length=8,
        max_length=128,
        description="Unified session ID (entropy floor >=8, ceiling <=128)",
    ),
]

ChannelMessageId = Annotated[
    str,
    Field(
        min_length=8,
        max_length=128,
        description="Carrier/provider unique message ID for discrete message deduplication",
    ),
]

PhoneNumberE164 = Annotated[
    str,
    Field(
        min_length=2,
        max_length=16,
        pattern=r"^\+[1-9]\d{1,14}$",
        description="Originating E.164 international phone number format (+919876543210)",
    ),
]

# Zero-PII SHA-256 HMAC digest (64 hex characters):
# Encrypts sensitive citizen identity (MSISDN or UIDAI Token UID under Aadhaar Act §29)
# to guarantee Zero-Trust anonymity across downstream processing layers.
HmacCitizenToken = Annotated[
    str,
    Field(
        min_length=64,
        max_length=64,
        pattern=r"^[a-fA-F0-9]{64}$",
        description="Zero-PII SHA-256 HMAC citizen identity token (exact 64-char hex string)",
    ),
    AfterValidator(str.lower),
]

EscalationCaseId = Annotated[
    str,
    Field(
        min_length=16,
        max_length=64,
        pattern=r"^\w+-CASE-\d{4}-[A-Za-z0-9_]{6,}$",
        description=(
            "Incident ticket ID pattern (e.g. SPP-CASE-2026-C1A2B3C4D_5E6F7890 "
            "or legacy numeric SPP-CASE-2026-981245)"
        ),
    ),
]


def validate_claim_id(raw_value: object) -> object:
    """Normalizes ClaimId strings and rejects ASCII control bytes before Pydantic str stripping."""
    if not isinstance(raw_value, str):
        return raw_value
    return normalize_required_claim_id(raw_value)


ClaimId = Annotated[
    str,
    BeforeValidator(validate_claim_id),
    Field(
        min_length=8,
        max_length=128,
        description=(
            "Immutable governance ledger claim identifier "
            "(e.g. claim-a1b2c3d4_e5f60718_293a4b5c_6d7e8f9a)"
        ),
    ),
]

DisbursementTxnId = Annotated[
    str,
    Field(
        min_length=8,
        max_length=128,
        description="Unique payment clearing transaction ID (entropy floor >=8, ceiling <=128)",
    ),
]

ExtractionPayloadId = Annotated[
    str,
    Field(
        min_length=8,
        max_length=128,
        description="Foreign key referencing original extraction payload_id",
    ),
]

# Raw citizen input content (1 to 5000 chars):
# - min=1: Allows single-digit USSD DTMF selections or single-character menu inputs ("1", "Y")
#   while whitespace-only strings are stripped and rejected by StrictBaseModel.
# - max=5000: Bounded ceiling accommodating long citizen text descriptions, multi-turn transcripts,
#   or signed audio URLs while preventing memory exhaustion attacks.
UnprocessedInputContent = Annotated[
    str,
    Field(
        min_length=1,
        max_length=5000,
        description="Raw citizen text, single-digit menu selection, or signed audio URL pointer",
    ),
]

# Fail-fast audio duration gatekeeper (1s to 600s / 10 min):
# - min=1: Rejects dropped calls with duration=0 before allocating ASR resources.
# - max=600: Prevents Out-Of-Memory (OOM) GPU crashes and context truncation hallucinations
#   on SLM workers.
AudioDurationSeconds = Annotated[
    int,
    BeforeValidator(validate_non_boolean_numeric),
    Field(
        ge=1,
        le=MAX_AUDIO_DURATION_SECONDS,
        description="Voice audio recording duration in seconds (1 to 600s ceiling)",
    ),
]

AiConfidenceScore = Annotated[
    float,
    BeforeValidator(validate_non_boolean_numeric),
    Field(
        ge=0.0,
        le=1.0,
        description="SLM/Governance confidence score bounded [0.0, 1.0]",
    ),
]

CropSeason = Annotated[
    str,
    Field(
        min_length=4,
        max_length=64,
        pattern=CROP_SEASON_REGEX,
        description="Crop season identifier (e.g. KHARIF-2026, RABI-2026-27, ZAID-2026)",
    ),
]


def validate_utc_freshness(timestamp: datetime) -> datetime:
    """Ensures timestamp is UTC and rejects future timestamps >5s (clock-skew violation).

    Why 5s? A tight 5-second window accommodates legitimate NTP server drift between edge
    connectors and core microservices while strictly blocking future-timestamp replay
    attacks.

    Args:
        timestamp: Datetime object to validate and normalize to UTC.

    Returns:
        Validated timezone-aware UTC datetime.

    Raises:
        ValueError: If timestamp is more than 5 seconds in the future.
    """
    now = datetime.now(UTC)
    parsed_datetime = timestamp if timestamp.tzinfo is not None else timestamp.replace(tzinfo=UTC)

    if (parsed_datetime - now).total_seconds() > _MAX_CLOCK_SKEW_SECONDS:
        raise ValueError("Timestamp cannot be >5 seconds in the future (clock-skew violation)")
    return parsed_datetime


UtcTimestamp = Annotated[
    datetime,
    Field(description="Valid ISO-8601 UTC timestamp with freshness check"),
    AfterValidator(validate_utc_freshness),
]


def validate_domain_entities_scalars(raw_entities: object) -> object:
    """Rejects booleans, non-finite floats, and negative numeric values in DomainEntities.

    Runs as a BeforeValidator so Python booleans (`True`/`False`) cannot be silently coerced
    into numeric `1.0`/`0.0` by Pydantic's `str | float | int` union.
    """
    if not isinstance(raw_entities, Mapping):
        return raw_entities
    for entity_key, entity_value in raw_entities.items():
        if isinstance(entity_value, bool):
            raise ValueError(
                f"Domain entity '{entity_key}' cannot use boolean values; "
                "expected str, int, or float."
            )
        if isinstance(entity_value, (int, float, Decimal)):
            # Guard math.isfinite with isinstance(..., float): arbitrary-precision ints >= 2**1024
            # raise OverflowError when implicitly converted to C double by math.isfinite().
            is_non_finite = (
                isinstance(entity_value, float) and not math.isfinite(entity_value)
            ) or (isinstance(entity_value, Decimal) and not entity_value.is_finite())
            if is_non_finite:
                raise ValueError(f"Domain entity '{entity_key}' must be a finite numeric value.")
            if entity_value < 0:
                raise ValueError(f"Domain entity '{entity_key}' cannot be negative.")
    return raw_entities


# Canonical domain parameters mapped to primitive scalars (str, float, int):
# Enforces key membership in DomainEntityKey and scalar strictness (str, float, int),
# preventing nested dictionary injection, bool coercion, and non-finite/negative numbers.
DomainEntities = Annotated[
    dict[DomainEntityKey, str | float | int],
    BeforeValidator(validate_domain_entities_scalars),
    Field(
        default_factory=dict,
        description="Canonical domain parameters mapped to primitive scalars (str, float, int)",
    ),
]
