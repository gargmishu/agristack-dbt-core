"""Error handling utilities and RFC 7807 problem details exception handlers."""

from src.errors.service_errors import (
    AudioPayloadTooLargeError,
    ServiceAuthenticationError,
    ServiceConfigurationError,
    ServiceIntegrationError,
    ServiceRequestPayloadError,
    ServiceResponsePayloadError,
    ServiceUnavailableError,
)
from src.errors.validation_exception_handler import validation_exception_handler

__all__ = [
    "AudioPayloadTooLargeError",
    "ServiceAuthenticationError",
    "ServiceConfigurationError",
    "ServiceIntegrationError",
    "ServiceRequestPayloadError",
    "ServiceResponsePayloadError",
    "ServiceUnavailableError",
    "validation_exception_handler",
]
