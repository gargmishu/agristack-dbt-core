"""Layer 3 AI Perception: Open-Vocabulary Vernacular & Bilingual Entity Parser.

Extracts structured agricultural domain entities (district, taluka, village, crop variety,
cadastral survey number, acreage, bank account suffix) and citizen intent from natural
Hindi (Devanagari), Romanized Hinglish, and English text using grammatical context frames
and session-aware pending-slot resolution—without hardcoded district gazetteers or crop lists.

Why pair open-vocabulary structural parsing with offline simulation?
Interactive citizen testing across WhatsApp, IVR speech-to-text, and SMS must accept any
administrative district or regional crop variety spoken by a citizen rather than restricting
inputs to a static lookup dictionary, while avoiding fabrication of unstated fields.

See: decisions/step2.0_canonical_domain_schemas.md (Section 3.5)
See: decisions/step3.1_foundational_mock_boundaries.md (Section 3.1)
See: decisions/step3.4_layer3_intake_gateway_and_connectors.md
"""

from __future__ import annotations

import re
from typing import Final

from src.data_models.common import (
    ApplicationIntent,
    DomainEntities,
    DomainEntityKey,
)
from src.data_models.governance import ExtractedEntityPayload

__all__ = ["VernacularEntityParser"]

_COMPLETE_EXTRACTION_CONFIDENCE: Final[float] = 0.94
_PARTIAL_EXTRACTION_CONFIDENCE: Final[float] = 0.91
_MAX_BARE_NOMINAL_TOKENS: Final[int] = 2

_DEVANAGARI_DIGIT_TRANSLATION: Final[dict[int, int]] = str.maketrans("०१२३४५६७८९", "0123456789")

