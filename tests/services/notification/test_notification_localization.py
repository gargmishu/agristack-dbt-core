"""Unit tests for outbound notification multilingual localization helpers."""

from src.data_models.common import (
    ChannelType,
    DomainEntityKey,
    GovernanceAction,
    RejectionReasonCode,
)
from src.data_models.notification import NotificationRequestPayload
from src.domain import EscalationReasonHint
from src.services.notification.notification_localization import (
    format_entity_label,
    format_escalation_reason_line,
    format_inr_amount,
    format_localized_rejection_reason,
    format_season_label,
    format_spoken_reference_id,
    format_statutory_inr_value,
    parcel_term_for_district,
    resolve_escalation_reason_text,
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


def test_spoken_reference_id_formats_segmented_alphanumeric_txn_and_case_ids() -> None:
    """Verifies TTS formatting handles underscore-segmented Zero-PII-safe UUID IDs."""
    txn_spoken = format_spoken_reference_id("TXN-2026-U12345678_90ABCDEF")
    case_spoken = format_spoken_reference_id("SPP-CASE-2026-CA1B2C3D4_E5F60718")

    assert txn_spoken == "2026, U 1 2 3 4 5 6 7 8 9 0 A B C D E F"
    assert case_spoken == "2026, C A 1 B 2 C 3 D 4 E 5 F 6 0 7 1 8"


def test_missing_statutory_payout_basis_escalation_reason_is_localized() -> None:
    """Verifies MISSING_STATUTORY_PAYOUT_BASIS renders localized Hindi & English review reasons."""
    notification_request = NotificationRequestPayload(
        session_id="sess-loc-payout-01",
        channel_type=ChannelType.WHATSAPP,
        governance_action=GovernanceAction.ROUTE_FOR_MANUAL_REVIEW,
        escalation_case_id="SPP-CASE-2026-CA1B2C3D4_E5F60718",
        escalation_reason_hint=EscalationReasonHint.MISSING_STATUTORY_PAYOUT_BASIS,
    )

    hindi_reason = format_escalation_reason_line(notification_request, is_hindi=True)
    english_reason = format_escalation_reason_line(notification_request, is_hindi=False)

    assert "एसडीआरएफ" in hindi_reason
    assert "Statutory SDRF relief amount" in english_reason


def test_format_inr_amount_and_escalation_reason_text_never_fabricate_defaults() -> None:
    """Verifies absent/non-positive amounts return '' and mixed-case hints normalize cleanly."""
    assert format_inr_amount(None) == ""
    assert format_inr_amount(0.0) == ""
    assert format_inr_amount(-500.0) == ""
    assert format_inr_amount(float("nan")) == ""
    assert format_inr_amount(1_000_000.01) == ""
    assert format_inr_amount(0.25) == "₹0.25"
    assert format_inr_amount(0.75) == "₹0.75"
    assert format_inr_amount(1234.50) == "₹1,234.50"
    assert format_statutory_inr_value(0.25, include_commas=False) == "0.25"
    assert format_statutory_inr_value(0.75, include_commas=False) == "0.75"
    assert format_statutory_inr_value(1234.50, include_commas=False) == "1234.50"
    assert format_statutory_inr_value(23800.0, include_commas=False) == "23800"
    assert "Statutory SDRF relief amount" in resolve_escalation_reason_text(
        "  missing_statutory_payout_basis  ", is_hindi=False
    )
    assert resolve_escalation_reason_text("UNRECOGNIZED_HINT", is_hindi=True) == ""
