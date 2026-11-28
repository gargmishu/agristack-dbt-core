"""Adaptive Multichannel Notification Delivery Service (Step 3.5 / Step 12).

Formats and dispatches final transaction receipts, caseworker escalation tickets,
or conversational re-prompts back to citizens across WhatsApp, IVR Voice, USSD, and SMS.

See: decisions/step3.5_adaptive_multichannel_confirmation_delivery.md
See: roadmap.md (Phase 3 Step 3.5)
"""

import logging
import re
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
    RejectionReasonCode,
)
from src.data_models.notification import (
    MAX_USSD_CHARACTERS,
    NotificationRequestPayload,
    OutboundNotificationPayload,
    TransmissionAck,
)
from src.services.ai.bhashini_service import BhashiniService, create_bhashini_service
from src.services.dpi.dpi_mock_fixtures import MOCK_CADASTRAL_REGISTRY

logger = logging.getLogger(__name__)

__all__ = ["MultichannelNotificationService"]

_DEFAULT_APPROVAL_AMOUNT_INR: Final[float] = 15000.0
_SEASON_PARTS_COUNT: Final[int] = 2
_REF_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"(\d{4})-(\d+)$")

_MAHARASHTRA_DISTRICTS: Final[frozenset[str]] = frozenset(
    {
        "pune",
        "पुणे",
        "nashik",
        "नाशिक",
        "nagpur",
        "नागपुर",
        "satara",
        "सातारा",
        "kolhapur",
        "कोल्हापुर",
        "solapur",
        "सोलापुर",
        "aurangabad",
        "ahmednagar",
    }
)

_HINDI_ENTITY_LABELS: Final[dict[DomainEntityKey, str]] = {
    DomainEntityKey.DISTRICT: "जिला",
    DomainEntityKey.TALUKA: "तहसील या तालुका",
    DomainEntityKey.VILLAGE: "गाँव",
    DomainEntityKey.CROP_NAME: "फसल का नाम",
    DomainEntityKey.CROP_VARIETY: "फसल की किस्म",
    DomainEntityKey.LAND_SIZE_ACRES: "भूमि का क्षेत्रफल (एकड़ में)",
    DomainEntityKey.SUBSIDY_SCHEME_ID: "योजना का नाम",
    DomainEntityKey.SURVEY_NUMBER: "खसरा / सर्वे नंबर",
    DomainEntityKey.BANK_ACCOUNT_LAST4: "बैंक खाते के अंतिम 4 अंक",
}

_HINDI_FEMININE_ENTITIES: Final[frozenset[DomainEntityKey]] = frozenset(
    {
        DomainEntityKey.CROP_NAME,
        DomainEntityKey.CROP_VARIETY,
        DomainEntityKey.SUBSIDY_SCHEME_ID,
    }
)

_DEVANAGARI_SPOKEN_TERMS: Final[dict[str, str]] = {
    "sangrur": "संगरूर",
    "barnala": "बरनाला",
    "bathinda": "बठिंडा",
    "ludhiana": "लुधियाना",
    "amritsar": "अमृतसर",
    "patiala": "पटियाला",
    "jalandhar": "जालंधर",
    "moga": "मोगा",
    "karnal": "करनाल",
    "hisar": "हिसार",
    "rohtak": "रोहतक",
    "panipat": "पानीपत",
    "ambala": "अंबाला",
    "kurukshetra": "कुरुक्षेत्र",
    "pune": "पुणे",
    "nashik": "नाशिक",
    "nagpur": "नागपुर",
    "satara": "सातारा",
    "kolhapur": "कोल्हापुर",
    "solapur": "सोलापुर",
    "barabanki": "बाराबंकी",
    "lucknow": "लखनऊ",
    "varanasi": "वाराणसी",
    "indore": "इंदौर",
    "jaipur": "जयपुर",
    "chawal": "धान",
    "chaval": "धान",
    "चावल": "धान",
    "rice": "धान",
    "paddy": "धान",
    "dhan": "धान",
    "dhaan": "धान",
    "wheat": "गेहूं",
    "gehu": "गेहूं",
    "gehun": "गेहूं",
    "cotton": "कपास",
    "kapas": "कपास",
    "onion": "प्याज़",
    "pyaz": "प्याज़",
    "pyaaz": "प्याज़",
    "प्याज": "प्याज़",
    "sugarcane": "गन्ना",
    "ganna": "गन्ना",
    "soybean": "सोयाबीन",
    "soyabean": "सोयाबीन",
    "mustard": "सरसों",
    "sarson": "सरसों",
    "maize": "मक्का",
    "makka": "मक्का",
    "chhajli": "छजली",
    "sunam": "सुनाम",
    "sultanpur": "सुल्तानपुर",
    "nilokheri": "नीलोखेड़ी",
    "uruli kanchan": "उरुली कांचन",
    "haveli": "हवेली",
    "palkhed": "पालखेड़",
    "dindori": "दिंडोरी",
}

_ASCII_GSM_DISTRICTS: Final[dict[str, str]] = {
    "संगरूर": "Sangrur",
    "बरनाला": "Barnala",
    "बठिंडा": "Bathinda",
    "लुधियाना": "Ludhiana",
    "अमृतसर": "Amritsar",
    "पटियाला": "Patiala",
    "जालंधर": "Jalandhar",
    "मोगा": "Moga",
    "करनाल": "Karnal",
    "हिसार": "Hisar",
    "रोहतक": "Rohtak",
    "पानीपत": "Panipat",
    "अंबाला": "Ambala",
    "कुरुक्षेत्र": "Kurukshetra",
    "पुणे": "Pune",
    "नाशिक": "Nashik",
    "नागपुर": "Nagpur",
    "सातारा": "Satara",
    "कोल्हापुर": "Kolhapur",
    "सोलापुर": "Solapur",
    "बाराबंकी": "Barabanki",
    "लखनऊ": "Lucknow",
    "वाराणसी": "Varanasi",
    "इंदौर": "Indore",
    "जयपुर": "Jaipur",
}

_ASCII_GSM_CROPS_ENGLISH: Final[dict[str, str]] = {
    "धान": "Paddy",
    "चावल": "Rice",
    "chawal": "Rice",
    "dhan": "Paddy",
    "गेहूं": "Wheat",
    "gehu": "Wheat",
    "gehun": "Wheat",
    "कपास": "Cotton",
    "kapas": "Cotton",
    "प्याज": "Onion",
    "प्याज़": "Onion",
    "pyaz": "Onion",
    "pyaaz": "Onion",
    "गन्ना": "Sugarcane",
    "ganna": "Sugarcane",
    "सोयाबीन": "Soybean",
    "soyabean": "Soybean",
    "मक्का": "Maize",
    "makka": "Maize",
    "सरसों": "Mustard",
    "sarson": "Mustard",
    "चना": "Gram",
    "आलू": "Potato",
}

_HINGLISH_CROP_LABELS: Final[dict[str, str]] = {
    "rice": "Dhan",
    "paddy": "Dhan",
    "chawal": "Dhan",
    "चावल": "Dhan",
    "धान": "Dhan",
    "wheat": "Gehu",
    "गेहूं": "Gehu",
    "cotton": "Kapas",
    "कपास": "Kapas",
    "onion": "Pyaaz",
    "pyaz": "Pyaaz",
    "प्याज": "Pyaaz",
    "प्याज़": "Pyaaz",
    "sugarcane": "Ganna",
    "गन्ना": "Ganna",
    "soybean": "Soyabean",
    "सोयाबीन": "Soyabean",
    "maize": "Makka",
    "मक्का": "Makka",
}

_MHA_SDRF_IRRIGATED_RATE_INR: Final[int] = 17000

_SEASON_HINDI_NAMES: Final[dict[str, str]] = {
    "KHARIF": "खरीफ",
    "RABI": "रबी",
    "ZAID": "जायद",
}

_ESCALATION_REASON_HINDI: Final[dict[str, str]] = {
    "APPEAL": "अस्वीकृत दावे पर किसान अपील की पुनः समीक्षा।",
    "DCS_PENDING": "इस भूमि का डिजिटल फसल सर्वेक्षण अभी लंबित है।",
    "DCS_DISPUTED": "इस भूमि के फसल सर्वेक्षण रिकॉर्ड में विसंगति पाई गई है।",
    "UNKNOWN_KHASRA": "खसरा / सर्वे नंबर दर्ज न होने के कारण राजस्व रिकॉर्ड से सत्यापन आवश्यक है।",
    "VERIFICATION_NEEDED": "भूमि व फसल विवरण का अधिकारी द्वारा सत्यापन आवश्यक है।",
}

_ESCALATION_REASON_ENGLISH: Final[dict[str, str]] = {
    "APPEAL": "Citizen grievance appeal requesting officer re-verification",
    "DCS_PENDING": "Digital Crop Survey verification is pending for this land record",
    "DCS_DISPUTED": "Digital Crop Survey record for this land requires officer resolution",
    "UNKNOWN_KHASRA": "Khasra or survey number not provided; revenue land record lookup required",
    "VERIFICATION_NEEDED": "Manual verification of submitted land and crop details required",
}

_REJECTION_REASON_ENGLISH: Final[dict[RejectionReasonCode, str]] = {
    RejectionReasonCode.LAND_RECORD_NOT_FOUND: (
        "This parcel number was not found under the stated district in AgriStack land records."
    ),
    RejectionReasonCode.INELIGIBLE_CROP_TYPE: (
        "The stated crop was not found on this parcel in the seasonal Digital Crop Survey."
    ),
    RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON: (
        "An approved relief claim is already registered for this mobile number in the active "
        "season (limit: 1 claim per season)."
    ),
    RejectionReasonCode.IDENTITY_NOT_VERIFIED: (
        "This mobile number is not linked to a verified Farmer Registry profile. "
        "Please link your mobile at the nearest CSC or agriculture office."
    ),
    RejectionReasonCode.POLICY_EXCLUSION: (
        "This district or crop is not covered under the active seasonal relief notification."
    ),
    RejectionReasonCode.INELIGIBLE_LAND_SIZE: (
        "The recorded landholding size falls outside the eligible relief scheme limits."
    ),
    RejectionReasonCode.ADVERSARIAL_ATTEMPT: (
        "The submitted message could not be validated automatically."
    ),
    RejectionReasonCode.OTHER: (
        "Eligibility criteria for the active seasonal relief scheme were not met."
    ),
}

_REJECTION_REASON_HINDI: Final[dict[RejectionReasonCode, str]] = {
    RejectionReasonCode.LAND_RECORD_NOT_FOUND: (
        "इस जिले के एग्रीस्टैक भूमि रिकॉर्ड में यह खसरा / सर्वे नंबर नहीं मिला।"
    ),
    RejectionReasonCode.INELIGIBLE_CROP_TYPE: (
        "इस भूमि के खरीफ 2026 डिजिटल फसल सर्वेक्षण में यह फसल दर्ज नहीं है।"
    ),
    RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON: (
        "इस सीजन में इस पंजीकृत मोबाइल नंबर से एक स्वीकृत आवेदन पहले से दर्ज है (प्रति सीजन 1 दावा मान्य)।"
    ),
    RejectionReasonCode.IDENTITY_NOT_VERIFIED: (
        "यह मोबाइल नंबर सत्यापित किसान रजिस्ट्री से जुड़ा नहीं है। "
        "कृपया नजदीकी सीएससी या कृषि केंद्र से मोबाइल लिंक कराएं।"
    ),
    RejectionReasonCode.POLICY_EXCLUSION: (
        "यह जिला या फसल वर्तमान सीजन की राहत अधिसूचना में शामिल नहीं है।"
    ),
    RejectionReasonCode.INELIGIBLE_LAND_SIZE: (
        "भूमि का क्षेत्रफल इस राहत योजना की पात्रता सीमा से बाहर है।"
    ),
    RejectionReasonCode.ADVERSARIAL_ATTEMPT: "आपका संदेश समझ नहीं आया।",
    RejectionReasonCode.OTHER: "वर्तमान राहत योजना की पात्रता शर्तें पूरी नहीं हुईं।",
}

