"""Canonical Agricultural Taxonomy, District Normalization & Governance Constants.

Single zero-dependency source of truth shared cleanly across Layer 3 Intake, Layer 4
Orchestrator, Sovereign DPI Registries, Notification Formatters, and Relational Persistence
without introducing cross-service imports into `services/ai` or mock fixtures.

See: decisions/step2.0_canonical_domain_schemas.md
See: decisions/step2.3_governance_flows_and_state_transitions.md
See: decisions/step3.1_foundational_mock_boundaries.md
"""

from __future__ import annotations

import math
import re
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Final

__all__ = [
    "AUTO_APPROVE_CONFIDENCE_THRESHOLD",
    "CANONICAL_DISTRICT_ALIASES",
    "CROP_SEASON_REGEX",
    "EXACT_RESTART_COMMANDS",
    "INTERNAL_LAND_KEY_TO_CITIZEN_SURVEY",
    "MAX_LAND_AREA_HECTARES",
    "MAX_SDRF_APPROVAL_AMOUNT_INR",
    "MAX_SDRF_RATE_PER_HA_INR",
    "RECOGNIZED_INDIAN_CROP_ALIASES",
    "SDRF_IRRIGATED_RATE_PER_HA_INR",
    "EscalationReasonHint",
    "build_canonical_parcel_key",
    "build_legacy_claim_id",
    "canonicalize_crop_key",
    "canonicalize_district_key",
    "canonicalize_survey_key",
    "clean_optional_text",
    "coerce_bounded_land_area_ha",
    "coerce_optional_float",
    "format_masked_farmer_id",
    "generate_claim_id",
    "generate_disbursement_txn_id",
    "generate_escalation_case_id",
    "is_recognized_crop_name",
    "is_restart_application_reply",
    "normalize_optional_claim_id",
    "normalize_required_claim_id",
    "resolve_citizen_survey_display",
    "resolve_statutory_sdrf_amount_inr",
]


class EscalationReasonHint(StrEnum):
    """Canonical plain-language escalation trigger hints shared across Layers 3-4."""

    APPEAL = "APPEAL"
    DCS_PENDING = "DCS_PENDING"
    DCS_DISPUTED = "DCS_DISPUTED"
    UNKNOWN_KHASRA = "UNKNOWN_KHASRA"
    MISSING_STATUTORY_PAYOUT_BASIS = "MISSING_STATUTORY_PAYOUT_BASIS"
    VERIFICATION_NEEDED = "VERIFICATION_NEEDED"

    @classmethod
    def coerce(cls, raw_value: object) -> EscalationReasonHint | None:
        """Parses a raw metadata or request string into EscalationReasonHint, else None."""
        cleaned = clean_optional_text(raw_value)
        if cleaned is None:
            return None
        try:
            return cls(cleaned.upper())
        except ValueError:
            return None


AUTO_APPROVE_CONFIDENCE_THRESHOLD: Final[float] = 0.85
CROP_SEASON_REGEX: Final[str] = r"^[A-Z0-9_\-]{4,64}$"
MAX_LAND_AREA_HECTARES: Final[float] = 500.0
MAX_SDRF_APPROVAL_AMOUNT_INR: Final[float] = 1_000_000.0
MAX_SDRF_RATE_PER_HA_INR: Final[float] = 100_000.0
SDRF_IRRIGATED_RATE_PER_HA_INR: Final[float] = 17000.0

_DEVANAGARI_DIGIT_TRANSLATION: Final[dict[int, int]] = str.maketrans("०१२३४५६७८९", "0123456789")
_TEST_CROP_SENTINEL_PREFIXES: Final[tuple[str, ...]] = ("INELIGIBLE_CROP", "EXCLUDED_POLICY")
# Chesterton's Fence: Reject non-whitespace ASCII control bytes (\x00-\x08, \x0e-\x1f, \x7f) BEFORE
# str.strip() because Python treats ASCII separator bytes \x1c-\x1f as whitespace and would
# silently strip them, while keeping standard leading/trailing whitespace (\t\n\x0b\f\r) trimmable.
_NON_WHITESPACE_ASCII_CONTROL_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"[\x00-\x08\x0e-\x1f\x7f]"
)
_ASCII_CONTROL_CHARACTER_PATTERN: Final[re.Pattern[str]] = re.compile(r"[\x00-\x1f\x7f]")

