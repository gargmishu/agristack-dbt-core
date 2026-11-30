"""Unit tests for structured service errors and RFC 7807 problem details serialization."""

from http import HTTPStatus
from typing import Final

from src.errors.service_errors import (
    AudioPayloadTooLargeError,
    DuplicateApprovedClaimError,
    ServiceAuthenticationError,
    ServiceConfigurationError,
    ServiceIntegrationError,
    ServiceRequestPayloadError,
    ServiceUnavailableError,
    SessionOwnershipMismatchError,
)

_SAMPLE_ACTUAL_AUDIO_BYTES: Final[int] = 6 * 1024 * 1024
_SAMPLE_MAX_AUDIO_BYTES: Final[int] = 5 * 1024 * 1024


def test_service_integration_error_defaults_and_str() -> None:
    error = ServiceIntegrationError("Generic gateway failure")
    assert str(error) == "Generic gateway failure"
    assert error.message == "Generic gateway failure"
    assert error.service_name is None
    assert error.status_code == HTTPStatus.BAD_GATEWAY
    assert error.is_retryable is False

    details = error.to_problem_details()
    assert details["type"] == "https://api.agristack.gov.in/errors/service-integration-error"
    assert details["title"] == "Base exception for all external DPI and sovereign AI service errors"
    assert details["status"] == HTTPStatus.BAD_GATEWAY
    assert details["detail"] == "Generic gateway failure"
    assert details["retryable"] is False
    assert "service" not in details


def test_service_configuration_error_properties() -> None:
    error = ServiceConfigurationError(
        "Missing BHASHINI_API_ENDPOINT",
        service_name="bhashini",
    )
    assert isinstance(error, ValueError)
    assert isinstance(error, ServiceIntegrationError)
    assert error.service_name == "bhashini"
    assert error.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert error.is_retryable is False

    details = error.to_problem_details()
    assert details["type"] == "https://api.agristack.gov.in/errors/service-configuration-error"
    assert details["status"] == HTTPStatus.INTERNAL_SERVER_ERROR
    assert details["service"] == "bhashini"
    assert details["retryable"] is False


def test_service_unavailable_error_properties() -> None:
    error = ServiceUnavailableError(
        "MOSIP registry timed out after 3.0s",
        service_name="mosip",
        status_code=HTTPStatus.GATEWAY_TIMEOUT,
    )
    assert error.service_name == "mosip"
    assert error.status_code == HTTPStatus.GATEWAY_TIMEOUT
    assert error.is_retryable is True

    details = error.to_problem_details()
    assert details["type"] == "https://api.agristack.gov.in/errors/service-unavailable-error"
    assert details["status"] == HTTPStatus.GATEWAY_TIMEOUT
    assert details["service"] == "mosip"
    assert details["retryable"] is True


def test_service_authentication_error_properties() -> None:
    error = ServiceAuthenticationError(
        "OpenSPP API key rejected with 401 Unauthorized",
        service_name="openspp",
        status_code=HTTPStatus.UNAUTHORIZED,
    )
    assert error.service_name == "openspp"
    assert error.status_code == HTTPStatus.UNAUTHORIZED
    assert error.is_retryable is False

    details = error.to_problem_details()
    assert details["type"] == "https://api.agristack.gov.in/errors/service-authentication-error"
    assert details["status"] == HTTPStatus.UNAUTHORIZED
    assert details["service"] == "openspp"
    assert details["retryable"] is False


def test_audio_payload_too_large_error_rfc7807_problem_details() -> None:
    error = AudioPayloadTooLargeError(
        "Audio payload exceeds 5 MiB limit",
        actual_bytes=_SAMPLE_ACTUAL_AUDIO_BYTES,
        max_bytes=_SAMPLE_MAX_AUDIO_BYTES,
    )
    assert isinstance(error, ServiceRequestPayloadError)
    assert isinstance(error, ValueError)
    assert error.service_name == "bhashini"
    assert error.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    assert error.is_retryable is False

    details = error.to_problem_details()
    assert details["type"] == "https://api.agristack.gov.in/errors/audio-payload-too-large-error"
    assert details["title"] == "Audio Payload Too Large"
    assert details["status"] == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    assert details["service"] == "bhashini"
    assert details["actual_bytes"] == _SAMPLE_ACTUAL_AUDIO_BYTES
    assert details["max_bytes"] == _SAMPLE_MAX_AUDIO_BYTES
    assert details["retryable"] is False


def test_session_ownership_mismatch_and_duplicate_approved_claim_errors() -> None:
    """Verifies ledger integrity exception hierarchies and structured attributes."""
    ownership_error = SessionOwnershipMismatchError("Session bound to another citizen.")
    duplicate_error = DuplicateApprovedClaimError(
        "Duplicate active season claim.",
        claim_id="claim-11112222_33334444_55556666_77778888",
        active_season="KHARIF-2026",
        conflict_scope="duplicate_parcel_season",
    )

    assert isinstance(ownership_error, PermissionError)
    assert str(ownership_error) == "Session bound to another citizen."
    assert isinstance(duplicate_error, RuntimeError)
    assert duplicate_error.claim_id == "claim-11112222_33334444_55556666_77778888"
    assert duplicate_error.active_season == "KHARIF-2026"
    assert duplicate_error.conflict_scope == "duplicate_parcel_season"
