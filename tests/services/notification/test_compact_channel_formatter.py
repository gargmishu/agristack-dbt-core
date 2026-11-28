"""Unit tests for IVR voice TTS and compact GSM-7 (USSD/SMS) channel formatters."""

from src.data_models.common import ChannelType, GovernanceAction, LanguageLocale
from src.data_models.notification import MAX_USSD_CHARACTERS, NotificationRequestPayload
from src.services.notification.compact_channel_formatter import (
    format_ivr_voice_text,
    format_plain_text_message,
)


def test_format_ivr_voice_text_uses_spaced_digits_and_devanagari() -> None:
    """Verifies Hindi IVR approval renders pure Devanagari with spaced TTS reference digits."""
    spoken = format_ivr_voice_text(
        NotificationRequestPayload(
            session_id="sess-ivr-fmt-1",
            channel_type=ChannelType.IVR_VOICE,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.HINDI,
            disbursement_txn_id="TXN-2026-505088",
            approved_amount=23800.0,
            verified_district="Sangrur",
            verified_crop_name="Rice",
            verified_survey_number="104/2",
        )
    )
    assert "संगरूर" in spoken
    assert "2026, 5 0 5 0 8 8" in spoken


def test_format_plain_text_message_stays_within_gsm_character_limit() -> None:
    """Verifies USSD/SMS plain-text formatting enforces MAX_USSD_CHARACTERS bound."""
    sms_text = format_plain_text_message(
        NotificationRequestPayload(
            session_id="sess-sms-fmt-1",
            channel_type=ChannelType.SMS,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.ENGLISH,
            disbursement_txn_id="TXN-2026-101010",
            approved_amount=23800.0,
            verified_district="Sangrur",
            verified_crop_name="Rice",
            verified_survey_number="104/2",
        )
    )
    assert len(sms_text) <= MAX_USSD_CHARACTERS
    assert "Rs.23800" in sms_text
