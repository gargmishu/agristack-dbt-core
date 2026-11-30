"""IVR Voice TTS & Compact GSM-7 Plain-Text (USSD / SMS) Channel Formatters.

Formats pure spoken Devanagari Hindi or natural English voice scripts for Bhashini TTS
over SIP IVR, and strictly <= 160-character GSM-7 ASCII messages for USSD (*147#) and
TRAI DLT SMS channels.

See: decisions/step3.5_adaptive_multichannel_confirmation_delivery.md
"""

from __future__ import annotations

from src.config import get_helpline_number
from src.data_models.common import (
    ChannelType,
    DisbursementStatus,
    DomainEntityKey,
    RejectionReasonCode,
)
from src.data_models.notification import MAX_USSD_CHARACTERS, NotificationRequestPayload
from src.services.notification.notification_localization import (
    HINDI_FEMININE_ENTITIES,
    REJECTION_REASON_COMPACT,
    REJECTION_REASON_COMPACT_HINGLISH,
    format_citizen_survey_number,
    format_entity_label,
    format_localized_rejection_reason,
    format_spoken_mobile_tail,
    format_spoken_reference_id,
    format_spoken_village_hindi,
    format_statutory_inr_value,
    parcel_term_for_district,
    resolve_escalation_reason_text,
    to_ascii_gsm_crop,
    to_ascii_gsm_district,
    to_spoken_devanagari,
    to_spoken_survey_english,
    to_spoken_survey_hindi,
)

__all__ = [
    "format_ivr_voice_text",
    "format_plain_text_message",
]


def format_ivr_voice_text(request: NotificationRequestPayload) -> str:
    """Formats pure spoken Hindi (Devanagari) or English text for IVR TTS synthesis."""
    is_hindi = request.language_locale.is_hindi
    if request.governance_action.is_approval:
        return _format_ivr_approval_text(request, is_hindi=is_hindi)
    if request.governance_action.is_review:
        return _format_ivr_review_text(request, is_hindi=is_hindi)
    if request.governance_action.is_rejection:
        return _format_ivr_rejection_text(request, is_hindi=is_hindi)
    return _format_ivr_inquiry_or_reprompt(request, is_hindi=is_hindi)


def format_plain_text_message(request: NotificationRequestPayload) -> str:
    """Formats compact channel-specific plain text strictly <= 160 chars for SMS and USSD."""
    is_ussd = request.channel_type == ChannelType.USSD
    is_hindi = request.language_locale.is_hindi
    if request.governance_action.is_approval:
        message = _format_plain_text_approval(request, is_ussd=is_ussd, is_hindi=is_hindi)
    elif request.governance_action.is_review:
        message = _format_plain_text_review(request, is_ussd=is_ussd, is_hindi=is_hindi)
    elif request.governance_action.is_rejection:
        message = _format_plain_text_rejection(request, is_ussd=is_ussd, is_hindi=is_hindi)
    else:
        message = _format_plain_text_inquiry_or_reprompt(
            request, is_ussd=is_ussd, is_hindi=is_hindi
        )
    return message[:MAX_USSD_CHARACTERS]


# -----------------------------------------------------------------------------
# Private IVR & GSM-7 Formatters (Strictly at Bottom)
# -----------------------------------------------------------------------------


def _format_ivr_approval_text(
    request: NotificationRequestPayload,
    *,
    is_hindi: bool,
) -> str:
    """Formats natural spoken IVR approval with village, area, timeline & spaced digits."""
    amount_text = format_statutory_inr_value(request.approved_amount, include_commas=False)
    citizen_survey = format_citizen_survey_number(request.verified_survey_number)
    spoken_reference = format_spoken_reference_id(request.disbursement_txn_id)
    if is_hindi:
        return _format_ivr_approval_hindi(
            request,
            amount_text=amount_text,
            citizen_survey=citizen_survey,
            spoken_reference=spoken_reference,
        )
    return _format_ivr_approval_english(
        request,
        amount_text=amount_text,
        citizen_survey=citizen_survey,
        spoken_reference=spoken_reference,
    )


