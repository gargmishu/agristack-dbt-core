"""Shared Zero-Dependency Sovereign AgriStack Domain Taxonomy & Policy Constants.

See: decisions/step2.0_canonical_domain_schemas.md
See: decisions/step3.1_foundational_mock_boundaries.md
"""

from src.domain.taxonomy import (
    AUTO_APPROVE_CONFIDENCE_THRESHOLD,
    CANONICAL_DISTRICT_ALIASES,
    DEFAULT_APPROVAL_AMOUNT_INR,
    EXACT_RESTART_COMMANDS,
    INTERNAL_LAND_KEY_TO_CITIZEN_SURVEY,
    RECOGNIZED_INDIAN_CROP_ALIASES,
    SDRF_IRRIGATED_RATE_PER_HA_INR,
    canonicalize_crop_key,
    canonicalize_district_key,
    format_masked_farmer_id,
    is_recognized_crop_name,
    is_restart_application_reply,
    resolve_citizen_survey_display,
)

__all__ = [
    "AUTO_APPROVE_CONFIDENCE_THRESHOLD",
    "CANONICAL_DISTRICT_ALIASES",
    "DEFAULT_APPROVAL_AMOUNT_INR",
    "EXACT_RESTART_COMMANDS",
    "INTERNAL_LAND_KEY_TO_CITIZEN_SURVEY",
    "RECOGNIZED_INDIAN_CROP_ALIASES",
    "SDRF_IRRIGATED_RATE_PER_HA_INR",
    "canonicalize_crop_key",
    "canonicalize_district_key",
    "format_masked_farmer_id",
    "is_recognized_crop_name",
    "is_restart_application_reply",
    "resolve_citizen_survey_display",
]
