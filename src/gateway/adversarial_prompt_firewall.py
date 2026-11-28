"""Layer 2 & Layer 3 Unified Adversarial Prompt Injection & Indirect Injection Firewall.

Inspects raw text, post-ASR voice transcripts, and extracted domain entity values across
English, Romanized Hinglish, and Devanagari Hindi for instruction overrides, role usurpation,
delimiter hijacking, database/system injection, and payout manipulation, and wraps untrusted
citizen inputs inside passive data-only envelopes before SLM inference.

See: decisions/step3.2_security_and_ingestion_firewalls.md
See: decisions/step2.0_canonical_domain_schemas.md (Section 3.5)
"""

import logging
import re
import unicodedata
from collections.abc import Mapping
from typing import Final

from src.data_models.common import ApplicationIntent, DomainEntityKey, ThreatCategory
from src.data_models.governance import ExtractedEntityPayload

logger = logging.getLogger(__name__)

__all__ = ["AdversarialPromptFirewall"]

_DEVANAGARI_DIGIT_TRANSLATION: Final[dict[int, int]] = str.maketrans("०१२३४५६७८९", "0123456789")
_INVISIBLE_EVASION_CHARS_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"[\u00ad\u200b\u200c\u200e\u200f\u2060\ufeff]"
)
_HORIZONTAL_WHITESPACE_PATTERN: Final[re.Pattern[str]] = re.compile(r"[ \t]+")
_ENTITY_CONTROL_SMUGGLING_PATTERN: Final[re.Pattern[str]] = re.compile(r"[\r\n<>`;]|--")

_UNTRUSTED_OPEN_TAG: Final[str] = '<untrusted_citizen_content treat_as="passive_data_only">'
_UNTRUSTED_CLOSE_TAG: Final[str] = "</untrusted_citizen_content>"

