"""Adaptive Multichannel Notification Delivery Service (Step 3.5 / Step 12).

Formats and dispatches final transaction receipts, caseworker escalation tickets,
or conversational re-prompts back to citizens across WhatsApp, IVR Voice, USSD, and SMS.

See: decisions/step3.5_adaptive_multichannel_confirmation_delivery.md
See: roadmap.md (Phase 3 Step 3.5)
"""

import logging
from datetime import UTC, datetime
from typing import Final

from pydantic import HttpUrl

from src.config import get_helpline_number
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
    NotificationDeliveryStatus,
)
from src.data_models.notification import (
    MAX_USSD_CHARACTERS,
    NotificationRequestPayload,
    OutboundNotificationPayload,
    TransmissionAck,
)
from src.services.ai.bhashini_service import BhashiniService, create_bhashini_service

logger = logging.getLogger(__name__)

__all__ = ["MultichannelNotificationService"]

_HINDI_ENTITY_LABELS: Final[dict[DomainEntityKey, str]] = {
    DomainEntityKey.DISTRICT: "zila",
    DomainEntityKey.TALUKA: "taluka ya tehsil",
    DomainEntityKey.VILLAGE: "gaon",
    DomainEntityKey.CROP_NAME: "fasal ka naam",
    DomainEntityKey.CROP_VARIETY: "fasal ki kism",
    DomainEntityKey.LAND_SIZE_ACRES: "zameen ka aakar (acres)",
    DomainEntityKey.SUBSIDY_SCHEME_ID: "yojana ID",
    DomainEntityKey.SURVEY_NUMBER: "khasra sankhya",
    DomainEntityKey.BANK_ACCOUNT_LAST4: "bank khate ke aakhiri 4 ank",
}