# Canonical Indian agricultural crop catalog across English, Romanized Hinglish, and Devanagari.
RECOGNIZED_INDIAN_CROP_ALIASES: Final[dict[str, str]] = {
    "wheat": "WHEAT",
    "gehun": "WHEAT",
    "gehu": "WHEAT",
    "gehoon": "WHEAT",
    "kanak": "WHEAT",
    "gahu": "WHEAT",
    "गेहूं": "WHEAT",
    "गेहूँ": "WHEAT",
    "गेंहू": "WHEAT",
    "गहू": "WHEAT",
    "कनक": "WHEAT",
    "ਕਣਕ": "WHEAT",
    "rice": "RICE",
    "paddy": "RICE",
    "chawal": "RICE",
    "chaval": "RICE",
    "dhan": "RICE",
    "dhaan": "RICE",
    "basmati": "RICE",
    "चावल": "RICE",
    "धान": "RICE",
    "बासमती": "RICE",
    "ਝੋਨਾ": "RICE",
    "cotton": "COTTON",
    "kapas": "COTTON",
    "kapaas": "COTTON",
    "narma": "COTTON",
    "कपास": "COTTON",
    "कापूस": "COTTON",
    "नरमा": "COTTON",
    "ਕਪਾਹ": "COTTON",
    "onion": "ONION",
    "pyaz": "ONION",
    "pyaaz": "ONION",
    "kanda": "ONION",
    "प्याज": "ONION",
    "प्याज़": "ONION",
    "कांदा": "ONION",
    "soybean": "SOYBEAN",
    "soyabean": "SOYBEAN",
    "soya": "SOYBEAN",
    "सोयाबीन": "SOYBEAN",
    "sugarcane": "SUGARCANE",
    "ganna": "SUGARCANE",
    "cane": "SUGARCANE",
    "गन्ना": "SUGARCANE",
    "ऊस": "SUGARCANE",
    "ਗੰਨਾ": "SUGARCANE",
    "maize": "MAIZE",
    "makka": "MAIZE",
    "मक्का": "MAIZE",
    "मका": "MAIZE",
    "ਮੱਕੀ": "MAIZE",
    "mustard": "MUSTARD",
    "sarson": "MUSTARD",
    "sarso": "MUSTARD",
    "rai": "MUSTARD",
    "सरसों": "MUSTARD",
    "राई": "MUSTARD",
    "corn": "MAIZE",
    "makki": "MAIZE",
    "मक्की": "MAIZE",
    "bajra": "BAJRA",
    "millet": "BAJRA",
    "बाजरा": "BAJRA",
    "jowar": "JOWAR",
    "sorghum": "JOWAR",
    "ज्वार": "JOWAR",
    "ragi": "RAGI",
    "रागी": "RAGI",
    "gram": "GRAM",
    "chana": "GRAM",
    "chickpea": "GRAM",
    "चना": "GRAM",
    "groundnut": "GROUNDNUT",
    "peanut": "GROUNDNUT",
    "moongfali": "GROUNDNUT",
    "mungfali": "GROUNDNUT",
    "मूंगफली": "GROUNDNUT",
    "makhana": "MAKHANA",
    "foxnut": "MAKHANA",
    "मखाना": "MAKHANA",
    "potato": "POTATO",
    "aloo": "POTATO",
    "alu": "POTATO",
    "आलू": "POTATO",
    "tomato": "TOMATO",
    "tamatar": "TOMATO",
    "टमाटर": "TOMATO",
    "turmeric": "TURMERIC",
    "haldi": "TURMERIC",
    "हल्दी": "TURMERIC",
    "chilli": "CHILLI",
    "chili": "CHILLI",
    "mirch": "CHILLI",
    "mirchi": "CHILLI",
    "मिर्च": "CHILLI",
    "ginger": "GINGER",
    "adrak": "GINGER",
    "अदरक": "GINGER",
    "arhar": "TUR",
    "tur": "TUR",
    "toor": "TUR",
    "pigeonpea": "TUR",
    "अरहर": "TUR",
    "तूर": "TUR",
    "moong": "MOONG",
    "mung": "MOONG",
    "मूंग": "MOONG",
    "urad": "URAD",
    "उड़द": "URAD",
    "masoor": "MASOOR",
    "lentil": "MASOOR",
    "मसूर": "MASOOR",
    "sesame": "SESAME",
    "til": "SESAME",
    "तिल": "SESAME",
    "sunflower": "SUNFLOWER",
    "surajmukhi": "SUNFLOWER",
    "सूरजमुखी": "SUNFLOWER",
    "barley": "BARLEY",
    "jau": "BARLEY",
    "जौ": "BARLEY",
    "jute": "JUTE",
    "patua": "JUTE",
    "जूट": "JUTE",
    "banana": "BANANA",
    "kela": "BANANA",
    "केला": "BANANA",
    "mango": "MANGO",
    "aam": "MANGO",
    "आम": "MANGO",
    "grapes": "GRAPES",
    "grape": "GRAPES",
    "angoor": "GRAPES",
    "अंगूर": "GRAPES",
    "pomegranate": "POMEGRANATE",
    "anar": "POMEGRANATE",
    "अनार": "POMEGRANATE",
    "apple": "APPLE",
    "seb": "APPLE",
    "सेब": "APPLE",
    "guar": "GUAR",
    "ग्वार": "GUAR",
    "garlic": "GARLIC",
    "lahsun": "GARLIC",
    "लहसुन": "GARLIC",
    "peas": "PEAS",
    "matar": "PEAS",
    "मटर": "PEAS",
    "castor": "CASTOR",
    "arandi": "CASTOR",
    "tea": "TEA",
    "coffee": "COFFEE",
    "cardamom": "CARDAMOM",
    "pepper": "PEPPER",
    "tobacco": "TOBACCO",
    "0101": "RICE",
    "0701": "ONION",
}

