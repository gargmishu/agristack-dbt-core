"""Multilingual Localization Tables & Pure Formatting Helpers for Outbound Notifications.

Provides Devanagari Hindi, Romanized Hinglish, and English vocabulary maps alongside
state-accurate parcel terminology (Khasra vs. Maharashtra Survey/Gat No.) and TTS/GSM-7
normalization helpers shared across WhatsApp, IVR Voice, USSD, and SMS formatters.

See: decisions/step3.5_adaptive_multichannel_confirmation_delivery.md
"""

from __future__ import annotations

import re
from typing import Final

from src.data_models.common import DomainEntityKey, RejectionReasonCode
from src.data_models.notification import NotificationRequestPayload
from src.domain.taxonomy import (
    EscalationReasonHint,
    resolve_citizen_survey_display,
    resolve_statutory_sdrf_amount_inr,
)

__all__ = [
    "ESCALATION_REASON_ENGLISH",
    "ESCALATION_REASON_HINDI",
    "HINDI_FEMININE_ENTITIES",
    "MAHARASHTRA_DISTRICTS",
    "REJECTION_REASON_COMPACT",
    "REJECTION_REASON_COMPACT_HINGLISH",
    "format_citizen_survey_number",
    "format_entity_clarification_hint",
    "format_entity_label",
    "format_escalation_reason_line",
    "format_inr_amount",
    "format_localized_rejection_reason",
    "format_season_label",
    "format_spoken_mobile_tail",
    "format_spoken_reference_id",
    "format_spoken_village_hindi",
    "format_statutory_inr_value",
    "format_village_display_hindi",
    "format_whatsapp_masked_mobile",
    "parcel_term_for_district",
    "resolve_escalation_reason_text",
    "to_ascii_gsm_crop",
    "to_ascii_gsm_district",
    "to_spoken_devanagari",
    "to_spoken_survey_english",
    "to_spoken_survey_hindi",
]

_SEASON_PARTS_COUNT: Final[int] = 2
_REFERENCE_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"(\d{4})-([A-Za-z0-9_]+)$")

