"""Unit tests for MultichannelNotificationService."""

import pytest

from src.config import (
    DEFAULT_IVR_INTERFACE,
    DEFAULT_SMS_INTERFACE,
    DEFAULT_USSD_INTERFACE,
)
from src.connectors import (
    IvrConnector,
    SmsConnector,
    UssdConnector,
    WhatsAppConnector,
)
from src.data_models.common import (
    ChannelType,
    DisbursementStatus,
    DomainEntityKey,
    GovernanceAction,
    LanguageLocale,
    NotificationDeliveryStatus,
    RejectionReasonCode,
)
from src.data_models.notification import (
    MAX_USSD_CHARACTERS,
    NotificationRequestPayload,
    TransmissionAck,
)
from src.services.ai.bhashini_service import MockBhashiniService
from src.services.notification import MultichannelNotificationService


@pytest.fixture
def delivery_service() -> MultichannelNotificationService:
    return MultichannelNotificationService()


@pytest.mark.asyncio
async def test_prepare_whatsapp_auto_approve(
    delivery_service: MultichannelNotificationService,
) -> None:
    request = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.WHATSAPP,
        governance_action=GovernanceAction.AUTO_APPROVE,
        language_locale=LanguageLocale.ENGLISH,
        disbursement_txn_id="TXN-2026-981245",
    )
    payload = await delivery_service._prepare_notification(request)
    assert payload.session_id == "sess_12345678"
    assert payload.channel_type == ChannelType.WHATSAPP
    assert payload.delivery_status == NotificationDeliveryStatus.DELIVERED
    assert "TXN-2026-981245" in payload.formatted_message
    assert "APPROVED" in payload.formatted_message
    assert payload.audio_playback_url is None

    verified_parcel_request = NotificationRequestPayload(
        session_id="sess_12345679",
        channel_type=ChannelType.WHATSAPP,
        governance_action=GovernanceAction.AUTO_APPROVE,
        language_locale=LanguageLocale.ENGLISH,
        disbursement_txn_id="TXN-2026-981246",
        verified_district="Karnal",
        verified_crop_name="Paddy",
        verified_survey_number="DCS-PLOT-PADDY-101",
        verified_season="KHARIF-2026",
    )
    verified_payload = await delivery_service._prepare_notification(verified_parcel_request)
    assert "Karnal" in verified_payload.formatted_message
    assert "Paddy" in verified_payload.formatted_message
    assert "AgriStack DCS ✓" not in verified_payload.formatted_message
    assert "≥33%" not in verified_payload.formatted_message
    assert "Satellite DCS" not in verified_payload.formatted_message


@pytest.mark.asyncio
async def test_prepare_whatsapp_manual_review(
    delivery_service: MultichannelNotificationService,
) -> None:
    request = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.WHATSAPP,
        governance_action=GovernanceAction.ROUTE_FOR_MANUAL_REVIEW,
        language_locale=LanguageLocale.ENGLISH,
        escalation_case_id="SPP-CASE-2026-100200",
    )
    payload = await delivery_service._prepare_notification(request)
    assert "SPP-CASE-2026-100200" in payload.formatted_message
    assert "District Agricultural Officer" in payload.formatted_message


@pytest.mark.asyncio
async def test_prepare_whatsapp_auto_reject(
    delivery_service: MultichannelNotificationService,
) -> None:
    request = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.WHATSAPP,
        governance_action=GovernanceAction.AUTO_REJECT,
        rejection_reason=RejectionReasonCode.INELIGIBLE_LAND_SIZE,
    )
    payload = await delivery_service._prepare_notification(request)
    assert "INELIGIBLE_LAND_SIZE" not in payload.formatted_message
    assert "landholding size" in payload.formatted_message
    assert "1800-180-1551" in payload.formatted_message


@pytest.mark.asyncio
async def test_prepare_whatsapp_reprompt_clarification(
    delivery_service: MultichannelNotificationService,
) -> None:
    request = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.WHATSAPP,
        governance_action=GovernanceAction.REQUEST_MORE_INFO,
        missing_entity=DomainEntityKey.SURVEY_NUMBER,
    )
    payload = await delivery_service._prepare_notification(request)
    assert "survey number" in payload.formatted_message
    assert "Reply directly" in payload.formatted_message


@pytest.mark.asyncio
async def test_prepare_ivr_voice_hindi_synthesis(
    delivery_service: MultichannelNotificationService,
) -> None:
    request = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.IVR_VOICE,
        governance_action=GovernanceAction.AUTO_APPROVE,
        language_locale=LanguageLocale.HINDI,
        disbursement_txn_id="TXN-2026-981245",
    )
    payload = await delivery_service._prepare_notification(request)
    assert payload.channel_type == ChannelType.IVR_VOICE
    assert payload.audio_playback_url is not None
    assert "https://" in str(payload.audio_playback_url)
    assert "फसल राहत आवेदन मंजूर हो गया है" in payload.formatted_message
    assert "आधार से जुड़े बैंक खाते" in payload.formatted_message


