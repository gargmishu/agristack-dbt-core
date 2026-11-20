"""Layer 3 AI Perception: Deterministic Vernacular & Bilingual Entity Parser.

Extracts structured agricultural domain entities (district, taluka, village, crop variety,
cadastral survey number, acreage, bank account suffix) and citizen intent from natural
Hindi (Devanagari), Romanized Hinglish, and English text without fabricating unstated fields.

Why pair heuristic vernacular parsing with offline simulation?
Interactive citizen testing across WhatsApp, IVR speech-to-text (which emits Devanagari Hindi
or Romanized Hinglish), and SMS requires parsing the exact entities spoken or typed by a human
user so multi-turn Gate 2 completeness checks and Gate 3 policy adjudications reflect real
conversational inputs rather than static canned fixtures.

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

_DEVANAGARI_DIGIT_TRANSLATION: Final[dict[int, int]] = str.maketrans("०१२३४५६७८९", "0123456789")

# Canonical crop mapping across English, Romanized Hinglish/Punjabi/Marathi, and Devanagari
_CROP_SYNONYM_MAP: Final[dict[str, str]] = {
    "rice": "Rice",
    "paddy": "Rice",
    "chawal": "Rice",
    "chaawal": "Rice",
    "dhan": "Rice",
    "dhaan": "Rice",
    "basmati": "Rice",
    "चावल": "Rice",
    "धान": "Rice",
    "बासमती": "Rice",
    "wheat": "Wheat",
    "gehu": "Wheat",
    "gehun": "Wheat",
    "kanak": "Wheat",
    "गेहूं": "Wheat",
    "गेहूँ": "Wheat",
    "कनक": "Wheat",
    "sugarcane": "Sugarcane",
    "ganna": "Sugarcane",
    "ganne": "Sugarcane",
    "ikh": "Sugarcane",
    "गन्ना": "Sugarcane",
    "गन्ने": "Sugarcane",
    "ईख": "Sugarcane",
    "cotton": "Cotton",
    "kapas": "Cotton",
    "kapaas": "Cotton",
    "narma": "Cotton",
    "कपास": "Cotton",
    "नरमा": "Cotton",
    "maize": "Maize",
    "corn": "Maize",
    "makka": "Maize",
    "makki": "Maize",
    "मक्का": "Maize",
    "मक्की": "Maize",
    "mustard": "Mustard",
    "sarso": "Mustard",
    "sarson": "Mustard",
    "सरसों": "Mustard",
    "राई": "Mustard",
    "millet": "Millet",
    "bajra": "Millet",
    "jowar": "Millet",
    "ragi": "Millet",
    "बाजरा": "Millet",
    "ज्वार": "Millet",
    "रागी": "Millet",
    "soybean": "Soybean",
    "soyabean": "Soybean",
    "सोयाबीन": "Soybean",
    "chickpea": "Chickpea",
    "chana": "Chickpea",
    "gram": "Chickpea",
    "चना": "Chickpea",
    "pulses": "Pulses",
    "moong": "Pulses",
    "urad": "Pulses",
    "arhar": "Pulses",
    "tur": "Pulses",
    "lentil": "Pulses",
    "मूंग": "Pulses",
    "अरहर": "Pulses",
    "दाल": "Pulses",
    "potato": "Potato",
    "potatoes": "Potato",
    "aloo": "Potato",
    "alu": "Potato",
    "आलू": "Potato",
    "onion": "Onion",
    "onions": "Onion",
    "pyaaz": "Onion",
    "pyaz": "Onion",
    "kanda": "Onion",
    "प्याज": "Onion",
    "प्याज़": "Onion",
    "कांदा": "Onion",
    "tomato": "Tomato",
    "tomatoes": "Tomato",
    "tamatar": "Tomato",
    "टमाटर": "Tomato",
    "groundnut": "Groundnut",
    "peanut": "Groundnut",
    "moongfali": "Groundnut",
    "mungfali": "Groundnut",
    "मूंगफली": "Groundnut",
}

# Gazetteer of major agricultural districts (Romanized lowercase + Devanagari -> Canonical English)
_DISTRICT_GAZETTEER: Final[dict[str, str]] = {
    "sangrur": "Sangrur",
    "संगरूर": "Sangrur",
    "karnal": "Karnal",
    "करनाल": "Karnal",
    "pune": "Pune",
    "पुणे": "Pune",
    "nashik": "Nashik",
    "नाशिक": "Nashik",
    "नासिक": "Nashik",
    "nagpur": "Nagpur",
    "नागपुर": "Nagpur",
    "ludhiana": "Ludhiana",
    "लुधियाना": "Ludhiana",
    "patiala": "Patiala",
    "पटियाला": "Patiala",
    "bathinda": "Bathinda",
    "बठिंडा": "Bathinda",
    "amritsar": "Amritsar",
    "अमृतसर": "Amritsar",
    "jalandhar": "Jalandhar",
    "जालंधर": "Jalandhar",
    "moga": "Moga",
    "मोगा": "Moga",
    "mansa": "Mansa",
    "मानसा": "Mansa",
    "barnala": "Barnala",
    "बरनाला": "Barnala",
    "ferozepur": "Ferozepur",
    "फिरोजपुर": "Ferozepur",
    "hisar": "Hisar",
    "हिसार": "Hisar",
    "ambala": "Ambala",
    "अंबाला": "Ambala",
    "rohtak": "Rohtak",
    "रोहतक": "Rohtak",
    "sirsa": "Sirsa",
    "सिरसा": "Sirsa",
    "kurukshetra": "Kurukshetra",
    "कुरुक्षेत्र": "Kurukshetra",
    "panipat": "Panipat",
    "पानीपत": "Panipat",
    "sonipat": "Sonipat",
    "सोनीपत": "Sonipat",
    "meerut": "Meerut",
    "मेरठ": "Meerut",
    "varanasi": "Varanasi",
    "वाराणसी": "Varanasi",
    "बनारस": "Varanasi",
    "lucknow": "Lucknow",
    "लखनऊ": "Lucknow",
    "gorakhpur": "Gorakhpur",
    "गोरखपुर": "Gorakhpur",
    "agra": "Agra",
    "आगरा": "Agra",
    "kanpur": "Kanpur",
    "कानपुर": "Kanpur",
    "prayagraj": "Prayagraj",
    "प्रयागराज": "Prayagraj",
    "bareilly": "Bareilly",
    "बरेली": "Bareilly",
    "muzaffarnagar": "Muzaffarnagar",
    "मुजफ्फरनगर": "Muzaffarnagar",
    "indore": "Indore",
    "इंदौर": "Indore",
    "bhopal": "Bhopal",
    "भोपाल": "Bhopal",
    "ujjain": "Ujjain",
    "उज्जैन": "Ujjain",
    "jabalpur": "Jabalpur",
    "जबलपुर": "Jabalpur",
    "jaipur": "Jaipur",
    "जयपुर": "Jaipur",
    "jodhpur": "Jodhpur",
    "जोधपुर": "Jodhpur",
    "kota": "Kota",
    "कोटा": "Kota",
    "bikaner": "Bikaner",
    "बीकानेर": "Bikaner",
    "ahmednagar": "Ahmednagar",
    "अहमदनगर": "Ahmednagar",
    "solapur": "Solapur",
    "सोलापुर": "Solapur",
    "kolhapur": "Kolhapur",
    "कोल्हापुर": "Kolhapur",
    "satara": "Satara",
    "सतारा": "Satara",
    "aurangabad": "Aurangabad",
    "औरंगाबाद": "Aurangabad",
    "amravati": "Amravati",
    "अमरावती": "Amravati",
    "patna": "Patna",
    "पटना": "Patna",
    "gaya": "Gaya",
    "गया": "Gaya",
    "muzaffarpur": "Muzaffarpur",
    "मुजफ्फरपुर": "Muzaffarpur",
    "ahmedabad": "Ahmedabad",
    "अहमदाबाद": "Ahmedabad",
    "rajkot": "Rajkot",
    "राजकोट": "Rajkot",
    "surat": "Surat",
    "सूरत": "Surat",
    "guntur": "Guntur",
    "गुंटूर": "Guntur",
    "warangal": "Warangal",
    "वारंगल": "Warangal",
    "mandya": "Mandya",
    "मांड्या": "Mandya",
    "mysuru": "Mysuru",
    "mysore": "Mysuru",
    "मैसूर": "Mysuru",
    "thanjavur": "Thanjavur",
    "तंजावुर": "Thanjavur",
    "coimbatore": "Coimbatore",
    "कोयंबटूर": "Coimbatore",
    "cuttack": "Cuttack",
    "कटक": "Cuttack",
    "bardhaman": "Bardhaman",
    "burdwan": "Bardhaman",
    "बर्धमान": "Bardhaman",
}

_NON_PLACE_STOPWORDS: Final[frozenset[str]] = frozenset(
    {
        "aavedan",
        "account",
        "application",
        "april",
        "august",
        "baadh",
        "bank",
        "barish",
        "bima",
        "claim",
        "crop",
        "damage",
        "december",
        "detail",
        "details",
        "din",
        "drought",
        "english",
        "farm",
        "farming",
        "fasal",
        "february",
        "field",
        "flood",
        "form",
        "hail",
        "help",
        "hindi",
        "india",
        "info",
        "information",
        "inquiry",
        "january",
        "july",
        "june",
        "kharif",
        "khata",
        "khet",
        "kheti",
        "kisan",
        "loss",
        "mahina",
        "march",
        "may",
        "mera",
        "mere",
        "meri",
        "mobile",
        "monsoon",
        "muawza",
        "november",
        "nuksan",
        "october",
        "paisa",
        "phone",
        "plot",
        "problem",
        "rabi",
        "rahat",
        "rain",
        "saal",
        "samasya",
        "season",
        "september",
        "scheme",
        "sookha",
        "status",
        "subsidy",
        "survey",
        "time",
        "toofan",
        "weather",
        "yojana",
        "zameen",
        "आवेदन",
        "खाता",
        "खेत",
        "खेती",
        "फसल",
        "बारिश",
        "बाढ़",
        "बीमा",
        "मदद",
        "मुआवजा",
        "योजना",
        "राहत",
        "सूखा",
    }
)

_GREETING_KEYWORDS: Final[tuple[str, ...]] = (
    "namaste",
    "namaskar",
    "sat sri akal",
    "ram ram",
    "hello",
    "help me",
    "madad",
    "नमस्ते",
    "नमस्कार",
    "मदद",
)

_EXACT_SHORT_GREETINGS: Final[frozenset[str]] = frozenset(
    {"hi", "hey", "hello", "help", "हेलो", "हाय"}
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

_TOKEN_SPLIT_PATTERN: Final[re.Pattern[str]] = re.compile(r"[^\w\u0900-\u097F/.\-]+", re.UNICODE)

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
    r"([A-Za-z\u0900-\u097F]{3,32})\s+(?:mein|me|vich|में)(?=$|[\s,.;:!?।])",
    re.IGNORECASE | re.UNICODE,
)
_LOCATIVE_PREPOSITION_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"\b(?:in|from)\s+([A-Za-z]{3,32})\b",
    re.IGNORECASE,
)
_SURVEY_PREFIX_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:survey|khasra|khewat|gat|plot|खसरा|सर्वे)"
    r"(?:\s*(?:no|number|num|sankhya|नंबर|संख्या|#))?\s*[:\-]?\s*"
    r"([0-9A-Za-z/\-_]{2,24})",
    re.IGNORECASE | re.UNICODE,
)
_SURVEY_SLASH_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:^|[\s,.;:!?।])(\d{1,4}/[0-9A-Za-z]+|LAND-REC-\d+|INVALID[-_A-Za-z0-9]*)(?=$|[\s,.;:!?।])"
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
    """Stateless parser extracting citizen domain entities across Hindi, Hinglish, and English."""

    # -------------------------------------------------------------------------
    # Primary Public Workflow Entrypoint
    # -------------------------------------------------------------------------

    @classmethod
    def parse_citizen_text(cls, unprocessed_content: str) -> ExtractedEntityPayload | None:
        """Parses domain entities and classifies intent when recognizable cues exist in text.

        Returns None when the text contains zero recognizable domain entities, greetings,
        or citizen intent cues so callers can decide whether to invoke static mock fallbacks.

        Args:
            unprocessed_content: Citizen text or speech transcript in Hindi, Hinglish, or English.

        Returns:
            ExtractedEntityPayload populated strictly with user-stated entities, or None.
        """
        normalized_text = unprocessed_content.translate(_DEVANAGARI_DIGIT_TRANSLATION).strip()
        if not normalized_text:
            return None

        extracted_entities = cls._extract_domain_entities(normalized_text)
        classified_intent = cls._classify_intent(normalized_text, extracted_entities)
        if classified_intent is None and not extracted_entities:
            return None

        resolved_intent = classified_intent or ApplicationIntent.APPLY_SUBSIDY
        has_mandatory_subsidy_pair = (
            DomainEntityKey.DISTRICT in extracted_entities
            and DomainEntityKey.CROP_NAME in extracted_entities
        )
        confidence_score = (
            _COMPLETE_EXTRACTION_CONFIDENCE
            if has_mandatory_subsidy_pair
            else _PARTIAL_EXTRACTION_CONFIDENCE
        )

        return ExtractedEntityPayload(
            application_intent=resolved_intent,
            ai_confidence_score=confidence_score,
            domain_entities=extracted_entities,
            is_adversarial_attempt=False,
            is_structured_menu_bypass=False,
        )

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    @classmethod
    def _extract_domain_entities(cls, normalized_text: str) -> DomainEntities:
        """Collects all explicitly stated domain entities from normalized citizen text."""
        entities: DomainEntities = {}

        crop_name = cls._extract_crop_name(normalized_text)
        if crop_name is not None:
            entities[DomainEntityKey.CROP_NAME] = crop_name

        district_name = cls._extract_district(normalized_text)
        if district_name is not None:
            entities[DomainEntityKey.DISTRICT] = district_name

        taluka_name = cls._extract_pattern_place(_TALUKA_PATTERN, normalized_text)
        if taluka_name is not None:
            entities[DomainEntityKey.TALUKA] = taluka_name

        village_name = cls._extract_pattern_place(_VILLAGE_PREFIX_PATTERN, normalized_text)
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

        return entities

    @staticmethod
    def _extract_crop_name(normalized_text: str) -> str | None:
        """Extracts canonical crop name from English, Hinglish, or Devanagari tokens."""
        sentinel_match = _SENTINEL_CROP_PATTERN.search(normalized_text)
        if sentinel_match is not None:
            return sentinel_match.group(1)

        tokens = [
            token.lower().strip(".,!?")
            for token in _TOKEN_SPLIT_PATTERN.split(normalized_text)
            if token.strip(".,!?")
        ]
        for token in tokens:
            if token in _CROP_SYNONYM_MAP:
                return _CROP_SYNONYM_MAP[token]
        return None

    @classmethod
    def _extract_district(cls, normalized_text: str) -> str | None:
        """Extracts administrative district via sentinel, explicit label, gazetteer, or locative."""
        sentinel_match = _SENTINEL_DISTRICT_PATTERN.search(normalized_text)
        if sentinel_match is not None:
            return sentinel_match.group(1)

        for district_pattern in (_DISTRICT_PREFIX_PATTERN, _DISTRICT_SUFFIX_PATTERN):
            explicit_district = cls._extract_pattern_place(district_pattern, normalized_text)
            if explicit_district is not None:
                return explicit_district

        tokens = [
            token.lower().strip(".,!?")
            for token in _TOKEN_SPLIT_PATTERN.split(normalized_text)
            if token.strip(".,!?")
        ]
        for token in tokens:
            if token in _DISTRICT_GAZETTEER:
                return _DISTRICT_GAZETTEER[token]

        for locative_pattern in (_LOCATIVE_POSTPOSITION_PATTERN, _LOCATIVE_PREPOSITION_PATTERN):
            locative_district = cls._extract_pattern_place(locative_pattern, normalized_text)
            if locative_district is not None:
                return locative_district

        return None

    @staticmethod
    def _extract_pattern_place(pattern: re.Pattern[str], normalized_text: str) -> str | None:
        """Extracts and canonicalizes a geographic place name captured by a regex pattern."""
        for match in pattern.finditer(normalized_text):
            candidate = match.group(1).strip(".,!?-:")
            candidate_lower = candidate.lower()
            if (
                not candidate_lower
                or candidate_lower in _NON_PLACE_STOPWORDS
                or candidate_lower in _CROP_SYNONYM_MAP
            ):
                continue
            if candidate_lower in _DISTRICT_GAZETTEER:
                return _DISTRICT_GAZETTEER[candidate_lower]
            return candidate.capitalize() if candidate.isascii() else candidate
        return None

    @staticmethod
    def _extract_survey_number(normalized_text: str) -> str | None:
        """Extracts cadastral survey or khasra parcel identifier if present."""
        prefix_match = _SURVEY_PREFIX_PATTERN.search(normalized_text)
        if prefix_match is not None:
            return prefix_match.group(1).strip(".,!?")

        slash_match = _SURVEY_SLASH_PATTERN.search(normalized_text)
        if slash_match is not None:
            return slash_match.group(1)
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

    @staticmethod
    def _classify_intent(
        normalized_text: str,
        extracted_entities: DomainEntities,
    ) -> ApplicationIntent | None:
        """Classifies citizen intent from vernacular cues and extracted entities."""
        content_lower = normalized_text.lower().strip(".,!?। ")

        if any(keyword in content_lower for keyword in _APPEAL_KEYWORDS):
            return ApplicationIntent.SUBMIT_APPEAL

        has_damage_or_apply_cue = any(
            keyword in content_lower for keyword in _DAMAGE_OR_APPLICATION_ACTION_KEYWORDS
        )
        if (
            any(keyword in content_lower for keyword in _STATUS_KEYWORDS)
            and not has_damage_or_apply_cue
            and not extracted_entities
        ):
            return ApplicationIntent.CHECK_STATUS

        has_subsidy_cue = has_damage_or_apply_cue or any(
            keyword in content_lower for keyword in _SUBSIDY_NOUN_KEYWORDS
        )
        if has_subsidy_cue or extracted_entities:
            return ApplicationIntent.APPLY_SUBSIDY

        is_inquiry_or_greeting = (
            content_lower in _EXACT_SHORT_GREETINGS
            or any(keyword in content_lower for keyword in _SCHEME_INQUIRY_KEYWORDS)
            or any(greeting in content_lower for greeting in _GREETING_KEYWORDS)
        )
        if is_inquiry_or_greeting:
            return ApplicationIntent.SCHEME_INQUIRY

        return None