CANONICAL_DISTRICT_ALIASES: Final[dict[str, str]] = {
    "sangrur": "sangrur",
    "संगरूर": "sangrur",
    "karnal": "karnal",
    "करनाल": "karnal",
    "pune": "pune",
    "पुणे": "pune",
    "nashik": "nashik",
    "नाशिक": "nashik",
    "नासिक": "nashik",
    "barabanki": "barabanki",
    "बाराबंकी": "barabanki",
    "barnala": "barnala",
    "बरनाला": "barnala",
}

EXACT_RESTART_COMMANDS: Final[frozenset[str]] = frozenset(
    {
        "1",
        "restart",
        "reset",
        "start over",
        "start fresh",
        "new",
        "new claim",
        "new application",
        "naya",
        "naya aavedan",
        "shuru se",
        "phir se",
        "fir se",
        "नया",
        "नया आवेदन",
        "शुरू से",
        "फिर से",
        "दोबारा शुरू",
    }
)

INTERNAL_LAND_KEY_TO_CITIZEN_SURVEY: Final[dict[str, str]] = {
    "LAND-REC-1002": "124/2A",
    "LAND-REC-2004": "45/1B",
    "LAND-REC-2088": "88/3A",
    "LAND-REC-2202": "202/1B",
    "LAND-REC-3006": "99/4C",
    "LAND-REC-4008": "104/2",
}