@pytest.mark.asyncio
async def test_prepare_ivr_voice_english_synthesis(
    delivery_service: MultichannelNotificationService,
) -> None:
    request = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.IVR_VOICE,
        governance_action=GovernanceAction.ROUTE_FOR_MANUAL_REVIEW,
        language_locale=LanguageLocale.ENGLISH,
        escalation_case_id="SPP-CASE-2026-100200",
    )
    payload = await delivery_service._prepare_notification(request)
    assert payload.audio_playback_url is not None
    assert "forwarded to the District Agricultural Officer" in payload.formatted_message


@pytest.mark.asyncio
async def test_prepare_ussd_length_boundary(
    delivery_service: MultichannelNotificationService,
) -> None:
    for action in (
        GovernanceAction.AUTO_APPROVE,
        GovernanceAction.ROUTE_FOR_MANUAL_REVIEW,
        GovernanceAction.AUTO_REJECT,
        GovernanceAction.REQUEST_MORE_INFO,
    ):
        request = NotificationRequestPayload(
            session_id="sess_12345678",
            channel_type=ChannelType.USSD,
            governance_action=action,
            disbursement_txn_id="TXN-2026-100200",
            escalation_case_id="SPP-CASE-2026-100200",
            rejection_reason=RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON,
            missing_entity=DomainEntityKey.VILLAGE,
        )
        payload = await delivery_service._prepare_notification(request)
        assert len(payload.formatted_message) <= MAX_USSD_CHARACTERS
        assert payload.audio_playback_url is None


@pytest.mark.asyncio
async def test_prepare_sms_delivery(
    delivery_service: MultichannelNotificationService,
) -> None:
    request = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.SMS,
        governance_action=GovernanceAction.AUTO_APPROVE,
        disbursement_txn_id="TXN-2026-981245",
    )
    payload = await delivery_service._prepare_notification(request)
    assert payload.channel_type == ChannelType.SMS
    assert "TXN-2026-981245" in payload.formatted_message
    assert "DBT" in payload.formatted_message


@pytest.mark.asyncio
async def test_dispatch_notification_whatsapp(
    delivery_service: MultichannelNotificationService,
) -> None:
    request = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.WHATSAPP,
        governance_action=GovernanceAction.AUTO_APPROVE,
        disbursement_txn_id="TXN-2026-981245",
    )
    result = await delivery_service.dispatch_notification(request)
    assert isinstance(result, TransmissionAck)
    assert result.session_id == "sess_12345678"
    assert result.channel_type == ChannelType.WHATSAPP
    assert result.status == NotificationDeliveryStatus.DELIVERED
    assert result.carrier_reference_id.startswith("wamid.")


@pytest.mark.asyncio
async def test_dispatch_notification_ivr_voice(
    delivery_service: MultichannelNotificationService,
) -> None:
    request = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.IVR_VOICE,
        governance_action=GovernanceAction.AUTO_APPROVE,
        disbursement_txn_id="TXN-2026-981245",
    )
    result = await delivery_service.dispatch_notification(request)
    assert isinstance(result, TransmissionAck)
    assert result.interface_id == DEFAULT_IVR_INTERFACE
    assert result.channel_type == ChannelType.IVR_VOICE
    assert result.carrier_reference_id.startswith("sip-call-")


@pytest.mark.asyncio
async def test_dispatch_notification_ussd(
    delivery_service: MultichannelNotificationService,
) -> None:
    request = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.USSD,
        governance_action=GovernanceAction.AUTO_APPROVE,
        disbursement_txn_id="TXN-2026-981245",
    )
    result = await delivery_service.dispatch_notification(request)
    assert isinstance(result, TransmissionAck)
    assert result.interface_id == DEFAULT_USSD_INTERFACE
    assert result.channel_type == ChannelType.USSD


@pytest.mark.asyncio
async def test_dispatch_notification_sms(
    delivery_service: MultichannelNotificationService,
) -> None:
    request = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.SMS,
        governance_action=GovernanceAction.AUTO_APPROVE,
        disbursement_txn_id="TXN-2026-981245",
    )
    result = await delivery_service.dispatch_notification(request)
    assert isinstance(result, TransmissionAck)
    assert result.interface_id == DEFAULT_SMS_INTERFACE
    assert result.channel_type == ChannelType.SMS