_REJECTION_REASON_COMPACT: Final[dict[RejectionReasonCode, str]] = {
    RejectionReasonCode.LAND_RECORD_NOT_FOUND: "Khasra/Survey not found in land records",
    RejectionReasonCode.INELIGIBLE_CROP_TYPE: "Crop not recorded on plot in crop survey",
    RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON: "Already claimed this season (1/season)",
    RejectionReasonCode.IDENTITY_NOT_VERIFIED: "Mobile not linked to Farmer Registry",
    RejectionReasonCode.POLICY_EXCLUSION: "District/crop outside active relief notice",
    RejectionReasonCode.INELIGIBLE_LAND_SIZE: "Land size outside eligible limit",
    RejectionReasonCode.ADVERSARIAL_ATTEMPT: "Message format not recognized",
    RejectionReasonCode.OTHER: "Scheme eligibility criteria not met",
}

_REJECTION_REASON_COMPACT_HINGLISH: Final[dict[RejectionReasonCode, str]] = {
    RejectionReasonCode.LAND_RECORD_NOT_FOUND: "Bhumi record me Khasra/Survey nahi mila",
    RejectionReasonCode.INELIGIBLE_CROP_TYPE: "Fasal survey me yeh fasal darj nahi",
    RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON: "Is season me 1 dawa pehle se manzur hai",
    RejectionReasonCode.IDENTITY_NOT_VERIFIED: "Mobile kisan registry se link nahi hai",
    RejectionReasonCode.POLICY_EXCLUSION: "Zila ya fasal is yojana me shamil nahi",
    RejectionReasonCode.INELIGIBLE_LAND_SIZE: "Bhumi kshetrafal yojana seema se bahar",
    RejectionReasonCode.ADVERSARIAL_ATTEMPT: "Sandesh samajh nahi aaya",
    RejectionReasonCode.OTHER: "Yojana patrata sharten puri nahi hui",
}