def _format_ivr_approval_hindi(
    request: NotificationRequestPayload,
    *,
    amount_text: str,
    citizen_survey: str | None,
    spoken_reference: str,
) -> str:
    """Formats spoken Devanagari Hindi IVR approval confirmation."""
    parcel_term_hindi = parcel_term_for_district(request.verified_district, is_hindi=True)
    spoken_district = to_spoken_devanagari(request.verified_district)
    spoken_crop = to_spoken_devanagari(request.verified_crop_name)
    spoken_survey = to_spoken_survey_hindi(citizen_survey)
    village_phrase = format_spoken_village_hindi(request.verified_village)
    area_phrase = (
        f"{request.verified_land_area_ha:g} हेक्टेयर भूमि के लिए "
        if request.verified_land_area_ha
        else ""
    )
    parcel_prefix = (
        f"आपके पंजीकृत मोबाइल नंबर से {village_phrase}{spoken_district} जिले में "
        f"{spoken_crop} की फसल, {parcel_term_hindi} {spoken_survey} की पुष्टि हो गई है। "
        if spoken_district and spoken_crop and spoken_survey
        else ""
    )
    amount_phrase = f"{amount_text} रुपये " if amount_text else "राहत राशि "
    return (
        f"{parcel_prefix}आपका फसल राहत आवेदन मंजूर हो गया है। "
        f"एस डी आर एफ नियम के अनुसार {area_phrase}{amount_phrase}2 से 3 कार्यदिवसों में "
        "आपके आधार से जुड़े बैंक खाते में भेजे जा रहे हैं। "
        f"आपका संदर्भ नंबर है {spoken_reference}, जो एस एम एस द्वारा भी भेजा गया है।"
    )


def _format_ivr_approval_english(
    request: NotificationRequestPayload,
    *,
    amount_text: str,
    citizen_survey: str | None,
    spoken_reference: str,
) -> str:
    """Formats spoken English IVR approval confirmation."""
    parcel_term_english = parcel_term_for_district(request.verified_district, is_hindi=False)
    spoken_survey_english = to_spoken_survey_english(citizen_survey)
    village_prefix_english = (
        f"village {request.verified_village}, " if request.verified_village else ""
    )
    area_phrase_english = (
        f" for {request.verified_land_area_ha:g} hectares under MHA SDRF norms"
        if request.verified_land_area_ha
        else ""
    )
    parcel_prefix_english = (
        f"Verified {parcel_term_english} {spoken_survey_english} for {request.verified_crop_name} "
        f"in {village_prefix_english}{request.verified_district} via your registered mobile "
        "number. "
        if request.verified_district and request.verified_crop_name and spoken_survey_english
        else ""
    )
    amount_phrase_english = f" for {amount_text} rupees" if amount_text else ""
    return (
        f"{parcel_prefix_english}Your crop loss relief claim is approved{amount_phrase_english}"
        f"{area_phrase_english}, being credited to your Aadhaar-linked bank account within 2 to 3 "
        f"working days. Your reference number is {spoken_reference}, also sent by SMS."
    )