def canonicalize_crop_key(candidate: str) -> str:
    """Maps English, Hinglish, or Devanagari crop aliases to a canonical uppercase key."""
    cleaned = candidate.strip(".,!?-:;। ")
    lower_cleaned = cleaned.lower()
    if lower_cleaned in RECOGNIZED_INDIAN_CROP_ALIASES:
        return RECOGNIZED_INDIAN_CROP_ALIASES[lower_cleaned]
    for part in lower_cleaned.split():
        if part in RECOGNIZED_INDIAN_CROP_ALIASES:
            return RECOGNIZED_INDIAN_CROP_ALIASES[part]
    return cleaned.upper()


def is_recognized_crop_name(candidate: str) -> bool:
    """Returns True when candidate matches a recognized Indian crop or test sentinel prefix."""
    cleaned = candidate.strip(".,!?-:;। ")
    if not cleaned:
        return False
    upper_cleaned = cleaned.upper()
    if any(upper_cleaned.startswith(prefix) for prefix in _TEST_CROP_SENTINEL_PREFIXES):
        return True
    lower_cleaned = cleaned.lower()
    if lower_cleaned in RECOGNIZED_INDIAN_CROP_ALIASES:
        return True
    tokens = [part for part in lower_cleaned.split() if part]
    return any(part in RECOGNIZED_INDIAN_CROP_ALIASES for part in tokens)


def canonicalize_district_key(district: str) -> str:
    """Normalizes English or Devanagari district names to lowercase canonical keys."""
    lowered = district.strip().lower()
    return CANONICAL_DISTRICT_ALIASES.get(lowered, lowered)


def is_restart_application_reply(unprocessed_content: str) -> bool:
    """Returns True when the citizen explicitly asks to start a fresh claim from scratch."""
    normalized_lower = (
        unprocessed_content.translate(_DEVANAGARI_DIGIT_TRANSLATION).lower().strip(".,!?। ")
    )
    return normalized_lower in EXACT_RESTART_COMMANDS


def format_masked_farmer_id(tokenized_hash: str) -> str:
    """Builds a deterministic Zero-PII masked Farmer ID suffix from a 64-hex HMAC token."""
    tail_hex = tokenized_hash.strip()[-8:]
    try:
        numeric_suffix = f"{int(tail_hex, 16) % 10000:04d}"
    except ValueError:
        numeric_suffix = "0000"
    return f"AGRI-••••{numeric_suffix}"


def resolve_citizen_survey_display(raw_survey_number: str | None) -> str | None:
    """Maps internal cadastral keys (e.g. LAND-REC-2004) to citizen-familiar Khasra/Survey No."""
    if not raw_survey_number or not raw_survey_number.strip():
        return None
    cleaned = raw_survey_number.strip()
    return INTERNAL_LAND_KEY_TO_CITIZEN_SURVEY.get(cleaned.upper(), cleaned)


def canonicalize_survey_key(raw_survey_number: str) -> str:
    """Normalizes internal cadastral keys or Devanagari/ASCII Khasra numbers to canonical keys."""
    ascii_survey = raw_survey_number.translate(_DEVANAGARI_DIGIT_TRANSLATION)
    resolved_survey = resolve_citizen_survey_display(ascii_survey) or ascii_survey.strip()
    return resolved_survey.strip().upper()


def clean_optional_text(raw_value: object) -> str | None:
    """Returns trimmed non-empty string representation, or None when absent/blank."""
    if raw_value is None:
        return None
    cleaned = str(raw_value).strip()
    return cleaned or None