class MultichannelNotificationService:
    """Outbound notification engine adapting messages and coordinating multi-channel delivery.

    Renders channel-specific message formats and dispatches them to configured carrier
    connectors:
    - WhatsApp: Renders localized Markdown cards with village, area, SDRF basis, and CTAs.
    - IVR Voice: Formats pure spoken Devanagari Hindi / natural English with spoken digits.
    - USSD & SMS: Generates bilingual Hinglish/English strings strictly <= 160 characters.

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
        """Initializes multi-channel notification delivery service with injected dependencies."""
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
        """Prepares the channel-formatted notification payload and dispatches it via connector."""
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
        """Prepares and dispatches notification through the appropriate edge connector."""
        _, transmission_ack = await self.prepare_and_dispatch_notification(request)
        return transmission_ack

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    async def _prepare_notification(
        self, request: NotificationRequestPayload
    ) -> OutboundNotificationPayload:
        """Prepares channel-adapted OutboundNotificationPayload with synthesized audio if voice."""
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
        else:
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
        """Dispatches outbound payload to the appropriate channel connector."""
        if payload.channel_type == ChannelType.WHATSAPP:
            return await self._whatsapp_connector.send_outbound_notification(payload)
        if payload.channel_type == ChannelType.IVR_VOICE:
            return await self._ivr_connector.send_outbound_notification(payload)
        if payload.channel_type == ChannelType.USSD:
            return await self._ussd_connector.send_outbound_notification(payload)
        return await self._sms_connector.send_outbound_notification(payload)

    def _format_rich_card(self, request: NotificationRequestPayload) -> str:
        """Formats WhatsApp markdown cards in user's language plus English when non-English."""
        if not request.language_locale.is_hindi:
            return self._format_single_language_whatsapp_card(request, is_hindi=False)

        hindi_card = self._format_single_language_whatsapp_card(request, is_hindi=True)
        english_card = self._format_single_language_whatsapp_card(request, is_hindi=False)
        return f"{hindi_card}\n\n──────────\n{english_card}"

    def _format_single_language_whatsapp_card(
        self,
        request: NotificationRequestPayload,
        *,
        is_hindi: bool,
    ) -> str:
        """Formats a complete single-language WhatsApp card with optional multi-claim history."""
        if request.governance_action.is_approval:
            primary_card = self._format_whatsapp_approval_card(request, is_hindi=is_hindi)
        elif request.governance_action.is_review:
            primary_card = self._format_whatsapp_review_card(request, is_hindi=is_hindi)
        elif request.governance_action.is_rejection:
            primary_card = self._format_whatsapp_rejection_card(request, is_hindi=is_hindi)
        else:
            return self._format_whatsapp_inquiry_or_reprompt(request, is_hindi=is_hindi)

        if request.is_status_check and request.additional_claim_records:
            extra_section = self._format_whatsapp_additional_claims_section(
                request.additional_claim_records,
                is_hindi=is_hindi,
            )
            return f"{primary_card}\n\n{extra_section}"
        return primary_card

    def _format_spoken_voice_text(self, request: NotificationRequestPayload) -> str:
        """Formats pure spoken Hindi (Devanagari) or English text for IVR TTS synthesis."""
        is_hindi = request.language_locale.is_hindi
        if request.governance_action.is_approval:
            return self._format_ivr_approval_text(request, is_hindi=is_hindi)
        if request.governance_action.is_review:
            return self._format_ivr_review_text(request, is_hindi=is_hindi)
        if request.governance_action.is_rejection:
            return self._format_ivr_rejection_text(request, is_hindi=is_hindi)
        return self._format_ivr_inquiry_or_reprompt(request, is_hindi=is_hindi)

    def _format_plain_text(self, request: NotificationRequestPayload) -> str:
        """Formats compact channel-specific plain text strictly <= 160 chars for SMS and USSD."""
        is_ussd = request.channel_type == ChannelType.USSD
        is_hindi = request.language_locale.is_hindi
        if request.governance_action.is_approval:
            message = self._format_plain_text_approval(request, is_ussd=is_ussd, is_hindi=is_hindi)
        elif request.governance_action.is_review:
            message = self._format_plain_text_review(request, is_ussd=is_ussd, is_hindi=is_hindi)
        elif request.governance_action.is_rejection:
            message = self._format_plain_text_rejection(request, is_ussd=is_ussd, is_hindi=is_hindi)
        else:
            message = self._format_plain_text_inquiry_or_reprompt(
                request, is_ussd=is_ussd, is_hindi=is_hindi
            )
        return message[:MAX_USSD_CHARACTERS]

    # -------------------------------------------------------------------------
    # WhatsApp Card Formatters
    # -------------------------------------------------------------------------

    def _format_whatsapp_approval_card(
        self,
        request: NotificationRequestPayload,
        *,
        is_hindi: bool,
    ) -> str:
        """Formats localized WhatsApp approval, status-check, or bank-failure card."""
        amount_display = self._format_amount_basis(request, is_hindi=is_hindi)
        dpi_summary_block = self._format_dpi_verification_block(request, is_hindi=is_hindi)
        farmer_line = self._format_farmer_identity_line(request, is_hindi=is_hindi)
        amount_label = "स्वीकृत राहत राशि (SDRF नियम)" if is_hindi else "Approved Relief (SDRF Norm)"
        txn_label = "संदर्भ संख्या" if is_hindi else "Transaction Reference"

        if request.disbursement_status == DisbursementStatus.FAILED:
            helpline = get_helpline_number()
            if is_hindi:
                return (
                    "⚠️ *भुगतान रुका हुआ है — बैंक खाता जांचें*\n\n"
                    "आपका फसल राहत आवेदन स्वीकृत है (राशि सुरक्षित है), लेकिन बैंक खाते में "
                    "आधार-डीबीटी लिंकिंग न होने या खाता निष्क्रिय होने के कारण भुगतान रुक गया है।\n\n"
                    f"{farmer_line}"
                    f"{dpi_summary_block}"
                    f"• *{amount_label}:* {amount_display}\n"
                    f"• *{txn_label}:* `{request.disbursement_txn_id}`\n"
                    "• *भुगतान स्थिति:* बैंक ट्रांसफ़र *विफल*\n\n"
                    "• *अगला कदम:* अपनी बैंक शाखा जाकर खाते में आधार-डीबीटी लिंकिंग व KYC "
                    "चालू कराएं। अपडेट होने पर PFMS पुनः प्रयास करेगा; सहायता हेतु नजदीकी CSC / "
                    f"कृषि कार्यालय या हेल्पलाइन *{helpline}* पर संपर्क करें।"
                )
            return (
                "⚠️ *AgriStack Payment Action Needed (Bank Transfer Failed)*\n\n"
                "Your relief claim is approved (funds are reserved), but bank transfer "
                "*FAILED* due to inactive Aadhaar-DBT seeding or bank KYC/account status.\n\n"
                f"{farmer_line}"
                f"{dpi_summary_block}"
                f"• *{amount_label}:* {amount_display}\n"
                f"• *{txn_label}:* `{request.disbursement_txn_id}`\n"
                "• *Status:* Bank credit *FAILED*\n\n"
                "• *Next Step:* Visit your bank branch to verify NPCI Aadhaar-DBT seeding & KYC. "
                "Once updated, PFMS will re-queue payment; contact your District Agriculture "
                f"Office/CSC or helpline {helpline} with this reference for assistance."
            )

        settlement_footer = self._format_whatsapp_settlement_footer(
            disbursement_status=request.disbursement_status,
            is_hindi=is_hindi,
        )
        if is_hindi:
            header = (
                "🔍 *आवेदन स्टेटस — स्वीकृत*\n\n"
                if request.is_status_check
                else "🌾 *एग्रीस्टैक फसल राहत स्वीकृति*\n\n"
            )
            intro = (
                "आपके आवेदन की वर्तमान स्थिति *स्वीकृत* है।\n\n"
                if request.is_status_check
                else "आपका फसल राहत आवेदन *स्वीकृत* हो गया है।\n\n"
            )
            return (
                f"{header}"
                f"{intro}"
                f"{farmer_line}"
                f"{dpi_summary_block}"
                f"• *{amount_label}:* {amount_display}\n"
                f"• *{txn_label}:* `{request.disbursement_txn_id}`\n"
                f"{settlement_footer}"
            )

        header_en = (
            "🔍 *AgriStack Claim Status — Approved*\n\n"
            if request.is_status_check
            else "🌾 *AgriStack Crop Relief Confirmation*\n\n"
        )
        intro_en = (
            "Your crop loss relief claim is *APPROVED*.\n\n"
            if request.is_status_check
            else "Your crop loss relief claim has been *APPROVED*.\n\n"
        )
        return (
            f"{header_en}"
            f"{intro_en}"
            f"{farmer_line}"
            f"{dpi_summary_block}"
            f"• *{amount_label}:* {amount_display}\n"
            f"• *{txn_label}:* `{request.disbursement_txn_id}`\n"
            f"{settlement_footer}"
        )

    def _format_whatsapp_review_card(
        self,
        request: NotificationRequestPayload,
        *,
        is_hindi: bool,
    ) -> str:
        """Formats localized officer-review, grievance-appeal, or calm invalid-input card."""
        helpline = get_helpline_number()
        if request.is_security_block:
            if is_hindi:
                return (
                    "ℹ️ *संदेश मान्य प्रारूप में नहीं है*\n\n"
                    "माफ़ कीजिए, यह संदेश पढ़ा नहीं जा सका। कृपया केवल सामान्य टेक्स्ट या "
                    "🎤 वॉइस नोट में अपना विवरण भेजें।\n\n"
                    "• *1* — नया आवेदन\n"
                    "• *2* — आवेदन का स्टेटस जानें\n"
                    "• *3* — अपील दर्ज करें\n"
                    f"• सहायता हेतु टोल-फ्री *{helpline}* पर कॉल करें।"
                )
            return (
                "ℹ️ *AgriStack — Message Not Recognized*\n\n"
                "Sorry, we could not read that message format. Please send plain text or a "
                "voice note with your claim details.\n\n"
                "• *1* — Apply for crop loss relief\n"
                "• *2* — Check claim status\n"
                "• *3* — File an appeal\n"
                f"• Call toll-free {helpline} for assisted help."
            )

        parcel_line = self._format_partial_parcel_line(request, is_hindi=is_hindi)
        reason_line = self._format_escalation_reason_line(request, is_hindi=is_hindi)
        case_label = "केस संदर्भ संख्या" if is_hindi else "Case Reference"

        if request.is_appeal_submission:
            is_mh = bool(
                request.verified_district
                and request.verified_district.strip().lower() in _MAHARASHTRA_DISTRICTS
            )
            doc_hi = "7/12 (सातबारा) उतारा" if is_mh else "जमाबंदी / खतौनी"
            doc_en = "7/12 (Satbara) land extract" if is_mh else "Jamabandi / Khatauni extract"
            if is_hindi:
                return (
                    "⚖️ *अपील दर्ज की गई*\n\n"
                    "आपके अस्वीकृत दावे पर अपील जिला कृषि अधिकारी के पास पुनः सत्यापन हेतु "
                    "भेज दी गई है (अनुमानित समय: 2–3 कार्यदिवस)।\n\n"
                    f"{parcel_line}"
                    f"• *{case_label}:* `{request.escalation_case_id}`\n"
                    f"• *दस्तावेज़ सुझाव:* अधिकारी के संपर्क करने पर {doc_hi} तैयार रखें।\n"
                    "• *अगला कदम:* अपील का स्टेटस देखने के लिए कभी भी *2* भेजें।"
                )
            return (
                "⚖️ *AgriStack Grievance Appeal Logged*\n\n"
                "Your appeal has been forwarded to the District Agricultural Officer for "
                "re-verification (typical review time: 2–3 working days).\n\n"
                f"{parcel_line}"
                f"• *{case_label}:* `{request.escalation_case_id}`\n"
                f"• *Document Tip:* Keep your {doc_en} handy if contacted.\n"
                "• *Next Step:* Reply *2* anytime to check your appeal status."
            )

        if request.is_status_check:
            return (
                "🔍 *आवेदन स्टेटस — अधिकारी जांच में*\n\n"
                "आपका आवेदन वर्तमान में जिला कृषि अधिकारी की जांच में है "
                "(अनुमानित समय: 2–3 कार्यदिवस)।\n\n"
                f"{parcel_line}"
                f"{reason_line}"
                f"• *{case_label}:* `{request.escalation_case_id}`\n"
                "• *अगला कदम:* अपडेट जानने हेतु बाद में पुनः *2* भेजें।"
                if is_hindi
                else "🔍 *AgriStack Claim Status — Under Officer Review*\n\n"
                "Your application is currently under review by the District Agricultural "
                "Officer (typical review time: 2–3 working days).\n\n"
                f"{parcel_line}"
                f"{reason_line}"
                f"• *{case_label}:* `{request.escalation_case_id}`\n"
                "• *Next Step:* Reply *2* again later for an updated decision."
            )

        return (
            "📋 *अधिकारी जांच हेतु भेजा गया*\n\n"
            "आपका आवेदन जिला कृषि अधिकारी के पास सत्यापन हेतु भेजा गया है "
            "(अनुमानित समय: 2–3 कार्यदिवस)।\n\n"
            f"{parcel_line}"
            f"{reason_line}"
            f"• *{case_label}:* `{request.escalation_case_id}`\n"
            "• *अगला कदम:* जांच का स्टेटस देखने के लिए कभी भी *2* भेजें।"
            if is_hindi
            else "📋 *AgriStack Officer Verification*\n\n"
            "Your application has been sent to the District Agricultural Officer "
            "for verification (typical review time: 2–3 working days).\n\n"
            f"{parcel_line}"
            f"{reason_line}"
            f"• *{case_label}:* `{request.escalation_case_id}`\n"
            "• *Next Step:* Reply *2* anytime to check your review status."
        )

    def _format_whatsapp_rejection_card(
        self,
        request: NotificationRequestPayload,
        *,
        is_hindi: bool,
    ) -> str:
        """Formats plain-language localized rejection card with non-contradictory CTAs."""
        helpline = get_helpline_number()
        reason_code = request.rejection_reason or RejectionReasonCode.OTHER
        parcel_line = self._format_partial_parcel_line(request, is_hindi=is_hindi)

        parcel_term_hi = self._parcel_term_for_district(request.verified_district, is_hindi=True)
        parcel_term_en = self._parcel_term_for_district(request.verified_district, is_hindi=False)
        parcel_phrase_hi = parcel_term_hi if "नंबर" in parcel_term_hi else f"{parcel_term_hi} नंबर"

        is_duplicate = reason_code == RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON
        if is_hindi:
            hindi_reason = self._format_localized_rejection_reason(
                reason_code,
                district=request.verified_district,
                is_hindi=True,
            )
            next_step = self._format_whatsapp_rejection_cta(
                reason_code=reason_code,
                parcel_label=parcel_phrase_hi,
                helpline=helpline,
                is_hindi=True,
            )
            header_hi = (
                "ℹ️ *आपका राहत आवेदन पहले से स्वीकृत है*\n\n"
                if is_duplicate
                else "❌ *आवेदन स्वीकृत नहीं हो सका*\n\n"
            )
            return (
                f"{header_hi}{parcel_line}• *विवरण:* {hindi_reason}\n\n{next_step}"
                if is_duplicate
                else f"{header_hi}{parcel_line}• *कारण:* {hindi_reason}\n\n{next_step}"
            )

        english_reason = self._format_localized_rejection_reason(
            reason_code,
            district=request.verified_district,
            is_hindi=False,
        )
        next_step_en = self._format_whatsapp_rejection_cta(
            reason_code=reason_code,
            parcel_label=parcel_term_en,
            helpline=helpline,
            is_hindi=False,
        )
        if is_duplicate:
            return (
                "ℹ️ *AgriStack — Relief Claim Already Approved*\n\n"
                f"{parcel_line}"
                f"• *Details:* {english_reason}\n\n"
                f"{next_step_en}"
            )
        return (
            "❌ *AgriStack — Claim Not Approved*\n\n"
            "Your relief application could not be approved at this time.\n\n"
            f"{parcel_line}"
            f"• *Reason:* {english_reason}\n\n"
            f"{next_step_en}"
        )

    @staticmethod
    def _format_whatsapp_rejection_cta(
        *,
        reason_code: RejectionReasonCode,
        parcel_label: str,
        helpline: str,
        is_hindi: bool,
    ) -> str:
        """Builds targeted single-field retry + start-over CTAs tailored to rejection reason."""
        if reason_code == RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON:
            if is_hindi:
                return (
                    "• अपने स्वीकृत भुगतान का स्टेटस देखने हेतु *2* भेजें।\n"
                    "• यदि साझा फ़ोन से किसी अन्य परिवार सदस्य का आवेदन करना है, "
                    f"तो नजदीकी सीएससी / कृषि केंद्र जाएं या सहायता डेस्क *{helpline}* पर कॉल करें।"
                )
            return (
                "• Reply *2* to view your approved payout.\n"
                "• If applying for another family member on a shared phone, visit your nearest "
                f"CSC / Agriculture Office or call the assisted desk at {helpline}."
            )

        is_survey = "सर्वे" in parcel_label or "Survey" in parcel_label
        example_hi = "`124/2A`" if is_survey else "`104/2` या `45/1B`"
        example_en = "`124/2A`" if is_survey else "`104/2` or `45/1B`"

        if is_hindi:
            if reason_code == RejectionReasonCode.LAND_RECORD_NOT_FOUND:
                fix_line = (
                    f"• केवल सही *{parcel_label}* (जैसे {example_hi}) या सही *जिला* भेजें "
                    "— बाकी विवरण सुरक्षित है।\n"
                )
            elif reason_code == RejectionReasonCode.INELIGIBLE_CROP_TYPE:
                fix_line = (
                    "• केवल सही *फसल का नाम* (जैसे धान/चावल, कपास, प्याज़) भेजें "
                    f"— आपका जिला व {parcel_label} सुरक्षित है।\n"
                )
            elif reason_code == RejectionReasonCode.POLICY_EXCLUSION:
                fix_line = (
                    "• केवल सही *जिला* (जैसे संगरूर, करनाल, पुणे) या *फसल का नाम* भेजें "
                    "— बाकी विवरण सुरक्षित है।\n"
                )
            else:
                fix_line = ""
            return (
                f"{fix_line}"
                "• शुरू से नया आवेदन हेतु *1* (या *नया*) भेजें।\n"
                "• अपील दर्ज करने हेतु *3* भेजें।\n"
                f"• सहायता के लिए टोल-फ्री *{helpline}* पर कॉल करें।"
            )

        if reason_code == RejectionReasonCode.LAND_RECORD_NOT_FOUND:
            fix_en = (
                f"• Reply with just the corrected *{parcel_label}* (e.g. {example_en}) "
                "or *District* — your other details are saved.\n"
            )
        elif reason_code == RejectionReasonCode.INELIGIBLE_CROP_TYPE:
            fix_en = (
                "• Reply with just the corrected *crop name* (e.g. Paddy/Rice, Cotton, Onion) — "
                f"your district & {parcel_label} are saved.\n"
            )
        elif reason_code == RejectionReasonCode.POLICY_EXCLUSION:
            fix_en = (
                "• Reply with just the corrected *District* (e.g. Sangrur, Karnal, Pune) "
                "or *crop name* — your other details are saved.\n"
            )
        else:
            fix_en = ""
        return (
            f"{fix_en}"
            "• Reply *1* (or *restart*) to start over from scratch.\n"
            "• Reply *3* to file an appeal.\n"
            f"• Call toll-free {helpline} for assisted help."
        )

    def _format_whatsapp_inquiry_or_reprompt(
        self,
        request: NotificationRequestPayload,
        *,
        is_hindi: bool,
    ) -> str:
        """Formats WhatsApp greetings, polite closings, empty status/appeal, or slot prompts."""
        if request.is_polite_closing:
            return self._format_whatsapp_polite_closing(is_hindi=is_hindi)
        if request.is_greeting_menu:
            return self._format_whatsapp_greeting_menu(is_hindi=is_hindi)
        if request.is_no_active_claim_status:
            return self._format_whatsapp_no_active_claim(
                season=request.verified_season,
                masked_mobile=request.masked_mobile_number,
                is_hindi=is_hindi,
            )
        if request.is_no_claim_to_appeal:
            return self._format_whatsapp_no_claim_to_appeal(
                season=request.verified_season,
                masked_mobile=request.masked_mobile_number,
                is_hindi=is_hindi,
            )

        entity_label = self._format_entity_label(
            request.missing_entity,
            district=request.verified_district,
            is_hindi=False,
        )
        hindi_entity_label = self._format_entity_label(
            request.missing_entity,
            district=request.verified_district,
            is_hindi=True,
        )
        possessive_hi = "अपनी" if request.missing_entity in _HINDI_FEMININE_ENTITIES else "अपना"
        retry_prefix_hi = (
            "माफ़ कीजिए, पिछला उत्तर समझ नहीं आया। "
            if is_hindi and request.previous_input_unrecognized
            else ""
        )
        retry_prefix_en = (
            "Sorry, we didn't recognize that entry. " if request.previous_input_unrecognized else ""
        )
        clarification_hint = self._format_entity_clarification_hint(
            missing_entity=request.missing_entity,
            district=request.verified_district,
            season=request.verified_season,
            is_hindi=is_hindi,
        )
        captured_line = self._format_partial_parcel_line(request, is_hindi=is_hindi)
        captured_block = f"{captured_line}\n" if captured_line else ""
        restart_tip_hi = (
            "\n_(शुरू से नया आवेदन करने हेतु *नया* या *restart* लिखें।)_" if captured_line else ""
        )
        restart_tip_en = (
            "\n_(Reply *restart* anytime to start over from scratch.)_" if captured_line else ""
        )
        restart_banner_hi = (
            "🔄 _पिछला विवरण हटा दिया गया है — आइए शुरू से नया आवेदन करें।_\n\n"
            if request.is_fresh_restart
            else ""
        )
        restart_banner_en = (
            "🔄 _Previous entries cleared — let's start a fresh application._\n\n"
            if request.is_fresh_restart
            else ""
        )
        if is_hindi:
            header_hi = (
                "ℹ️ *अतिरिक्त जानकारी आवश्यक*\n\n"
                if request.previous_input_unrecognized
                else "🌾 *फसल राहत आवेदन*\n\n"
            )
            prompt_hi = (
                f"{retry_prefix_hi}कृपया आगे बढ़ने के लिए "
                f"{possessive_hi} *{hindi_entity_label}* बताएं।\n\n"
            )
            return (
                f"{header_hi}"
                f"{restart_banner_hi}"
                f"{captured_block}"
                f"{prompt_hi}"
                f"{clarification_hint}"
                "कृपया नीचे लिखकर या 🎤 वॉइस नोट बोलकर उत्तर भेजें।"
                f"{restart_tip_hi}"
            )
        header_en = (
            "ℹ️ *AgriStack Clarification Needed*\n\n"
            if request.previous_input_unrecognized
            else "🌾 *AgriStack Crop Relief Application*\n\n"
        )
        return (
            f"{header_en}"
            f"{restart_banner_en}"
            f"{captured_block}"
            f"{retry_prefix_en}Please provide your *{entity_label}* to proceed with your claim.\n\n"
            f"{clarification_hint}"
            "Reply directly by text or 🎤 voice note with the requested details."
            f"{restart_tip_en}"
        )

    # -------------------------------------------------------------------------
    # IVR Voice TTS Formatters (Pure Devanagari Hindi / Natural English)
    # -------------------------------------------------------------------------

    def _format_ivr_approval_text(
        self,
        request: NotificationRequestPayload,
        *,
        is_hindi: bool,
    ) -> str:
        """Formats natural spoken IVR approval with village, area, timeline & spaced digits."""
        amount_inr = int(round(request.approved_amount or _DEFAULT_APPROVAL_AMOUNT_INR))
        citizen_survey = self._format_citizen_survey_number(request.verified_survey_number)
        spoken_ref = self._format_spoken_reference_id(request.disbursement_txn_id)
        parcel_term_hi = self._parcel_term_for_district(request.verified_district, is_hindi=True)
        parcel_term_en = self._parcel_term_for_district(request.verified_district, is_hindi=False)

        if is_hindi:
            spoken_district = self._to_spoken_devanagari(request.verified_district)
            spoken_crop = self._to_spoken_devanagari(request.verified_crop_name)
            spoken_survey = self._to_spoken_survey_hindi(citizen_survey)
            village_phrase = self._format_spoken_village_hindi(request.verified_village)
            area_phrase = (
                f"{request.verified_land_area_ha:g} हेक्टेयर सिंचित भूमि के लिए "
                if request.verified_land_area_ha
                else ""
            )
            parcel_prefix = (
                f"आपके पंजीकृत मोबाइल नंबर से {village_phrase}{spoken_district} जिले में "
                f"{spoken_crop} की फसल, {parcel_term_hi} {spoken_survey} की पुष्टि हो गई है। "
                if spoken_district and spoken_crop and spoken_survey
                else ""
            )
            return (
                f"{parcel_prefix}आपका फसल राहत आवेदन मंजूर हो गया है। "
                f"एस डी आर एफ नियम के अनुसार {area_phrase}{amount_inr} रुपये 2 से 3 कार्यदिवसों में "
                "आपके आधार से जुड़े बैंक खाते में भेजे जा रहे हैं। "
                f"आपका संदर्भ नंबर है {spoken_ref}, जो एस एम एस द्वारा भी भेजा गया है।"
            )

        spoken_survey_en = self._to_spoken_survey_english(citizen_survey)
        village_prefix_en = (
            f"village {request.verified_village}, " if request.verified_village else ""
        )
        area_phrase_en = (
            f" for {request.verified_land_area_ha:g} hectares under MHA SDRF irrigated norms"
            if request.verified_land_area_ha
            else ""
        )
        parcel_prefix_en = (
            f"Verified {parcel_term_en} {spoken_survey_en} for {request.verified_crop_name} in "
            f"{village_prefix_en}{request.verified_district} via your registered mobile number. "
            if request.verified_district and request.verified_crop_name and spoken_survey_en
            else ""
        )
        return (
            f"{parcel_prefix_en}Your crop loss relief claim is approved for {amount_inr} rupees"
            f"{area_phrase_en}, being credited to your Aadhaar-linked bank account within 2 to 3 "
            f"working days. Your reference number is {spoken_ref}, also sent by SMS."
        )

    def _format_ivr_review_text(
        self,
        request: NotificationRequestPayload,
        *,
        is_hindi: bool,
    ) -> str:
        """Formats spoken IVR officer-review confirmation with read-back, reason & spaced digits."""
        citizen_survey = self._format_citizen_survey_number(request.verified_survey_number)
        spoken_case = self._format_spoken_reference_id(request.escalation_case_id)
        parcel_term_hi = self._parcel_term_for_district(request.verified_district, is_hindi=True)
        parcel_term_en = self._parcel_term_for_district(request.verified_district, is_hindi=False)

        if is_hindi:
            spoken_district = self._to_spoken_devanagari(request.verified_district)
            spoken_crop = self._to_spoken_devanagari(request.verified_crop_name)
            spoken_survey = self._to_spoken_survey_hindi(citizen_survey)
            survey_part = f", {parcel_term_hi} {spoken_survey}" if spoken_survey else ""
            detail_prefix = (
                f"{spoken_district} जिले में {spoken_crop} की फसल{survey_part} का विवरण दर्ज हुआ। "
                if spoken_district and spoken_crop
                else ""
            )
            reason_hi = _ESCALATION_REASON_HINDI.get(request.escalation_reason_hint or "", "")
            reason_sentence = f"क्योंकि {reason_hi}, " if reason_hi else ""
            return (
                f"{detail_prefix}{reason_sentence}"
                "आपका आवेदन जिला कृषि अधिकारी के पास सत्यापन के लिए भेजा गया है। "
                "जांच में 2 से 3 कार्यदिवस लगते हैं। "
                f"आपका केस नंबर है {spoken_case}, जो एस एम एस द्वारा भी भेजा गया है।"
            )

        spoken_survey_en = self._to_spoken_survey_english(citizen_survey)
        survey_part_en = f", {parcel_term_en} {spoken_survey_en}" if spoken_survey_en else ""
        detail_prefix_en = (
            f"Recorded {request.verified_crop_name} in {request.verified_district}"
            f"{survey_part_en}. "
            if request.verified_district and request.verified_crop_name
            else ""
        )
        reason_en = _ESCALATION_REASON_ENGLISH.get(request.escalation_reason_hint or "", "")
        reason_clause_en = f"{reason_en}. " if reason_en else ""
        return (
            f"{detail_prefix_en}{reason_clause_en}"
            "Your application is forwarded to the District Agricultural Officer for review, "
            "typically completed within 2 to 3 working days. "
            f"Your case reference is {spoken_case}, also sent by SMS. "
            "Call back anytime and ask for claim status."
        )

    def _format_ivr_rejection_text(
        self,
        request: NotificationRequestPayload,
        *,
        is_hindi: bool,
    ) -> str:
        """Formats voice-native spoken IVR rejection with ASR read-back and zero channel leaks."""
        reason_code = request.rejection_reason or RejectionReasonCode.OTHER
        citizen_survey = self._format_citizen_survey_number(request.verified_survey_number)
        parcel_term_hi = self._parcel_term_for_district(request.verified_district, is_hindi=True)
        parcel_term_en = self._parcel_term_for_district(request.verified_district, is_hindi=False)

        if is_hindi:
            spoken_district = self._to_spoken_devanagari(request.verified_district)
            spoken_crop = self._to_spoken_devanagari(request.verified_crop_name)
            spoken_survey = self._to_spoken_survey_hindi(citizen_survey)
            readback = (
                f"हमें {spoken_district} जिले में {spoken_crop} की फसल, "
                f"{parcel_term_hi} {spoken_survey} की जानकारी मिली। "
                if spoken_district and spoken_crop and spoken_survey
                else ""
            )
            hindi_reason = self._format_localized_rejection_reason(
                reason_code,
                district=request.verified_district,
                is_hindi=True,
            )
            if reason_code == RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON:
                voice_next_step = "अपने स्वीकृत भुगतान का स्टेटस सुनने के लिए 'स्टेटस' बोलें।"
            elif reason_code == RejectionReasonCode.INELIGIBLE_CROP_TYPE:
                voice_next_step = (
                    "केवल सही फसल का नाम बोलें, शुरू से शुरू करने हेतु 'नया आवेदन' बोलें, "
                    "या अधिकारी समीक्षा हेतु 'अपील' बोलें।"
                )
            elif reason_code == RejectionReasonCode.POLICY_EXCLUSION:
                voice_next_step = (
                    "केवल सही जिला या फसल का नाम बोलें, शुरू से शुरू करने हेतु 'नया आवेदन' बोलें, "
                    "या अधिकारी समीक्षा हेतु 'अपील' बोलें।"
                )
            else:
                spoken_example_hi = (
                    "124 बटा 2 ए" if "सर्वे" in parcel_term_hi else "104 बटा 2 या 45 बटा 1 बी"
                )
                voice_next_step = (
                    f"केवल सही {parcel_term_hi} (जैसे {spoken_example_hi}) या जिला बोलें, "
                    "शुरू से शुरू करने हेतु 'नया आवेदन' बोलें, या अधिकारी समीक्षा हेतु 'अपील' बोलें।"
                )
            return (
                f"{readback}माफ़ कीजिए, आपका आवेदन अभी मंजूर नहीं हो सका, "
                f"क्योंकि {hindi_reason} {voice_next_step}"
            )

        spoken_survey_en = self._to_spoken_survey_english(citizen_survey)
        readback_en = (
            f"We heard {request.verified_crop_name} in {request.verified_district}, "
            f"{parcel_term_en} {spoken_survey_en}. "
            if request.verified_district and request.verified_crop_name and spoken_survey_en
            else ""
        )
        english_reason = self._format_localized_rejection_reason(
            reason_code,
            district=request.verified_district,
            is_hindi=False,
        )
        if reason_code == RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON:
            voice_next_step_en = "Say 'status' to hear details of your approved payout."
        elif reason_code == RejectionReasonCode.INELIGIBLE_CROP_TYPE:
            voice_next_step_en = (
                "Please speak just the corrected crop name, say 'start over' for a fresh "
                "application, or say 'appeal' for District Agricultural Officer review."
            )
        elif reason_code == RejectionReasonCode.POLICY_EXCLUSION:
            voice_next_step_en = (
                "Please speak just the corrected district or crop name, say 'start over' for a "
                "fresh application, or say 'appeal' for District Agricultural Officer review."
            )
        else:
            spoken_example_en = (
                "124 slash 2 A" if parcel_term_en == "Survey No." else "104 slash 2 or 45 slash 1 B"
            )
            voice_next_step_en = (
                f"Please speak just the corrected {parcel_term_en} "
                f"(for example {spoken_example_en}) or district, say 'start over' for a fresh "
                "application, or say 'appeal' for District Agricultural Officer review."
            )
        return (
            f"{readback_en}Your application could not be approved at this time. "
            f"{english_reason} {voice_next_step_en}"
        )

    def _format_ivr_inquiry_or_reprompt(
        self,
        request: NotificationRequestPayload,
        *,
        is_hindi: bool,
    ) -> str:
        """Formats spoken IVR greetings (with DTMF fallback), empty status/appeal, or prompts."""
        if request.is_polite_closing:
            return (
                "आपकी सहायता करके खुशी हुई! किसी भी सहायता के लिए दोबारा कॉल करें। नमस्ते!"
                if is_hindi
                else "Glad to help! Call us anytime for crop relief assistance. Goodbye."
            )
        if request.is_greeting_menu:
            return (
                "नमस्ते! एग्रीस्टैक किसान सहायता में आपका स्वागत है। "
                "फसल राहत आवेदन के लिए अपना जिला, फसल और खसरा या सर्वे नंबर बोलें, "
                "स्टेटस पूछें, या कीपैड पर 1 आवेदन और 2 स्टेटस के लिए दबाएं।"
                if is_hindi
                else "Welcome to AgriStack Citizen Helpline. Speak your district, crop name, "
                "and parcel number to apply, ask for status, or press 1 to apply and 2 for status."
            )
        if request.is_no_active_claim_status:
            spoken_tail = self._format_spoken_mobile_tail(request.masked_mobile_number)
            mobile_hi = (
                f"अंतिम 4 अंक {spoken_tail} वाले पंजीकृत मोबाइल नंबर"
                if spoken_tail
                else "इस पंजीकृत मोबाइल नंबर"
            )
            mobile_en = (
                f"registered mobile number ending in {spoken_tail}"
                if spoken_tail
                else "this registered mobile number"
            )
            return (
                f"{mobile_hi} से जुड़े किसान खाते पर अभी कोई सक्रिय आवेदन दर्ज नहीं है। "
                "नया आवेदन करने के लिए कृपया अपना जिला, फसल और खसरा या सर्वे नंबर बोलें।"
                if is_hindi
                else f"No active crop loss relief claim was found for {mobile_en}. "
                "Please speak your district, crop name, and parcel number to apply."
            )
        if request.is_no_claim_to_appeal:
            spoken_tail = self._format_spoken_mobile_tail(request.masked_mobile_number)
            mobile_hi = (
                f"अंतिम 4 अंक {spoken_tail} वाले पंजीकृत मोबाइल नंबर"
                if spoken_tail
                else "इस पंजीकृत मोबाइल नंबर"
            )
            mobile_en = (
                f"registered mobile number ending in {spoken_tail}"
                if spoken_tail
                else "this registered mobile number"
            )
            return (
                f"{mobile_hi} पर अपील के लिए कोई अस्वीकृत आवेदन नहीं मिला। "
                "नया आवेदन करने के लिए कृपया अपना जिला, फसल और खसरा या सर्वे नंबर बोलें।"
                if is_hindi
                else f"No rejected claim was found for {mobile_en} to appeal. "
                "Please speak your district, crop name, and parcel number to apply first."
            )

        entity_label = self._format_entity_label(
            request.missing_entity,
            district=request.verified_district,
            is_hindi=is_hindi,
        )
        if is_hindi:
            spoken_district = self._to_spoken_devanagari(request.verified_district)
            spoken_crop = self._to_spoken_devanagari(request.verified_crop_name)
            possessive_hi = "अपनी" if request.missing_entity in _HINDI_FEMININE_ENTITIES else "अपना"
            confirmed_prefix = (
                f"{spoken_district} जिले में {spoken_crop} की फसल दर्ज हुई। "
                if spoken_district
                and spoken_crop
                and request.missing_entity == DomainEntityKey.SURVEY_NUMBER
                else ""
            )
            unknown_tip = (
                f" यदि {entity_label} याद नहीं है, तो 'पता नहीं' बोलें।"
                if request.missing_entity == DomainEntityKey.SURVEY_NUMBER
                else ""
            )
            restart_prefix_hi = (
                "पिछला विवरण हटा दिया गया है, आइए शुरू से नया आवेदन करें। "
                if request.is_fresh_restart
                else ""
            )
            return (
                f"{restart_prefix_hi}{confirmed_prefix}कृपया {possessive_hi} "
                f"{entity_label} बोलें।{unknown_tip}"
            )
        restart_prefix_en = (
            "Previous entries cleared, let's start a fresh application. "
            if request.is_fresh_restart
            else ""
        )
        return f"{restart_prefix_en}Please provide your {entity_label} to complete your claim."

    # -------------------------------------------------------------------------
    # Compact Bilingual SMS / USSD Plain-Text Formatters (Strictly <= 160 Chars)
    # -------------------------------------------------------------------------

    def _format_plain_text_approval(
        self,
        request: NotificationRequestPayload,
        *,
        is_ussd: bool,
        is_hindi: bool,
    ) -> str:
        """Formats compact GSM-7 approval or settlement receipt in Hinglish or English."""
        helpline = get_helpline_number()
        txn_id = str(request.disbursement_txn_id or "")
        if request.disbursement_status == DisbursementStatus.FAILED:
            if is_hindi:
                return (
                    f"AgriStack: Bhugtan FAIL (Ref {txn_id}). "
                    f"Bank me Aadhaar-DBT link karayen aur {helpline} par call karen."
                )
            return (
                f"AgriStack: Payment FAILED (Ref {txn_id}). "
                f"Seed Aadhaar at bank branch & call {helpline} to retry."
            )

        amount_inr = int(round(request.approved_amount or _DEFAULT_APPROVAL_AMOUNT_INR))
        citizen_survey = self._format_citizen_survey_number(request.verified_survey_number)
        parcel_term = self._parcel_term_for_district(
            request.verified_district, is_hindi=False, compact=True
        )
        district_ascii = self._to_ascii_gsm_district(request.verified_district)
        crop_ascii = self._to_ascii_gsm_crop(request.verified_crop_name, is_hindi=is_hindi)
        area_tag = f" {request.verified_land_area_ha:g}ha" if request.verified_land_area_ha else ""
        parcel_tag = (
            f" ({district_ascii}, {crop_ascii}, {parcel_term} {citizen_survey})"
            if district_ascii and crop_ascii and citizen_survey
            else ""
        )
        if request.disbursement_status == DisbursementStatus.SUCCESS:
            if is_hindi:
                return (
                    f"AgriStack: Jama! Rs.{amount_inr} DBT bank me aaya{parcel_tag}. Ref: {txn_id}."
                )
            return f"AgriStack: Paid! Rs.{amount_inr} DBT credited{parcel_tag}. Ref: {txn_id}."

        note_suffix = (
            ""
            if request.is_status_check
            else (" (SMS bheja)" if is_ussd and is_hindi else (" (SMS sent)" if is_ussd else ""))
        )
        if is_hindi:
            prefix_hi = "Status: Manzur," if request.is_status_check else "Manzur!"
            return (
                f"AgriStack: {prefix_hi} Rs.{amount_inr}{area_tag} SDRF DBT bank me 2-3 din me"
                f"{parcel_tag}. Ref: {txn_id}{note_suffix}."
            )
        prefix_en = "Status: Approved," if request.is_status_check else "Approved!"
        return (
            f"AgriStack: {prefix_en} Rs.{amount_inr}{area_tag} SDRF DBT to bank in 2-3d"
            f"{parcel_tag}. Ref: {txn_id}{note_suffix}."
        )

    @staticmethod
    def _format_plain_text_review(
        request: NotificationRequestPayload,
        *,
        is_ussd: bool,
        is_hindi: bool,
    ) -> str:
        """Formats compact officer-review or appeal notice in Hinglish or English."""
        helpline = get_helpline_number()
        if request.is_security_block:
            if is_hindi:
                action_hi = (
                    "*147# dial karke 1 dabayen"
                    if is_ussd
                    else "Zila, Fasal aur Khasra/Survey bhejen"
                )
                return (
                    f"AgriStack: Sandesh manya nahi hai. Aavedan hetu {action_hi}. "
                    f"Help: {helpline}."
                )
            action_en = "Dial *147# & press 1" if is_ussd else "Send District, Crop & Khasra/Survey"
            return (
                f"AgriStack: Message format not recognized. {action_en} to apply. Help: {helpline}."
            )

        if is_hindi:
            track_hi = (
                "(SMS bheja). Status: *147# dial karen, 2 dabayen."
                if is_ussd
                else "Status hetu STATUS bhejen."
            )
            prefix_hi = "Appeal darj! " if request.is_appeal_submission else ""
            return (
                f"AgriStack: {prefix_hi}Adhikari jaanch (2-3 din). "
                f"Case: {request.escalation_case_id} {track_hi}"
            )
        track_en = (
            "(SMS sent). Dial *147# & press 2 for status." if is_ussd else "Reply STATUS anytime."
        )
        prefix_en = "Appeal logged! " if request.is_appeal_submission else ""
        return (
            f"AgriStack: {prefix_en}Officer review (2-3 days). "
            f"Case: {request.escalation_case_id} {track_en}"
        )

    def _format_plain_text_rejection(
        self,
        request: NotificationRequestPayload,
        *,
        is_ussd: bool,
        is_hindi: bool,
    ) -> str:
        """Formats compact ASCII GSM-7 rejection respecting USSD vs SMS contracts."""
        helpline = get_helpline_number()
        reason_code = request.rejection_reason or RejectionReasonCode.OTHER
        citizen_survey = self._format_citizen_survey_number(request.verified_survey_number)
        district_ascii = self._to_ascii_gsm_district(request.verified_district)
        echo_tag = (
            f" ({district_ascii} {citizen_survey})" if district_ascii and citizen_survey else ""
        )
        if is_hindi:
            short_reason_hi = _REJECTION_REASON_COMPACT_HINGLISH.get(
                reason_code,
                _REJECTION_REASON_COMPACT_HINGLISH[RejectionReasonCode.OTHER],
            )
            cta_hi = self._format_plain_text_rejection_cta(
                reason_code=reason_code,
                helpline=helpline,
                is_ussd=is_ussd,
                is_hindi=True,
            )
            if reason_code == RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON:
                return f"AgriStack: Manzur nahi - {short_reason_hi}. {cta_hi}"
            candidate_hi = f"AgriStack: Manzur nahi{echo_tag} - {short_reason_hi}. {cta_hi}"
            if len(candidate_hi) <= MAX_USSD_CHARACTERS:
                return candidate_hi
            return f"AgriStack: Manzur nahi - {short_reason_hi}. {cta_hi}"

        short_reason = _REJECTION_REASON_COMPACT.get(
            reason_code,
            _REJECTION_REASON_COMPACT[RejectionReasonCode.OTHER],
        )
        cta_en = self._format_plain_text_rejection_cta(
            reason_code=reason_code,
            helpline=helpline,
            is_ussd=is_ussd,
            is_hindi=False,
        )
        if reason_code == RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON:
            return f"AgriStack: Not approved - {short_reason}. {cta_en}"
        candidate = f"AgriStack: Not approved{echo_tag} - {short_reason}. {cta_en}"
        if len(candidate) <= MAX_USSD_CHARACTERS:
            return candidate
        return f"AgriStack: Not approved - {short_reason}. {cta_en}"

    @staticmethod
    def _format_plain_text_rejection_cta(
        *,
        reason_code: RejectionReasonCode,
        helpline: str,
        is_ussd: bool,
        is_hindi: bool,
    ) -> str:
        """Builds compact GSM-7 rejection retry/start-over CTA for SMS or USSD."""
        if reason_code == RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON:
            if is_hindi:
                return (
                    f"*147# dial karke 2 dabayen. Saajha phone/help: {helpline}."
                    if is_ussd
                    else f"Status hetu STATUS bhejen. Saajha phone/help: {helpline}."
                )
            return (
                f"Dial *147# & press 2. Shared phone/help: {helpline}."
                if is_ussd
                else f"Reply STATUS. Shared phone/help: {helpline}."
            )
        if is_ussd:
            return (
                f"*147# dial karke 1 dubara ya 3 appeal. Help: {helpline}."
                if is_hindi
                else f"Dial *147# & press 1 to retry or 3 to appeal. Help: {helpline}."
            )
        sms_templates: dict[RejectionReasonCode, str] = (
            {
                RejectionReasonCode.INELIGIBLE_CROP_TYPE: (
                    "Sahi fasal bhejen (shuru se: 'naya'), ya APPEAL."
                ),
                RejectionReasonCode.LAND_RECORD_NOT_FOUND: (
                    "Sahi Khasra/Zila bhejen (ya 'naya'), ya APPEAL."
                ),
                RejectionReasonCode.POLICY_EXCLUSION: (
                    "Sahi Zila/fasal bhejen (ya 'naya'), ya APPEAL."
                ),
            }
            if is_hindi
            else {
                RejectionReasonCode.INELIGIBLE_CROP_TYPE: (
                    "Send corrected crop (or 'restart'), or APPEAL."
                ),
                RejectionReasonCode.LAND_RECORD_NOT_FOUND: (
                    "Send corrected Khasra/District (or 'restart'), or APPEAL."
                ),
                RejectionReasonCode.POLICY_EXCLUSION: (
                    "Send corrected District/crop (or 'restart'), or APPEAL."
                ),
            }
        )
        default_sms = (
            "Sahi vivaran dubara bhejen ya APPEAL likhen."
            if is_hindi
            else "Send correct details to retry or reply APPEAL."
        )
        return f"{sms_templates.get(reason_code, default_sms)} Help: {helpline}."

    def _format_plain_text_inquiry_or_reprompt(
        self,
        request: NotificationRequestPayload,
        *,
        is_ussd: bool,
        is_hindi: bool,
    ) -> str:
        """Formats channel-accurate Hinglish or English USSD/SMS menus and prompts."""
        helpline = get_helpline_number()
        if request.is_polite_closing:
            return (
                f"AgriStack: Dhanyawad! Sahayata hetu sandesh bhejen ya {helpline} call karen."
                if is_hindi
                else f"AgriStack: Glad to help! Message anytime or call {helpline} for support."
            )
        if request.is_greeting_menu:
            return self._format_plain_text_menu(
                is_ussd=is_ussd, is_hindi=is_hindi, helpline=helpline
            )
        if request.is_no_active_claim_status:
            return self._format_plain_text_no_claim(
                is_ussd=is_ussd,
                is_hindi=is_hindi,
                helpline=helpline,
                masked_mobile=request.masked_mobile_number,
            )
        if request.is_no_claim_to_appeal:
            return self._format_plain_text_no_appeal(
                is_ussd=is_ussd,
                is_hindi=is_hindi,
                helpline=helpline,
                masked_mobile=request.masked_mobile_number,
            )
        return self._format_plain_text_missing_slot(request, is_hindi=is_hindi)

    @staticmethod
    def _format_plain_text_menu(*, is_ussd: bool, is_hindi: bool, helpline: str) -> str:
        """Formats compact USSD or SMS welcome menu."""
        if is_hindi:
            return (
                f"AgriStack: *147# dial karen - 1 Aavedan, 2 Status, 3 Appeal. Help: {helpline}."
                if is_ussd
                else (
                    "AgriStack Sahayata: Aavedan hetu Zila, Fasal aur Khasra/Survey bhejen "
                    "(jaise Sangrur, Dhan, 104/2), ya STATUS likhen."
                )
            )
        return (
            f"AgriStack: Dial *147# & press 1 Apply, 2 Status, 3 Appeal. Help: {helpline}."
            if is_ussd
            else (
                "AgriStack Helpline: Reply District, Crop & Khasra/Survey No. "
                "(e.g. Sangrur, Rice, 104/2) to apply, or reply STATUS."
            )
        )

    @staticmethod
    def _format_plain_text_no_claim(
        *,
        is_ussd: bool,
        is_hindi: bool,
        helpline: str,
        masked_mobile: str | None = None,
    ) -> str:
        """Formats compact no-active-claim status notice with masked mobile suffix."""
        mobile_ref_hi = f"Mobile {masked_mobile}" if masked_mobile else "Is panjikrit mobile"
        mobile_ref_en = f"mobile {masked_mobile}" if masked_mobile else "this registered mobile"
        if is_hindi:
            return (
                f"AgriStack: {mobile_ref_hi} par koi sakriya dawa nahi hai. "
                f"*147# dial karke 1 dabayen. Help: {helpline}."
                if is_ussd
                else (
                    f"AgriStack: {mobile_ref_hi} par koi sakriya dawa nahi hai. "
                    "Aavedan hetu Zila, Fasal, Khasra/Survey bhejen (jaise Sangrur, Dhan, 104/2)."
                )
            )
        return (
            f"AgriStack: No active claim for {mobile_ref_en}. "
            f"Dial *147# & press 1 to apply. Help: {helpline}."
            if is_ussd
            else (
                f"AgriStack: No active claim for {mobile_ref_en}. "
                "Reply District, Crop & Khasra (e.g. Sangrur, Rice, 104/2) to apply."
            )
        )

    @staticmethod
    def _format_plain_text_no_appeal(
        *,
        is_ussd: bool,
        is_hindi: bool,
        helpline: str,
        masked_mobile: str | None = None,
    ) -> str:
        """Formats compact no-rejected-claim-to-appeal notice with masked mobile suffix."""
        mobile_ref_hi = f" ({masked_mobile})" if masked_mobile else ""
        mobile_ref_en = f"mobile {masked_mobile}" if masked_mobile else "this mobile"
        if is_hindi:
            return (
                f"AgriStack: Appeal hetu koi aswikrit dawa nahi mila{mobile_ref_hi}. "
                f"Pehle *147# dial karke 1 se aavedan karen. Help: {helpline}."
                if is_ussd
                else (
                    f"AgriStack: Appeal hetu koi aswikrit dawa nahi mila{mobile_ref_hi}. "
                    f"Pehle Zila, Fasal, Khasra/Survey bhejkar aavedan karen. Help: {helpline}."
                )
            )
        return (
            f"AgriStack: No rejected claim on {mobile_ref_en} to appeal. "
            f"Dial *147# & press 1 to apply first. Help: {helpline}."
            if is_ussd
            else (
                f"AgriStack: No rejected claim on {mobile_ref_en} to appeal. "
                f"Send District, Crop & Khasra/Survey to apply first. Help: {helpline}."
            )
        )

    def _format_plain_text_missing_slot(
        self,
        request: NotificationRequestPayload,
        *,
        is_hindi: bool,
    ) -> str:
        """Formats compact GSM-7 ASCII missing-slot reprompt for SMS."""
        parcel_term = self._parcel_term_for_district(
            request.verified_district, is_hindi=False, compact=True
        )
        district_ascii = self._to_ascii_gsm_district(request.verified_district)
        if request.missing_entity == DomainEntityKey.SURVEY_NUMBER:
            if is_hindi:
                crop_hi = self._to_ascii_gsm_crop(request.verified_crop_name, is_hindi=True)
                captured_hi = (
                    f"{district_ascii}, {crop_hi} darj hua. " if district_ascii and crop_hi else ""
                )
                return (
                    f"AgriStack: {captured_hi}Kripya {parcel_term} no. bhejen (jaise 104/2) "
                    "ya adhikari jaanch hetu 'pata nahi' likhen."
                )
            crop_en = self._to_ascii_gsm_crop(request.verified_crop_name, is_hindi=False)
            captured_prefix = (
                f"Got {district_ascii}, {crop_en}. "
                if district_ascii and crop_en
                else f"Missing {parcel_term} No. "
            )
            return (
                f"AgriStack: {captured_prefix}Reply with {parcel_term} No. (e.g. 104/2) "
                "or 'pata nahi' for officer check."
            )
        entity_label = self._format_entity_label(
            request.missing_entity,
            district=request.verified_district,
            is_hindi=False,
        )
        if is_hindi:
            hinglish_entity_map: dict[DomainEntityKey, str] = {
                DomainEntityKey.DISTRICT: "Zila",
                DomainEntityKey.CROP_NAME: "Fasal ka naam",
            }
            hinglish_label = (
                hinglish_entity_map.get(request.missing_entity, entity_label)
                if request.missing_entity is not None
                else entity_label
            )
            restart_prefix_hi = "Naya aavedan shuru hua. " if request.is_fresh_restart else ""
            return f"AgriStack: {restart_prefix_hi}Kripya apna {hinglish_label} bhejen."
        restart_prefix_en = "Previous entries cleared. " if request.is_fresh_restart else ""
        return (
            f"AgriStack: {restart_prefix_en}Missing {entity_label}. "
            f"Reply directly with your {entity_label}."
        )

    # -------------------------------------------------------------------------
    # Shared Formatting Sub-Helpers
    # -------------------------------------------------------------------------

    @staticmethod
    def _parcel_term_for_district(
        district: str | None,
        *,
        is_hindi: bool,
        compact: bool = False,
    ) -> str:
        """Returns state-accurate land record label: Survey No. (Maharashtra) vs Khasra (North)."""
        is_maharashtra = bool(district and district.strip().lower() in _MAHARASHTRA_DISTRICTS)
        if is_maharashtra:
            if is_hindi:
                return "सर्वे नंबर"
            return "Survey" if compact else "Survey No."
        if is_hindi:
            return "खसरा"
        return "Khasra"

    @staticmethod
    def _format_spoken_reference_id(raw_ref_id: str | None) -> str:
        """Formats TXN/Case IDs into clear TTS-friendly spaced digits (e.g. '2026, 5 0 5 0 8 8')."""
        if not raw_ref_id or not raw_ref_id.strip():
            return ""
        cleaned = raw_ref_id.strip()
        match = _REF_ID_PATTERN.search(cleaned)
        if match:
            year_part, number_part = match.groups()
            spaced_digits = " ".join(number_part)
            return f"{year_part}, {spaced_digits}"
        return cleaned

    @staticmethod
    def _to_spoken_survey_hindi(citizen_survey: str | None) -> str:
        """Converts alphanumeric survey IDs like '99/4C' into natural spoken Hindi."""
        if not citizen_survey:
            return ""
        letter_map = {"A": " ए", "B": " बी", "C": " सी", "D": " डी"}
        spoken = citizen_survey.replace("/", " बटा ")
        for latin_char, hindi_char in letter_map.items():
            spoken = spoken.replace(latin_char, hindi_char)
        return spoken.strip()

    @staticmethod
    def _to_spoken_survey_english(citizen_survey: str | None) -> str:
        """Converts alphanumeric survey IDs like '202/1B' into natural spoken English."""
        if not citizen_survey:
            return ""
        return re.sub(r"(\d)([A-Za-z])\b", r"\1 \2", citizen_survey.replace("/", " slash ")).strip()

    @classmethod
    def _format_spoken_village_hindi(cls, verified_village: str | None) -> str:
        """Formats revenue village prefix in Devanagari for Hindi IVR TTS."""
        if not verified_village:
            return ""
        village_only = verified_village.split("(", maxsplit=1)[0].strip()
        spoken_village = cls._to_spoken_devanagari(village_only)
        return f"गाँव {spoken_village}, " if spoken_village else ""

    @classmethod
    def _format_village_display_hindi(cls, verified_village: str | None) -> str:
        """Transliterates 'Village (Tehsil)' into clean Devanagari for Hindi WhatsApp cards."""
        if not verified_village:
            return ""
        match = re.match(r"^\s*([^(]+?)\s*\(([^)]+)\)\s*$", verified_village)
        if match:
            village_hi = cls._to_spoken_devanagari(match.group(1).strip())
            tehsil_hi = cls._to_spoken_devanagari(match.group(2).strip())
            return f"गाँव {village_hi} ({tehsil_hi}), "
        return f"गाँव {cls._to_spoken_devanagari(verified_village)}, "

    @staticmethod
    def _to_spoken_devanagari(raw_term: str | None) -> str:
        """Normalizes known Latin district/crop/village names to Devanagari."""
        if not raw_term or not raw_term.strip():
            return ""
        cleaned = raw_term.strip()
        return _DEVANAGARI_SPOKEN_TERMS.get(cleaned.lower(), cleaned)

    @staticmethod
    def _to_ascii_gsm_district(raw_district: str | None) -> str:
        """Converts Devanagari district names to pure ASCII GSM-7 for SMS/USSD."""
        if not raw_district or not raw_district.strip():
            return ""
        cleaned = raw_district.strip()
        return _ASCII_GSM_DISTRICTS.get(cleaned, cleaned)

    @staticmethod
    def _to_ascii_gsm_crop(raw_crop: str | None, *, is_hindi: bool) -> str:
        """Converts crop names (including Devanagari) to pure ASCII GSM-7 for SMS/USSD."""
        if not raw_crop or not raw_crop.strip():
            return ""
        cleaned = raw_crop.strip()
        if is_hindi:
            return _HINGLISH_CROP_LABELS.get(
                cleaned.lower(), _HINGLISH_CROP_LABELS.get(cleaned, cleaned)
            )
        return _ASCII_GSM_CROPS_ENGLISH.get(
            cleaned, _ASCII_GSM_CROPS_ENGLISH.get(cleaned.lower(), cleaned)
        )

    @classmethod
    def _format_localized_rejection_reason(
        cls,
        reason_code: RejectionReasonCode,
        *,
        district: str | None,
        is_hindi: bool,
    ) -> str:
        """Returns state-accurate plain-language rejection reason without duplicate words."""
        parcel_term = cls._parcel_term_for_district(district, is_hindi=is_hindi)
        if is_hindi:
            if reason_code == RejectionReasonCode.LAND_RECORD_NOT_FOUND:
                parcel_phrase = parcel_term if "नंबर" in parcel_term else f"{parcel_term} नंबर"
                return f"इस जिले के एग्रीस्टैक भूमि रिकॉर्ड में यह {parcel_phrase} नहीं मिला।"
            return _REJECTION_REASON_HINDI.get(
                reason_code,
                _REJECTION_REASON_HINDI[RejectionReasonCode.OTHER],
            )
        if reason_code == RejectionReasonCode.LAND_RECORD_NOT_FOUND:
            return (
                f"This {parcel_term} was not found under the stated district in AgriStack "
                "land records."
            )
        return _REJECTION_REASON_ENGLISH.get(
            reason_code,
            _REJECTION_REASON_ENGLISH[RejectionReasonCode.OTHER],
        )

    @staticmethod
    def _format_season_label(raw_season: str | None, *, is_hindi: bool) -> str:
        """Formats canonical season codes like 'KHARIF-2026' into human-readable labels."""
        if not raw_season or not raw_season.strip():
            return ""
        parts = raw_season.strip().upper().split("-", maxsplit=1)
        if len(parts) != _SEASON_PARTS_COUNT:
            return raw_season.strip()
        season_key, season_year = parts
        if is_hindi and season_key in _SEASON_HINDI_NAMES:
            return f"{_SEASON_HINDI_NAMES[season_key]} {season_year}"
        return f"{season_key.title()} {season_year}"

    @staticmethod
    def _format_inr_amount(approved_amount: float | None) -> str:
        """Formats INR relief amount cleanly with comma separation."""
        amount_inr = int(round(approved_amount or _DEFAULT_APPROVAL_AMOUNT_INR))
        return f"₹{amount_inr:,}"

    @classmethod
    def _format_amount_basis(
        cls,
        request: NotificationRequestPayload,
        *,
        is_hindi: bool,
    ) -> str:
        """Formats approved INR relief amount with explicit statutory MHA SDRF rate formula."""
        formatted_inr = cls._format_inr_amount(request.approved_amount)
        if request.verified_land_area_ha:
            rate_inr = (
                int(round(request.approved_amount / request.verified_land_area_ha))
                if request.approved_amount
                else _MHA_SDRF_IRRIGATED_RATE_INR
            )
            if is_hindi:
                return (
                    f"*{formatted_inr}* ({request.verified_land_area_ha:g} हेक्टेयर × "
                    f"₹{rate_inr:,}/हेक्टेयर · MHA SDRF सिंचित नियम)"
                )
            return (
                f"*{formatted_inr}* ({request.verified_land_area_ha:g} ha × "
                f"₹{rate_inr:,}/ha · MHA SDRF irrigated norm)"
            )
        return f"*{formatted_inr}*"

    @classmethod
    def _format_farmer_identity_line(
        cls,
        request: NotificationRequestPayload,
        *,
        is_hindi: bool,
    ) -> str:
        """Formats masked non-PII AgriStack Farmer ID & mobile suffix on approval/status cards."""
        if not request.masked_farmer_id:
            return ""
        wa_mobile = cls._format_whatsapp_masked_mobile(request.masked_mobile_number)
        if is_hindi:
            mobile_part = (
                f" (मोबाइल `{wa_mobile}` से सत्यापित)" if wa_mobile else " (पंजीकृत मोबाइल से सत्यापित)"
            )
            return f"• *किसान पहचान:* `{request.masked_farmer_id}`{mobile_part}\n"
        mobile_part_en = f" (mobile `{wa_mobile}`)" if wa_mobile else " (registered mobile)"
        return f"• *AgriStack Farmer ID:* `{request.masked_farmer_id}`{mobile_part_en}\n"

    @staticmethod
    def _format_whatsapp_masked_mobile(masked_mobile: str | None) -> str:
        """Converts GSM-7 'XXXXXX4102' to visual WhatsApp bullets '••••••4102'."""
        if not masked_mobile or not masked_mobile.strip():
            return ""
        cleaned = masked_mobile.strip()
        if cleaned.startswith("XXXXXX"):
            return f"••••••{cleaned[6:]}"
        return cleaned

    @staticmethod
    def _format_spoken_mobile_tail(masked_mobile: str | None) -> str:
        """Extracts spaced last 4 spoken digits for IVR TTS (e.g. '4 1 0 2')."""
        if not masked_mobile:
            return ""
        digits = "".join(character for character in masked_mobile if character.isdigit())
        min_tail = 4
        if len(digits) < min_tail:
            return ""
        return " ".join(digits[-min_tail:])

    @staticmethod
    def _format_escalation_reason_line(
        request: NotificationRequestPayload,
        *,
        is_hindi: bool,
    ) -> str:
        """Formats plain-language reason why the claim was routed for officer review."""
        if not request.escalation_reason_hint:
            return ""
        if is_hindi:
            reason_hi = _ESCALATION_REASON_HINDI.get(request.escalation_reason_hint)
            return f"• *जांच का कारण:* {reason_hi}\n" if reason_hi else ""
        reason_en = _ESCALATION_REASON_ENGLISH.get(request.escalation_reason_hint)
        return f"• *Review Reason:* {reason_en}\n" if reason_en else ""

    @staticmethod
    def _format_citizen_survey_number(raw_survey_number: str | None) -> str | None:
        """Maps internal registry parcel keys (e.g. LAND-REC-2004) to citizen parcel numbers."""
        if not raw_survey_number or not raw_survey_number.strip():
            return None
        cleaned = raw_survey_number.strip()
        seeded_parcel = MOCK_CADASTRAL_REGISTRY.get(cleaned)
        if seeded_parcel is not None:
            return seeded_parcel.survey_number
        return cleaned

    @staticmethod
    def _format_whatsapp_greeting_menu(*, is_hindi: bool) -> str:
        """Formats the WhatsApp greeting menu asking the citizen's intent first."""
        if is_hindi:
            return (
                "🙏 *एग्रीस्टैक किसान सहायता*\n\n"
                "नमस्ते! बताइए हम आपकी किस प्रकार सहायता कर सकते हैं?\n"
                "• *1* — फसल नुकसान राहत आवेदन (जिला, फसल व खसरा/सर्वे नंबर)\n"
                "• *2* — अपने आवेदन का स्टेटस जानें\n"
                "• *3* — अस्वीकृत दावे पर अपील दर्ज करें"
            )
        return (
            "🙏 *AgriStack Citizen Helpline*\n\n"
            "How can we help you today?\n"
            "• Reply *1* to apply for crop loss relief "
            "(or share your *District, Crop & Khasra/Survey No.*)\n"
            "• Reply *2* to check your claim status\n"
            "• Reply *3* to file an appeal on a rejected claim"
        )

    @staticmethod
    def _format_whatsapp_polite_closing(*, is_hindi: bool) -> str:
        """Formats a warm natural Hindi or English closing for gratitude messages."""
        helpline = get_helpline_number()
        if is_hindi:
            return (
                "🙏 *आपकी सहायता करके खुशी हुई!*\n\n"
                "फसल राहत संबंधी किसी भी सहायता के लिए कभी भी संदेश भेजें:\n"
                "• *1* — नया राहत आवेदन\n"
                "• *2* — आवेदन का स्टेटस जानें\n"
                f"• सहायता हेतु टोल-फ्री *{helpline}* पर कॉल करें।"
            )
        return (
            "🙏 *Glad to help!*\n\n"
            "Message anytime:\n"
            "• *1* — Apply for crop loss relief\n"
            "• *2* — Check claim status\n"
            f"• Call toll-free {helpline} for assisted support."
        )

    @staticmethod
    def _format_whatsapp_settlement_footer(
        *,
        disbursement_status: DisbursementStatus | None,
        is_hindi: bool,
    ) -> str:
        """Formats localized NPCI APBS / PFMS disbursement status for WhatsApp cards."""
        if disbursement_status == DisbursementStatus.SUCCESS:
            if is_hindi:
                return (
                    "• *भुगतान स्थिति:* बैंक खाते में सफलतापूर्वक जमा\n\n"
                    "राहत राशि आपके NPCI आधार-लिंक्ड बैंक खाते में सफलतापूर्वक जमा हो गई है।"
                )
            return (
                "• *Status:* Direct Benefit Transfer (DBT) Credited to Bank\n\n"
                "Funds have been credited directly to your NPCI Aadhaar-linked bank account."
            )
        if is_hindi:
            return (
                "• *भुगतान स्थिति:* बैंक ट्रांसफ़र प्रक्रियाधीन (NPCI आधार-DBT)\n\n"
                "राहत राशि 2–3 कार्यदिवसों में आपके NPCI आधार-लिंक्ड बैंक खाते में सीधे जमा की जाएगी।"
            )
        return (
            "• *Status:* Direct Benefit Transfer (DBT) clearing initiated\n\n"
            "Funds will be credited directly to your NPCI Aadhaar-linked bank account "
            "(typically within 2–3 working days)."
        )

    def _format_dpi_verification_block(
        self,
        request: NotificationRequestPayload,
        *,
        is_hindi: bool = False,
    ) -> str:
        """Formats verified land parcel (with village, area & calamity-loss provenance)."""
        citizen_survey = self._format_citizen_survey_number(request.verified_survey_number)
        if not (request.verified_district and request.verified_crop_name and citizen_survey):
            return ""
        season_display = self._format_season_label(request.verified_season, is_hindi=is_hindi)
        season_tag = f" ({season_display})" if season_display else ""

        if is_hindi:
            village_hi = self._format_village_display_hindi(request.verified_village)
            district_hi = (
                self._to_spoken_devanagari(request.verified_district)
                if request.verified_district.strip().lower() != "barabanki"
                else request.verified_district
            )
            display_crop = self._to_spoken_devanagari(request.verified_crop_name)
            parcel_term_hi = (
                "Khasra"
                if request.verified_district.strip().lower() == "barabanki"
                else self._parcel_term_for_district(request.verified_district, is_hindi=True)
            )
            area_part_hi = (
                f" · {request.verified_land_area_ha:g} हेक्टेयर"
                if request.verified_land_area_ha
                else ""
            )
            checks_line_hi = (
                "• *सत्यापन:* आधार किसान पहचान (Aadhaar Farmer ID) ✓ · "
                "जिला कृषि अधिकारी व ≥33% फसल क्षति सत्यापन (District Agricultural Officer Review ✓)\n"
                if request.verified_by_officer
                else "• *सत्यापन:* आधार किसान पहचान (Aadhaar Farmer ID) ✓ · भूमि रिकॉर्ड ✓ · "
                "डिजिटल फसल सर्वेक्षण (AgriStack DCS ✓) · अधिसूचित आपदा तहसील व ≥33% क्षति आकलन ✓\n"
            )
            return (
                f"• *सत्यापित भूमि रिकॉर्ड:* {village_hi}{district_hi} · "
                f"{display_crop} · {parcel_term_hi} `{citizen_survey}`{area_part_hi}{season_tag}\n"
                f"{checks_line_hi}"
            )

        parcel_term_en = self._parcel_term_for_district(request.verified_district, is_hindi=False)
        village_prefix_en = f"{request.verified_village}, " if request.verified_village else ""
        area_part_en = (
            f" · {request.verified_land_area_ha:g} ha" if request.verified_land_area_ha else ""
        )
        checks_line_en = (
            "• *Verification:* Registered Mobile & Aadhaar Farmer ID ✓ · "
            "District Agricultural Officer & ≥33% Loss Verification ✓\n"
            if request.verified_by_officer
            else "• *Verification:* Aadhaar Farmer ID ✓ · Land Record ✓ · "
            "Digital Crop Survey (AgriStack DCS ✓) · Notified Calamity Tehsil & ≥33% Loss ✓\n"
        )
        district_en = self._to_ascii_gsm_district(request.verified_district)
        crop_en = self._to_ascii_gsm_crop(request.verified_crop_name, is_hindi=False)
        return (
            f"• *Verified Land Record:* {village_prefix_en}{district_en} · "
            f"{crop_en} · {parcel_term_en} `{citizen_survey}`"
            f"{area_part_en}{season_tag}\n"
            f"{checks_line_en}"
        )

    def _format_partial_parcel_line(
        self,
        request: NotificationRequestPayload,
        *,
        is_hindi: bool = False,
    ) -> str:
        """Formats stated district/crop/parcel summary using state-accurate terminology."""
        citizen_survey = self._format_citizen_survey_number(request.verified_survey_number)
        parcel_term = self._parcel_term_for_district(request.verified_district, is_hindi=is_hindi)
        district_display = (
            self._to_spoken_devanagari(request.verified_district)
            if is_hindi
            else self._to_ascii_gsm_district(request.verified_district)
        )
        crop_display = (
            self._to_spoken_devanagari(request.verified_crop_name)
            if is_hindi
            else self._to_ascii_gsm_crop(request.verified_crop_name, is_hindi=False)
        )
        stated_parts = [
            part
            for part in (
                district_display,
                crop_display,
                f"{parcel_term} `{citizen_survey}`" if citizen_survey else None,
            )
            if part
        ]
        if not stated_parts:
            return ""
        details_label = "दर्ज विवरण" if is_hindi else "Submitted Details"
        return f"• *{details_label}:* {' · '.join(stated_parts)}\n"

    def _format_whatsapp_additional_claims_section(
        self,
        additional_records: tuple[dict[str, str], ...],
        *,
        is_hindi: bool,
    ) -> str:
        """Formats a compact history of other claims registered on the same mobile number."""
        status_labels_hi: dict[str, str] = {
            "APPROVED": "✅ स्वीकृत",
            "UNDER_REVIEW": "📋 जांच में",
            "REJECTED": "❌ अस्वीकृत",
        }
        status_labels_en: dict[str, str] = {
            "APPROVED": "✅ Approved",
            "UNDER_REVIEW": "📋 Under Review",
            "REJECTED": "❌ Not Approved",
        }
        header = "*इस नंबर के अन्य आवेदन:*" if is_hindi else "*Other Claims on this Mobile Number:*"
        bullet_lines: list[str] = [header]
        for record in additional_records:
            raw_status = record.get("status", "")
            badge = (status_labels_hi if is_hindi else status_labels_en).get(
                raw_status, raw_status or "Recorded"
            )
            raw_district = record.get("district")
            raw_crop = record.get("crop")
            raw_survey = record.get("survey")
            citizen_survey = self._format_citizen_survey_number(raw_survey)
            parcel_term = self._parcel_term_for_district(raw_district, is_hindi=is_hindi)
            district_txt = (
                self._to_spoken_devanagari(raw_district)
                if is_hindi
                else self._to_ascii_gsm_district(raw_district)
            )
            crop_txt = (
                self._to_spoken_devanagari(raw_crop)
                if is_hindi
                else self._to_ascii_gsm_crop(raw_crop, is_hindi=False)
            )
            parts = [badge]
            if record.get("amount"):
                parts.append(f"₹{int(record['amount']):,}")
            if district_txt:
                parts.append(district_txt)
            if crop_txt:
                parts.append(crop_txt)
            if citizen_survey:
                parts.append(f"{parcel_term} `{citizen_survey}`")
            season_txt = self._format_season_label(record.get("season"), is_hindi=is_hindi)
            season_suffix = f" ({season_txt})" if season_txt else ""
            ref_suffix = f" · `{record['reference']}`" if record.get("reference") else ""
            bullet_lines.append(f"• {' · '.join(parts)}{season_suffix}{ref_suffix}")
        return "\n".join(bullet_lines)

    def _format_whatsapp_no_active_claim(
        self,
        *,
        season: str | None,
        masked_mobile: str | None = None,
        is_hindi: bool,
    ) -> str:
        """Formats localized WhatsApp response when CHECK_STATUS finds no claim for the mobile."""
        _ = season
        helpline = get_helpline_number()
        wa_mobile = self._format_whatsapp_masked_mobile(masked_mobile)
        mobile_hi = f"पंजीकृत मोबाइल नंबर `{wa_mobile}`" if wa_mobile else "इस पंजीकृत मोबाइल नंबर"
        mobile_en = (
            f"registered mobile number `{wa_mobile}`"
            if wa_mobile
            else "this registered mobile number"
        )
        if is_hindi:
            return (
                "🔍 *आवेदन स्टेटस*\n\n"
                f"{mobile_hi} से जुड़ी किसान पहचान के लिए अभी कोई सक्रिय राहत "
                "आवेदन दर्ज नहीं है।\n\n"
                "• नया आवेदन करने के लिए *1* भेजें (या *जिला, फसल व खसरा/सर्वे नंबर* लिखें/बोलें)।\n"
                f"• किसी अन्य फ़ोन से आवेदन कर रहे हैं? सहायता हेतु *{helpline}* पर कॉल करें।"
            )
        return (
            "🔍 *AgriStack Claim Status*\n\n"
            f"No active crop loss relief claim was found for {mobile_en} "
            "(linked Farmer ID).\n\n"
            "• Reply *1* (or share your *District, Crop & Khasra/Survey No.*) to apply.\n"
            f"• Applying from another phone? Dial toll-free {helpline} for assisted help."
        )

    def _format_whatsapp_no_claim_to_appeal(
        self,
        *,
        season: str | None,
        masked_mobile: str | None = None,
        is_hindi: bool,
    ) -> str:
        """Formats localized response when option 3 is pressed with no rejected claim."""
        _ = season
        helpline = get_helpline_number()
        wa_mobile = self._format_whatsapp_masked_mobile(masked_mobile)
        mobile_hi = f"पंजीकृत मोबाइल नंबर `{wa_mobile}`" if wa_mobile else "इस पंजीकृत मोबाइल नंबर"
        mobile_en = (
            f"registered mobile number `{wa_mobile}`"
            if wa_mobile
            else "this registered mobile number"
        )
        if is_hindi:
            return (
                "ℹ️ *अपील हेतु कोई अस्वीकृत दावा नहीं*\n\n"
                f"{mobile_hi} पर अपील करने के लिए कोई अस्वीकृत आवेदन नहीं मिला।\n\n"
                "• *1* — नया राहत आवेदन करें\n"
                "• *2* — आवेदन का स्टेटस जानें\n"
                f"• सहायता हेतु टोल-फ्री *{helpline}* पर कॉल करें।"
            )
        return (
            "ℹ️ *AgriStack Appeal Check*\n\n"
            f"No rejected claim was found for {mobile_en} "
            "(linked Farmer ID).\n\n"
            "• *1* — Submit a new claim\n"
            "• *2* — Check claim status\n"
            f"• Call toll-free {helpline} for assisted help."
        )

    @classmethod
    def _format_entity_clarification_hint(
        cls,
        *,
        missing_entity: DomainEntityKey | None,
        district: str | None,
        season: str | None,
        is_hindi: bool,
    ) -> str:
        """Adds clean season-accurate crop examples or state-accurate parcel guidance."""
        if missing_entity == DomainEntityKey.CROP_NAME:
            is_rabi = bool(season and season.strip().upper().startswith("RABI"))
            if is_rabi:
                return (
                    "💡 _मान्य रबी फसलें: गेहूं (Wheat), सरसों (Mustard), चना (Gram), "
                    "प्याज़ (Onion), आलू (Potato)।_\n\n"
                    if is_hindi
                    else ("💡 _Rabi crop examples: Wheat, Mustard, Gram, Onion, Potato._\n\n")
                )
            return (
                "💡 _मान्य खरीफ फसलें: धान/चावल (Paddy/Rice), कपास (Cotton), प्याज़ (Onion), "
                "सोयाबीन (Soybean), मक्का (Maize) · वार्षिक: गन्ना (Sugarcane)।_\n\n"
                if is_hindi
                else (
                    "💡 _Kharif crop examples: Paddy/Rice, Cotton, Onion, Soybean, Maize "
                    "· Annual: Sugarcane._\n\n"
                )
            )
        if missing_entity == DomainEntityKey.SURVEY_NUMBER:
            parcel_term_hi = cls._parcel_term_for_district(district, is_hindi=True)
            parcel_term_en = cls._parcel_term_for_district(district, is_hindi=False)
            example_val = "124/2A" if parcel_term_en == "Survey No." else "104/2 या 45/1B"
            if is_hindi:
                return (
                    f"💡 _उदाहरण: {example_val}। यदि {parcel_term_hi} याद नहीं है तो *पता नहीं* "
                    "(don't know) लिखें या बोलें ताकि कृषि अधिकारी भूमि रिकॉर्ड से जांच कर सकें।_\n\n"
                )
            example_en = "124/2A" if parcel_term_en == "Survey No." else "104/2 or 45/1B"
            return (
                f"💡 _Example: {example_en}. If you don't know your {parcel_term_en}, "
                "reply *don't know* and an agriculture officer will look up your land record._\n\n"
            )
        return ""

    @classmethod
    def _format_entity_label(
        cls,
        entity_key: DomainEntityKey | None,
        *,
        district: str | None = None,
        is_hindi: bool,
    ) -> str:
        """Converts canonical DomainEntityKey enum into state-aware Hindi or English label."""
        if entity_key is None:
            return "आवश्यक विवरण" if is_hindi else "required details"
        if entity_key == DomainEntityKey.SURVEY_NUMBER:
            is_mh = bool(district and district.strip().lower() in _MAHARASHTRA_DISTRICTS)
            if is_hindi:
                return "सर्वे / गट नंबर" if is_mh else "खसरा नंबर"
            return "survey / Gat number" if is_mh else "Khasra / survey number"
        if is_hindi:
            return _HINDI_ENTITY_LABELS.get(entity_key, "आवश्यक विवरण")
        return entity_key.value.replace("_", " ")