MAHARASHTRA_DISTRICTS: Final[frozenset[str]] = frozenset(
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

HINDI_FEMININE_ENTITIES: Final[frozenset[DomainEntityKey]] = frozenset(
    {
        DomainEntityKey.CROP_NAME,
        DomainEntityKey.CROP_VARIETY,
        DomainEntityKey.SUBSIDY_SCHEME_ID,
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

_SEASON_HINDI_NAMES: Final[dict[str, str]] = {
    "KHARIF": "खरीफ",
    "RABI": "रबी",
    "ZAID": "जायद",
}

ESCALATION_REASON_HINDI: Final[dict[EscalationReasonHint, str]] = {
    EscalationReasonHint.APPEAL: "अस्वीकृत दावे पर किसान अपील की पुनः समीक्षा।",
    EscalationReasonHint.DCS_PENDING: "इस भूमि का डिजिटल फसल सर्वेक्षण अभी लंबित है।",
    EscalationReasonHint.DCS_DISPUTED: "इस भूमि के फसल सर्वेक्षण रिकॉर्ड में विसंगति पाई गई है।",
    EscalationReasonHint.UNKNOWN_KHASRA: (
        "खसरा / सर्वे नंबर दर्ज न होने के कारण राजस्व रिकॉर्ड से सत्यापन आवश्यक है।"
    ),
    EscalationReasonHint.MISSING_STATUTORY_PAYOUT_BASIS: (
        "भूमि क्षेत्रफल या वैधानिक एसडीआरएफ राहत राशि रिकॉर्ड में उपलब्ध न होने के कारण "
        "अधिकारी सत्यापन आवश्यक है।"
    ),
    EscalationReasonHint.VERIFICATION_NEEDED: ("भूमि व फसल विवरण का अधिकारी द्वारा सत्यापन आवश्यक है।"),
}

ESCALATION_REASON_ENGLISH: Final[dict[EscalationReasonHint, str]] = {
    EscalationReasonHint.APPEAL: "Citizen grievance appeal requesting officer re-verification",
    EscalationReasonHint.DCS_PENDING: (
        "Digital Crop Survey verification is pending for this land record"
    ),
    EscalationReasonHint.DCS_DISPUTED: (
        "Digital Crop Survey record for this land requires officer resolution"
    ),
    EscalationReasonHint.UNKNOWN_KHASRA: (
        "Khasra or survey number not provided; revenue land record lookup required"
    ),
    EscalationReasonHint.MISSING_STATUTORY_PAYOUT_BASIS: (
        "Statutory SDRF relief amount or verified land area is missing from cadastral records; "
        "officer review required"
    ),
    EscalationReasonHint.VERIFICATION_NEEDED: (
        "Manual verification of submitted land and crop details required"
    ),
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

REJECTION_REASON_COMPACT: Final[dict[RejectionReasonCode, str]] = {
    RejectionReasonCode.LAND_RECORD_NOT_FOUND: "Khasra/Survey not found in land records",
    RejectionReasonCode.INELIGIBLE_CROP_TYPE: "Crop not recorded on plot in crop survey",
    RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON: "Already claimed this season (1/season)",
    RejectionReasonCode.IDENTITY_NOT_VERIFIED: "Mobile not linked to Farmer Registry",
    RejectionReasonCode.POLICY_EXCLUSION: "District/crop outside active relief notice",
    RejectionReasonCode.INELIGIBLE_LAND_SIZE: "Land size outside eligible limit",
    RejectionReasonCode.ADVERSARIAL_ATTEMPT: "Message format not recognized",
    RejectionReasonCode.OTHER: "Scheme eligibility criteria not met",
}

REJECTION_REASON_COMPACT_HINGLISH: Final[dict[RejectionReasonCode, str]] = {
    RejectionReasonCode.LAND_RECORD_NOT_FOUND: "Bhumi record me Khasra/Survey nahi mila",
    RejectionReasonCode.INELIGIBLE_CROP_TYPE: "Fasal survey me yeh fasal darj nahi",
    RejectionReasonCode.DUPLICATE_CLAIM_ACTIVE_SEASON: "Is season me 1 dawa pehle se manzur hai",
    RejectionReasonCode.IDENTITY_NOT_VERIFIED: "Mobile kisan registry se link nahi hai",
    RejectionReasonCode.POLICY_EXCLUSION: "Zila ya fasal is yojana me shamil nahi",
    RejectionReasonCode.INELIGIBLE_LAND_SIZE: "Bhumi kshetrafal yojana seema se bahar",
    RejectionReasonCode.ADVERSARIAL_ATTEMPT: "Sandesh samajh nahi aaya",
    RejectionReasonCode.OTHER: "Yojana patrata sharten puri nahi hui",
}


def parcel_term_for_district(
    district: str | None,
    *,
    is_hindi: bool,
    compact: bool = False,
) -> str:
    """Returns state-accurate land record label: Survey No. (Maharashtra) vs Khasra (North)."""
    is_maharashtra = bool(district and district.strip().lower() in MAHARASHTRA_DISTRICTS)
    if is_maharashtra:
        if is_hindi:
            return "सर्वे नंबर"
        return "Survey" if compact else "Survey No."
    if is_hindi:
        return "खसरा"
    return "Khasra"


def format_spoken_reference_id(raw_reference_id: str | None) -> str:
    """Formats TXN/Case IDs into clear TTS-friendly spaced digits (e.g. '2026, 5 0 5 0 8 8')."""
    if not raw_reference_id or not raw_reference_id.strip():
        return ""
    cleaned = raw_reference_id.strip()
    match = _REFERENCE_ID_PATTERN.search(cleaned)
    if match:
        year_part, number_part = match.groups()
        spaced_characters = " ".join(character for character in number_part if character != "_")
        return f"{year_part}, {spaced_characters}"
    return cleaned


def to_spoken_survey_hindi(citizen_survey: str | None) -> str:
    """Converts alphanumeric survey IDs like '99/4C' into natural spoken Hindi."""
    if not citizen_survey:
        return ""
    letter_map = {"A": " ए", "B": " बी", "C": " सी", "D": " डी"}
    spoken = citizen_survey.replace("/", " बटा ")
    for latin_char, hindi_char in letter_map.items():
        spoken = spoken.replace(latin_char, hindi_char)
    return spoken.strip()


def to_spoken_survey_english(citizen_survey: str | None) -> str:
    """Converts alphanumeric survey IDs like '202/1B' into natural spoken English."""
    if not citizen_survey:
        return ""
    return re.sub(r"(\d)([A-Za-z])\b", r"\1 \2", citizen_survey.replace("/", " slash ")).strip()


def format_spoken_village_hindi(verified_village: str | None) -> str:
    """Formats revenue village prefix in Devanagari for Hindi IVR TTS."""
    if not verified_village:
        return ""
    village_only = verified_village.split("(", maxsplit=1)[0].strip()
    spoken_village = to_spoken_devanagari(village_only)
    return f"गाँव {spoken_village}, " if spoken_village else ""


def format_village_display_hindi(verified_village: str | None) -> str:
    """Transliterates 'Village (Tehsil)' into clean Devanagari for Hindi WhatsApp cards."""
    if not verified_village:
        return ""
    match = re.match(r"^\s*([^(]+?)\s*\(([^)]+)\)\s*$", verified_village)
    if match:
        village_hindi = to_spoken_devanagari(match.group(1).strip())
        tehsil_hindi = to_spoken_devanagari(match.group(2).strip())
        return f"गाँव {village_hindi} ({tehsil_hindi}), "
    return f"गाँव {to_spoken_devanagari(verified_village)}, "


def to_spoken_devanagari(raw_term: str | None) -> str:
    """Normalizes known Latin district/crop/village names to Devanagari."""
    if not raw_term or not raw_term.strip():
        return ""
    cleaned = raw_term.strip()
    return _DEVANAGARI_SPOKEN_TERMS.get(cleaned.lower(), cleaned)


def to_ascii_gsm_district(raw_district: str | None) -> str:
    """Converts Devanagari district names to pure ASCII GSM-7 for SMS/USSD."""
    if not raw_district or not raw_district.strip():
        return ""
    cleaned = raw_district.strip()
    return _ASCII_GSM_DISTRICTS.get(cleaned, cleaned)


def to_ascii_gsm_crop(raw_crop: str | None, *, is_hindi: bool) -> str:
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


def format_localized_rejection_reason(
    reason_code: RejectionReasonCode,
    *,
    district: str | None,
    is_hindi: bool,
) -> str:
    """Returns state-accurate plain-language rejection reason without duplicate words."""
    parcel_term = parcel_term_for_district(district, is_hindi=is_hindi)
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
            f"This {parcel_term} was not found under the stated district in AgriStack land records."
        )
    return _REJECTION_REASON_ENGLISH.get(
        reason_code,
        _REJECTION_REASON_ENGLISH[RejectionReasonCode.OTHER],
    )


def format_season_label(raw_season: str | None, *, is_hindi: bool) -> str:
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


def format_statutory_inr_value(
    approved_amount: float | None,
    *,
    include_commas: bool = True,
) -> str:
    """Formats strictly positive statutory INR text, keeping exact 2 decimals on fractional INR."""
    resolved_amount = resolve_statutory_sdrf_amount_inr(
        explicit_relief_amount_inr=approved_amount,
        land_area_hectares=None,
    )
    if resolved_amount is None:
        return ""
    if resolved_amount.is_integer():
        whole_rupees = int(resolved_amount)
        return f"{whole_rupees:,}" if include_commas else str(whole_rupees)
    return f"{resolved_amount:,.2f}" if include_commas else f"{resolved_amount:.2f}"


def format_inr_amount(approved_amount: float | None) -> str:
    """Formats strictly positive finite statutory INR relief amount, or empty string if absent."""
    numeric_text = format_statutory_inr_value(approved_amount, include_commas=True)
    return f"₹{numeric_text}" if numeric_text else ""


def format_whatsapp_masked_mobile(masked_mobile: str | None) -> str:
    """Converts GSM-7 'XXXXXX4102' to visual WhatsApp bullets '••••••4102'."""
    if not masked_mobile or not masked_mobile.strip():
        return ""
    cleaned = masked_mobile.strip()
    if cleaned.startswith("XXXXXX"):
        return f"••••••{cleaned[6:]}"
    return cleaned


def format_spoken_mobile_tail(masked_mobile: str | None) -> str:
    """Extracts spaced last 4 spoken digits for IVR TTS (e.g. '4 1 0 2')."""
    if not masked_mobile:
        return ""
    digits = "".join(character for character in masked_mobile if character.isdigit())
    min_tail = 4
    if len(digits) < min_tail:
        return ""
    return " ".join(digits[-min_tail:])


def resolve_escalation_reason_text(
    reason_hint: EscalationReasonHint | str | None,
    *,
    is_hindi: bool,
) -> str:
    """Resolves a localized escalation reason phrase for a typed or string hint, or empty string."""
    typed_hint = EscalationReasonHint.coerce(reason_hint)
    if typed_hint is None:
        return ""
    reason_table = ESCALATION_REASON_HINDI if is_hindi else ESCALATION_REASON_ENGLISH
    return reason_table.get(typed_hint, "")


def format_escalation_reason_line(
    request: NotificationRequestPayload,
    *,
    is_hindi: bool,
) -> str:
    """Formats plain-language reason why the claim was routed for officer review."""
    reason_text = resolve_escalation_reason_text(request.escalation_reason_hint, is_hindi=is_hindi)
    if not reason_text:
        return ""
    if is_hindi:
        return f"• *जांच का कारण:* {reason_text}\n"
    return f"• *Review Reason:* {reason_text}\n"


def format_citizen_survey_number(raw_survey_number: str | None) -> str | None:
    """Maps internal registry parcel keys (e.g. LAND-REC-2004) to citizen parcel numbers."""
    return resolve_citizen_survey_display(raw_survey_number)


def format_entity_clarification_hint(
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
        parcel_term_hindi = parcel_term_for_district(district, is_hindi=True)
        parcel_term_english = parcel_term_for_district(district, is_hindi=False)
        parcel_example_hindi = "124/2A" if parcel_term_english == "Survey No." else "104/2 या 45/1B"
        if is_hindi:
            return (
                f"💡 _उदाहरण: {parcel_example_hindi}। यदि {parcel_term_hindi} याद नहीं है तो "
                "*पता नहीं* (don't know) लिखें या बोलें ताकि कृषि अधिकारी भूमि रिकॉर्ड से "
                "जांच कर सकें।_\n\n"
            )
        example_english = "124/2A" if parcel_term_english == "Survey No." else "104/2 or 45/1B"
        return (
            f"💡 _Example: {example_english}. If you don't know your {parcel_term_english}, "
            "reply *don't know* and an agriculture officer will look up your land record._\n\n"
        )
    return ""


def format_entity_label(
    entity_key: DomainEntityKey | None,
    *,
    district: str | None = None,
    is_hindi: bool,
) -> str:
    """Converts canonical DomainEntityKey enum into state-aware Hindi or English label."""
    if entity_key is None:
        return "आवश्यक विवरण" if is_hindi else "required details"
    if entity_key == DomainEntityKey.SURVEY_NUMBER:
        is_maharashtra = bool(district and district.strip().lower() in MAHARASHTRA_DISTRICTS)
        if is_hindi:
            return "सर्वे / गट नंबर" if is_maharashtra else "खसरा नंबर"
        return "survey / Gat number" if is_maharashtra else "Khasra / survey number"
    if is_hindi:
        return _HINDI_ENTITY_LABELS.get(entity_key, "आवश्यक विवरण")
    return entity_key.value.replace("_", " ")