@pytest.mark.asyncio
async def test_env_and_custom_injection_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WHATSAPP_INTERFACE_ID", "CUSTOM_WHATSAPP_ENV")
    monkeypatch.setenv("IVR_INTERFACE_ID", "CUSTOM_IVR_ENV")
    monkeypatch.setenv("USSD_INTERFACE_ID", "CUSTOM_USSD_ENV")
    monkeypatch.setenv("SMS_INTERFACE_ID", "CUSTOM_SMS_ENV")

    env_service = MultichannelNotificationService()

    whatsapp_request = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.WHATSAPP,
        governance_action=GovernanceAction.AUTO_APPROVE,
        disbursement_txn_id="TXN-2026-981245",
    )
    whatsapp_ack = await env_service.dispatch_notification(whatsapp_request)
    assert whatsapp_ack.interface_id == "CUSTOM_WHATSAPP_ENV"

    ivr_request = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.IVR_VOICE,
        governance_action=GovernanceAction.AUTO_APPROVE,
        disbursement_txn_id="TXN-2026-981245",
    )
    ivr_ack = await env_service.dispatch_notification(ivr_request)
    assert ivr_ack.interface_id == "CUSTOM_IVR_ENV"

    ussd_request = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.USSD,
        governance_action=GovernanceAction.AUTO_APPROVE,
        disbursement_txn_id="TXN-2026-981245",
    )
    ussd_ack = await env_service.dispatch_notification(ussd_request)
    assert ussd_ack.interface_id == "CUSTOM_USSD_ENV"

    sms_request = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.SMS,
        governance_action=GovernanceAction.AUTO_APPROVE,
        disbursement_txn_id="TXN-2026-981245",
    )
    sms_ack = await env_service.dispatch_notification(sms_request)
    assert sms_ack.interface_id == "CUSTOM_SMS_ENV"

    custom_whatsapp = WhatsAppConnector(interface_id="MANUAL_WHATSAPP")
    custom_ivr = IvrConnector(interface_id="MANUAL_IVR")
    custom_ussd = UssdConnector(interface_id="MANUAL_USSD")
    custom_sms = SmsConnector(interface_id="MANUAL_SMS")
    custom_service = MultichannelNotificationService(
        bhashini_service=MockBhashiniService(),
        whatsapp_connector=custom_whatsapp,
        ivr_connector=custom_ivr,
        ussd_connector=custom_ussd,
        sms_connector=custom_sms,
    )
    custom_whatsapp_ack = await custom_service.dispatch_notification(whatsapp_request)
    assert custom_whatsapp_ack.interface_id == "MANUAL_WHATSAPP"

    custom_ivr_ack = await custom_service.dispatch_notification(ivr_request)
    assert custom_ivr_ack.interface_id == "MANUAL_IVR"

    custom_ussd_ack = await custom_service.dispatch_notification(ussd_request)
    assert custom_ussd_ack.interface_id == "MANUAL_USSD"

    custom_sms_ack = await custom_service.dispatch_notification(sms_request)
    assert custom_sms_ack.interface_id == "MANUAL_SMS"


@pytest.mark.asyncio
async def test_prepare_ivr_voice_rejection_hindi_and_english(
    delivery_service: MultichannelNotificationService,
) -> None:
    request_hindi = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.IVR_VOICE,
        governance_action=GovernanceAction.AUTO_REJECT,
        language_locale=LanguageLocale.HINDI,
        rejection_reason=RejectionReasonCode.INELIGIBLE_LAND_SIZE,
    )
    payload_hindi = await delivery_service._prepare_notification(request_hindi)
    assert "आवेदन अभी मंजूर नहीं हो सका" in payload_hindi.formatted_message
    assert "INELIGIBLE_LAND_SIZE" not in payload_hindi.formatted_message

    request_english = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.IVR_VOICE,
        governance_action=GovernanceAction.AUTO_REJECT,
        language_locale=LanguageLocale.ENGLISH,
        rejection_reason=RejectionReasonCode.INELIGIBLE_LAND_SIZE,
    )
    payload_english = await delivery_service._prepare_notification(request_english)
    assert "Your application could not be approved" in payload_english.formatted_message
    assert "INELIGIBLE_LAND_SIZE" not in payload_english.formatted_message


@pytest.mark.asyncio
async def test_prepare_ivr_voice_reprompt_hindi_and_english(
    delivery_service: MultichannelNotificationService,
) -> None:
    request_hindi = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.IVR_VOICE,
        governance_action=GovernanceAction.REQUEST_MORE_INFO,
        language_locale=LanguageLocale.HINDI,
        missing_entity=DomainEntityKey.BANK_ACCOUNT_LAST4,
    )
    payload_hindi = await delivery_service._prepare_notification(request_hindi)
    assert "कृपया अपना" in payload_hindi.formatted_message
    assert "बैंक खाते के अंतिम 4 अंक" in payload_hindi.formatted_message

    request_english = NotificationRequestPayload(
        session_id="sess_12345678",
        channel_type=ChannelType.IVR_VOICE,
        governance_action=GovernanceAction.REQUEST_MORE_INFO,
        language_locale=LanguageLocale.ENGLISH,
        missing_entity=DomainEntityKey.DISTRICT,
    )
    payload_english = await delivery_service._prepare_notification(request_english)
    assert "Please provide your" in payload_english.formatted_message


def test_format_entity_label_edge_cases() -> None:
    assert (
        MultichannelNotificationService._format_entity_label(None, is_hindi=False)
        == "required details"
    )
    assert (
        MultichannelNotificationService._format_entity_label(None, is_hindi=True) == "आवश्यक विवरण"
    )
    assert (
        MultichannelNotificationService._format_entity_label(DomainEntityKey.VILLAGE, is_hindi=True)
        == "गाँव"
    )
    assert (
        MultichannelNotificationService._format_entity_label(
            DomainEntityKey.VILLAGE, is_hindi=False
        )
        == "village"
    )