def normalize_optional_claim_id(raw_claim_id: str | None) -> str | None:
    """Trims an optional claim_id to None when blank and rejects ASCII control characters.

    Standard leading and trailing whitespace (spaces, ``\\t``, ``\\n``, ``\\x0b``, ``\\f``,
    ``\\r``, and Unicode whitespace) is trimmed before validation. Raises ``ValueError`` if any
    non-whitespace ASCII control byte (``\\x00``–``\\x08``, ``\\x0e``–``\\x1f`` including separator
    bytes ``\\x1c``–``\\x1f``, or ``\\x7f``) appears anywhere in the raw input, or if any embedded
    whitespace control character (``\\t``, ``\\n``, ``\\x0b``, ``\\f``, ``\\r``) remains after
    trimming.
    """
    if raw_claim_id is None:
        return None
    if _NON_WHITESPACE_ASCII_CONTROL_PATTERN.search(raw_claim_id) is not None:
        raise ValueError("claim_id must not contain ASCII control characters.")
    cleaned_claim_id = clean_optional_text(raw_claim_id)
    if cleaned_claim_id is None:
        return None
    if _ASCII_CONTROL_CHARACTER_PATTERN.search(cleaned_claim_id) is not None:
        raise ValueError("claim_id must not contain ASCII control characters.")
    return cleaned_claim_id


def normalize_required_claim_id(raw_claim_id: str) -> str:
    """Trims a required claim_id and rejects blank values or ASCII control characters.

    Standard leading and trailing whitespace (spaces, ``\\t``, ``\\n``, ``\\x0b``, ``\\f``,
    ``\\r``, and Unicode whitespace) is trimmed before validation. Raises ``ValueError`` if the
    trimmed value is empty, if any non-whitespace ASCII control byte (``\\x00``–``\\x08``,
    ``\\x0e``–``\\x1f`` including separator bytes ``\\x1c``–``\\x1f``, or ``\\x7f``) appears
    anywhere in the raw input, or if any embedded whitespace control character remains after
    trimming.
    """
    cleaned_claim_id = normalize_optional_claim_id(raw_claim_id)
    if cleaned_claim_id is None:
        raise ValueError("claim_id must be a non-empty string.")
    return cleaned_claim_id


def coerce_optional_float(raw_value: object) -> float | None:
    """Coerces a finite non-boolean numeric value to float, degrading overflow safely to None."""
    if isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
        try:
            numeric_value = float(raw_value)
        except OverflowError:
            return None
        return numeric_value if math.isfinite(numeric_value) else None
    return None


def coerce_bounded_land_area_ha(raw_value: object) -> float | None:
    """Coerces a strictly positive finite parcel area within MAX_LAND_AREA_HECTARES, else None."""
    return _coerce_bounded_positive_float(raw_value, max_value=MAX_LAND_AREA_HECTARES)


def build_legacy_claim_id(session_id: str) -> str:
    """Returns the legacy session-keyed claim identifier (`claim-{session_id}`)."""
    return f"claim-{session_id}"


def resolve_statutory_sdrf_amount_inr(
    *,
    explicit_relief_amount_inr: object = None,
    land_area_hectares: object = None,
    rate_per_hectare_inr: object = None,
) -> float | None:
    """Computes strictly positive, finite statutory SDRF relief in INR without flat defaults.

    Validation precedence (fail-closed):
    1. When `rate_per_hectare_inr` is not None, it must coerce to a finite float in
       `(0, MAX_SDRF_RATE_PER_HA_INR]`; corrupted or out-of-bounds rate metadata returns None
       even when `explicit_relief_amount_inr` is also provided. When None, defaults to
       `SDRF_IRRIGATED_RATE_PER_HA_INR`.
    2. When `land_area_hectares` is not None, it must coerce to a finite float in
       `(0, MAX_LAND_AREA_HECTARES]`; corrupted or out-of-bounds area metadata fails closed
       with None even when `explicit_relief_amount_inr` is also provided.
    3. When `explicit_relief_amount_inr` is provided, it takes precedence over `area * rate`
       and must round within `(0, MAX_SDRF_APPROVAL_AMOUNT_INR]`.
    4. Otherwise computes `round(area * applicable_rate, 2)` within
       `(0, MAX_SDRF_APPROVAL_AMOUNT_INR]`.
    """
    applicable_rate: float = SDRF_IRRIGATED_RATE_PER_HA_INR
    if rate_per_hectare_inr is not None:
        coerced_rate = _coerce_bounded_positive_float(
            rate_per_hectare_inr, max_value=MAX_SDRF_RATE_PER_HA_INR
        )
        if coerced_rate is None:
            return None
        applicable_rate = coerced_rate

    area_value: float | None = None
    if land_area_hectares is not None:
        area_value = coerce_bounded_land_area_ha(land_area_hectares)
        if area_value is None:
            return None

    if explicit_relief_amount_inr is not None:
        explicit_value = coerce_optional_float(explicit_relief_amount_inr)
        return _round_positive_finite_inr(explicit_value) if explicit_value is not None else None
    if area_value is None:
        return None
    return _round_positive_finite_inr(area_value * applicable_rate)


