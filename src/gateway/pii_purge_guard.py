"""Layer 2 Zero-Trust PII Purge Guard (In-Memory Privacy Sanitizer & Sentinel).

Combines free-text PII sanitization (redacting cleartext phone numbers and 12-digit Aadhaar
numbers) with downstream compliance assertions (verifying that all citizen identifiers are
strictly SHA-256 HMAC tokens in volatile RAM).

See: decisions/step3.2_security_and_ingestion_firewalls.md
See: decisions/step0.3_zero_trust_tokenization.md
"""

import logging
import re
from typing import Final

from src.data_models.public_agent import PublicAgentStandardizedIntakePayload

logger = logging.getLogger(__name__)

__all__ = ["PiiPurgeGuard"]

_SHA256_HEX_TOKEN_LENGTH: Final[int] = 64
_MIN_CRYPTO_DISTINCT_HEX_CHARS: Final[int] = 10
_REDACTION_MARKER: Final[str] = "[REDACTED]"
_HEX_TOKEN_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[a-fA-F0-9]{64}$")
_REPEATED_PADDING_PATTERN: Final[re.Pattern[str]] = re.compile(r"([a-fA-F0-9])\1{7,}")

# E.164 international phone numbers embedded in free text or discrete fields
_E164_PHONE_PATTERN: Final[re.Pattern[str]] = re.compile(r"\+[1-9]\d{1,14}")

# 10-digit Indian mobile numbers with optional +91/91 prefix
_INDIAN_PHONE_PATTERN: Final[re.Pattern[str]] = re.compile(r"(?:\+91|91)?[6-9]\d{9}")

# 12-digit Aadhaar UID with optional spaces or hyphens (e.g., "1234 5678 9012" or "1234-5678-9012")
_AADHAAR_PATTERN: Final[re.Pattern[str]] = re.compile(r"(?<!\d)\d{4}[\s\-]?\d{4}[\s\-]?\d{4}(?!\d)")

# Indian Financial System Code (IFSC): 4 letters + '0' + 6 alphanumerics (e.g., SBIN0001234)
_IFSC_CODE_PATTERN: Final[re.Pattern[str]] = re.compile(r"\b[A-Za-z]{4}0[A-Za-z0-9]{6}\b")

# Context-labeled bank account numbers (9-18 digits, preserving 4-digit suffixes like "ending 4321")
_BANK_ACCOUNT_CONTEXT_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?i)("
    r"(?:\b(?:bank\s+account|account(?:\s+no\.?|\s+number)?|"
    r"a/c(?:\s+no\.?)?|acct(?:\s+no\.?)?|"
    r"khata(?:\s+no\.?|\s+sankhya|\s+number)?)|"
    r"खाता(?:\s+(?:संख्या|नंबर))?)"
    r"\s*[:#\-]?\s*)\d{9,18}(?!\d)",
    re.UNICODE,
)

# Standalone 13-18 digit financial/bank account numbers not preceded by '+' or word characters
_STANDALONE_BANK_ACCOUNT_PATTERN: Final[re.Pattern[str]] = re.compile(r"(?<![\w+])\d{13,18}(?!\w)")