@pytest.mark.asyncio
async def test_blind_audit_ux_invariants_across_channels(
    delivery_service: MultichannelNotificationService,
) -> None:
    """Verifies blind-audit UX fixes: failed bank warning, USSD Khasra/CTA, officer provenance."""
    # 1. Bank FAILED uses warning header (never celebratory APPROVED header) + Hindi remedy
    failed_request = NotificationRequestPayload(
        session_id="sess_fail_card1",
        channel_type=ChannelType.WHATSAPP,
        governance_action=GovernanceAction.AUTO_APPROVE,
        language_locale=LanguageLocale.HINDI,
        disbursement_txn_id="TXN-2026-809921",
        disbursement_status=DisbursementStatus.FAILED,
        approved_amount=15000.0,
        verified_by_officer=True,
        verified_district="Karnal",
        verified_crop_name="Paddy",
        verified_survey_number="LAND-REC-2004",
    )
    failed_payload = await delivery_service._prepare_notification(failed_request)
    assert "⚠️" in failed_payload.formatted_message
    assert "🌾" not in failed_payload.formatted_message
    assert "बैंक शाखा" in failed_payload.formatted_message
    assert "AgriStack DCS ✓" not in failed_payload.formatted_message
    assert "≥33%" not in failed_payload.formatted_message
    assert "45/1B" in failed_payload.formatted_message
    assert "LAND-REC-2004" not in failed_payload.formatted_message

    # 2. USSD uses Dial *147# (never free-text Reply) & displays citizen Khasra 45/1B
    ussd_no_claim = NotificationRequestPayload(
        session_id="sess_ussd_nocl1",
        channel_type=ChannelType.USSD,
        governance_action=GovernanceAction.REQUEST_MORE_INFO,
        is_no_active_claim_status=True,
    )
    ussd_no_claim_payload = await delivery_service._prepare_notification(ussd_no_claim)
    assert "Dial *147#" in ussd_no_claim_payload.formatted_message
    assert "Reply 1" not in ussd_no_claim_payload.formatted_message
    assert len(ussd_no_claim_payload.formatted_message) <= MAX_USSD_CHARACTERS

    ussd_approved = NotificationRequestPayload(
        session_id="sess_ussd_ok001",
        channel_type=ChannelType.USSD,
        governance_action=GovernanceAction.AUTO_APPROVE,
        disbursement_txn_id="TXN-2026-956736",
        approved_amount=25500.0,
        verified_district="Karnal",
        verified_crop_name="Wheat",
        verified_survey_number="LAND-REC-2004",
    )
    ussd_approved_payload = await delivery_service._prepare_notification(ussd_approved)
    assert "Khasra 45/1B" in ussd_approved_payload.formatted_message
    assert "LAND-REC-2004" not in ussd_approved_payload.formatted_message
    assert "Rs.25500" in ussd_approved_payload.formatted_message
    assert len(ussd_approved_payload.formatted_message) <= MAX_USSD_CHARACTERS

    # 2b. Absent approved_amount never fabricates flat ₹15,000 across WhatsApp, IVR, USSD, or SMS
    for channel in (ChannelType.WHATSAPP, ChannelType.IVR_VOICE, ChannelType.USSD, ChannelType.SMS):
        no_amount_request = NotificationRequestPayload(
            session_id=f"sess_no_amt_{str(channel).lower()}",
            channel_type=channel,
            governance_action=GovernanceAction.AUTO_APPROVE,
            disbursement_txn_id="TXN-2026-956736",
            approved_amount=None,
            verified_district="Karnal",
            verified_crop_name="Wheat",
            verified_survey_number="45/1B",
        )
        no_amount_payload = await delivery_service._prepare_notification(no_amount_request)
        assert "15000" not in no_amount_payload.formatted_message
        assert "15,000" not in no_amount_payload.formatted_message

    # 3. Polite closing & no-claim-to-appeal cards render cleanly
    closing_request = NotificationRequestPayload(
        session_id="sess_closing_01",
        channel_type=ChannelType.WHATSAPP,
        governance_action=GovernanceAction.REQUEST_MORE_INFO,
        language_locale=LanguageLocale.HINDI,
        is_polite_closing=True,
    )
    closing_payload = await delivery_service._prepare_notification(closing_request)
    assert "आपकी सहायता करके खुशी हुई" in closing_payload.formatted_message

    no_appeal_request = NotificationRequestPayload(
        session_id="sess_noappeal_1",
        channel_type=ChannelType.USSD,
        governance_action=GovernanceAction.REQUEST_MORE_INFO,
        is_no_claim_to_appeal=True,
    )
    no_appeal_payload = await delivery_service._prepare_notification(no_appeal_request)
    assert "No rejected claim" in no_appeal_payload.formatted_message
    assert "Dial *147#" in no_appeal_payload.formatted_message
    assert len(no_appeal_payload.formatted_message) <= MAX_USSD_CHARACTERS


