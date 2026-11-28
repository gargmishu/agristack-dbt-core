"""Unit tests for bilingual WhatsApp Markdown card formatting."""

from src.data_models.common import (
    ChannelType,
    DisbursementStatus,
    GovernanceAction,
    LanguageLocale,
    RejectionReasonCode,
)
from src.data_models.notification import NotificationRequestPayload
from src.services.notification.whatsapp_card_formatter import format_whatsapp_card


def test_format_whatsapp_card_renders_bilingual_hindi_and_english_approval() -> None:
    """Verifies Hindi locale renders both Hindi and English halves separated by divider."""
    card = format_whatsapp_card(
        NotificationRequestPayload(
            session_id="sess-wa-fmt-1",
            channel_type=ChannelType.WHATSAPP,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.HINDI,
            disbursement_txn_id="TXN-2026-100001",
            disbursement_status=DisbursementStatus.PENDING,
            approved_amount=23800.0,
            verified_district="Sangrur",
            verified_crop_name="Rice",
            verified_survey_number="104/2",
            verified_season="KHARIF-2026",
        )
    )
    assert "──────────" in card
    assert "फसल राहत आवेदन स्वीकृत" in card
    assert "Crop Relief Claim APPROVED" in card
    assert "₹23,800" in card


def test_format_whatsapp_card_includes_concrete_khasra_example_on_rejection() -> None:
    """Verifies rejection CTA guides citizens with concrete parcel number examples."""
    card = format_whatsapp_card(
        NotificationRequestPayload(
            session_id="sess-wa-fmt-2",
            channel_type=ChannelType.WHATSAPP,
            governance_action=GovernanceAction.AUTO_REJECT,
            language_locale=LanguageLocale.ENGLISH,
            rejection_reason=RejectionReasonCode.LAND_RECORD_NOT_FOUND,
            verified_district="Barnala",
            verified_crop_name="Wheat",
            verified_survey_number="432",
        )
    )
    assert "──────────" not in card
    assert "104/2" in card