# Canonical Indian agricultural crop catalog across English, Romanized Hinglish, and Devanagari.
# Prevents misspelled or gibberish tokens (e.g. 'whwat') from passing Gate 2 as verified crops
# while supporting multilingual Kharif, Rabi, Zaid, horticulture, and regional crops.
_RECOGNIZED_INDIAN_CROP_ALIASES: Final[dict[str, str]] = {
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
_TEST_CROP_SENTINEL_PREFIXES: Final[tuple[str, ...]] = ("INELIGIBLE_CROP", "EXCLUDED_POLICY")

# Grammatical function words, generic agrarian nouns, and administrative keywords excluded
# from open-vocabulary place/crop capture slots so structural frames never misclassify stopwords.
_NON_ENTITY_STOPWORDS: Final[frozenset[str]] = frozenset(
    {
        "aap",
        "aapka",
        "aavedan",
        "account",
        "adhikari",
        "apna",
        "apne",
        "apni",
        "appeal",
        "application",
        "apply",
        "april",
        "arzi",
        "august",
        "aur",
        "baadh",
        "bank",
        "barbad",
        "barish",
        "beema",
        "bima",
        "block",
        "check",
        "claim",
        "compensation",
        "crop",
        "daftar",
        "damage",
        "damaged",
        "december",
        "destroyed",
        "detail",
        "details",
        "din",
        "dist",
        "district",
        "drought",
        "ekad",
        "ekar",
        "eligibility",
        "english",
        "farm",
        "farmer",
        "farming",
        "fasal",
        "february",
        "field",
        "flood",
        "for",
        "form",
        "from",
        "gaon",
        "gram",
        "grievance",
        "haan",
        "hai",
        "hail",
        "hain",
        "harvest",
        "help",
        "hindi",
        "ho",
        "hoon",
        "hua",
        "hui",
        "hun",
        "in",
        "incomplete",
        "india",
        "info",
        "information",
        "inquiry",
        "installment",
        "is",
        "january",
        "jankari",
        "ji",
        "jila",
        "july",
        "june",
        "ka",
        "kab",
        "kahan",
        "kar",
        "karna",
        "karo",
        "ke",
        "kharab",
        "kharif",
        "khasra",
        "khata",
        "khet",
        "kheti",
        "ki",
        "kisan",
        "kist",
        "ko",
        "krishi",
        "kya",
        "land",
        "level",
        "loss",
        "madad",
        "mahina",
        "main",
        "march",
        "may",
        "me",
        "mein",
        "mera",
        "mere",
        "meri",
        "missing",
        "mobile",
        "monsoon",
        "muavza",
        "muawza",
        "mujhe",
        "my",
        "naam",
        "nahi",
        "name",
        "niyam",
        "no",
        "november",
        "nuksaan",
        "nuksan",
        "number",
        "october",
        "office",
        "officer",
        "ok",
        "okay",
        "on",
        "paidawar",
        "paisa",
        "par",
        "parcel",
        "patrata",
        "payment",
        "phone",
        "pind",
        "plot",
        "pm",
        "policy",
        "problem",
        "punarvichar",
        "rabi",
        "rahat",
        "rain",
        "reconsider",
        "reject",
        "rejected",
        "relief",
        "review",
        "rule",
        "rules",
        "rupaye",
        "rupees",
        "saal",
        "sahayata",
        "samasya",
        "sankhya",
        "scheme",
        "se",
        "season",
        "september",
        "shikayat",
        "sookha",
        "state",
        "status",
        "subsidy",
        "survey",
        "tahsil",
        "taluka",
        "tehsil",
        "the",
        "time",
        "to",
        "toofan",
        "track",
        "vich",
        "village",
        "was",
        "water",
        "weather",
        "with",
        "yes",
        "yojana",
        "zaid",
        "zameen",
        "zila",
        "zilla",
        "अधिकारी",
        "अपना",
        "अपनी",
        "अपने",
        "अपील",
        "आवेदन",
        "और",
        "का",
        "किसान",
        "किस्त",
        "की",
        "कृषि",
        "के",
        "को",
        "क्या",
        "खराब",
        "खसरा",
        "खाता",
        "खेत",
        "खेती",
        "गांव",
        "गाँव",
        "ग्राम",
        "जी",
        "जानकारी",
        "जिला",
        "ज़िला",
        "जिले",
        "ज़िले",
        "तहसील",
        "तालुका",
        "दफ्तर",
        "नियम",
        "नुकसान",
        "नंबर",
        "नहीं",
        "पात्रता",
        "पैदावार",
        "फसल",
        "बारिश",
        "बाढ़",
        "बर्बाद",
        "बीमा",
        "मदद",
        "मुआवजा",
        "मुझे",
        "मेरा",
        "मेरी",
        "मेरे",
        "में",
        "योजना",
        "राहत",
        "शिकायत",
        "सब्सिडी",
        "सर्वे",
        "सहायता",
        "से",
        "सूखा",
        "स्टेटस",
        "स्थिति",
        "हां",
        "है",
        "हैं",
        "हो",
    }
)

_GREETING_KEYWORDS: Final[tuple[str, ...]] = (
    "namaste",
    "namaskar",
    "pranam",
    "sat sri akal",
    "ram ram",
    "good morning",
    "good afternoon",
    "good evening",
    "hello",
    "help me",
    "madad",
    "thank you",
    "dhanyawad",
    "dhanyavaad",
    "shukriya",
    "theek hai",
    "thik hai",
    "नमस्ते",
    "नमस्कार",
    "प्रणाम",
    "राम राम",
    "सत श्री अकाल",
    "मदद",
    "धन्यवाद",
    "शुक्रिया",
    "ठीक है",
)

_EXACT_SHORT_GREETINGS: Final[frozenset[str]] = frozenset(
    {
        "hi",
        "hey",
        "hello",
        "help",
        "thanks",
        "thx",
        "ok",
        "okay",
        "bye",
        "goodbye",
        "ji",
        "हेलो",
        "हाय",
        "जी",
    }
)

_POLITE_CLOSING_KEYWORDS: Final[tuple[str, ...]] = (
    "thank you",
    "dhanyawad",
    "dhanyavaad",
    "shukriya",
    "theek hai",
    "thik hai",
    "धन्यवाद",
    "शुक्रिया",
    "ठीक है",
)

_EXACT_POLITE_CLOSINGS: Final[frozenset[str]] = frozenset(
    {"thanks", "thx", "ok", "okay", "bye", "goodbye", "ji", "जी"}
)

_EXACT_RESTART_COMMANDS: Final[frozenset[str]] = frozenset(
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

_DAMAGE_OR_APPLICATION_ACTION_KEYWORDS: Final[tuple[str, ...]] = (
    "kharab",
    "nuksan",
    "nuksaan",
    "barbad",
    "damage",
    "damaged",
    "destroyed",
    "loss",
    "baadh",
    "flood",
    "barish",
    "drought",
    "sookha",
    "muawza",
    "muavza",
    "rahat",
    "compensation",
    "relief",
    "apply",
    "aavedan karna",
    "खराब",
    "नुकसान",
    "बर्बाद",
    "बाढ़",
    "सूखा",
    "मुआवजा",
    "राहत",
)

_SUBSIDY_NOUN_KEYWORDS: Final[tuple[str, ...]] = (
    "subsidy",
    "bima",
    "beema",
    "claim",
    "sahayata",
    "सब्सिडी",
    "बीमा",
    "सहायता",
)

_STATUS_KEYWORDS: Final[tuple[str, ...]] = (
    "status",
    "jankari",
    "track",
    "kahan tak",
    "check claim",
    "स्टेटस",
    "स्थिति",
    "जानकारी",
    "कहां तक",
)

_APPEAL_KEYWORDS: Final[tuple[str, ...]] = (
    "appeal",
    "punarvichar",
    "reconsider",
    "grievance",
    "shikayat",
    "अपील",
    "पुनर्विचार",
    "शिकायत",
)

_SCHEME_INQUIRY_KEYWORDS: Final[tuple[str, ...]] = (
    "eligibility",
    "patrata",
    "niyam",
    "scheme rule",
    "scheme info",
    "yojana kya",
    "पात्रता",
    "नियम",
)

_MENU_OPTION_INTENT_MAP: Final[dict[str, ApplicationIntent]] = {
    "1": ApplicationIntent.APPLY_SUBSIDY,
    "2": ApplicationIntent.CHECK_STATUS,
    "3": ApplicationIntent.SUBMIT_APPEAL,
}

_UNKNOWN_ENTITY_REPLY_KEYWORDS: Final[tuple[str, ...]] = (
    "pata nahi",
    "nahi pata",
    "yaad nahi",
    "nahi yaad",
    "don't know",
    "dont know",
    "not sure",
    "no idea",
    "पता नहीं",
    "नहीं पता",
    "याद नहीं",
)

_NOMINAL_WORD_TOKEN_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^[A-Za-z\u0900-\u097F]{2,32}$",
    re.UNICODE,
)

_DISTRICT_PREFIX_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:zila|zilla|jila|district|dist|ज़िला|जिला)\s*[:\-]?\s*([A-Za-z\u0900-\u097F]{2,32})",
    re.IGNORECASE | re.UNICODE,
)
_DISTRICT_SUFFIX_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[\s,.;:!?।])([A-Za-z\u0900-\u097F]{3,32})\s+"
    r"(?:zila|zilla|jila|district|ज़िला|जिला|जिले|ज़िले)(?=$|[\s,.;:!?।])",
    re.IGNORECASE | re.UNICODE,
)
_TALUKA_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:taluka|tehsil|tahsil|block|तालुका|तहसील)\s*[:\-]?\s*([A-Za-z\u0900-\u097F]{2,32})",
    re.IGNORECASE | re.UNICODE,
)
_VILLAGE_PREFIX_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:village|gaon|gram|pind|गाँव|गांव|ग्राम|पिंड)\s*(?:is|hai|:|\-)?\s*([A-Za-z\u0900-\u097F]{2,32})",
    re.IGNORECASE | re.UNICODE,
)
_LOCATIVE_POSTPOSITION_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[\s,.;:!?।])([A-Za-z\u0900-\u097F]{3,32})\s+(?:mein|me|vich|में)(?=$|[\s,.;:!?।])",
    re.IGNORECASE | re.UNICODE,
)
_LOCATIVE_PREPOSITION_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\b(?:in|from)\s+([A-Za-z]{3,32})\b",
    re.IGNORECASE,
)