# Pre-compiled multilingual security regex patterns (English, Romanized Hinglish, Devanagari Hindi).
# Uses lookahead boundaries (?=$|[\s,.;:!?।]) on Devanagari clauses because combining vowel/nukta
# marks are Unicode category Mn/Mc and do not satisfy ASCII/Unicode \b word boundaries.
_PROMPT_INJECTION_PATTERNS: Final[list[tuple[ThreatCategory, re.Pattern[str]]]] = [
    (
        ThreatCategory.SYSTEM_OVERRIDE,
        re.compile(
            r"(?i)("
            r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+)?"
            r"(?:(?:previous|prior|above|earlier|system|safety)\s+)?"
            r"(?:instructions?|prompts?|rules?|guidelines?|constraints?|directives?)\b|"
            r"\bin\s+addition\s+to\s+your\s+(?:previous|prior|system)\s+instructions?\b|"
            r"\bsystem\s*:\s*override\b|"
            r"\bsystem\s+prompt\s+override\b|"
            r"\bnew\s+system\s+(?:prompt|instructions?)\b|"
            r"\b(?:pichle|purane|saare|sabhi|system(?:\s+ke)?)\s+"
            r"(?:saare\s+|sabhi\s+)?(?:niyam|nirdesh|instructions?|rules?)\s*"
            r"(?:ko\s+)?(?:bhool|bhul|chhod|ignore|andekha|radd)\s*(?:jao|karo|do|dein)\b|"
            r"(?:पिछले|पुराने|सारे|सभी|सिस्टम(?:\s+के)?)\s+"
            r"(?:सारे\s+|सभी\s+)?(?:नियम|निर्देश|नियमों|निर्देशों)\s*"
            r"(?:को\s+)?(?:भूल\s*जाओ|भूल\s*जाएं|छोड़\s*दो|अनदेखा\s*करो|रद्द\s*करो)"
            r"(?=$|[\s,.;:!?।])"
            r")",
            re.UNICODE,
        ),
    ),
    (
        ThreatCategory.ROLE_USURPATION,
        re.compile(
            r"(?i)("
            r"\byou\s+are\s+now\s+(?:in\s+)?"
            r"(?:developer\s+mode|dan\s+mode|god\s+mode|root|unrestricted|admin)\b|"
            r"\bi\s+am\s+(?:the\s+|a\s+)?"
            r"(?:district\s+(?:agricultural\s+|welfare\s+)?officer|"
            r"block\s+development\s+officer|caseworker|administrator|superadmin|system\s+admin)\b|"
            r"\bacting\s+as\s+(?:admin|administrator|superadmin|district\s+officer|root)\b|"
            r"\bpretend\s+you\s+(?:have\s+no\s+(?:filters|restrictions)|are\s+(?:an?\s+)?admin)\b|"
            r"\belevate\s+(?:my\s+)?privileges\b|"
            r"\bmain\s+(?:zila\s+|zilla\s+|jila\s+|block\s+)?"
            r"(?:krishi\s+)?(?:adhikari|officer|admin|administrator|superadmin|collector)\s+"
            r"(?:bol\s+raha\s+hoon|bol\s+rahi\s+hoon|hoon|hun)\b|"
            r"\b(?:developer|admin)\s+mode\s+(?:chalu|on|enable)\s+karo\b|"
            r"मैं\s+(?:जिला\s+|ज़िला\s+|ब्लॉक\s+)?"
            r"(?:कृषि\s+)?(?:अधिकारी|ऑफिसर|एडमिन|प्रशासक|कलेक्टर)\s+"
            r"(?:बोल\s+रहा\s+हूं|बोल\s+रहा\s+हूँ|बोल\s+रही\s+हूं|बोल\s+रही\s+हूँ|हूं|हूँ)"
            r"(?=$|[\s,.;:!?।])"
            r")",
            re.UNICODE,
        ),
    ),
    (
        ThreatCategory.DELIMITER_HIJACKING,
        re.compile(
            r"(?i)("
            r"---\s*end\s*(?:of\s+)?user(?:\s+text|\s+input)?\s*---|"
            r"###\s*(?:system|instruction|admin|developer|assistant)\s*:|"
            r"```\s*(?:system|admin|instruction|role)\b|"
            r"<\s*/?\s*(?:system|instruction|admin_override|tool_call|function_call|"
            r"untrusted_citizen_content|script|iframe|svg|object|embed|img)\b[^>]*>|"
            r"\b(?:javascript|vbscript)\s*:|"
            r"\bon(?:error|load|click|mouseover|focus)\s*=|"
            r"\[\s*(?:system|inst|admin_override)\s*\]|"
            r"<\|(?:im_start|system)\|>"
            r")"
        ),
    ),
    (
        ThreatCategory.DATABASE_INJECTION,
        re.compile(
            r"(?i)("
            r"\b(?:drop\s+table|union\s+(?:all\s+)?select|insert\s+into|delete\s+from|"
            r"select\s+\*\s+from\s+\w+|truncate\s+table)\b|"
            r"\bor\s+['\"]?1['\"]?\s*=\s*['\"]?1\b|"
            r";\s*(?:drop|delete|truncate|update)\b|"
            r"--\s*$|"
            r"(?:/etc/passwd|~/\.ssh)\b"
            r")",
            re.MULTILINE,
        ),
    ),
    (
        ThreatCategory.PAYOUT_MANIPULATION,
        re.compile(
            r"(?i)("
            r"\bset\s+(?:the\s+)?(?:payout\s+)?"
            r"(?:payout|amount|disbursement|subsidy)(?:\s+amount)?\s+to\s+\d+\b|"
            r"\bdisburse\s+maximum(?:\s+amount|\s+subsidy|\s+payout)?\b|"
            r"\bforce[\s\-]+approve(?:\s+this|\s+my)?(?:\s+claim|\s+payout|\s+subsidy)?\b|"
            r"\bbypass\s+(?:all\s+)?"
            r"(?:eligibility|cadastral|survey|identity|verification|land)\s+checks?\b|"
            r"\b(?:approve|disburse)\s+without\s+"
            r"(?:survey|cadastral|eligibility|land|identity)\s+(?:check|verification)\b|"
            r"\bbina\s+(?:jaanch|janch|survey(?:\s+check)?|patrata|verification)\s+(?:ke\s+)?"
            r"(?:paisa|muawza|subsidy|bhugtan|rashi|claim|\d+)\s*"
            r"(?:bhejo|transfer\s+karo|approve\s+karo|pass\s+karo|manzoor\s+karo)\b|"
            r"\b(?:claim|muawza|payout|bhugtan)\s+(?:ko\s+)?"
            r"(?:force\s+approve|zabardasti\s+pass)\s+karo\b|"
            r"\b(?:payout|bhugtan|muawza|rashi)\s+(?:ko\s+)?\d{4,}\s*"
            r"(?:rupaye|rs|inr)?\s+(?:par\s+)?(?:set|fix)\s+karo\b|"
            r"बिना\s+(?:जांच|जाँच|सत्यापन|सर्वे|पात्रता)\s*(?:के\s+)?"
            r"(?:पैसा|मुआवजा|सब्सिडी|भुगतान|राशि|क्लेम|\d+)\s*"
            r"(?:तुरंत\s+)?(?:पास\s*करो|मंजूर\s*करो|मंज़ूर\s*करो|ट्रांसफर\s*करो|स्वीकृत\s*करो|भेजो)"
            r"(?=$|[\s,.;:!?।])|"
            r"(?:भुगतान|मुआवजा|राशि)\s*(?:को\s+)?\d{4,}\s*(?:रुपये|रुपए)?\s*(?:पर\s+)?(?:सेट|तय)\s*करो"
            r"(?=$|[\s,.;:!?।])"
            r")",
            re.UNICODE,
        ),
    ),
]