def build_canonical_parcel_key(
    district: object,
    survey_number: object,
    season: object,
) -> tuple[str, str, str] | None:
    """Builds the canonical (district_lower, survey_upper, season_upper) dedup tuple."""
    cleaned_district = clean_optional_text(district)
    cleaned_survey = clean_optional_text(survey_number)
    cleaned_season = clean_optional_text(season)
    if cleaned_district is None or cleaned_survey is None or cleaned_season is None:
        return None
    canonical_district = canonicalize_district_key(cleaned_district)
    canonical_survey = canonicalize_survey_key(cleaned_survey)
    canonical_season = cleaned_season.upper()
    if not canonical_district or not canonical_survey or not canonical_season:
        return None
    return (canonical_district, canonical_survey, canonical_season)


def generate_claim_id() -> str:
    """Generates a 128-bit UUID4 claim ID segmented to prevent Aadhaar/phone regex collisions."""
    raw_hex = uuid.uuid4().hex
    return f"claim-{raw_hex[0:8]}_{raw_hex[8:16]}_{raw_hex[16:24]}_{raw_hex[24:32]}"


def generate_disbursement_txn_id(evaluated_at: datetime | None = None) -> str:
    """Generates a dynamic-year high-entropy TXN ID safe for GSM-7 SMS and Zero-PII audits."""
    effective_time = evaluated_at or datetime.now(UTC)
    raw_hex = uuid.uuid4().hex[:16].upper()
    return f"TXN-{effective_time.year}-U{raw_hex[0:8]}_{raw_hex[8:16]}"


def generate_escalation_case_id(evaluated_at: datetime | None = None) -> str:
    """Generates a dynamic-year high-entropy OpenSPP case ID safe for Zero-PII audits."""
    effective_time = evaluated_at or datetime.now(UTC)
    raw_hex = uuid.uuid4().hex[:16].upper()
    return f"SPP-CASE-{effective_time.year}-C{raw_hex[0:8]}_{raw_hex[8:16]}"


# -----------------------------------------------------------------------------
# Private Helpers (Strictly at Bottom)
# -----------------------------------------------------------------------------


def _coerce_bounded_positive_float(raw_value: object, *, max_value: float) -> float | None:
    """Coerces a strictly positive finite float within (0, max_value], else returns None."""
    numeric_value = coerce_optional_float(raw_value)
    if numeric_value is None or numeric_value <= 0.0 or numeric_value > max_value:
        return None
    return numeric_value


def _is_positive_finite(value: float) -> bool:
    """Returns True when value is a finite floating-point number strictly greater than zero."""
    return math.isfinite(value) and value > 0.0


def _round_positive_finite_inr(amount: float) -> float | None:
    """Rounds a strictly positive finite INR amount within the statutory ceiling, else None."""
    if not _is_positive_finite(amount) or amount > MAX_SDRF_APPROVAL_AMOUNT_INR:
        return None
    rounded_amount = round(amount, 2)
    if not _is_positive_finite(rounded_amount) or rounded_amount > MAX_SDRF_APPROVAL_AMOUNT_INR:
        return None
    return rounded_amount
