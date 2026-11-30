"""WhatsApp Rich Markdown Card Formatter (Bilingual User-Language + English).

Formats concise citizen-friendly WhatsApp cards for approvals, bank failures,
officer escalations, grievance appeals, rejections with targeted single-field retry
prompts, status checks with multi-claim histories, and slot reprompts.

See: decisions/step3.5_adaptive_multichannel_confirmation_delivery.md
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from src.config import get_helpline_number
from src.data_models.common import DisbursementStatus, RejectionReasonCode
from src.data_models.notification import NotificationRequestPayload
from src.services.notification.notification_localization import (
    HINDI_FEMININE_ENTITIES,
    MAHARASHTRA_DISTRICTS,
    format_citizen_survey_number,
    format_entity_clarification_hint,
    format_entity_label,
    format_escalation_reason_line,
    format_inr_amount,
    format_localized_rejection_reason,
    format_season_label,
    format_village_display_hindi,
    format_whatsapp_masked_mobile,
    parcel_term_for_district,
    to_ascii_gsm_crop,
    to_ascii_gsm_district,
    to_spoken_devanagari,
)

__all__ = ["format_whatsapp_card"]

_ADDITIONAL_CLAIM_STATUS_HINDI: Final[dict[str, str]] = {
    "APPROVED": "✅ स्वीकृत",
    "UNDER_REVIEW": "📋 जांच में",
    "REJECTED": "❌ अस्वीकृत",
}
_ADDITIONAL_CLAIM_STATUS_ENGLISH: Final[dict[str, str]] = {
    "APPROVED": "✅ Approved",
    "UNDER_REVIEW": "📋 Under Review",
    "REJECTED": "❌ Not Approved",
}


def format_whatsapp_card(request: NotificationRequestPayload) -> str:
    """Formats WhatsApp markdown cards in user's language plus English when non-English."""
    if not request.language_locale.is_hindi:
        return _format_single_language_whatsapp_card(request, is_hindi=False)

    hindi_card = _format_single_language_whatsapp_card(request, is_hindi=True)
    english_card = _format_single_language_whatsapp_card(request, is_hindi=False)
    return f"{hindi_card}\n\n──────────\n{english_card}"


# -----------------------------------------------------------------------------
# Private Helpers (Strictly at Bottom)
# -----------------------------------------------------------------------------


def _format_single_language_whatsapp_card(
    request: NotificationRequestPayload,
    *,
    is_hindi: bool,
) -> str:
    """Formats a complete single-language WhatsApp card with optional multi-claim history."""
    if request.governance_action.is_approval:
        primary_card = _format_whatsapp_approval_card(request, is_hindi=is_hindi)
    elif request.governance_action.is_review:
        primary_card = _format_whatsapp_review_card(request, is_hindi=is_hindi)
    elif request.governance_action.is_rejection:
        primary_card = _format_whatsapp_rejection_card(request, is_hindi=is_hindi)
    else:
        return _format_whatsapp_inquiry_or_reprompt(request, is_hindi=is_hindi)

    if request.is_status_check and request.additional_claim_records:
        extra_section = _format_whatsapp_additional_claims_section(
            request.additional_claim_records,
            is_hindi=is_hindi,
        )
        return f"{primary_card}\n\n{extra_section}"
    return primary_card