@pytest.mark.asyncio
async def test_round_two_blind_audit_voice_hindi_season_and_duplicate_fixes(
    delivery_service: MultichannelNotificationService,
) -> None:
    """Verify voice-native IVR rejections, full Hindi labels, season hints, and SMS echo."""
    # 1. Voice-native Hindi IVR rejection has no WhatsApp "1 भेजें" or self-referential helpline
    ivr_rejected = NotificationRequestPayload(
        session_id="sess_ivr_rej_01",
        channel_type=ChannelType.IVR_VOICE,
        governance_action=GovernanceAction.AUTO_REJECT,
        language_locale=LanguageLocale.HINDI,
        rejection_reason=RejectionReasonCode.LAND_RECORD_NOT_FOUND,
        verified_district="Sangrur",
        verified_crop_name="Chawal",
        verified_survey_number="445",
    )
    ivr_rej_payload = await delivery_service._prepare_notification(ivr_rejected)
    assert "1 भेजें" not in ivr_rej_payload.formatted_message
    assert "1800-180-1551" not in ivr_rej_payload.formatted_message
    assert "अपील" in ivr_rej_payload.formatted_message

    # 1b. Hindi IVR approval transliterates Latin district/crop names to pure Devanagari
    ivr_approved = NotificationRequestPayload(
        session_id="sess_ivr_ok_01",
        channel_type=ChannelType.IVR_VOICE,
        governance_action=GovernanceAction.AUTO_APPROVE,
        language_locale=LanguageLocale.HINDI,
        disbursement_txn_id="TXN-2026-445566",
        approved_amount=15000.0,
        verified_district="Sangrur",
        verified_crop_name="Chawal",
        verified_survey_number="104/2",
    )
    ivr_ok_payload = await delivery_service._prepare_notification(ivr_approved)
    assert "संगरूर" in ivr_ok_payload.formatted_message
    assert "धान" in ivr_ok_payload.formatted_message
    assert "104 बटा 2" in ivr_ok_payload.formatted_message
    assert "एस एम एस" in ivr_ok_payload.formatted_message

    # 2. WhatsApp hi-IN approval & no-active-claim localize structured labels & season
    wa_hi_approved = NotificationRequestPayload(
        session_id="sess_wa_hi_ok1",
        channel_type=ChannelType.WHATSAPP,
        governance_action=GovernanceAction.AUTO_APPROVE,
        language_locale=LanguageLocale.HINDI,
        disbursement_txn_id="TXN-2026-112233",
        approved_amount=15000.0,
        verified_district="Sangrur",
        verified_crop_name="Rice",
        verified_survey_number="104/2",
        verified_season="KHARIF-2026",
    )
    wa_hi_payload = await delivery_service._prepare_notification(wa_hi_approved)
    assert "स्वीकृत राशि" in wa_hi_payload.formatted_message
    assert "संदर्भ संख्या" in wa_hi_payload.formatted_message
    assert "खरीफ 2026" in wa_hi_payload.formatted_message
    assert "KHARIF-2026" not in wa_hi_payload.formatted_message

    wa_hi_no_claim = NotificationRequestPayload(
        session_id="sess_wa_hi_nc1",
        channel_type=ChannelType.WHATSAPP,
        governance_action=GovernanceAction.REQUEST_MORE_INFO,
        language_locale=LanguageLocale.HINDI,
        is_no_active_claim_status=True,
        verified_season="KHARIF-2026",
    )
    wa_hi_nc_payload = await delivery_service._prepare_notification(wa_hi_no_claim)
    assert "नया आवेदन करने के लिए *1* भेजें" in wa_hi_nc_payload.formatted_message
    assert "खरीफ 2026" not in wa_hi_nc_payload.formatted_message
    assert "KHARIF-2026" not in wa_hi_nc_payload.formatted_message

    # 3. Season-aware crop hints: Kharif prompts Paddy/Rice, Rabi prompts Wheat
    kharif_hint_payload = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_hint_kh1",
            channel_type=ChannelType.WHATSAPP,
            governance_action=GovernanceAction.REQUEST_MORE_INFO,
            language_locale=LanguageLocale.HINDI,
            missing_entity=DomainEntityKey.CROP_NAME,
            previous_input_unrecognized=True,
            verified_season="KHARIF-2026",
        )
    )
    assert "धान/चावल" in kharif_hint_payload.formatted_message
    assert "Paddy/Rice" in kharif_hint_payload.formatted_message
    assert "Wheat" not in kharif_hint_payload.formatted_message

    rabi_hint_payload = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_hint_rb1",
            channel_type=ChannelType.WHATSAPP,
            governance_action=GovernanceAction.REQUEST_MORE_INFO,
            language_locale=LanguageLocale.HINDI,
            missing_entity=DomainEntityKey.CROP_NAME,
            previous_input_unrecognized=True,
            verified_season="RABI-2026",
        )
    )
    assert "गेहूं" in rabi_hint_payload.formatted_message
    assert "Wheat" in rabi_hint_payload.formatted_message

    # 4. Duplicate-claim USSD does not tell farmer to resubmit (*1*)
    dup_ussd = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_dup_ussd1",
            channel_type=ChannelType.USSD,
            governance_action=GovernanceAction.AUTO_REJECT,
            rejection_reason=RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON,
        )
    )
    assert "*1*" not in dup_ussd.formatted_message
    assert "press 2" in dup_ussd.formatted_message
    assert len(dup_ussd.formatted_message) <= MAX_USSD_CHARACTERS

    # 5. SMS missing Khasra echoes already captured district & crop
    sms_reprompt = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_sms_echo1",
            channel_type=ChannelType.SMS,
            governance_action=GovernanceAction.REQUEST_MORE_INFO,
            missing_entity=DomainEntityKey.SURVEY_NUMBER,
            verified_district="Sangrur",
            verified_crop_name="Chawal",
        )
    )
    assert "Got Sangrur, Rice." in sms_reprompt.formatted_message
    assert len(sms_reprompt.formatted_message) <= MAX_USSD_CHARACTERS


