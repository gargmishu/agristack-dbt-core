"""Unit tests for outbound notification multilingual localization helpers."""

from src.data_models.common import DomainEntityKey, RejectionReasonCode
from src.services.notification.notification_localization import (
    format_entity_label,
    format_inr_amount,
    format_localized_rejection_reason,
    format_season_label,
    format_spoken_reference_id,
    parcel_term_for_district,
    to_ascii_gsm_crop,
    to_ascii_gsm_district,
)


def test_state_aware_parcel_terms_and_entity_labels() -> None:
    """Verifies Maharashtra uses Survey No. while northern states use Khasra."""
    assert parcel_term_for_district("Pune", is_hindi=False) == "Survey No."
    assert parcel_term_for_district("Sangrur", is_hindi=True) == "खसरा"
    assert format_entity_label(DomainEntityKey.SURVEY_NUMBER, district="Pune", is_hindi=True) == (
        "सर्वे / गट नंबर"
    )
    assert format_entity_label(None, is_hindi=False) == "required details"


def test_spoken_reference_season_gsm_and_rejection_localization() -> None:
    """Verifies TTS digit spacing, ASCII GSM-7 transliteration, INR formatting, and reasons."""
    assert format_spoken_reference_id("TXN-2026-104509") == "2026, 1 0 4 5 0 9"
    assert format_season_label("KHARIF-2026", is_hindi=True) == "खरीफ 2026"
    assert format_inr_amount(23800.0) == "₹23,800"
    assert to_ascii_gsm_district("संगरूर") == "Sangrur"
    assert to_ascii_gsm_crop("धान", is_hindi=False) == "Paddy"
    assert "Survey No." in format_localized_rejection_reason(
        RejectionReasonCode.LAND_RECORD_NOT_FOUND,
        district="Pune",
        is_hindi=False,
    )