def _format_ivr_review_text(
    request: NotificationRequestPayload,
    *,
    is_hindi: bool,
) -> str:
    """Formats spoken IVR officer-review confirmation with read-back, reason & spaced digits."""
    citizen_survey = format_citizen_survey_number(request.verified_survey_number)
    spoken_case = format_spoken_reference_id(request.escalation_case_id)
    parcel_term_hindi = parcel_term_for_district(request.verified_district, is_hindi=True)
    parcel_term_english = parcel_term_for_district(request.verified_district, is_hindi=False)

    if is_hindi:
        spoken_district = to_spoken_devanagari(request.verified_district)
        spoken_crop = to_spoken_devanagari(request.verified_crop_name)
        spoken_survey = to_spoken_survey_hindi(citizen_survey)
        survey_part = f", {parcel_term_hindi} {spoken_survey}" if spoken_survey else ""
        detail_prefix = (
            f"{spoken_district} जिले में {spoken_crop} की फसल{survey_part} का विवरण दर्ज हुआ। "
            if spoken_district and spoken_crop
            else ""
        )
        reason_hindi = resolve_escalation_reason_text(request.escalation_reason_hint, is_hindi=True)
        reason_sentence = f"क्योंकि {reason_hindi}, " if reason_hindi else ""
        return (
            f"{detail_prefix}{reason_sentence}"
            "आपका आवेदन जिला कृषि अधिकारी के पास सत्यापन के लिए भेजा गया है। "
            "जांच में 2 से 3 कार्यदिवस लगते हैं। "
            f"आपका केस नंबर है {spoken_case}, जो एस एम एस द्वारा भी भेजा गया है।"
        )

    spoken_survey_english = to_spoken_survey_english(citizen_survey)
    survey_part_english = (
        f", {parcel_term_english} {spoken_survey_english}" if spoken_survey_english else ""
    )
    detail_prefix_english = (
        f"Recorded {request.verified_crop_name} in {request.verified_district}"
        f"{survey_part_english}. "
        if request.verified_district and request.verified_crop_name
        else ""
    )
    reason_english = resolve_escalation_reason_text(request.escalation_reason_hint, is_hindi=False)
    reason_clause_english = f"{reason_english}. " if reason_english else ""
    return (
        f"{detail_prefix_english}{reason_clause_english}"
        "Your application is forwarded to the District Agricultural Officer for review, "
        "typically completed within 2 to 3 working days. "
        f"Your case reference is {spoken_case}, also sent by SMS. "
        "Call back anytime and ask for claim status."
    )