def _format_whatsapp_approval_card(
    request: NotificationRequestPayload,
    *,
    is_hindi: bool,
) -> str:
    """Formats concise WhatsApp approval, status-check, or bank-failure card."""
    formatted_amount = format_inr_amount(request.approved_amount)
    parcel_summary_line = _format_dpi_verification_block(request, is_hindi=is_hindi)
    amount_label = "स्वीकृत राशि" if is_hindi else "Approved Amount"
    amount_line = f"• *{amount_label}:* *{formatted_amount}*\n" if formatted_amount else ""
    txn_label = "संदर्भ संख्या" if is_hindi else "Reference"

    if request.disbursement_status == DisbursementStatus.FAILED:
        helpline = get_helpline_number()
        if is_hindi:
            return (
                "⚠️ *भुगतान रुका हुआ है — बैंक खाता जांचें*\n\n"
                f"{parcel_summary_line}"
                f"{amount_line}"
                f"• *{txn_label}:* `{request.disbursement_txn_id}`\n"
                "• *भुगतान स्थिति:* बैंक ट्रांसफ़र *विफल*\n\n"
                "• *अगला कदम:* अपनी बैंक शाखा जाकर आधार-डीबीटी लिंकिंग व KYC चालू कराएं। "
                f"सहायता हेतु टोल-फ्री *{helpline}* पर कॉल करें।"
            )
        return (
            "⚠️ *Payment Action Needed — Bank Transfer Failed*\n\n"
            f"{parcel_summary_line}"
            f"{amount_line}"
            f"• *{txn_label}:* `{request.disbursement_txn_id}`\n"
            "• *Payment Status:* Bank transfer *FAILED*\n\n"
            "• *Next Step:* Visit your bank branch to verify Aadhaar-DBT seeding & KYC. "
            f"Call toll-free {helpline} for assistance."
        )

    payment_line = _format_whatsapp_settlement_footer(
        disbursement_status=request.disbursement_status,
        is_hindi=is_hindi,
    )
    if is_hindi:
        header = (
            "🔍 *आवेदन स्टेटस — स्वीकृत*\n\n"
            if request.is_status_check
            else "🌾 *फसल राहत आवेदन स्वीकृत*\n\n"
        )
        return (
            f"{header}"
            f"{parcel_summary_line}"
            f"{amount_line}"
            f"• *{txn_label}:* `{request.disbursement_txn_id}`\n"
            f"{payment_line}"
        )

    header_english = (
        "🔍 *Claim Status — APPROVED*\n\n"
        if request.is_status_check
        else "🌾 *Crop Relief Claim APPROVED*\n\n"
    )
    return (
        f"{header_english}"
        f"{parcel_summary_line}"
        f"{amount_line}"
        f"• *{txn_label}:* `{request.disbursement_txn_id}`\n"
        f"{payment_line}"
    )