@pytest.mark.asyncio
async def test_round_three_state_terminology_sdrf_basis_spoken_digits_and_bilingual_ussd_sms(
    delivery_service: MultichannelNotificationService,
) -> None:
    """Verify Maharashtra Survey No., MHA SDRF formula, pure ASCII SMS, and zero stutter."""
    # 1. Maharashtra parcel uses 'Survey No.' & displays Uruli Kanchan + MHA SDRF rate + Farmer ID
    pune_approved = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_r3_pune1",
            channel_type=ChannelType.WHATSAPP,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.ENGLISH,
            disbursement_txn_id="TXN-2026-112233",
            approved_amount=20400.0,
            verified_district="Pune",
            verified_village="Uruli Kanchan (Haveli)",
            verified_land_area_ha=1.2,
            masked_farmer_id="AGRI-••••4A2F",
            verified_crop_name="Onion",
            verified_survey_number="124/2A",
            verified_season="KHARIF-2026",
            is_status_check=True,
        )
    )
    assert "Survey No. `124/2A`" in pune_approved.formatted_message
    assert "Khasra" not in pune_approved.formatted_message
    assert "Uruli Kanchan (Haveli)" in pune_approved.formatted_message
    assert "₹20,400" in pune_approved.formatted_message
    assert "1.2 ha" in pune_approved.formatted_message
    assert "AgriStack DCS ✓" not in pune_approved.formatted_message
    assert "≥33%" not in pune_approved.formatted_message
    assert "Claim Status" in pune_approved.formatted_message

    # 2. Hindi IVR approval speaks spaced digits (no raw TXN- prefix) + 2-3 days timeline + एस एम एस
    ivr_hi_ok = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_r3_ivr1",
            channel_type=ChannelType.IVR_VOICE,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.HINDI,
            disbursement_txn_id="TXN-2026-505088",
            approved_amount=23800.0,
            verified_district="Sangrur",
            verified_village="Chhajli (Sunam)",
            verified_land_area_ha=1.4,
            verified_crop_name="Rice",
            verified_survey_number="104/2",
        )
    )
    assert "TXN-" not in ivr_hi_ok.formatted_message
    assert "2026, 5 0 5 0 8 8" in ivr_hi_ok.formatted_message
    assert "2 से 3 कार्यदिवसों" in ivr_hi_ok.formatted_message
    assert "एस एम एस" in ivr_hi_ok.formatted_message

    # 3. Hindi IVR rejection has ZERO 'सर्वे नंबर नंबर' stutter & includes ASR read-back
    ivr_hi_rej = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_r3_ivr2",
            channel_type=ChannelType.IVR_VOICE,
            governance_action=GovernanceAction.AUTO_REJECT,
            language_locale=LanguageLocale.HINDI,
            rejection_reason=RejectionReasonCode.LAND_RECORD_NOT_FOUND,
            verified_district="Nashik",
            verified_crop_name="Pyaz",
            verified_survey_number="99/4C",
        )
    )
    assert "नाशिक" in ivr_hi_rej.formatted_message
    assert "सर्वे नंबर 99 बटा 4 सी" in ivr_hi_rej.formatted_message
    assert "सर्वे नंबर नंबर" not in ivr_hi_rej.formatted_message
    assert "कारण:" not in ivr_hi_rej.formatted_message

    # 3b. Cross-channel Devanagari entities in English SMS stay 100% pure ASCII GSM-7
    sms_cross_script = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_r4_gsm1",
            channel_type=ChannelType.SMS,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.ENGLISH,
            disbursement_txn_id="TXN-2026-531188",
            disbursement_status=DisbursementStatus.SUCCESS,
            approved_amount=22100.0,
            verified_district="करनाल",
            verified_crop_name="धान",
            verified_survey_number="202/1B",
        )
    )
    assert sms_cross_script.formatted_message.isascii()
    assert "Karnal, Paddy, Khasra 202/1B" in sms_cross_script.formatted_message
    assert len(sms_cross_script.formatted_message) <= MAX_USSD_CHARACTERS

    # 3c. SMS rejection uses keyword contract (APPEAL) — never WhatsApp 'Reply 1 / 3'
    sms_rej = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_r4_smsrej",
            channel_type=ChannelType.SMS,
            governance_action=GovernanceAction.AUTO_REJECT,
            language_locale=LanguageLocale.ENGLISH,
            rejection_reason=RejectionReasonCode.LAND_RECORD_NOT_FOUND,
            verified_district="Sangrur",
            verified_survey_number="445",
        )
    )
    assert "Reply 1" not in sms_rej.formatted_message
    assert "APPEAL" in sms_rej.formatted_message
    assert len(sms_rej.formatted_message) <= MAX_USSD_CHARACTERS

    # 3d. English IVR review speaks '202 slash 1 B' & drops parenthetical '(DCS)'
    ivr_en_rev = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_r4_ivren",
            channel_type=ChannelType.IVR_VOICE,
            governance_action=GovernanceAction.ROUTE_FOR_MANUAL_REVIEW,
            language_locale=LanguageLocale.ENGLISH,
            escalation_case_id="SPP-CASE-2026-759902",
            escalation_reason_hint="DCS_PENDING",
            verified_district="Karnal",
            verified_crop_name="Paddy",
            verified_survey_number="202/1B",
        )
    )
    assert "202 slash 1 B" in ivr_en_rev.formatted_message
    assert "(DCS)" not in ivr_en_rev.formatted_message

    # 4. Appeal confirmation uses dedicated header & calm security block hides SPP-CASE
    appeal_card = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_r3_app1",
            channel_type=ChannelType.WHATSAPP,
            governance_action=GovernanceAction.ROUTE_FOR_MANUAL_REVIEW,
            language_locale=LanguageLocale.HINDI,
            escalation_case_id="SPP-CASE-2026-223344",
            is_appeal_submission=True,
            escalation_reason_hint="APPEAL",
            verified_district="Nashik",
            verified_crop_name="Pyaz",
            verified_survey_number="99/4C",
        )
    )
    assert "अपील दर्ज की गई" in appeal_card.formatted_message
    assert "सर्वे नंबर `99/4C`" in appeal_card.formatted_message

    sec_card = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_r3_sec1",
            channel_type=ChannelType.WHATSAPP,
            governance_action=GovernanceAction.ROUTE_FOR_MANUAL_REVIEW,
            language_locale=LanguageLocale.HINDI,
            escalation_case_id="SPP-CASE-2026-667788",
            is_security_block=True,
        )
    )
    assert "SPP-CASE" not in sec_card.formatted_message
    assert "सुरक्षा जांच" not in sec_card.formatted_message

    # 5. Bilingual Hinglish SMS/USSD for hi-IN stays <= 160 chars & uses feminine अपनी फसल
    sms_hi = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_r3_sms1",
            channel_type=ChannelType.SMS,
            governance_action=GovernanceAction.REQUEST_MORE_INFO,
            language_locale=LanguageLocale.HINDI,
            missing_entity=DomainEntityKey.SURVEY_NUMBER,
            verified_district="Sangrur",
            verified_crop_name="Chawal",
        )
    )
    assert "Sangrur, Dhan darj hua." in sms_hi.formatted_message
    assert len(sms_hi.formatted_message) <= MAX_USSD_CHARACTERS

    wa_crop_prompt = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_r3_gram1",
            channel_type=ChannelType.WHATSAPP,
            governance_action=GovernanceAction.REQUEST_MORE_INFO,
            language_locale=LanguageLocale.HINDI,
            missing_entity=DomainEntityKey.CROP_NAME,
            verified_season="KHARIF-2026",
        )
    )
    assert "अपनी *फसल का नाम*" in wa_crop_prompt.formatted_message