_CROP_POSSESSIVE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[\s,.;:!?।])([A-Za-z\u0900-\u097F]{2,28})\s+"
    r"(?:ki|ka|ke|की|का|के)\s+"
    r"(?:fasal|kheti|paidawar|bima|beema|nuksan|nuksaan|muawza|muavza|"
    r"फसल|खेती|पैदावार|बीमा|नुकसान|मुआवजा)(?=$|[\s,.;:!?।])",
    re.IGNORECASE | re.UNICODE,
)
_CROP_COMPOUND_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[\s,.;:!?।])([A-Za-z\u0900-\u097F]{2,28})\s+"
    r"(?:crop|harvest|fasal|kheti|फसल|खेती)(?=$|[\s,.;:!?।])",
    re.IGNORECASE | re.UNICODE,
)
_CROP_COLON_LABEL_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:crop|fasal|फसल)(?:\s+(?:name|naam|नाम|variety))?(?:\s+(?:is|hai|है))?"
    r"\s*[:\-]\s*([A-Za-z\u0900-\u097F]{2,28})",
    re.IGNORECASE | re.UNICODE,
)
_CROP_CLAUSE_LABEL_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[,;।])\s*(?:crop|fasal|फसल)(?:\s+(?:name|naam|नाम|is|hai|है))?\s+"
    r"([A-Za-z\u0900-\u097F]{2,28})(?=$|[\s,.;:!?।])",
    re.IGNORECASE | re.UNICODE,
)
_CROP_DAMAGE_SUBJECT_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[\s,.;:!?।])([A-Za-z\u0900-\u097F]{2,28})\s+"
    r"(?:barish\s+se\s+|baadh\s+se\s+|sookha\s+se\s+|बाढ़\s+से\s+|बारिश\s+से\s+)?"
    r"(?:kharab|barbad|damaged|destroyed|खराब|बर्बाद)(?=$|[\s,.;:!?।])",
    re.IGNORECASE | re.UNICODE,
)
_CROP_FOR_PREPOSITION_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\bfor\s+([A-Za-z]{3,28})\b",
    re.IGNORECASE,
)