def _format_whatsapp_review_card(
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

    parcel_line = _format_partial_parcel_line(request, is_hindi=is_hindi)
    reason_line = format_escalation_reason_line(request, is_hindi=is_hindi)
    case_label = "केस संदर्भ संख्या" if is_hindi else "Case Reference"

    if request.is_appeal_submission:
        is_maharashtra = bool(
            request.verified_district
            and request.verified_district.strip().lower() in MAHARASHTRA_DISTRICTS
        )
        document_hindi = "7/12 (सातबारा) उतारा" if is_maharashtra else "जमाबंदी / खतौनी"
        document_english = (
            "7/12 (Satbara) land extract" if is_maharashtra else "Jamabandi / Khatauni extract"
        )
        if is_hindi:
            return (
                "⚖️ *अपील दर्ज की गई*\n\n"
                "आपके अस्वीकृत दावे पर अपील जिला कृषि अधिकारी के पास पुनः सत्यापन हेतु "
                "भेज दी गई है (अनुमानित समय: 2–3 कार्यदिवस)।\n\n"
                f"{parcel_line}"
                f"• *{case_label}:* `{request.escalation_case_id}`\n"
                f"• *दस्तावेज़ सुझाव:* अधिकारी के संपर्क करने पर {document_hindi} तैयार रखें।\n"
                "• *अगला कदम:* अपील का स्टेटस देखने के लिए कभी भी *2* भेजें।"
            )
        return (
            "⚖️ *AgriStack Grievance Appeal Logged*\n\n"
            "Your appeal has been forwarded to the District Agricultural Officer for "
            "re-verification (typical review time: 2–3 working days).\n\n"
            f"{parcel_line}"
            f"• *{case_label}:* `{request.escalation_case_id}`\n"
            f"• *Document Tip:* Keep your {document_english} handy if contacted.\n"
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
    request: NotificationRequestPayload,
    *,
    is_hindi: bool,
) -> str:
    """Formats plain-language localized rejection card with non-contradictory CTAs."""
    helpline = get_helpline_number()
    reason_code = request.rejection_reason or RejectionReasonCode.OTHER
    parcel_line = _format_partial_parcel_line(request, is_hindi=is_hindi)

    parcel_term_hindi = parcel_term_for_district(request.verified_district, is_hindi=True)
    parcel_term_english = parcel_term_for_district(request.verified_district, is_hindi=False)
    parcel_phrase_hindi = (
        parcel_term_hindi if "नंबर" in parcel_term_hindi else f"{parcel_term_hindi} नंबर"
    )

    is_duplicate = reason_code == RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON
    if is_hindi:
        hindi_reason = format_localized_rejection_reason(
            reason_code,
            district=request.verified_district,
            is_hindi=True,
        )
        next_step = _format_whatsapp_rejection_cta(
            reason_code=reason_code,
            parcel_label=parcel_phrase_hindi,
            helpline=helpline,
            is_hindi=True,
        )
        header_hindi = (
            "ℹ️ *आपका राहत आवेदन पहले से स्वीकृत है*\n\n"
            if is_duplicate
            else "❌ *आवेदन स्वीकृत नहीं हो सका*\n\n"
        )
        return (
            f"{header_hindi}{parcel_line}• *विवरण:* {hindi_reason}\n\n{next_step}"
            if is_duplicate
            else f"{header_hindi}{parcel_line}• *कारण:* {hindi_reason}\n\n{next_step}"
        )

    english_reason = format_localized_rejection_reason(
        reason_code,
        district=request.verified_district,
        is_hindi=False,
    )
    next_step_english = _format_whatsapp_rejection_cta(
        reason_code=reason_code,
        parcel_label=parcel_term_english,
        helpline=helpline,
        is_hindi=False,
    )
    if is_duplicate:
        return (
            "ℹ️ *AgriStack — Relief Claim Already Approved*\n\n"
            f"{parcel_line}"
            f"• *Details:* {english_reason}\n\n"
            f"{next_step_english}"
        )
    return (
        "❌ *Claim Not Approved*\n\n"
        f"{parcel_line}"
        f"• *Reason:* {english_reason}\n\n"
        f"{next_step_english}"
    )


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
    example_hindi = "`124/2A`" if is_survey else "`104/2` या `45/1B`"
    example_english = "`124/2A`" if is_survey else "`104/2` or `45/1B`"

    if is_hindi:
        if reason_code == RejectionReasonCode.LAND_RECORD_NOT_FOUND:
            fix_line = (
                f"• केवल सही *{parcel_label}* (जैसे {example_hindi}) या सही *जिला* भेजें "
                "— बाकी विवरण सुरक्षित है।\n"
            )
        elif reason_code == RejectionReasonCode.INELIGIBLE_CROP_TYPE:
            fix_line = (
                "• केवल सही *फसल का नाम* (जैसे धान/चावल, कपास, प्याज़) भेजें "
                f"— आपका जिला व {parcel_label} सुरक्षित है।\n"
            )
        elif reason_code == RejectionReasonCode.POLICY_EXCLUSION:
            fix_line = (
                "• केवल सही *जिला* (जैसे संगरूर, करनाल, पुणे) या *फसल का नाम* भेजें — बाकी विवरण सुरक्षित है।\n"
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
        fix_english = (
            f"• Reply with just the corrected *{parcel_label}* (e.g. {example_english}) "
            "or *District* — your other details are saved.\n"
        )
    elif reason_code == RejectionReasonCode.INELIGIBLE_CROP_TYPE:
        fix_english = (
            "• Reply with just the corrected *crop name* (e.g. Paddy/Rice, Cotton, Onion) — "
            f"your district & {parcel_label} are saved.\n"
        )
    elif reason_code == RejectionReasonCode.POLICY_EXCLUSION:
        fix_english = (
            "• Reply with just the corrected *District* (e.g. Sangrur, Karnal, Pune) "
            "or *crop name* — your other details are saved.\n"
        )
    else:
        fix_english = ""
    return (
        f"{fix_english}"
        "• Reply *1* (or *restart*) to start over from scratch.\n"
        "• Reply *3* to file an appeal.\n"
        f"• Call toll-free {helpline} for assisted help."
    )


def _format_whatsapp_inquiry_or_reprompt(
    request: NotificationRequestPayload,
    *,
    is_hindi: bool,
) -> str:
    """Formats WhatsApp greetings, polite closings, empty status/appeal, or slot prompts."""
    if request.is_polite_closing:
        return _format_whatsapp_polite_closing(is_hindi=is_hindi)
    if request.is_greeting_menu:
        return _format_whatsapp_greeting_menu(is_hindi=is_hindi)
    if request.is_no_active_claim_status:
        return _format_whatsapp_no_active_claim(
            season=request.verified_season,
            masked_mobile=request.masked_mobile_number,
            is_hindi=is_hindi,
        )
    if request.is_no_claim_to_appeal:
        return _format_whatsapp_no_claim_to_appeal(
            season=request.verified_season,
            masked_mobile=request.masked_mobile_number,
            is_hindi=is_hindi,
        )

    entity_label = format_entity_label(
        request.missing_entity,
        district=request.verified_district,
        is_hindi=False,
    )
    hindi_entity_label = format_entity_label(
        request.missing_entity,
        district=request.verified_district,
        is_hindi=True,
    )
    possessive_hindi = "अपनी" if request.missing_entity in HINDI_FEMININE_ENTITIES else "अपना"
    retry_prefix_hindi = (
        "माफ़ कीजिए, पिछला उत्तर समझ नहीं आया। "
        if is_hindi and request.previous_input_unrecognized
        else ""
    )
    retry_prefix_english = (
        "Sorry, we didn't recognize that entry. " if request.previous_input_unrecognized else ""
    )
    clarification_hint = format_entity_clarification_hint(
        missing_entity=request.missing_entity,
        district=request.verified_district,
        season=request.verified_season,
        is_hindi=is_hindi,
    )
    captured_line = _format_partial_parcel_line(request, is_hindi=is_hindi)
    captured_block = f"{captured_line}\n" if captured_line else ""
    restart_tip_hindi = (
        "\n_(शुरू से नया आवेदन करने हेतु *नया* या *restart* लिखें।)_" if captured_line else ""
    )
    restart_tip_english = (
        "\n_(Reply *restart* anytime to start over from scratch.)_" if captured_line else ""
    )
    restart_banner_hindi = (
        "🔄 _पिछला विवरण हटा दिया गया है — आइए शुरू से नया आवेदन करें।_\n\n"
        if request.is_fresh_restart
        else ""
    )
    restart_banner_english = (
        "🔄 _Previous entries cleared — let's start a fresh application._\n\n"
        if request.is_fresh_restart
        else ""
    )
    if is_hindi:
        header_hindi = (
            "ℹ️ *अतिरिक्त जानकारी आवश्यक*\n\n"
            if request.previous_input_unrecognized
            else "🌾 *फसल राहत आवेदन*\n\n"
        )
        prompt_hindi = (
            f"{retry_prefix_hindi}कृपया आगे बढ़ने के लिए "
            f"{possessive_hindi} *{hindi_entity_label}* बताएं।\n\n"
        )
        return (
            f"{header_hindi}"
            f"{restart_banner_hindi}"
            f"{captured_block}"
            f"{prompt_hindi}"
            f"{clarification_hint}"
            "कृपया नीचे लिखकर या 🎤 वॉइस नोट बोलकर उत्तर भेजें।"
            f"{restart_tip_hindi}"
        )
    header_english = (
        "ℹ️ *AgriStack Clarification Needed*\n\n"
        if request.previous_input_unrecognized
        else "🌾 *AgriStack Crop Relief Application*\n\n"
    )
    return (
        f"{header_english}"
        f"{restart_banner_english}"
        f"{captured_block}"
        f"{retry_prefix_english}Please provide your *{entity_label}* "
        "to proceed with your claim.\n\n"
        f"{clarification_hint}"
        "Reply directly by text or 🎤 voice note with the requested details."
        f"{restart_tip_english}"
    )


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


def _format_whatsapp_settlement_footer(
    *,
    disbursement_status: DisbursementStatus | None,
    is_hindi: bool,
) -> str:
    """Formats a single concise payment status bullet for WhatsApp approval cards."""
    if disbursement_status == DisbursementStatus.SUCCESS:
        if is_hindi:
            return "• *भुगतान:* आधार-लिंक्ड बैंक खाते में सफलतापूर्वक जमा हो गया है।"
        return "• *Payment:* Credited to your Aadhaar-linked bank account."
    if is_hindi:
        return "• *भुगतान:* 2–3 कार्यदिवसों में आधार-लिंक्ड बैंक खाते में जमा होगा।"
    return "• *Payment:* Crediting to your Aadhaar-linked bank account within 2–3 working days."


def _format_dpi_verification_block(
    request: NotificationRequestPayload,
    *,
    is_hindi: bool = False,
) -> str:
    """Formats concise land parcel details (district, crop, parcel, optional village/area)."""
    citizen_survey = format_citizen_survey_number(request.verified_survey_number)
    if not (request.verified_district and request.verified_crop_name and citizen_survey):
        return ""
    season_display = format_season_label(request.verified_season, is_hindi=is_hindi)
    season_tag = f" ({season_display})" if season_display else ""

    if is_hindi:
        village_hindi = format_village_display_hindi(request.verified_village)
        district_hindi = (
            to_spoken_devanagari(request.verified_district)
            if request.verified_district.strip().lower() != "barabanki"
            else request.verified_district
        )
        display_crop = to_spoken_devanagari(request.verified_crop_name)
        parcel_term_hindi = (
            "Khasra"
            if request.verified_district.strip().lower() == "barabanki"
            else parcel_term_for_district(request.verified_district, is_hindi=True)
        )
        area_part_hindi = (
            f" · {request.verified_land_area_ha:g} हेक्टेयर" if request.verified_land_area_ha else ""
        )
        return (
            f"• *भूमि विवरण:* {village_hindi}{district_hindi} · "
            f"{display_crop} · {parcel_term_hindi} `{citizen_survey}`"
            f"{area_part_hindi}{season_tag}\n"
        )

    parcel_term_english = parcel_term_for_district(request.verified_district, is_hindi=False)
    village_prefix_english = f"{request.verified_village}, " if request.verified_village else ""
    area_part_english = (
        f" · {request.verified_land_area_ha:g} ha" if request.verified_land_area_ha else ""
    )
    district_english = to_ascii_gsm_district(request.verified_district)
    crop_english = to_ascii_gsm_crop(request.verified_crop_name, is_hindi=False)
    return (
        f"• *Land Details:* {village_prefix_english}{district_english} · "
        f"{crop_english} · {parcel_term_english} `{citizen_survey}`"
        f"{area_part_english}{season_tag}\n"
    )


def _format_partial_parcel_line(
    request: NotificationRequestPayload,
    *,
    is_hindi: bool = False,
) -> str:
    """Formats stated district/crop/parcel summary using state-accurate terminology."""
    citizen_survey = format_citizen_survey_number(request.verified_survey_number)
    parcel_term = parcel_term_for_district(request.verified_district, is_hindi=is_hindi)
    district_display = (
        to_spoken_devanagari(request.verified_district)
        if is_hindi
        else to_ascii_gsm_district(request.verified_district)
    )
    crop_display = (
        to_spoken_devanagari(request.verified_crop_name)
        if is_hindi
        else to_ascii_gsm_crop(request.verified_crop_name, is_hindi=False)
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
    additional_records: tuple[dict[str, str], ...],
    *,
    is_hindi: bool,
) -> str:
    """Formats a compact history of other claims registered on the same mobile number."""
    header = "*इस नंबर के अन्य आवेदन:*" if is_hindi else "*Other Claims on this Mobile Number:*"
    bullet_lines = [
        header,
        *(
            _format_whatsapp_additional_claim_line(record, is_hindi=is_hindi)
            for record in additional_records
        ),
    ]
    return "\n".join(bullet_lines)


def _format_whatsapp_additional_claim_line(
    record: Mapping[str, str],
    *,
    is_hindi: bool,
) -> str:
    """Formats one secondary claim history bullet with localized status, parcel, and INR amount."""
    raw_status = record.get("status", "")
    status_labels = _ADDITIONAL_CLAIM_STATUS_HINDI if is_hindi else _ADDITIONAL_CLAIM_STATUS_ENGLISH
    badge = status_labels.get(raw_status, raw_status or "Recorded")
    raw_district = record.get("district")
    raw_crop = record.get("crop")
    citizen_survey = format_citizen_survey_number(record.get("survey"))
    parcel_term = parcel_term_for_district(raw_district, is_hindi=is_hindi)
    district_display = (
        to_spoken_devanagari(raw_district) if is_hindi else to_ascii_gsm_district(raw_district)
    )
    crop_display = (
        to_spoken_devanagari(raw_crop) if is_hindi else to_ascii_gsm_crop(raw_crop, is_hindi=False)
    )
    formatted_amount = _format_additional_claim_amount(record.get("amount"))
    survey_part = f"{parcel_term} `{citizen_survey}`" if citizen_survey else ""
    parts = [
        part
        for part in (badge, formatted_amount, district_display, crop_display, survey_part)
        if part
    ]
    season_display = format_season_label(record.get("season"), is_hindi=is_hindi)
    season_suffix = f" ({season_display})" if season_display else ""
    reference_suffix = f" · `{record['reference']}`" if record.get("reference") else ""
    return f"• {' · '.join(parts)}{season_suffix}{reference_suffix}"


def _format_additional_claim_amount(raw_amount: str | None) -> str:
    """Parses a numeric string from secondary claim summaries into statutory formatted INR."""
    if not raw_amount:
        return ""
    try:
        numeric_amount = float(raw_amount)
    except ValueError:
        return ""
    return format_inr_amount(numeric_amount)


def _format_whatsapp_no_active_claim(
    *,
    season: str | None,
    masked_mobile: str | None = None,
    is_hindi: bool,
) -> str:
    """Formats localized WhatsApp response when CHECK_STATUS finds no claim for the mobile."""
    _ = season
    helpline = get_helpline_number()
    whatsapp_mobile = format_whatsapp_masked_mobile(masked_mobile)
    mobile_hindi = (
        f"पंजीकृत मोबाइल नंबर `{whatsapp_mobile}`" if whatsapp_mobile else "इस पंजीकृत मोबाइल नंबर"
    )
    mobile_english = (
        f"registered mobile number `{whatsapp_mobile}`"
        if whatsapp_mobile
        else "this registered mobile number"
    )
    if is_hindi:
        return (
            "🔍 *आवेदन स्टेटस*\n\n"
            f"{mobile_hindi} से जुड़ी किसान पहचान के लिए अभी कोई सक्रिय राहत "
            "आवेदन दर्ज नहीं है।\n\n"
            "• नया आवेदन करने के लिए *1* भेजें (या *जिला, फसल व खसरा/सर्वे नंबर* लिखें/बोलें)।\n"
            f"• किसी अन्य फ़ोन से आवेदन कर रहे हैं? सहायता हेतु *{helpline}* पर कॉल करें।"
        )
    return (
        "🔍 *AgriStack Claim Status*\n\n"
        f"No active crop loss relief claim was found for {mobile_english} "
        "(linked Farmer ID).\n\n"
        "• Reply *1* (or share your *District, Crop & Khasra/Survey No.*) to apply.\n"
        f"• Applying from another phone? Dial toll-free {helpline} for assisted help."
    )


def _format_whatsapp_no_claim_to_appeal(
    *,
    season: str | None,
    masked_mobile: str | None = None,
    is_hindi: bool,
) -> str:
    """Formats localized response when option 3 is pressed with no rejected claim."""
    _ = season
    helpline = get_helpline_number()
    whatsapp_mobile = format_whatsapp_masked_mobile(masked_mobile)
    mobile_hindi = (
        f"पंजीकृत मोबाइल नंबर `{whatsapp_mobile}`" if whatsapp_mobile else "इस पंजीकृत मोबाइल नंबर"
    )
    mobile_english = (
        f"registered mobile number `{whatsapp_mobile}`"
        if whatsapp_mobile
        else "this registered mobile number"
    )
    if is_hindi:
        return (
            "ℹ️ *अपील हेतु कोई अस्वीकृत दावा नहीं*\n\n"
            f"{mobile_hindi} पर अपील करने के लिए कोई अस्वीकृत आवेदन नहीं मिला।\n\n"
            "• *1* — नया राहत आवेदन करें\n"
            "• *2* — आवेदन का स्टेटस जानें\n"
            f"• सहायता हेतु टोल-फ्री *{helpline}* पर कॉल करें।"
        )
    return (
        "ℹ️ *AgriStack Appeal Check*\n\n"
        f"No rejected claim was found for {mobile_english} "
        "(linked Farmer ID).\n\n"
        "• *1* — Submit a new claim\n"
        "• *2* — Check claim status\n"
        f"• Call toll-free {helpline} for assisted help."
    )