@pytest.mark.asyncio
async def test_masked_mobile_display_and_season_preposition_across_channels(
    delivery_service: MultichannelNotificationService,
) -> None:
    """Verify masked mobile display and season-free no-claim copy across WhatsApp, SMS & IVR."""
    wa_no_claim_mob = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_r5_mob1",
            channel_type=ChannelType.WHATSAPP,
            governance_action=GovernanceAction.REQUEST_MORE_INFO,
            language_locale=LanguageLocale.HINDI,
            is_no_active_claim_status=True,
            masked_mobile_number="XXXXXX4102",
            verified_season="KHARIF-2026",
        )
    )
    assert "••••••4102" in wa_no_claim_mob.formatted_message
    assert "Kharif 2026" not in wa_no_claim_mob.formatted_message
    assert "खरीफ 2026" not in wa_no_claim_mob.formatted_message

    sms_no_claim_mob = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_r5_mob2",
            channel_type=ChannelType.SMS,
            governance_action=GovernanceAction.REQUEST_MORE_INFO,
            language_locale=LanguageLocale.ENGLISH,
            is_no_active_claim_status=True,
            masked_mobile_number="XXXXXX4102",
        )
    )
    assert "XXXXXX4102" in sms_no_claim_mob.formatted_message
    assert sms_no_claim_mob.formatted_message.isascii()
    assert len(sms_no_claim_mob.formatted_message) <= MAX_USSD_CHARACTERS

    ivr_no_claim_mob = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_r5_mob3",
            channel_type=ChannelType.IVR_VOICE,
            governance_action=GovernanceAction.REQUEST_MORE_INFO,
            language_locale=LanguageLocale.HINDI,
            is_no_active_claim_status=True,
            masked_mobile_number="XXXXXX4102",
        )
    )
    assert "4 1 0 2" in ivr_no_claim_mob.formatted_message