def _format_ivr_rejection_text(
    request: NotificationRequestPayload,
    *,
    is_hindi: bool,
) -> str:
    """Formats voice-native spoken IVR rejection with ASR read-back and zero channel leaks."""
    reason_code = request.rejection_reason or RejectionReasonCode.OTHER
    citizen_survey = format_citizen_survey_number(request.verified_survey_number)
    parcel_term_hindi = parcel_term_for_district(request.verified_district, is_hindi=True)
    parcel_term_english = parcel_term_for_district(request.verified_district, is_hindi=False)

    if is_hindi:
        spoken_district = to_spoken_devanagari(request.verified_district)
        spoken_crop = to_spoken_devanagari(request.verified_crop_name)
        spoken_survey = to_spoken_survey_hindi(citizen_survey)
        readback = (
            f"हमें {spoken_district} जिले में {spoken_crop} की फसल, "
            f"{parcel_term_hindi} {spoken_survey} की जानकारी मिली। "
            if spoken_district and spoken_crop and spoken_survey
            else ""
        )
        hindi_reason = format_localized_rejection_reason(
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
            spoken_example_hindi = (
                "124 बटा 2 ए" if "सर्वे" in parcel_term_hindi else "104 बटा 2 या 45 बटा 1 बी"
            )
            voice_next_step = (
                f"केवल सही {parcel_term_hindi} (जैसे {spoken_example_hindi}) या जिला बोलें, "
                "शुरू से शुरू करने हेतु 'नया आवेदन' बोलें, या अधिकारी समीक्षा हेतु 'अपील' बोलें।"
            )
        return (
            f"{readback}माफ़ कीजिए, आपका आवेदन अभी मंजूर नहीं हो सका, "
            f"क्योंकि {hindi_reason} {voice_next_step}"
        )

    spoken_survey_english = to_spoken_survey_english(citizen_survey)
    readback_english = (
        f"We heard {request.verified_crop_name} in {request.verified_district}, "
        f"{parcel_term_english} {spoken_survey_english}. "
        if request.verified_district and request.verified_crop_name and spoken_survey_english
        else ""
    )
    english_reason = format_localized_rejection_reason(
        reason_code,
        district=request.verified_district,
        is_hindi=False,
    )
    if reason_code == RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON:
        voice_next_step_english = "Say 'status' to hear details of your approved payout."
    elif reason_code == RejectionReasonCode.INELIGIBLE_CROP_TYPE:
        voice_next_step_english = (
            "Please speak just the corrected crop name, say 'start over' for a fresh "
            "application, or say 'appeal' for District Agricultural Officer review."
        )
    elif reason_code == RejectionReasonCode.POLICY_EXCLUSION:
        voice_next_step_english = (
            "Please speak just the corrected district or crop name, say 'start over' for a "
            "fresh application, or say 'appeal' for District Agricultural Officer review."
        )
    else:
        spoken_example_english = (
            "124 slash 2 A"
            if parcel_term_english == "Survey No."
            else "104 slash 2 or 45 slash 1 B"
        )
        voice_next_step_english = (
            f"Please speak just the corrected {parcel_term_english} "
            f"(for example {spoken_example_english}) or district, say 'start over' for a fresh "
            "application, or say 'appeal' for District Agricultural Officer review."
        )
    return (
        f"{readback_english}Your application could not be approved at this time. "
        f"{english_reason} {voice_next_step_english}"
    )


def _format_ivr_inquiry_or_reprompt(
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
        spoken_tail = format_spoken_mobile_tail(request.masked_mobile_number)
        mobile_hindi = (
            f"अंतिम 4 अंक {spoken_tail} वाले पंजीकृत मोबाइल नंबर"
            if spoken_tail
            else "इस पंजीकृत मोबाइल नंबर"
        )
        mobile_english = (
            f"registered mobile number ending in {spoken_tail}"
            if spoken_tail
            else "this registered mobile number"
        )
        return (
            f"{mobile_hindi} से जुड़े किसान खाते पर अभी कोई सक्रिय आवेदन दर्ज नहीं है। "
            "नया आवेदन करने के लिए कृपया अपना जिला, फसल और खसरा या सर्वे नंबर बोलें।"
            if is_hindi
            else f"No active crop loss relief claim was found for {mobile_english}. "
            "Please speak your district, crop name, and parcel number to apply."
        )
    if request.is_no_claim_to_appeal:
        spoken_tail = format_spoken_mobile_tail(request.masked_mobile_number)
        mobile_hindi = (
            f"अंतिम 4 अंक {spoken_tail} वाले पंजीकृत मोबाइल नंबर"
            if spoken_tail
            else "इस पंजीकृत मोबाइल नंबर"
        )
        mobile_english = (
            f"registered mobile number ending in {spoken_tail}"
            if spoken_tail
            else "this registered mobile number"
        )
        return (
            f"{mobile_hindi} पर अपील के लिए कोई अस्वीकृत आवेदन नहीं मिला। "
            "नया आवेदन करने के लिए कृपया अपना जिला, फसल और खसरा या सर्वे नंबर बोलें।"
            if is_hindi
            else f"No rejected claim was found for {mobile_english} to appeal. "
            "Please speak your district, crop name, and parcel number to apply first."
        )

    entity_label = format_entity_label(
        request.missing_entity,
        district=request.verified_district,
        is_hindi=is_hindi,
    )
    if is_hindi:
        spoken_district = to_spoken_devanagari(request.verified_district)
        spoken_crop = to_spoken_devanagari(request.verified_crop_name)
        possessive_hindi = "अपनी" if request.missing_entity in HINDI_FEMININE_ENTITIES else "अपना"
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
        restart_prefix_hindi = (
            "पिछला विवरण हटा दिया गया है, आइए शुरू से नया आवेदन करें। " if request.is_fresh_restart else ""
        )
        return (
            f"{restart_prefix_hindi}{confirmed_prefix}कृपया {possessive_hindi} "
            f"{entity_label} बोलें।{unknown_tip}"
        )
    restart_prefix_english = (
        "Previous entries cleared, let's start a fresh application. "
        if request.is_fresh_restart
        else ""
    )
    return f"{restart_prefix_english}Please provide your {entity_label} to complete your claim."


def _format_plain_text_approval(
    request: NotificationRequestPayload,
    *,
    is_ussd: bool,
    is_hindi: bool,
) -> str:
    """Formats compact GSM-7 approval or settlement receipt in Hinglish or English."""
    txn_id = str(request.disbursement_txn_id or "")
    if request.disbursement_status == DisbursementStatus.FAILED:
        return _format_plain_text_failed_approval(txn_id=txn_id, is_hindi=is_hindi)

    amount_text = format_statutory_inr_value(request.approved_amount, include_commas=False)
    parcel_tag = _build_plain_text_parcel_tag(request, is_hindi=is_hindi)
    if request.disbursement_status == DisbursementStatus.SUCCESS:
        return _format_plain_text_credited_approval(
            amount_text=amount_text,
            parcel_tag=parcel_tag,
            txn_id=txn_id,
            is_hindi=is_hindi,
        )
    return _format_plain_text_pending_approval(
        request,
        amount_text=amount_text,
        parcel_tag=parcel_tag,
        is_ussd=is_ussd,
        is_hindi=is_hindi,
    )


def _build_plain_text_parcel_tag(
    request: NotificationRequestPayload,
    *,
    is_hindi: bool,
) -> str:
    """Builds compact parenthesized ASCII parcel summary for GSM-7 approval messages."""
    citizen_survey = format_citizen_survey_number(request.verified_survey_number)
    parcel_term = parcel_term_for_district(request.verified_district, is_hindi=False, compact=True)
    district_ascii = to_ascii_gsm_district(request.verified_district)
    crop_ascii = to_ascii_gsm_crop(request.verified_crop_name, is_hindi=is_hindi)
    if district_ascii and crop_ascii and citizen_survey:
        return f" ({district_ascii}, {crop_ascii}, {parcel_term} {citizen_survey})"
    return ""


def _format_plain_text_failed_approval(*, txn_id: str, is_hindi: bool) -> str:
    """Formats GSM-7 bank-failure guidance with progressive compaction preserving full TXN ID."""
    helpline = get_helpline_number()
    if is_hindi:
        return _select_fitting_gsm_candidate(
            (
                f"AgriStack: Bhugtan FAIL (Ref {txn_id}). "
                f"Bank me Aadhaar-DBT link karayen aur {helpline} par call karen.",
                f"AgriStack: Bhugtan FAIL (Ref {txn_id}). Aadhaar-DBT link karen; help {helpline}.",
                f"AgriStack: Bhugtan FAIL. Ref: {txn_id}.",
            ),
            txn_id=txn_id,
        )
    return _select_fitting_gsm_candidate(
        (
            f"AgriStack: Payment FAILED (Ref {txn_id}). "
            f"Seed Aadhaar at bank branch & call {helpline} to retry.",
            f"AgriStack: Pay FAILED (Ref {txn_id}). Seed Aadhaar at bank; call {helpline}.",
            f"AgriStack: Pay FAIL. Ref: {txn_id}.",
        ),
        txn_id=txn_id,
    )


def _format_plain_text_credited_approval(
    *,
    amount_text: str,
    parcel_tag: str,
    txn_id: str,
    is_hindi: bool,
) -> str:
    """Formats GSM-7 bank-credited receipt with progressive compaction preserving full TXN ID."""
    amount_token = f"Rs.{amount_text} " if amount_text else ""
    body_prefix = (
        f"AgriStack: Jama! {amount_token}DBT bank me aaya"
        if is_hindi
        else f"AgriStack: Paid! {amount_token}DBT credited"
    )
    return _select_fitting_gsm_candidate(
        (
            f"{body_prefix}{parcel_tag}. Ref: {txn_id}.",
            f"{body_prefix}. Ref: {txn_id}.",
        ),
        txn_id=txn_id,
    )


def _format_plain_text_pending_approval(
    request: NotificationRequestPayload,
    *,
    amount_text: str,
    parcel_tag: str,
    is_ussd: bool,
    is_hindi: bool,
) -> str:
    """Formats GSM-7 approved/pending notice, compacting progressively to protect full TXN ID."""
    txn_id = str(request.disbursement_txn_id or "")
    area_tag = f" {request.verified_land_area_ha:g}ha" if request.verified_land_area_ha else ""
    amount_only_token = f"Rs.{amount_text} " if amount_text else ""
    if amount_text:
        amount_area_token = f"Rs.{amount_text}{area_tag} "
    else:
        amount_area_token = f"{area_tag.strip()} " if area_tag else ""

    note_suffix = _resolve_ussd_sms_note_suffix(
        is_status_check=request.is_status_check,
        is_ussd=is_ussd,
        is_hindi=is_hindi,
    )
    if is_hindi:
        prefix = "Status: Manzur," if request.is_status_check else "Manzur!"
        settlement_body = "SDRF DBT bank me 2-3 din me"
    else:
        prefix = "Status: Approved," if request.is_status_check else "Approved!"
        settlement_body = "SDRF DBT to bank in 2-3d"

    return _select_fitting_gsm_candidate(
        (
            f"AgriStack: {prefix} {amount_area_token}{settlement_body}"
            f"{parcel_tag}. Ref: {txn_id}{note_suffix}.",
            f"AgriStack: {prefix} {amount_area_token}{settlement_body}. "
            f"Ref: {txn_id}{note_suffix}.",
            f"AgriStack: {prefix} {amount_only_token}{settlement_body}. "
            f"Ref: {txn_id}{note_suffix}.",
            f"AgriStack: {prefix} {amount_only_token}{settlement_body}. Ref: {txn_id}.",
        ),
        txn_id=txn_id,
    )


def _select_fitting_gsm_candidate(candidates: tuple[str, ...], *, txn_id: str) -> str:
    """Returns the first GSM-7 candidate <= 160 chars, falling back to minimal Ref envelope."""
    for candidate in candidates:
        if len(candidate) <= MAX_USSD_CHARACTERS:
            return candidate
    return f"AgriStack: Ref: {txn_id}."


def _resolve_ussd_sms_note_suffix(
    *,
    is_status_check: bool,
    is_ussd: bool,
    is_hindi: bool,
) -> str:
    """Returns compact USSD '(SMS sent)' suffix for non-status approval receipts."""
    if is_status_check or not is_ussd:
        return ""
    return " (SMS bheja)" if is_hindi else " (SMS sent)"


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
            action_hindi = (
                "*147# dial karke 1 dabayen" if is_ussd else "Zila, Fasal aur Khasra/Survey bhejen"
            )
            return (
                f"AgriStack: Sandesh manya nahi hai. Aavedan hetu {action_hindi}. Help: {helpline}."
            )
        action_english = (
            "Dial *147# & press 1" if is_ussd else "Send District, Crop & Khasra/Survey"
        )
        return (
            f"AgriStack: Message format not recognized. {action_english} to apply. "
            f"Help: {helpline}."
        )

    if is_hindi:
        track_hindi = (
            "(SMS bheja). Status: *147# dial karen, 2 dabayen."
            if is_ussd
            else "Status hetu STATUS bhejen."
        )
        prefix_hindi = "Appeal darj! " if request.is_appeal_submission else ""
        return (
            f"AgriStack: {prefix_hindi}Adhikari jaanch (2-3 din). "
            f"Case: {request.escalation_case_id} {track_hindi}"
        )
    track_english = (
        "(SMS sent). Dial *147# & press 2 for status." if is_ussd else "Reply STATUS anytime."
    )
    prefix_english = "Appeal logged! " if request.is_appeal_submission else ""
    return (
        f"AgriStack: {prefix_english}Officer review (2-3 days). "
        f"Case: {request.escalation_case_id} {track_english}"
    )


def _format_plain_text_rejection(
    request: NotificationRequestPayload,
    *,
    is_ussd: bool,
    is_hindi: bool,
) -> str:
    """Formats compact ASCII GSM-7 rejection respecting USSD vs SMS contracts."""
    helpline = get_helpline_number()
    reason_code = request.rejection_reason or RejectionReasonCode.OTHER
    citizen_survey = format_citizen_survey_number(request.verified_survey_number)
    district_ascii = to_ascii_gsm_district(request.verified_district)
    echo_tag = f" ({district_ascii} {citizen_survey})" if district_ascii and citizen_survey else ""
    if is_hindi:
        short_reason_hindi = REJECTION_REASON_COMPACT_HINGLISH.get(
            reason_code,
            REJECTION_REASON_COMPACT_HINGLISH[RejectionReasonCode.OTHER],
        )
        cta_hindi = _format_plain_text_rejection_cta(
            reason_code=reason_code,
            helpline=helpline,
            is_ussd=is_ussd,
            is_hindi=True,
        )
        if reason_code == RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON:
            return f"AgriStack: Manzur nahi - {short_reason_hindi}. {cta_hindi}"
        candidate_hindi = f"AgriStack: Manzur nahi{echo_tag} - {short_reason_hindi}. {cta_hindi}"
        if len(candidate_hindi) <= MAX_USSD_CHARACTERS:
            return candidate_hindi
        return f"AgriStack: Manzur nahi - {short_reason_hindi}. {cta_hindi}"

    short_reason = REJECTION_REASON_COMPACT.get(
        reason_code,
        REJECTION_REASON_COMPACT[RejectionReasonCode.OTHER],
    )
    cta_english = _format_plain_text_rejection_cta(
        reason_code=reason_code,
        helpline=helpline,
        is_ussd=is_ussd,
        is_hindi=False,
    )
    if reason_code == RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON:
        return f"AgriStack: Not approved - {short_reason}. {cta_english}"
    candidate = f"AgriStack: Not approved{echo_tag} - {short_reason}. {cta_english}"
    if len(candidate) <= MAX_USSD_CHARACTERS:
        return candidate
    return f"AgriStack: Not approved - {short_reason}. {cta_english}"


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
        return _format_plain_text_menu(is_ussd=is_ussd, is_hindi=is_hindi, helpline=helpline)
    if request.is_no_active_claim_status:
        return _format_plain_text_no_claim(
            is_ussd=is_ussd,
            is_hindi=is_hindi,
            helpline=helpline,
            masked_mobile=request.masked_mobile_number,
        )
    if request.is_no_claim_to_appeal:
        return _format_plain_text_no_appeal(
            is_ussd=is_ussd,
            is_hindi=is_hindi,
            helpline=helpline,
            masked_mobile=request.masked_mobile_number,
        )
    return _format_plain_text_missing_slot(request, is_hindi=is_hindi)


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


def _format_plain_text_no_claim(
    *,
    is_ussd: bool,
    is_hindi: bool,
    helpline: str,
    masked_mobile: str | None = None,
) -> str:
    """Formats compact no-active-claim status notice with masked mobile suffix."""
    mobile_reference_hindi = f"Mobile {masked_mobile}" if masked_mobile else "Is panjikrit mobile"
    mobile_reference_english = (
        f"mobile {masked_mobile}" if masked_mobile else "this registered mobile"
    )
    if is_hindi:
        return (
            f"AgriStack: {mobile_reference_hindi} par koi sakriya dawa nahi hai. "
            f"*147# dial karke 1 dabayen. Help: {helpline}."
            if is_ussd
            else (
                f"AgriStack: {mobile_reference_hindi} par koi sakriya dawa nahi hai. "
                "Aavedan hetu Zila, Fasal, Khasra/Survey bhejen (jaise Sangrur, Dhan, 104/2)."
            )
        )
    return (
        f"AgriStack: No active claim for {mobile_reference_english}. "
        f"Dial *147# & press 1 to apply. Help: {helpline}."
        if is_ussd
        else (
            f"AgriStack: No active claim for {mobile_reference_english}. "
            "Reply District, Crop & Khasra (e.g. Sangrur, Rice, 104/2) to apply."
        )
    )


def _format_plain_text_no_appeal(
    *,
    is_ussd: bool,
    is_hindi: bool,
    helpline: str,
    masked_mobile: str | None = None,
) -> str:
    """Formats compact no-rejected-claim-to-appeal notice with masked mobile suffix."""
    mobile_reference_hindi = f" ({masked_mobile})" if masked_mobile else ""
    mobile_reference_english = f"mobile {masked_mobile}" if masked_mobile else "this mobile"
    if is_hindi:
        return (
            f"AgriStack: Appeal hetu koi aswikrit dawa nahi mila{mobile_reference_hindi}. "
            f"Pehle *147# dial karke 1 se aavedan karen. Help: {helpline}."
            if is_ussd
            else (
                f"AgriStack: Appeal hetu koi aswikrit dawa nahi mila{mobile_reference_hindi}. "
                f"Pehle Zila, Fasal, Khasra/Survey bhejkar aavedan karen. Help: {helpline}."
            )
        )
    return (
        f"AgriStack: No rejected claim on {mobile_reference_english} to appeal. "
        f"Dial *147# & press 1 to apply first. Help: {helpline}."
        if is_ussd
        else (
            f"AgriStack: No rejected claim on {mobile_reference_english} to appeal. "
            f"Send District, Crop & Khasra/Survey to apply first. Help: {helpline}."
        )
    )


def _format_plain_text_missing_slot(
    request: NotificationRequestPayload,
    *,
    is_hindi: bool,
) -> str:
    """Formats compact GSM-7 ASCII missing-slot reprompt for SMS."""
    parcel_term = parcel_term_for_district(request.verified_district, is_hindi=False, compact=True)
    district_ascii = to_ascii_gsm_district(request.verified_district)
    if request.missing_entity == DomainEntityKey.SURVEY_NUMBER:
        if is_hindi:
            crop_hindi = to_ascii_gsm_crop(request.verified_crop_name, is_hindi=True)
            captured_hindi = (
                f"{district_ascii}, {crop_hindi} darj hua. "
                if district_ascii and crop_hindi
                else ""
            )
            return (
                f"AgriStack: {captured_hindi}Kripya {parcel_term} no. bhejen (jaise 104/2) "
                "ya adhikari jaanch hetu 'pata nahi' likhen."
            )
        crop_english = to_ascii_gsm_crop(request.verified_crop_name, is_hindi=False)
        captured_prefix = (
            f"Got {district_ascii}, {crop_english}. "
            if district_ascii and crop_english
            else f"Missing {parcel_term} No. "
        )
        return (
            f"AgriStack: {captured_prefix}Reply with {parcel_term} No. (e.g. 104/2) "
            "or 'pata nahi' for officer check."
        )
    entity_label = format_entity_label(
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
        restart_prefix_hindi = "Naya aavedan shuru hua. " if request.is_fresh_restart else ""
        return f"AgriStack: {restart_prefix_hindi}Kripya apna {hinglish_label} bhejen."
    restart_prefix_english = "Previous entries cleared. " if request.is_fresh_restart else ""
    return (
        f"AgriStack: {restart_prefix_english}Missing {entity_label}. "
        f"Reply directly with your {entity_label}."
    )
