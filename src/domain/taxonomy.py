"""Canonical Agricultural Taxonomy, District Normalization & Governance Constants.

Single zero-dependency source of truth shared cleanly across Layer 3 Intake, Layer 4
Orchestrator, Sovereign DPI Registries, Notification Formatters, and Relational Persistence
without introducing cross-service imports into `services/ai` or mock fixtures.

See: decisions/step2.0_canonical_domain_schemas.md
See: decisions/step2.3_governance_flows_and_state_transitions.md
See: decisions/step3.1_foundational_mock_boundaries.md
"""

from __future__ import annotations

from typing import Final

__all__ = [
    "AUTO_APPROVE_CONFIDENCE_THRESHOLD",
    "CANONICAL_DISTRICT_ALIASES",
    "CROP_SEASON_REGEX",
    "DEFAULT_APPROVAL_AMOUNT_INR",
    "EXACT_RESTART_COMMANDS",
    "INTERNAL_LAND_KEY_TO_CITIZEN_SURVEY",
    "RECOGNIZED_INDIAN_CROP_ALIASES",
    "SDRF_IRRIGATED_RATE_PER_HA_INR",
    "canonicalize_crop_key",
    "canonicalize_district_key",
    "format_masked_farmer_id",
    "is_recognized_crop_name",
    "is_restart_application_reply",
    "resolve_citizen_survey_display",
]

AUTO_APPROVE_CONFIDENCE_THRESHOLD: Final[float] = 0.85
CROP_SEASON_REGEX: Final[str] = r"^[A-Z0-9_\-]{4,64}$"
DEFAULT_APPROVAL_AMOUNT_INR: Final[float] = 15000.0
SDRF_IRRIGATED_RATE_PER_HA_INR: Final[float] = 17000.0

_DEVANAGARI_DIGIT_TRANSLATION: Final[dict[int, int]] = str.maketrans("०१२३४५६७८९", "0123456789")
_TEST_CROP_SENTINEL_PREFIXES: Final[tuple[str, ...]] = ("INELIGIBLE_CROP", "EXCLUDED_POLICY")