class MultichannelNotificationService:
    """Outbound notification engine adapting messages and coordinating multi-channel delivery.

    Renders channel-specific message formats and dispatches them to configured carrier
    connectors:
    - WhatsApp: Renders structured Markdown cards with status badges and reference keys.
    - IVR Voice: Formats phonetic vernacular text and coordinates TTS audio synthesis.
    - USSD & SMS: Generates plain-text strings constrained to 160 characters.

    Operations:
    - `dispatch_notification`: Constructs an `OutboundNotificationPayload` and dispatches it
      via the target connector, returning a `TransmissionAck`.

    See: decisions/step3.5_adaptive_multichannel_confirmation_delivery.md
    """

    def __init__(
        self,
        bhashini_service: BhashiniService | None = None,
        whatsapp_connector: WhatsAppConnector | None = None,
        ivr_connector: IvrConnector | None = None,
        ussd_connector: UssdConnector | None = None,
        sms_connector: SmsConnector | None = None,
    ) -> None:
        """Initializes multi-channel notification delivery service with injected dependencies.

        Args:
            bhashini_service: Optional speech synthesis service instance.
            whatsapp_connector: Optional messaging connector instance.
            ivr_connector: Optional telephony voice connector instance.
            ussd_connector: Optional signaling connector instance.
            sms_connector: Optional carrier SMS connector instance.
        """
        self._bhashini_service = bhashini_service or create_bhashini_service()
        self._whatsapp_connector = whatsapp_connector or WhatsAppConnector()
        self._ivr_connector = ivr_connector or IvrConnector()
        self._ussd_connector = ussd_connector or UssdConnector()
        self._sms_connector = sms_connector or SmsConnector()

    # -------------------------------------------------------------------------
    # Primary Public Workflow Entrypoint
    # -------------------------------------------------------------------------

    async def prepare_and_dispatch_notification(
        self, request: NotificationRequestPayload
    ) -> tuple[OutboundNotificationPayload, TransmissionAck]:
        """Prepares the channel-formatted notification payload and dispatches it via connector.

        Args:
            request: Validated NotificationRequestPayload specifying channel and determination.

        Returns:
            Tuple of (OutboundNotificationPayload, TransmissionAck).
        """
        payload = await self._prepare_notification(request)
        transmission_ack = await self._dispatch_to_connector(payload)

        logger.info(
            "Dispatched notification for session=%s across channel=%s with status=%s",
            payload.session_id,
            payload.channel_type,
            payload.delivery_status,
        )
        return payload, transmission_ack

    async def dispatch_notification(self, request: NotificationRequestPayload) -> TransmissionAck:
        """Prepares and dispatches notification through the appropriate edge connector.

        Args:
            request: Validated NotificationRequestPayload specifying channel and determination.

        Returns:
            Authoritative carrier TransmissionAck receipt.
        """
        _, transmission_ack = await self.prepare_and_dispatch_notification(request)
        return transmission_ack

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    async def _prepare_notification(
        self, request: NotificationRequestPayload
    ) -> OutboundNotificationPayload:
        """Prepares channel-adapted OutboundNotificationPayload with synthesized audio if voice.

        Args:
            request: Validated NotificationRequestPayload specifying channel, action, and fields.

        Returns:
            Validated OutboundNotificationPayload ready for channel transmission.
        """
        logger.info(
            "Preparing outbound notification for session=%s, channel=%s, action=%s, locale=%s",
            request.session_id,
            request.channel_type,
            request.governance_action,
            request.language_locale,
        )

        audio_playback_url: HttpUrl | None = None

        if request.channel_type == ChannelType.WHATSAPP:
            message = self._format_rich_card(request)
        elif request.channel_type == ChannelType.IVR_VOICE:
            spoken_text = self._format_spoken_voice_text(request)
            raw_url = await self._bhashini_service.synthesize_speech(
                spoken_text, str(request.language_locale)
            )
            audio_playback_url = HttpUrl(raw_url)
            message = spoken_text
        else:  # SMS and USSD (both use compact plain text <=160 chars)
            message = self._format_plain_text(request)

        return OutboundNotificationPayload(
            session_id=request.session_id,
            channel_type=request.channel_type,
            language_locale=request.language_locale,
            governance_action=request.governance_action,
            delivery_status=NotificationDeliveryStatus.DELIVERED,
            formatted_message=message,
            audio_playback_url=audio_playback_url,
            delivered_at=datetime.now(UTC),
        )

    async def _dispatch_to_connector(self, payload: OutboundNotificationPayload) -> TransmissionAck:
        """Dispatches outbound payload to the appropriate channel connector.

        Args:
            payload: Prepared OutboundNotificationPayload.

        Returns:
            TransmissionAck from the carrier connector.
        """
        if payload.channel_type == ChannelType.WHATSAPP:
            return await self._whatsapp_connector.send_outbound_notification(payload)
        if payload.channel_type == ChannelType.IVR_VOICE:
            return await self._ivr_connector.send_outbound_notification(payload)
        if payload.channel_type == ChannelType.USSD:
            return await self._ussd_connector.send_outbound_notification(payload)
        return await self._sms_connector.send_outbound_notification(payload)

    def _format_rich_card(self, request: NotificationRequestPayload) -> str:
        """Formats rich WhatsApp markdown card message."""
        is_hindi = request.language_locale.is_hindi
        if request.governance_action.is_approval:
            hindi_line = "आपका फसल राहत आवेदन *स्वीकृत (APPROVED)* हो गया है।\n" if is_hindi else ""
            dpi_summary_block = self._format_dpi_verification_block(request)
            settlement_footer = self._format_whatsapp_settlement_footer(
                disbursement_status=request.disbursement_status,
                is_hindi=is_hindi,
            )
            return (
                "🌾 *AgriStack Sovereign Relief Confirmation*\n\n"
                f"{hindi_line}"
                "Your crop loss subsidy claim has been *APPROVED*.\n\n"
                f"{dpi_summary_block}"
                f"• *Transaction ID:* `{request.disbursement_txn_id}`\n"
                f"{settlement_footer}"
            )
        if request.governance_action.is_review:
            hindi_line = "आपका आवेदन कृषि अधिकारी के पास जांच के लिए भेजा गया है।\n" if is_hindi else ""
            parcel_line = self._format_partial_parcel_line(request)
            return (
                "📋 *AgriStack Claim Staged for Review*\n\n"
                f"{hindi_line}"
                "Your application requires verification by a District Agricultural Officer.\n\n"
                f"{parcel_line}"
                f"• *Incident Case ID:* `{request.escalation_case_id}`\n"
                "• *Status:* Assigned to verification queue.\n\n"
                "You will receive an update once the officer review is completed."
            )
        if request.governance_action.is_rejection:
            helpline = get_helpline_number()
            hindi_line = "आपका सब्सिडी आवेदन इस समय स्वीकृत नहीं हो सका।\n" if is_hindi else ""
            return (
                "❌ *AgriStack Claim Determination*\n\n"
                f"{hindi_line}"
                "Your subsidy application could not be approved at this time.\n\n"
                f"• *Reason:* {request.rejection_reason}\n"
                f"• *Helpline:* Dial toll-free {helpline} to file an appeal or inquiry."
            )
        if request.is_greeting_menu:
            return self._format_whatsapp_greeting_menu(is_hindi=is_hindi)
        if request.is_no_active_claim_status:
            return self._format_whatsapp_no_active_claim(
                season=request.verified_season,
                is_hindi=is_hindi,
            )

        # REQUEST_MORE_INFO / Clarification
        entity_label = self._format_entity_label(request.missing_entity, is_hindi=False)
        hindi_entity_label = self._format_entity_label(request.missing_entity, is_hindi=True)
        hindi_line = f"कृपया आगे बढ़ने के लिए अपना *{hindi_entity_label}* बताएं।\n" if is_hindi else ""
        clarification_hint = self._format_entity_clarification_hint(
            missing_entity=request.missing_entity,
            is_hindi=is_hindi,
        )
        return (
            "ℹ️ *AgriStack Clarification Needed*\n\n"
            f"{hindi_line}"
            f"Please provide your *{entity_label}* to proceed with your claim.\n\n"
            f"{clarification_hint}"
            "Reply directly to this message with the requested details."
        )

    def _format_spoken_voice_text(self, request: NotificationRequestPayload) -> str:
        """Formats vernacular text string for Bhashini Text-To-Speech (TTS) synthesis."""
        is_hindi = request.language_locale.is_hindi
        if request.governance_action.is_approval:
            parcel_prefix = ""
            if (
                request.verified_district
                and request.verified_crop_name
                and request.verified_survey_number
            ):
                parcel_prefix = (
                    f"AgriStack bhumi abhilekh se zila {request.verified_district}, "
                    f"fasal {request.verified_crop_name}, khasra {request.verified_survey_number} "
                    "satyapit hua. "
                    if is_hindi
                    else f"Verified AgriStack plot {request.verified_survey_number} for "
                    f"{request.verified_crop_name} in {request.verified_district}. "
                )
            return (
                f"{parcel_prefix}Aapka fasal rahat aavedan swikrit ho gaya hai. "
                f"Transaction sankhya hai {request.disbursement_txn_id}."
                if is_hindi
                else f"{parcel_prefix}Your crop loss subsidy claim is approved. "
                f"Transaction reference is {request.disbursement_txn_id}."
            )
        if request.governance_action.is_review:
            return (
                "Aapka aavedan krishi adhikari ke paas jaanch ke liye bhej diya gaya hai. "
                f"Ticket sankhya hai {request.escalation_case_id}."
                if is_hindi
                else "Your application is forwarded to the district officer for review. "
                f"Ticket number is {request.escalation_case_id}."
            )
        if request.governance_action.is_rejection:
            return (
                f"Aapka aavedan aswikrit kiya gaya hai. Karan hai: {request.rejection_reason}."
                if is_hindi
                else f"Your application could not be approved due to: {request.rejection_reason}."
            )
        if request.is_greeting_menu:
            return (
                "Namaste! AgriStack Kisan Sahayata mein aapka swagat hai. "
                "Fasal rahat aavedan ke liye apna zila, fasal aur khasra sankhya bolein, "
                "ya apne aavedan ka status poochein."
                if is_hindi
                else "Welcome to AgriStack Citizen Helpline. Speak your district, crop name, "
                "and survey number to apply for relief, or ask to check your claim status."
            )
        if request.is_no_active_claim_status:
            return (
                "Is panjikrit mobile number se jude kisan khate ke liye abhi koi sakriya "
                "aavedan darj nahi hai. Naya aavedan karne ke liye ek dabaiye ya apna zila, "
                "fasal aur khasra bolein."
                if is_hindi
                else "No active crop loss subsidy claim was found for this registered mobile "
                "number. Press 1 or speak your district, crop name, and survey number to apply."
            )
        # REQUEST_MORE_INFO
        entity_label = self._format_entity_label(request.missing_entity, is_hindi=is_hindi)
        return (
            f"Kripya apna {entity_label} batayein taaki aavedan aage badhaya ja sake."
            if is_hindi
            else f"Please provide your {entity_label} to complete your claim."
        )

    def _format_plain_text(self, request: NotificationRequestPayload) -> str:
        """Formats compact plain text string strictly under 160 characters for SMS and USSD."""
        if request.governance_action.is_approval:
            parcel_tag = (
                f" ({request.verified_district}/{request.verified_crop_name}"
                f"/#{request.verified_survey_number})"
                if request.verified_district
                and request.verified_crop_name
                and request.verified_survey_number
                else ""
            )
            dbt_suffix = self._format_plain_text_settlement_suffix(request.disbursement_status)
            message = (
                f"AgriStack: Claim Approved{parcel_tag}. "
                f"Txn: {request.disbursement_txn_id}. {dbt_suffix}"
            )
        elif request.governance_action.is_review:
            message = (
                f"AgriStack: Claim Under Review. Ticket: {request.escalation_case_id}. "
                "Officer review pending."
            )
        elif request.governance_action.is_rejection:
            helpline = get_helpline_number()
            message = f"AgriStack: Claim Rejected ({request.rejection_reason}). Help: {helpline}."
        elif request.is_greeting_menu:
            message = (
                "AgriStack Helpline: Reply 1 (or District, Crop & Khasra) to apply, "
                "2 for Status, or 3 for Appeal."
            )
        elif request.is_no_active_claim_status:
            message = (
                "AgriStack: No active claim found for this registered mobile number. "
                "Reply 1 (or District, Crop & Khasra) to apply."
            )
        else:
            entity_label = self._format_entity_label(request.missing_entity, is_hindi=False)
            message = f"AgriStack: Missing {entity_label}. Reply to update."

        # Enforce hard 160 character boundary
        return message[:MAX_USSD_CHARACTERS]

    @staticmethod
    def _format_whatsapp_greeting_menu(*, is_hindi: bool) -> str:
        """Formats the bilingual WhatsApp greeting menu asking the citizen's intent first."""
        hindi_block = (
            "नमस्ते! बताइए हम आपकी किस प्रकार सहायता कर सकते हैं?\n"
            "• *1* — फसल नुकसान सब्सिडी आवेदन (जिला, फसल व खसरा नंबर)\n"
            "• *2* — अपने आवेदन का स्टेटस जानें\n"
            "• *3* — अस्वीकृत दावे पर अपील दर्ज करें\n\n"
            if is_hindi
            else ""
        )
        return (
            "🙏 *AgriStack Citizen Helpline*\n\n"
            f"{hindi_block}"
            "How can we help you today?\n"
            "• Reply *1* to apply for crop loss relief "
            "(or share your *District, Crop & Khasra/Survey No.*)\n"
            "• Reply *2* to check your claim status\n"
            "• Reply *3* to file an appeal"
        )

    @staticmethod
    def _format_whatsapp_settlement_footer(
        *,
        disbursement_status: DisbursementStatus | None,
        is_hindi: bool,
    ) -> str:
        """Formats NPCI APBS / PFMS disbursement status line for WhatsApp approval cards."""
        if disbursement_status == DisbursementStatus.SUCCESS:
            hindi_note = (
                "राहत राशि आपके आधार-लिंक्ड बैंक खाते में सफलतापूर्वक जमा हो गई है।\n" if is_hindi else ""
            )
            return (
                "• *Status:* Direct Benefit Transfer (DBT) *SETTLED (SUCCESS)*.\n\n"
                f"{hindi_note}"
                "Funds have been credited directly to your Aadhaar-linked bank account."
            )
        if disbursement_status == DisbursementStatus.FAILED:
            helpline = get_helpline_number()
            hindi_note = (
                "बैंक खाता आधार से लिंक (NPCI seeded) न होने के कारण भुगतान विफल रहा।\n"
                if is_hindi
                else ""
            )
            return (
                "• *Status:* Direct Benefit Transfer (DBT) *FAILED*.\n\n"
                f"{hindi_note}"
                f"Please verify Aadhaar-bank NPCI seeding at your bank branch or dial {helpline}."
            )
        return (
            "• *Status:* Direct Benefit Transfer (DBT) clearing initiated.\n\n"
            "The funds will be credited directly to your Aadhaar-linked bank account."
        )

    @staticmethod
    def _format_plain_text_settlement_suffix(
        disbursement_status: DisbursementStatus | None,
    ) -> str:
        """Formats compact NPCI settlement suffix for 160-char SMS and USSD receipts."""
        if disbursement_status == DisbursementStatus.SUCCESS:
            return "DBT settled (SUCCESS)."
        if disbursement_status == DisbursementStatus.FAILED:
            return "DBT FAILED. Check bank Aadhaar link."
        return "DBT initiated."

    @staticmethod
    def _format_dpi_verification_block(request: NotificationRequestPayload) -> str:
        """Formats verified AgriStack cadastral, DCS crop survey, and policy registry details."""
        if not (
            request.verified_district
            and request.verified_crop_name
            and request.verified_survey_number
        ):
            return ""
        season_tag = f" (`{request.verified_season}`)" if request.verified_season else ""
        return (
            f"• *Verified AgriStack Parcel:* `{request.verified_district}` · "
            f"`{request.verified_crop_name}` · "
            f"Khasra `{request.verified_survey_number}`{season_tag}\n"
            "• *DPI Checks Passed:* Farmer ID (MOSIP) ✓ · Cadastral Land ✓ · "
            "AgriStack DCS ✓ · Scheme Policy ✓\n"
        )

    @staticmethod
    def _format_partial_parcel_line(request: NotificationRequestPayload) -> str:
        """Formats stated district/crop summary on officer-review escalation cards."""
        stated_parts = [
            part
            for part in (
                request.verified_district,
                request.verified_crop_name,
                f"Khasra {request.verified_survey_number}"
                if request.verified_survey_number
                else None,
            )
            if part
        ]
        if not stated_parts:
            return ""
        return f"• *Stated Claim Details:* `{' · '.join(stated_parts)}`\n"

    @staticmethod
    def _format_whatsapp_no_active_claim(
        *,
        season: str | None,
        is_hindi: bool,
    ) -> str:
        """Formats the bilingual WhatsApp response when CHECK_STATUS finds no active claim."""
        helpline = get_helpline_number()
        season_tag = f", `{season}`" if season else ""
        hindi_line = (
            "इस पंजीकृत मोबाइल नंबर (लिंक्ड किसान पहचान) के लिए अभी कोई सक्रिय सब्सिडी आवेदन दर्ज नहीं है।\n"
            if is_hindi
            else ""
        )
        return (
            "🔍 *AgriStack Claim Status*\n\n"
            f"{hindi_line}"
            "No active crop loss subsidy claim was found for this registered mobile number "
            f"(linked Farmer ID{season_tag}).\n\n"
            "• Reply *1* (or share your *District, Crop & Khasra/Survey No.*) "
            "to submit a new claim.\n"
            f"• Dial toll-free {helpline} for assisted help."
        )

    @staticmethod
    def _format_entity_clarification_hint(
        *,
        missing_entity: DomainEntityKey | None,
        is_hindi: bool,
    ) -> str:
        """Adds contextual examples when asking for crop name or Khasra/survey number."""
        if missing_entity == DomainEntityKey.CROP_NAME:
            if is_hindi:
                return (
                    "💡 _मान्य फसल उदाहरण: `गेहूं (Wheat)`, `चावल/धान (Rice/Paddy)`, "
                    "`कपास (Cotton)`, `प्याज (Onion)`, `गन्ना (Sugarcane)`, `सोयाबीन (Soybean)`।_\n\n"
                )
            return (
                "💡 _Recognized crop examples: `Wheat`, `Rice/Paddy`, `Cotton`, `Onion`, "
                "`Soybean`, or `Sugarcane`._\n\n"
            )
        if missing_entity != DomainEntityKey.SURVEY_NUMBER:
            return ""
        if is_hindi:
            return (
                "💡 _उदाहरण: `104/2`, `45/1B` या `124/2A`। यदि खसरा नंबर याद नहीं है तो `पता नहीं` "
                "(`don't know`) लिखें ताकि कृषि अधिकारी भूमि रिकॉर्ड से जांच कर सकें।_\n\n"
            )
        return (
            "💡 _Example: `104/2`, `45/1B`, or `124/2A`. If you don't remember your survey number, "
            "reply `don't know` to forward your claim for officer lookup._\n\n"
        )

    @staticmethod
    def _format_entity_label(entity: DomainEntityKey | None, is_hindi: bool = False) -> str:
        """Returns human-readable, channel-adapted label for a DomainEntityKey."""
        if entity is None:
            return "kripya vivaran" if is_hindi else "required details"
        if is_hindi:
            return _HINDI_ENTITY_LABELS.get(entity, entity.value.replace("_", " "))
        return entity.value.replace("_", " ")
