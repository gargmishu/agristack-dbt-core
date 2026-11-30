"""Error handling utilities and RFC 7807 problem details exception handlers."""

from src.errors.service_errors import (
    AudioPayloadTooLargeError,
    DuplicateApprovedClaimError,
    ServiceAuthenticationError,
    ServiceConfigurationError,
    ServiceIntegrationError,
    ServiceRequestPayloadError,
    ServiceResponsePayloadError,
    ServiceUnavailableError,
    SessionOwnershipMismatchError,
)
from src.errors.validation_exception_handler import validation_exception_handler

__all__ = [
    "AudioPayloadTooLargeError",
    "DuplicateApprovedClaimError",
    "ServiceAuthenticationError",
    "ServiceConfigurationError",
    "ServiceIntegrationError",
    "ServiceRequestPayloadError",
    "ServiceResponsePayloadError",
    "ServiceUnavailableError",
    "SessionOwnershipMismatchError",
    "validation_exception_handler",
]