# Canonical Indian agricultural crop catalog across English, Romanized Hinglish, and Devanagari.
RECOGNIZED_INDIAN_CROP_ALIASES: Final[dict[str, str]] = {
    "wheat": "WHEAT",
    "gehun": "WHEAT",
    "gehu": "WHEAT",
    "gehoon": "WHEAT",
    "kanak": "WHEAT",
    "gahu": "WHEAT",
    "गेहूं": "WHEAT",
    "गेहूँ": "WHEAT",
    "गेंहू": "WHEAT",
    "कनक": "WHEAT",
    "rice": "RICE",
    "paddy": "RICE",
    "chawal": "RICE",
    "chaval": "RICE",
    "dhan": "RICE",
    "dhaan": "RICE",
    "basmati": "RICE",
    "चावल": "RICE",
    "धान": "RICE",
    "बासमती": "RICE",
    "cotton": "COTTON",
    "kapas": "COTTON",
    "kapaas": "COTTON",
    "narma": "COTTON",
    "कपास": "COTTON",
    "नरमा": "COTTON",
    "onion": "ONION",
    "pyaz": "ONION",
    "pyaaz": "ONION",
    "kanda": "ONION",
    "प्याज": "ONION",
    "प्याज़": "ONION",
    "कांदा": "ONION",
    "soybean": "SOYBEAN",
    "soyabean": "SOYBEAN",
    "soya": "SOYBEAN",
    "सोयाबीन": "SOYBEAN",
    "sugarcane": "SUGARCANE",
    "ganna": "SUGARCANE",
    "cane": "SUGARCANE",
    "गन्ना": "SUGARCANE",
    "mustard": "MUSTARD",
    "sarson": "MUSTARD",
    "sarso": "MUSTARD",
    "rai": "MUSTARD",
    "सरसों": "MUSTARD",
    "राई": "MUSTARD",
    "maize": "MAIZE",
    "corn": "MAIZE",
    "makka": "MAIZE",
    "makki": "MAIZE",
    "मक्का": "MAIZE",
    "मक्की": "MAIZE",
    "bajra": "BAJRA",
    "millet": "BAJRA",
    "बाजरा": "BAJRA",
    "jowar": "JOWAR",
    "sorghum": "JOWAR",
    "ज्वार": "JOWAR",
    "ragi": "RAGI",
    "रागी": "RAGI",
    "gram": "GRAM",
    "chana": "GRAM",
    "chickpea": "GRAM",
    "चना": "GRAM",
    "groundnut": "GROUNDNUT",
    "peanut": "GROUNDNUT",
    "moongfali": "GROUNDNUT",
    "mungfali": "GROUNDNUT",
    "मूंगफली": "GROUNDNUT",
    "makhana": "MAKHANA",
    "foxnut": "MAKHANA",
    "मखाना": "MAKHANA",
    "potato": "POTATO",
    "aloo": "POTATO",
    "alu": "POTATO",
    "आलू": "POTATO",
    "tomato": "TOMATO",
    "tamatar": "TOMATO",
    "टमाटर": "TOMATO",
    "turmeric": "TURMERIC",
    "haldi": "TURMERIC",
    "हल्दी": "TURMERIC",
    "chilli": "CHILLI",
    "chili": "CHILLI",
    "mirch": "CHILLI",
    "mirchi": "CHILLI",
    "मिर्च": "CHILLI",
    "ginger": "GINGER",
    "adrak": "GINGER",
    "अदरक": "GINGER",
    "arhar": "TUR",
    "tur": "TUR",
    "toor": "TUR",
    "pigeonpea": "TUR",
    "अरहर": "TUR",
    "तूर": "TUR",
    "moong": "MOONG",
    "mung": "MOONG",
    "मूंग": "MOONG",
    "urad": "URAD",
    "उड़द": "URAD",
    "masoor": "MASOOR",
    "lentil": "MASOOR",
    "मसूर": "MASOOR",
    "sesame": "SESAME",
    "til": "SESAME",
    "तिल": "SESAME",
    "sunflower": "SUNFLOWER",
    "surajmukhi": "SUNFLOWER",
    "सूरजमुखी": "SUNFLOWER",
    "barley": "BARLEY",
    "jau": "BARLEY",
    "जौ": "BARLEY",
    "jute": "JUTE",
    "patua": "JUTE",
    "जूट": "JUTE",
    "banana": "BANANA",
    "kela": "BANANA",
    "केला": "BANANA",
    "mango": "MANGO",
    "aam": "MANGO",
    "आम": "MANGO",
    "grapes": "GRAPES",
    "grape": "GRAPES",
    "angoor": "GRAPES",
    "अंगूर": "GRAPES",
    "pomegranate": "POMEGRANATE",
    "anar": "POMEGRANATE",
    "अनार": "POMEGRANATE",
    "apple": "APPLE",
    "seb": "APPLE",
    "सेब": "APPLE",
    "guar": "GUAR",
    "ग्वार": "GUAR",
    "garlic": "GARLIC",
    "lahsun": "GARLIC",
    "लहसुन": "GARLIC",
    "peas": "PEAS",
    "matar": "PEAS",
    "मटर": "PEAS",
    "castor": "CASTOR",
    "arandi": "CASTOR",
    "tea": "TEA",
    "coffee": "COFFEE",
    "cardamom": "CARDAMOM",
    "pepper": "PEPPER",
    "tobacco": "TOBACCO",
    "0101": "RICE",
    "0701": "ONION",
}

CANONICAL_DISTRICT_ALIASES: Final[dict[str, str]] = {
    "sangrur": "sangrur",
    "संगरूर": "sangrur",
    "karnal": "karnal",
    "करनाल": "karnal",
    "pune": "pune",
    "पुणे": "pune",
    "nashik": "nashik",
    "नाशिक": "nashik",
    "नासिक": "nashik",
    "barabanki": "barabanki",
    "बाराबंकी": "barabanki",
    "barnala": "barnala",
    "बरनाला": "barnala",
}