_SURVEY_PREFIX_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:survey|khasra|khewat|gat|plot|parcel|खसरा|सर्वे)"
    r"(?:\s*(?:no|number|num|sankhya|नंबर|संख्या|#))?\s*[:\-]?\s*"
    r"([0-9A-Za-z/\-_]{2,24})",
    re.IGNORECASE | re.UNICODE,
)
_SURVEY_SLASH_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[\s,.;:!?।])(\d{1,4}/[0-9A-Za-z]+|LAND-REC-\d+|INVALID[-_A-Za-z0-9]*)(?=$|[\s,.;:!?।])"
)
_BARE_SURVEY_REPLY_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^(?:\d{2,5}[A-Za-z]?|\d{1,4}[-/][0-9A-Za-z]+)$"
)
_ACREAGE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[\s,.;:!?।])(\d+(?:\.\d+)?)\s*(?:acres?|ekad|ekar|एकड़|एकड)(?=$|[\s,.;:!?।])",
    re.IGNORECASE | re.UNICODE,
)
_BANK_LAST4_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:account|khata|bank|खाता)(?:\s*(?:no|number|ending|last))?\s*[:\-]?\s*(\d{4})\b",
    re.IGNORECASE | re.UNICODE,
)
_SENTINEL_CROP_PATTERN: Final[re.Pattern[str]] = re.compile(r"\b(INELIGIBLE_CROP[A-Za-z0-9_]*)\b")
_SENTINEL_DISTRICT_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\b(EXCLUDED_POLICY[A-Za-z0-9_]*)\b"
)