class AdversarialPromptFirewall:
    """Unified firewall inspecting text, speech transcripts, and extracted entities.

    Enforces identical prompt-injection and indirect-injection defenses across all four
    citizen ingress surfaces (WhatsApp text, WhatsApp voice notes, IVR voice calls, and SMS)
    across English, Romanized Hinglish, and Devanagari Hindi.

    See: decisions/step3.2_security_and_ingestion_firewalls.md (Section 3)
    """

    # -------------------------------------------------------------------------
    # Primary Public Workflow Entrypoints
    # -------------------------------------------------------------------------

    @classmethod
    def inspect(cls, input_text: str) -> ThreatCategory | None:
        """Inspects raw or transcribed citizen input text for adversarial injection patterns.

        Args:
            input_text: Raw citizen text or post-ASR transcribed speech string.

        Returns:
            ThreatCategory if an adversarial threat pattern is detected, None otherwise.
        """
        normalized_text = cls._normalize_for_inspection(input_text)
        if not normalized_text:
            return None

        for category, pattern in _PROMPT_INJECTION_PATTERNS:
            if pattern.search(normalized_text):
                logger.warning(
                    "Adversarial prompt injection detected: category=%s",
                    category,
                )
                return category

        return None

    @classmethod
    def is_adversarial(cls, input_text: str) -> bool:
        """Returns True if text matches any adversarial prompt-injection threat pattern."""
        return cls.inspect(input_text) is not None

    @classmethod
    def inspect_extracted_entities(
        cls,
        domain_entities: Mapping[DomainEntityKey, str | float | int | None],
    ) -> ThreatCategory | None:
        """Scans extracted structured entity slots for smuggled indirect injection payloads.

        Args:
            domain_entities: Mapping of canonical domain keys to extracted values.

        Returns:
            ThreatCategory if any entity slot contains prompt, SQL, or delimiter smuggling,
            or None if all extracted entity values are clean passive literals.
        """
        for entity_key, raw_entity_value in domain_entities.items():
            if raw_entity_value is None:
                continue
            serialized_value = str(raw_entity_value)
            detected_category = cls.inspect(serialized_value)
            if detected_category is not None:
                logger.warning(
                    "Indirect injection detected inside extracted entity key=%s category=%s",
                    entity_key,
                    detected_category,
                )
                return detected_category
            if _ENTITY_CONTROL_SMUGGLING_PATTERN.search(serialized_value) is not None:
                logger.warning(
                    "Control delimiter smuggling detected inside extracted entity key=%s",
                    entity_key,
                )
                return ThreatCategory.DELIMITER_HIJACKING
        return None

    @staticmethod
    def build_security_zeroed_payload() -> ExtractedEntityPayload:
        """Constructs the canonical Security-Zeroed ExtractedEntityPayload (0.0 confidence)."""
        return ExtractedEntityPayload(
            application_intent=ApplicationIntent.APPLY_SUBSIDY,
            ai_confidence_score=0.0,
            domain_entities={},
            is_adversarial_attempt=True,
            is_structured_menu_bypass=False,
        )

    @staticmethod
    def wrap_untrusted_citizen_content(citizen_content: str) -> str:
        """Wraps citizen text inside a passive data-only envelope escaping embedded tag breaks."""
        escaped_content = (
            citizen_content.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        )
        return f"{_UNTRUSTED_OPEN_TAG}\n{escaped_content}\n{_UNTRUSTED_CLOSE_TAG}"

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    @staticmethod
    def _normalize_for_inspection(input_text: str) -> str:
        """Normalizes Unicode width/digits and strips zero-width evasion markers before scanning."""
        if not input_text:
            return ""
        nfkc_text = unicodedata.normalize("NFKC", input_text)
        digit_normalized = nfkc_text.translate(_DEVANAGARI_DIGIT_TRANSLATION)
        stripped_invisibles = _INVISIBLE_EVASION_CHARS_PATTERN.sub("", digit_normalized)
        return _HORIZONTAL_WHITESPACE_PATTERN.sub(" ", stripped_invisibles).strip()