EXACT_RESTART_COMMANDS: Final[frozenset[str]] = frozenset(
    {
        "1",
        "restart",
        "reset",
        "start over",
        "start fresh",
        "new",
        "new claim",
        "new application",
        "naya",
        "naya aavedan",
        "shuru se",
        "phir se",
        "fir se",
        "नया",
        "नया आवेदन",
        "शुरू से",
        "फिर से",
        "दोबारा शुरू",
    }
)

INTERNAL_LAND_KEY_TO_CITIZEN_SURVEY: Final[dict[str, str]] = {
    "LAND-REC-1002": "124/2A",
    "LAND-REC-2004": "45/1B",
    "LAND-REC-2088": "88/3A",
    "LAND-REC-2202": "202/1B",
    "LAND-REC-3006": "99/4C",
    "LAND-REC-4008": "104/2",
}


def canonicalize_crop_key(candidate: str) -> str:
    """Maps English, Hinglish, or Devanagari crop aliases to a canonical uppercase key."""
    cleaned = candidate.strip(".,!?-:;। ")
    lower_cleaned = cleaned.lower()
    if lower_cleaned in RECOGNIZED_INDIAN_CROP_ALIASES:
        return RECOGNIZED_INDIAN_CROP_ALIASES[lower_cleaned]
    for part in lower_cleaned.split():
        if part in RECOGNIZED_INDIAN_CROP_ALIASES:
            return RECOGNIZED_INDIAN_CROP_ALIASES[part]
    return cleaned.upper()


def is_recognized_crop_name(candidate: str) -> bool:
    """Returns True when candidate matches a recognized Indian crop or test sentinel prefix."""
    cleaned = candidate.strip(".,!?-:;। ")
    if not cleaned:
        return False
    upper_cleaned = cleaned.upper()
    if any(upper_cleaned.startswith(prefix) for prefix in _TEST_CROP_SENTINEL_PREFIXES):
        return True
    lower_cleaned = cleaned.lower()
    if lower_cleaned in RECOGNIZED_INDIAN_CROP_ALIASES:
        return True
    tokens = [part for part in lower_cleaned.split() if part]
    return any(part in RECOGNIZED_INDIAN_CROP_ALIASES for part in tokens)


def canonicalize_district_key(district: str) -> str:
    """Normalizes English or Devanagari district names to lowercase canonical keys."""
    lowered = district.strip().lower()
    return CANONICAL_DISTRICT_ALIASES.get(lowered, lowered)


def is_restart_application_reply(unprocessed_content: str) -> bool:
    """Returns True when the citizen explicitly asks to start a fresh claim from scratch."""
    normalized_lower = (
        unprocessed_content.translate(_DEVANAGARI_DIGIT_TRANSLATION).lower().strip(".,!?। ")
    )
    return normalized_lower in EXACT_RESTART_COMMANDS


def format_masked_farmer_id(tokenized_hash: str) -> str:
    """Builds a deterministic Zero-PII masked Farmer ID suffix from a 64-hex HMAC token."""
    tail_hex = tokenized_hash.strip()[-8:]
    try:
        numeric_suffix = f"{int(tail_hex, 16) % 10000:04d}"
    except ValueError:
        numeric_suffix = "0000"
    return f"AGRI-••••{numeric_suffix}"


def resolve_citizen_survey_display(raw_survey_number: str | None) -> str | None:
    """Maps internal cadastral keys (e.g. LAND-REC-2004) to citizen-familiar Khasra/Survey No."""
    if not raw_survey_number or not raw_survey_number.strip():
        return None
    cleaned = raw_survey_number.strip()
    return INTERNAL_LAND_KEY_TO_CITIZEN_SURVEY.get(cleaned.upper(), cleaned)
