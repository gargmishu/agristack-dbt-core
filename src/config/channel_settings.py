"""Channel and carrier transport gateway configuration settings.

Defines carrier-neutral defaults and environment variable bindings for Layer 1
connectors and Layer 4 outbound delivery services.

See: decisions/step3.4_layer3_intake_gateway_and_connectors.md
See: decisions/step3.5_adaptive_multichannel_confirmation_delivery.md
"""

import os
from typing import Final

DEFAULT_WHATSAPP_INTERFACE: Final[str] = "WHATSAPP_GATEWAY_DEFAULT"
DEFAULT_IVR_INTERFACE: Final[str] = "IVR_GATEWAY_DEFAULT"
DEFAULT_USSD_INTERFACE: Final[str] = "USSD_GATEWAY_DEFAULT"
DEFAULT_SMS_INTERFACE: Final[str] = "SMS_GATEWAY_DEFAULT"
DEFAULT_HELPLINE_NUMBER: Final[str] = "1800-180-1551"

__all__ = [
    "DEFAULT_HELPLINE_NUMBER",
    "DEFAULT_IVR_INTERFACE",
    "DEFAULT_SMS_INTERFACE",
    "DEFAULT_USSD_INTERFACE",
    "DEFAULT_WHATSAPP_INTERFACE",
    "get_helpline_number",
    "get_ivr_interface_id",
    "get_pepper_secret",
    "get_rate_limit_capacity",
    "get_rate_per_minute",
    "get_sms_interface_id",
    "get_ussd_interface_id",
    "get_whatsapp_interface_id",
]


def get_whatsapp_interface_id() -> str:
    """Returns configured WhatsApp webhook interface ID from environment or default.

    Returns:
        Configured WhatsApp interface ID string.
    """
    return os.getenv("WHATSAPP_INTERFACE_ID", DEFAULT_WHATSAPP_INTERFACE)


def get_ivr_interface_id() -> str:
    """Returns configured IVR telephony interface ID from environment or default.

    Returns:
        Configured IVR telephony interface ID string.
    """
    return os.getenv("IVR_INTERFACE_ID", DEFAULT_IVR_INTERFACE)


def get_ussd_interface_id() -> str:
    """Returns configured USSD signaling interface ID from environment or default.

    Returns:
        Configured USSD interface ID string.
    """
    return os.getenv("USSD_INTERFACE_ID", DEFAULT_USSD_INTERFACE)


def get_sms_interface_id() -> str:
    """Returns configured SMS gateway interface ID from environment or default.

    Returns:
        Configured SMS gateway interface ID string.
    """
    return os.getenv("SMS_INTERFACE_ID", DEFAULT_SMS_INTERFACE)


def get_helpline_number() -> str:
    """Returns configured grievance helpline number from environment or default.

    Returns:
        Toll-free helpline phone number string.
    """
    return os.getenv("HELPLINE_NUMBER", DEFAULT_HELPLINE_NUMBER)


def get_rate_per_minute() -> int:
    """Returns the configured sustained ingress rate limit per minute.

    Returns:
        Positive integer representing allowed requests per minute.
    """
    return _get_positive_int("RATE_LIMIT_PER_MINUTE")


def get_rate_limit_capacity() -> int:
    """Returns the configured ingress burst capacity.

    Returns:
        Positive integer representing maximum burst token capacity.
    """
    return _get_positive_int("RATE_LIMIT_CAPACITY")


def get_pepper_secret() -> str:
    """Returns configured cryptographic pepper secret for Zero-PII HMAC tokenization.

    Returns:
        Non-empty pepper secret string.

    Raises:
        ValueError: If environment variable 'AGRISTACK_PEPPER_SECRET' is missing or empty.
    """
    pepper_secret = os.getenv("AGRISTACK_PEPPER_SECRET")
    if not pepper_secret or not pepper_secret.strip():
        raise ValueError(
            "Required environment variable 'AGRISTACK_PEPPER_SECRET' is missing or empty."
        )
    return pepper_secret.strip()


def _get_positive_int(variable_name: str) -> int:
    """Reads and validates a positive integer from the environment.

    Args:
        variable_name: Environment variable name to parse.

    Returns:
        Positive integer parsed from environment.

    Raises:
        ValueError: If environment variable is missing, not an integer, or not positive.
    """
    value = os.getenv(variable_name)
    if value is None:
        raise ValueError(f"Required environment variable '{variable_name}' is missing.")

    try:
        parsed_value = int(value)
    except ValueError as error:
        raise ValueError(f"Environment variable '{variable_name}' must be an integer.") from error

    if parsed_value <= 0:
        raise ValueError(f"Environment variable '{variable_name}' must be positive.")
    return parsed_value