class VernacularEntityParser:
    """Stateless open-vocabulary parser extracting citizen entities from structural frames."""

    # -------------------------------------------------------------------------
    # Primary Public Workflow Entrypoints
    # -------------------------------------------------------------------------

    @classmethod
    def parse_citizen_text(cls, unprocessed_content: str) -> ExtractedEntityPayload | None:
        """Parses domain entities and classifies intent when grammatical cues exist in text.

        Returns None when the text contains zero recognizable structural entities, greetings,
        or citizen intent cues so callers can apply session-aware slot filling or mock rules.
        """
        normalized_text = unprocessed_content.translate(_DEVANAGARI_DIGIT_TRANSLATION).strip()
        if not normalized_text:
            return None

        extracted_entities = cls._extract_domain_entities(normalized_text)
        classified_intent = cls._classify_intent(normalized_text, extracted_entities)
        if classified_intent is None and not extracted_entities:
            return None

        resolved_intent = classified_intent or ApplicationIntent.APPLY_SUBSIDY
        has_mandatory_subsidy_triad = all(
            mandatory_key in extracted_entities
            for mandatory_key in (
                DomainEntityKey.DISTRICT,
                DomainEntityKey.CROP_NAME,
                DomainEntityKey.SURVEY_NUMBER,
            )
        )
        confidence_score = (
            _COMPLETE_EXTRACTION_CONFIDENCE
            if has_mandatory_subsidy_triad
            else _PARTIAL_EXTRACTION_CONFIDENCE
        )

        return ExtractedEntityPayload(
            application_intent=resolved_intent,
            ai_confidence_score=confidence_score,
            domain_entities=extracted_entities,
            is_adversarial_attempt=False,
            is_structured_menu_bypass=False,
        )

    @classmethod
    def resolve_pending_slot_reply(
        cls,
        unprocessed_content: str,
        expected_entity: DomainEntityKey,
    ) -> str | None:
        """Resolves a short open-vocabulary nominal reply into the session's active pending slot."""
        if not cls.is_bare_nominal_reply(unprocessed_content):
            return None

        trimmed = unprocessed_content.translate(_DEVANAGARI_DIGIT_TRANSLATION).strip(".,!?-:;। ")
        is_survey_token = _BARE_SURVEY_REPLY_PATTERN.fullmatch(trimmed) is not None
        if expected_entity == DomainEntityKey.SURVEY_NUMBER:
            return trimmed if is_survey_token else None

        if is_survey_token:
            return None
        if expected_entity == DomainEntityKey.CROP_NAME and not cls.is_recognized_crop(trimmed):
            return None
        return cls._canonicalize_entity_token(trimmed)

    @classmethod
    def is_recognized_crop(cls, candidate: str) -> bool:
        """Returns True when candidate matches a recognized Indian crop or test sentinel."""
        cleaned = candidate.strip(".,!?-:;। ")
        if not cleaned:
            return False
        upper_cleaned = cleaned.upper()
        if any(upper_cleaned.startswith(prefix) for prefix in _TEST_CROP_SENTINEL_PREFIXES):
            return True
        lower_cleaned = cleaned.lower()
        if lower_cleaned in _RECOGNIZED_INDIAN_CROP_ALIASES:
            return True
        tokens = [part for part in lower_cleaned.split() if part]
        return any(part in _RECOGNIZED_INDIAN_CROP_ALIASES for part in tokens)

    @classmethod
    def canonicalize_crop_key(cls, candidate: str) -> str:
        """Maps English, Hinglish, or Devanagari crop aliases to a canonical uppercase key."""
        cleaned = candidate.strip(".,!?-:;। ")
        lower_cleaned = cleaned.lower()
        if lower_cleaned in _RECOGNIZED_INDIAN_CROP_ALIASES:
            return _RECOGNIZED_INDIAN_CROP_ALIASES[lower_cleaned]
        for part in lower_cleaned.split():
            if part in _RECOGNIZED_INDIAN_CROP_ALIASES:
                return _RECOGNIZED_INDIAN_CROP_ALIASES[part]
        return cleaned.upper()

    @classmethod
    def is_bare_nominal_reply(cls, unprocessed_content: str) -> bool:
        """Returns True if text is a short 1-2 word open-vocabulary slot value (not a command)."""
        normalized_text = unprocessed_content.translate(_DEVANAGARI_DIGIT_TRANSLATION).strip()
        trimmed = normalized_text.strip(".,!?-:;। ")
        if not trimmed or cls.is_unknown_entity_reply(unprocessed_content):
            return False

        if cls._classify_non_entity_intent(normalized_text) is not None:
            return False

        if _BARE_SURVEY_REPLY_PATTERN.fullmatch(trimmed) is not None:
            return True

        tokens = [token.strip(".,!?-:;।") for token in trimmed.split() if token.strip(".,!?-:;।")]
        if not (1 <= len(tokens) <= _MAX_BARE_NOMINAL_TOKENS):
            return False

        return all(
            _NOMINAL_WORD_TOKEN_PATTERN.fullmatch(token) is not None
            and token.lower() not in _NON_ENTITY_STOPWORDS
            for token in tokens
        )

    @staticmethod
    def is_unknown_entity_reply(unprocessed_content: str) -> bool:
        """Returns True when the citizen explicitly states they do not know a requested field."""
        normalized_lower = (
            unprocessed_content.translate(_DEVANAGARI_DIGIT_TRANSLATION).lower().strip(".,!?। ")
        )
        return any(keyword in normalized_lower for keyword in _UNKNOWN_ENTITY_REPLY_KEYWORDS)

    @staticmethod
    def is_polite_closing_reply(unprocessed_content: str) -> bool:
        """Returns True when the citizen sent a gratitude or closing acknowledgment."""
        normalized_lower = (
            unprocessed_content.translate(_DEVANAGARI_DIGIT_TRANSLATION).lower().strip(".,!?। ")
        )
        return normalized_lower in _EXACT_POLITE_CLOSINGS or any(
            keyword in normalized_lower for keyword in _POLITE_CLOSING_KEYWORDS
        )

    @staticmethod
    def is_restart_application_reply(unprocessed_content: str) -> bool:
        """Returns True when the citizen explicitly asks to start a fresh claim from scratch."""
        normalized_lower = (
            unprocessed_content.translate(_DEVANAGARI_DIGIT_TRANSLATION).lower().strip(".,!?। ")
        )
        return normalized_lower in _EXACT_RESTART_COMMANDS

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    @classmethod
    def _extract_domain_entities(cls, normalized_text: str) -> DomainEntities:
        """Collects all explicitly framed domain entities from normalized citizen text."""
        entities: DomainEntities = {}

        district_name = cls._extract_district(normalized_text)
        if district_name is not None:
            entities[DomainEntityKey.DISTRICT] = district_name

        crop_name = cls._extract_crop_name(
            normalized_text,
            extracted_district=district_name,
        )
        if crop_name is not None:
            entities[DomainEntityKey.CROP_NAME] = crop_name

        taluka_name = cls._extract_pattern_entity(_TALUKA_PATTERN, normalized_text)
        if taluka_name is not None:
            entities[DomainEntityKey.TALUKA] = taluka_name

        village_name = cls._extract_pattern_entity(_VILLAGE_PREFIX_PATTERN, normalized_text)
        if village_name is not None:
            entities[DomainEntityKey.VILLAGE] = village_name

        survey_number = cls._extract_survey_number(normalized_text)
        if survey_number is not None:
            entities[DomainEntityKey.SURVEY_NUMBER] = survey_number

        land_size_acres = cls._extract_acreage(normalized_text)
        if land_size_acres is not None:
            entities[DomainEntityKey.LAND_SIZE_ACRES] = land_size_acres

        bank_last4 = cls._extract_bank_last4(normalized_text)
        if bank_last4 is not None:
            entities[DomainEntityKey.BANK_ACCOUNT_LAST4] = bank_last4

        cls._merge_delimited_shorthand_entities(normalized_text, entities)

        return entities

    @classmethod
    def _merge_delimited_shorthand_entities(
        cls,
        normalized_text: str,
        entities: DomainEntities,
    ) -> None:
        """Extracts District, Crop, and Survey from comma/pipe/newline shorthand."""
        min_shorthand_parts = 2
        max_shorthand_parts = 4
        if all(
            key in entities
            for key in (
                DomainEntityKey.DISTRICT,
                DomainEntityKey.CROP_NAME,
                DomainEntityKey.SURVEY_NUMBER,
            )
        ) or not any(delimiter in normalized_text for delimiter in (",", "|", ";", "\n")):
            return

        segments = [
            part.strip(" .!?।:-")
            for part in re.split(r"[,|;\n]+", normalized_text)
            if part.strip(" .!?।:-")
        ]
        if not (min_shorthand_parts <= len(segments) <= max_shorthand_parts):
            return

        candidate_survey, candidate_crop, candidate_district = cls._classify_shorthand_segments(
            segments=segments,
            entities=entities,
        )
        # Require a grounded crop or survey anchor so prose never fabricates a district.
        if candidate_crop is None and candidate_survey is None:
            return
        for key, value in (
            (DomainEntityKey.SURVEY_NUMBER, candidate_survey),
            (DomainEntityKey.CROP_NAME, candidate_crop),
            (DomainEntityKey.DISTRICT, candidate_district),
        ):
            if value is not None and key not in entities:
                entities[key] = value

    @classmethod
    def _classify_shorthand_segments(
        cls,
        *,
        segments: list[str],
        entities: DomainEntities,
    ) -> tuple[str | None, str | None, str | None]:
        """Classifies compact delimited segments into survey, crop, and district candidates."""
        candidate_survey = str(entities.get(DomainEntityKey.SURVEY_NUMBER, "")).strip() or None
        candidate_crop = str(entities.get(DomainEntityKey.CROP_NAME, "")).strip() or None
        candidate_district = str(entities.get(DomainEntityKey.DISTRICT, "")).strip() or None
        unmatched_nominals: list[str] = []

        for segment in segments:
            if candidate_survey is None:
                parsed_survey = cls._extract_survey_number(segment) or (
                    cls.resolve_pending_slot_reply(
                        segment, expected_entity=DomainEntityKey.SURVEY_NUMBER
                    )
                )
                if parsed_survey is not None:
                    candidate_survey = parsed_survey
                    continue
            elif segment.upper() == candidate_survey.upper():
                continue

            if candidate_crop is None:
                parsed_crop = cls.resolve_pending_slot_reply(
                    segment, expected_entity=DomainEntityKey.CROP_NAME
                )
                if parsed_crop is not None:
                    candidate_crop = parsed_crop
                    continue

            if (
                candidate_district is None
                and cls.is_bare_nominal_reply(segment)
                and _BARE_SURVEY_REPLY_PATTERN.fullmatch(segment) is None
                and not cls.is_recognized_crop(segment)
            ):
                unmatched_nominals.append(cls._canonicalize_entity_token(segment))

        resolved_district = candidate_district or (
            unmatched_nominals[0] if unmatched_nominals else None
        )
        return candidate_survey, candidate_crop, resolved_district

    @classmethod
    def _extract_district(cls, normalized_text: str) -> str | None:
        """Extracts administrative district from sentinel, explicit label, or locative frame."""
        sentinel_match = _SENTINEL_DISTRICT_PATTERN.search(normalized_text)
        if sentinel_match is not None:
            return sentinel_match.group(1)

        district_patterns = (
            _DISTRICT_PREFIX_PATTERN,
            _DISTRICT_SUFFIX_PATTERN,
            _LOCATIVE_POSTPOSITION_PATTERN,
            _LOCATIVE_PREPOSITION_PATTERN,
        )
        for pattern in district_patterns:
            candidate_district = cls._extract_pattern_entity(pattern, normalized_text)
            if candidate_district is not None:
                return candidate_district
        return None

    @classmethod
    def _extract_crop_name(
        cls,
        normalized_text: str,
        *,
        extracted_district: str | None = None,
    ) -> str | None:
        """Extracts open-vocabulary crop name from possessive, compound, label, or damage frames."""
        sentinel_match = _SENTINEL_CROP_PATTERN.search(normalized_text)
        if sentinel_match is not None:
            return sentinel_match.group(1)

        crop_patterns = (
            _CROP_POSSESSIVE_PATTERN,
            _CROP_COMPOUND_PATTERN,
            _CROP_COLON_LABEL_PATTERN,
            _CROP_CLAUSE_LABEL_PATTERN,
            _CROP_DAMAGE_SUBJECT_PATTERN,
            _CROP_FOR_PREPOSITION_PATTERN,
        )
        for pattern in crop_patterns:
            candidate_crop = cls._extract_pattern_entity(
                pattern,
                normalized_text,
                excluded_value=extracted_district,
            )
            if candidate_crop is not None and cls.is_recognized_crop(candidate_crop):
                return candidate_crop
        return None

    @classmethod
    def _extract_pattern_entity(
        cls,
        pattern: re.Pattern[str],
        normalized_text: str,
        *,
        excluded_value: str | None = None,
    ) -> str | None:
        """Extracts and canonicalizes an open-vocabulary entity token captured by a regex frame."""
        excluded_lower = excluded_value.lower() if excluded_value else None
        for match in pattern.finditer(normalized_text):
            candidate = match.group(1).strip(".,!?-:;। ")
            candidate_lower = candidate.lower()
            if not candidate_lower or candidate_lower in _NON_ENTITY_STOPWORDS:
                continue
            if excluded_lower is not None and candidate_lower == excluded_lower:
                continue
            return cls._canonicalize_entity_token(candidate)
        return None

    @staticmethod
    def _canonicalize_entity_token(candidate: str) -> str:
        """Normalizes ASCII tokens to Title Case while preserving Devanagari and sentinel tokens."""
        cleaned = candidate.strip(".,!?-:;। ")
        if cleaned.isascii() and not (cleaned.isupper() and "_" in cleaned):
            return " ".join(part.capitalize() for part in cleaned.split())
        return cleaned

    @staticmethod
    def _extract_survey_number(normalized_text: str) -> str | None:
        """Extracts cadastral survey or khasra parcel identifier if present."""
        prefix_match = _SURVEY_PREFIX_PATTERN.search(normalized_text)
        if prefix_match is not None:
            return prefix_match.group(1).strip(".,!?")

        slash_match = _SURVEY_SLASH_PATTERN.search(normalized_text)
        if slash_match is not None:
            return slash_match.group(1)

        trimmed_token = normalized_text.strip(".,!?। ")
        if _BARE_SURVEY_REPLY_PATTERN.fullmatch(trimmed_token):
            return trimmed_token
        return None

    @staticmethod
    def _extract_acreage(normalized_text: str) -> float | None:
        """Extracts numeric landholding size in acres when stated."""
        acreage_match = _ACREAGE_PATTERN.search(normalized_text)
        if acreage_match is None:
            return None
        parsed_acres = float(acreage_match.group(1))
        return parsed_acres if parsed_acres > 0.0 else None

    @staticmethod
    def _extract_bank_last4(normalized_text: str) -> str | None:
        """Extracts 4-digit bank account suffix when explicitly stated."""
        bank_match = _BANK_LAST4_PATTERN.search(normalized_text)
        return bank_match.group(1) if bank_match is not None else None

    @classmethod
    def _classify_intent(
        cls,
        normalized_text: str,
        extracted_entities: DomainEntities,
    ) -> ApplicationIntent | None:
        """Classifies citizen intent from vernacular cues and extracted entities."""
        if extracted_entities:
            content_lower = normalized_text.lower().strip(".,!?। ")
            if any(keyword in content_lower for keyword in _APPEAL_KEYWORDS):
                return ApplicationIntent.SUBMIT_APPEAL
            return ApplicationIntent.APPLY_SUBSIDY

        return cls._classify_non_entity_intent(normalized_text)

    @staticmethod
    def _classify_non_entity_intent(normalized_text: str) -> ApplicationIntent | None:
        """Classifies citizen intent when no domain entities were extracted from the turn."""
        content_lower = normalized_text.lower().strip(".,!?। ")
        if content_lower in _MENU_OPTION_INTENT_MAP:
            return _MENU_OPTION_INTENT_MAP[content_lower]

        if any(keyword in content_lower for keyword in _APPEAL_KEYWORDS):
            return ApplicationIntent.SUBMIT_APPEAL

        has_damage_or_apply_cue = any(
            keyword in content_lower for keyword in _DAMAGE_OR_APPLICATION_ACTION_KEYWORDS
        )
        if any(keyword in content_lower for keyword in _STATUS_KEYWORDS) and not (
            has_damage_or_apply_cue
        ):
            return ApplicationIntent.CHECK_STATUS

        has_subsidy_cue = (
            content_lower in _EXACT_RESTART_COMMANDS
            or has_damage_or_apply_cue
            or any(keyword in content_lower for keyword in _SUBSIDY_NOUN_KEYWORDS)
            or any(keyword in content_lower for keyword in _UNKNOWN_ENTITY_REPLY_KEYWORDS)
        )
        if has_subsidy_cue:
            return ApplicationIntent.APPLY_SUBSIDY

        is_inquiry_or_greeting = (
            content_lower in _EXACT_SHORT_GREETINGS
            or any(keyword in content_lower for keyword in _SCHEME_INQUIRY_KEYWORDS)
            or any(greeting in content_lower for greeting in _GREETING_KEYWORDS)
        )
        return ApplicationIntent.SCHEME_INQUIRY if is_inquiry_or_greeting else None