@pytest.mark.asyncio
async def test_bilingual_whatsapp_cards_and_khasra_examples(
    delivery_service: MultichannelNotificationService,
) -> None:
    """Verify Hindi WhatsApp cards pair Hindi + English and include concrete Khasra examples."""
    hi_rejection = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_bi_rej1",
            channel_type=ChannelType.WHATSAPP,
            governance_action=GovernanceAction.AUTO_REJECT,
            language_locale=LanguageLocale.HINDI,
            rejection_reason=RejectionReasonCode.LAND_RECORD_NOT_FOUND,
            verified_district="Barnala",
            verified_crop_name="Wheat",
            verified_survey_number="432",
        )
    )
    assert "आवेदन स्वीकृत नहीं हो सका" in hi_rejection.formatted_message
    assert "──────────" in hi_rejection.formatted_message
    assert "Claim Not Approved" in hi_rejection.formatted_message
    assert "`104/2`" in hi_rejection.formatted_message
    assert "`45/1B`" in hi_rejection.formatted_message

    en_rejection = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_bi_rej2",
            channel_type=ChannelType.WHATSAPP,
            governance_action=GovernanceAction.AUTO_REJECT,
            language_locale=LanguageLocale.ENGLISH,
            rejection_reason=RejectionReasonCode.LAND_RECORD_NOT_FOUND,
            verified_district="Pune",
            verified_crop_name="Onion",
            verified_survey_number="999",
        )
    )
    assert "──────────" not in en_rejection.formatted_message
    assert "`124/2A`" in en_rejection.formatted_message


@pytest.mark.asyncio
@pytest.mark.parametrize("language_locale", [LanguageLocale.HINDI, LanguageLocale.ENGLISH])
@pytest.mark.parametrize(
    "disbursement_status", [DisbursementStatus.PENDING, DisbursementStatus.SUCCESS]
)
async def test_ussd_approval_preserves_full_uuid4_txn_id_with_long_district_name(
    delivery_service: MultichannelNotificationService,
    language_locale: LanguageLocale,
    disbursement_status: DisbursementStatus,
) -> None:
    """Verifies USSD approvals drop parcel_tag when needed so 27-char TXN IDs never truncate."""
    uuid_txn_id = "TXN-2026-U12345678_90ABCDEF"
    prepared = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_ussd_long_dist_01",
            channel_type=ChannelType.USSD,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=language_locale,
            approved_amount=25500.0,
            disbursement_txn_id=uuid_txn_id,
            disbursement_status=disbursement_status,
            verified_district="Chhatrapati Sambhajinagar",
            verified_crop_name="Sugarcane",
            verified_survey_number="1248/12B",
            verified_land_area_ha=1.5,
        )
    )

    assert len(prepared.formatted_message) <= MAX_USSD_CHARACTERS
    assert prepared.formatted_message.isascii()
    assert f"Ref: {uuid_txn_id}" in prepared.formatted_message


@pytest.mark.asyncio
async def test_sub_rupee_positive_sdrf_amount_never_renders_zero_across_channels(
    delivery_service: MultichannelNotificationService,
) -> None:
    """Verifies sub-rupee positive SDRF amounts render as 2 decimals rather than ₹0 / Rs.0 / 0."""
    txn_id = "TXN-2026-USUB11111_2222AAAA"
    whatsapp_card = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_sub_rupee_wa",
            channel_type=ChannelType.WHATSAPP,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.ENGLISH,
            approved_amount=0.25,
            disbursement_txn_id=txn_id,
            disbursement_status=DisbursementStatus.PENDING,
            is_status_check=True,
            additional_claim_records=(
                {
                    "status": "APPROVED",
                    "amount": "0.25",
                    "district": "Karnal",
                    "crop": "Wheat",
                    "survey": "104/2",
                    "season": "KHARIF-2026",
                    "reference": txn_id,
                },
            ),
        )
    )
    ussd_notice = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_sub_rupee_ussd",
            channel_type=ChannelType.USSD,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.ENGLISH,
            approved_amount=0.25,
            disbursement_txn_id=txn_id,
            disbursement_status=DisbursementStatus.PENDING,
        )
    )
    ivr_english = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_sub_rupee_ivr_en",
            channel_type=ChannelType.IVR_VOICE,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.ENGLISH,
            approved_amount=0.25,
            disbursement_txn_id=txn_id,
            disbursement_status=DisbursementStatus.PENDING,
        )
    )
    ivr_hindi = await delivery_service._prepare_notification(
        NotificationRequestPayload(
            session_id="sess_sub_rupee_ivr_hi",
            channel_type=ChannelType.IVR_VOICE,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.HINDI,
            approved_amount=0.25,
            disbursement_txn_id=txn_id,
            disbursement_status=DisbursementStatus.PENDING,
        )
    )

    assert "₹0.25" in whatsapp_card.formatted_message
    assert "₹0*" not in whatsapp_card.formatted_message
    assert "Rs.0.25" in ussd_notice.formatted_message
    assert "Rs.0 " not in ussd_notice.formatted_message
    assert "0.25 rupees" in ivr_english.formatted_message
    assert " 0 rupees" not in ivr_english.formatted_message
    assert "0.25 रुपये" in ivr_hindi.formatted_message
    assert " 0 रुपये" not in ivr_hindi.formatted_message