class PiiPurgeGuard:
    """In-memory PII redactor and zero-PII contract compliance sentinel.

    Provides privacy protection across text inputs and standardized intake contracts:
    1. Active Text Redaction (`redact_text`): Replaces E.164 phone numbers, 10-digit Indian
       mobile numbers, and 12-digit Aadhaar UID numbers with `[REDACTED]`.
    2. Compliance Sentinel (`assert_zero_pii`): Inspects
       `PublicAgentStandardizedIntakePayload`
       contracts to verify citizen tokens are valid SHA-256 HMAC digests and text contains
       zero cleartext PII.

    Invariants:
    - In-memory execution without disk persistence of sensitive numbers.
    - Raises `ValueError` immediately if cleartext PII is detected on inter-layer payloads.

    See: decisions/step3.2_security_and_ingestion_firewalls.md
    See: decisions/step0.3_zero_trust_tokenization.md
    """

    # -------------------------------------------------------------------------
    # Public API
    # -------------------------------------------------------------------------

    @classmethod
    def redact_all(cls, text: str, session_id: str) -> str:
        """Applies all PII redaction rules in sequence and returns sanitized text.

        Redacts E.164 phone numbers, Indian bank identifiers (IFSC codes and 9-18 digit
        bank account numbers), 10-digit Indian mobile numbers, and 12-digit Aadhaar UIDs.

        Args:
            text: Raw free-text input string to sanitize.
            session_id: Session identifier for audit logging.

        Returns:
            Sanitized text with all detected PII replaced by [REDACTED].
        """
        if not text or not text.strip():
            return text

        redacted = _E164_PHONE_PATTERN.sub(_REDACTION_MARKER, text)
        redacted = cls._redact_bank_identifiers(redacted)
        redacted = cls._redact_phone_numbers(redacted)
        redacted = cls._redact_aadhaar_numbers(redacted)

        if redacted != text:
            logger.info(
                "PII redacted from free-text input for session=%s",
                session_id,
            )

        return redacted

    @classmethod
    def assert_zero_pii_text(
        cls,
        text: str,
        *,
        field_name: str = "outbound_content",
    ) -> None:
        """Asserts that a text string contains zero cleartext phone, Aadhaar, or bank PII.

        Args:
            text: Text string to inspect before inter-layer or outbound network transmission.
            field_name: Logical field path included in error diagnostics (never raw PII).

        Raises:
            ValueError: If cleartext phone, Aadhaar, or bank identifier patterns are found.
        """
        if cls._contains_cleartext_phone(text):
            raise ValueError(f"Cleartext phone number detected in {field_name}")
        if cls._contains_cleartext_aadhaar(text):
            raise ValueError(f"Cleartext Aadhaar number detected in {field_name}")
        if cls._contains_cleartext_bank_identifier(text):
            raise ValueError(f"Cleartext bank identifier detected in {field_name}")

    @classmethod
    def assert_zero_pii_outbound_payload(
        cls,
        payload: object,
        *,
        context_label: str = "",
    ) -> None:
        """Recursively asserts an outbound JSON payload contains zero cleartext PII.

        Walks every string field inside dictionaries, lists, and tuples right before an
        outbound HTTP request leaves the sovereign runtime boundary.

        Args:
            payload: Outbound JSON-serializable object (dict, list, tuple, or scalar).
            context_label: Safe diagnostic label such as session identifier.

        Raises:
            ValueError: If any string value contains cleartext phone, Aadhaar, or bank PII.
        """
        cls._scan_outbound_node(payload, field_path="outbound_payload")
        logger.debug("Pre-egress Zero-PII payload audit passed (%s)", context_label)

    @classmethod
    def assert_zero_pii(cls, payload: PublicAgentStandardizedIntakePayload) -> None:
        """Asserts that standardized intake payload contains only HMAC tokens and no raw PII.

        Args:
            payload: Validated PublicAgentStandardizedIntakePayload instance.

        Raises:
            ValueError: If cleartext MSISDN or Aadhaar is detected in non-token fields.
        """
        # Token must be strictly a 64-char SHA-256 HMAC hash
        if len(payload.tokenized_citizen_id) != _SHA256_HEX_TOKEN_LENGTH:
            raise ValueError(
                f"tokenized_citizen_id must be a {_SHA256_HEX_TOKEN_LENGTH}-character "
                f"SHA-256 HMAC token, got length {len(payload.tokenized_citizen_id)}"
            )

        # Ensure citizen token is not a padded cleartext phone number or Aadhaar UID.
        # Genuine high-entropy SHA-256 hex digests have ~18% random chance of containing a
        # 10-digit decimal substring, whereas padded raw identifiers exhibit repeated padding
        # runs or low hex character diversity.
        if cls._is_low_entropy_padded_token(payload.tokenized_citizen_id):
            if cls._contains_cleartext_phone(payload.tokenized_citizen_id):
                raise ValueError("Cleartext phone number detected in tokenized_citizen_id field")

            if cls._contains_cleartext_aadhaar(payload.tokenized_citizen_id):
                raise ValueError("Cleartext Aadhaar number detected in tokenized_citizen_id field")

        # Scan unprocessed_input_content for cleartext phone, Aadhaar, or bank PII leak
        if payload.payload_type.is_text:
            cls.assert_zero_pii_text(
                payload.unprocessed_input_content,
                field_name="unprocessed_input_content",
            )

        logger.debug(
            "Zero-PII compliance verified for session=%s token=%s",
            payload.session_id,
            payload.tokenized_citizen_id[:16],
        )

    # -------------------------------------------------------------------------
    # Private Sanitization & Detection Helpers
    # -------------------------------------------------------------------------

    @staticmethod
    def _is_low_entropy_padded_token(token: str) -> bool:
        """Detects non-hex tokens or low-entropy padded strings masquerading as 64-char digests."""
        if not _HEX_TOKEN_PATTERN.fullmatch(token):
            return True
        if _REPEATED_PADDING_PATTERN.search(token) is not None:
            return True
        return len(set(token.lower())) < _MIN_CRYPTO_DISTINCT_HEX_CHARS

    @classmethod
    def _contains_cleartext_phone(cls, text: str) -> bool:
        """Checks if a string contains raw E.164 or 10-digit Indian phone numbers.

        Args:
            text: Input string to scan for cleartext phone number patterns.

        Returns:
            True if cleartext phone pattern is found, False otherwise.
        """
        if not text or not text.strip():
            return False
        clean = text.strip()
        return bool(_E164_PHONE_PATTERN.search(clean) or _INDIAN_PHONE_PATTERN.search(clean))

    @classmethod
    def _contains_cleartext_aadhaar(cls, text: str) -> bool:
        """Checks if a string contains a 12-digit Aadhaar number pattern.

        Args:
            text: Input string to scan for Aadhaar patterns.

        Returns:
            True if cleartext 12-digit Aadhaar pattern is found, False otherwise.
        """
        if not text or not text.strip():
            return False
        return bool(_AADHAAR_PATTERN.search(text.strip()))

    @classmethod
    def _redact_phone_numbers(cls, text: str) -> str:
        """Replaces cleartext E.164 and 10-digit Indian phone numbers with [REDACTED].

        Args:
            text: Input string with potential phone numbers.

        Returns:
            Sanitized text with phone numbers replaced by [REDACTED].
        """
        sanitized_text = _E164_PHONE_PATTERN.sub(_REDACTION_MARKER, text)
        return _INDIAN_PHONE_PATTERN.sub(_REDACTION_MARKER, sanitized_text)

    @classmethod
    def _scan_outbound_node(cls, node: object, *, field_path: str) -> None:
        """Recursively scans an outbound payload tree for cleartext PII strings."""
        if isinstance(node, str):
            cls.assert_zero_pii_text(node, field_name=field_path)
            return
        if isinstance(node, dict):
            for key, value in node.items():
                cls._scan_outbound_node(value, field_path=f"{field_path}.{key}")
            return
        if isinstance(node, (list, tuple)):
            for index, item in enumerate(node):
                cls._scan_outbound_node(item, field_path=f"{field_path}[{index}]")

    @classmethod
    def _contains_cleartext_bank_identifier(cls, text: str) -> bool:
        """Checks if a string contains an IFSC code or raw 9-18 digit bank account number."""
        if not text or not text.strip():
            return False
        clean = text.strip()
        return bool(
            _IFSC_CODE_PATTERN.search(clean)
            or _BANK_ACCOUNT_CONTEXT_PATTERN.search(clean)
            or _STANDALONE_BANK_ACCOUNT_PATTERN.search(clean)
        )

    @classmethod
    def _redact_bank_identifiers(cls, text: str) -> str:
        """Replaces IFSC codes and raw 9-18 digit bank account numbers with [REDACTED]."""
        sanitized_text = _BANK_ACCOUNT_CONTEXT_PATTERN.sub(rf"\1{_REDACTION_MARKER}", text)
        sanitized_text = _STANDALONE_BANK_ACCOUNT_PATTERN.sub(_REDACTION_MARKER, sanitized_text)
        return _IFSC_CODE_PATTERN.sub(_REDACTION_MARKER, sanitized_text)

    @classmethod
    def _redact_aadhaar_numbers(cls, text: str) -> str:
        """Replaces cleartext 12-digit Aadhaar UID patterns with [REDACTED].

        Args:
            text: Input string with potential Aadhaar numbers.

        Returns:
            Sanitized text with 12-digit Aadhaar patterns replaced by [REDACTED].
        """
        return _AADHAAR_PATTERN.sub(_REDACTION_MARKER, text)
