"""Authoritative DPI Registry: MOSIP Sovereign Identity Verification Service.

Connects to the national Modular Open Source Identity Platform (MOSIP) to verify
citizen identity tokens without transmitting raw PII across network boundaries.

In production environments, LiveIdentityVerificationService enforces live HTTPS communication with
strict fail-fast configuration and fail-closed error handling (no mock fallback).
In non-production, MockIdentityVerificationService provides deterministic simulation for
offline testing.

See: decisions/step0.3_zero_trust_tokenization.md
See: decisions/step3.1_foundational_mock_boundaries.md (Section 3.1)
See: decisions/step3.7_live_service_integration.md
See: roadmap.md (Phase 3 Step 3.1 Service Abstractions)
"""

import logging
from typing import Any, Final, Protocol, Self

from httpx import AsyncClient

from src.config.service_settings import (
    get_enable_vc_proof_verification,
    get_identity_api_key,
    get_identity_endpoint,
    is_production,
)
from src.data_models.dpi.verifiable_credential_proof import (
    SelectiveDisclosurePredicate,
    SelectiveDisclosureProofPayload,
    VerifiableCredentialVerifierProtocol,
)
from src.errors.service_errors import ServiceResponsePayloadError
from src.services.dpi.dpi_mock_fixtures import (
    UNVERIFIED_IDENTITY_PREFIX,
    UNVERIFIED_IDENTITY_TOKEN_ZERO,
)
from src.services.dpi.verifiable_credential_verifier import (
    MockVerifiableCredentialVerifier,
    create_verifiable_credential_verifier,
)
from src.services.http_transport import (
    ServiceHttpTransport,
    ServiceTransportConfig,
    get_shared_http_client,
)

logger = logging.getLogger(__name__)

__all__ = [
    "IdentityVerificationService",
    "LiveIdentityVerificationService",
    "MockIdentityVerificationService",
    "create_identity_verification_service",
]

_DEFAULT_DPI_TIMEOUT_SECONDS: Final[float] = 3.0
_HMAC_TOKEN_HEX_LENGTH: Final[int] = 64
_IDENTITY_VERIFY_PATH: Final[str] = "/v1/identity/verify"


class IdentityVerificationService(Protocol):
    """Protocol contract for sovereign identity registry verification operations."""

    async def verify_identity_token(
        self,
        tokenized_citizen_id: str,
        *,
        vc_proof: SelectiveDisclosureProofPayload | None = None,
    ) -> bool:
        """Verifies if citizen identity token exists in authoritative registry or via VC proof."""
        ...


class LiveIdentityVerificationService:
    """Production live client executing HTTPS calls to sovereign MOSIP identity gateways.

    Strictly requires endpoint URL, API key, and pooled HTTP client. Fails closed with
    ServiceUnavailableError on network errors, timeouts, or remote outages, raises
    ServiceRequestPayloadError on malformed identity tokens or unprocessable payloads (400/422),
    and raises ServiceResponsePayloadError on schema contract violations (502).

    Supports strictly opt-in W3C Verifiable Credential selective-disclosure boolean proofs
    (`is_verified_adult_farmer`) when enabled via `ENABLE_VC_PROOF_VERIFICATION=true` or an
    injected verifier, preserving pure boolean outputs with zero raw VC PII leakage.
    """

    def __init__(  # noqa: PLR0913
        self,
        endpoint_url: str,
        api_key: str,
        http_client: AsyncClient,
        *,
        timeout_seconds: float = _DEFAULT_DPI_TIMEOUT_SECONDS,
        vc_verifier: VerifiableCredentialVerifierProtocol | None = None,
        enable_vc_verification: bool | None = None,
    ) -> None:
        """Initializes live identity client with mandatory credentials and transport."""
        self._vc_verifier = vc_verifier
        self._enable_vc_verification = enable_vc_verification
        self._transport = ServiceHttpTransport(
            http_client=http_client,
            api_key=api_key,
            config=ServiceTransportConfig(
                service_name="mosip",
                service_title="MOSIP",
                timeout_seconds=timeout_seconds,
            ),
            base_url=endpoint_url,
        )

    @classmethod
    def from_env(  # noqa: PLR0913
        cls,
        *,
        endpoint_url: str | None = None,
        api_key: str | None = None,
        http_client: AsyncClient | None = None,
        timeout_seconds: float = _DEFAULT_DPI_TIMEOUT_SECONDS,
        vc_verifier: VerifiableCredentialVerifierProtocol | None = None,
        enable_vc_verification: bool | None = None,
    ) -> Self:
        """Factory constructor building live instance from environment settings or overrides."""
        return cls(
            endpoint_url=endpoint_url or get_identity_endpoint() or "",
            api_key=api_key or get_identity_api_key() or "",
            http_client=http_client or get_shared_http_client(),
            timeout_seconds=timeout_seconds,
            vc_verifier=vc_verifier,
            enable_vc_verification=enable_vc_verification,
        )

    # -------------------------------------------------------------------------
    # Primary Public Workflow Entrypoints
    # -------------------------------------------------------------------------

    async def verify_identity_token(
        self,
        tokenized_citizen_id: str,
        *,
        vc_proof: SelectiveDisclosureProofPayload | None = None,
    ) -> bool:
        """Verifies citizen identity via opt-in W3C VC proof or live MOSIP registry API.

        Args:
            tokenized_citizen_id: 64-character SHA-256 HMAC citizen identity token.
            vc_proof: Optional W3C selective-disclosure proof asserting
                `is_verified_adult_farmer` (honored only when opt-in VC verification is enabled).

        Returns:
            True if identity is verified via authoritative registry or valid VC proof, else False.

        Raises:
            ServiceRequestPayloadError: If citizen token is rejected as malformed (400/422).
            ServiceResponsePayloadError: If MOSIP or VC verifier returns invalid schema.
            ServiceUnavailableError: If live service fails, times out, or returns 5xx.
            ServiceAuthenticationError: If live service returns 401/403.
        """
        if vc_proof is not None and self._is_vc_verification_enabled():
            verifier = self._vc_verifier or create_verifiable_credential_verifier(require_live=True)
            verification_result = await verifier.verify_predicate_proof(
                proof=vc_proof,
                expected_predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
                expected_subject_token=tokenized_citizen_id,
            )
            logger.info(
                "Opt-in identity VC verification completed token=%s... status=%s",
                tokenized_citizen_id[:16],
                verification_result.status,
            )
            return verification_result.is_valid

        logger.info("Live verifying identity token=%s...", tokenized_citizen_id[:16])

        payload: dict[str, Any] = {"tokenized_citizen_id": tokenized_citizen_id}

        data = await self._transport.post_json(
            _IDENTITY_VERIFY_PATH,
            payload=payload,
            context_label=tokenized_citizen_id[:16],
        )
        if "is_verified" in data:
            return bool(data["is_verified"])

        target_url = self._transport.resolve_url(_IDENTITY_VERIFY_PATH)
        raise ServiceResponsePayloadError(
            f"Live MOSIP verification returned invalid schema from {target_url}.",
            service_name="mosip",
        )

    def _is_vc_verification_enabled(self) -> bool:
        """Resolves whether opt-in VC selective-disclosure proof verification is active."""
        if self._enable_vc_verification is not None:
            return self._enable_vc_verification
        if self._vc_verifier is not None:
            return True
        return get_enable_vc_proof_verification()


class MockIdentityVerificationService:
    """Deterministic local identity verification simulation for offline testing."""

    def __init__(
        self,
        *,
        vc_verifier: VerifiableCredentialVerifierProtocol | None = None,
        enable_vc_verification: bool | None = None,
    ) -> None:
        """Initializes offline identity simulator with optional VC selective-disclosure verifier."""
        self._vc_verifier = vc_verifier
        self._enable_vc_verification = enable_vc_verification

    async def verify_identity_token(
        self,
        tokenized_citizen_id: str,
        *,
        vc_proof: SelectiveDisclosureProofPayload | None = None,
    ) -> bool:
        """Simulates identity verification via opt-in VC proof or deterministic HMAC rules."""
        if not tokenized_citizen_id.strip():
            return False

        if vc_proof is not None and self._is_vc_verification_enabled():
            verifier = self._vc_verifier or MockVerifiableCredentialVerifier()
            verification_result = await verifier.verify_predicate_proof(
                proof=vc_proof,
                expected_predicate=SelectiveDisclosurePredicate.IS_VERIFIED_ADULT_FARMER,
                expected_subject_token=tokenized_citizen_id,
            )
            return verification_result.is_valid

        if (
            tokenized_citizen_id == UNVERIFIED_IDENTITY_TOKEN_ZERO
            or tokenized_citizen_id.startswith(UNVERIFIED_IDENTITY_PREFIX)
        ):
            return False

        return len(tokenized_citizen_id) == _HMAC_TOKEN_HEX_LENGTH

    def _is_vc_verification_enabled(self) -> bool:
        """Resolves whether opt-in VC selective-disclosure proof verification is active."""
        if self._enable_vc_verification is not None:
            return self._enable_vc_verification
        if self._vc_verifier is not None:
            return True
        return get_enable_vc_proof_verification()


def create_identity_verification_service(  # noqa: PLR0913
    *,
    endpoint_url: str | None = None,
    api_key: str | None = None,
    http_client: AsyncClient | None = None,
    timeout_seconds: float = _DEFAULT_DPI_TIMEOUT_SECONDS,
    require_live: bool | None = None,
    vc_verifier: VerifiableCredentialVerifierProtocol | None = None,
    enable_vc_verification: bool | None = None,
) -> IdentityVerificationService:
    """Factory creating appropriate identity service implementation based on environment.

    Resolution follows a 3-tier precedence model:
    1. Mandatory Production: If require_live=True (or ENVIRONMENT='production' is set),
       constructs LiveIdentityVerificationService via environment settings, failing fast if
       credentials are missing.
    2. Explicit Parameters: If endpoint_url and api_key are provided directly as arguments,
       constructs LiveIdentityVerificationService targeting those coordinates (useful for local
       WireMock, stub proxies, or sandbox integration without enforcing production invariants).
    3. Offline Simulation: If require_live is False and explicit credentials are not passed
       (even if present in environment variables), returns MockIdentityVerificationService to
       guarantee offline test isolation for local development and CI pipelines.
    """
    must_be_live = is_production() if require_live is None else require_live
    if must_be_live:
        return LiveIdentityVerificationService.from_env(
            endpoint_url=endpoint_url,
            api_key=api_key,
            http_client=http_client,
            timeout_seconds=timeout_seconds,
            vc_verifier=vc_verifier,
            enable_vc_verification=enable_vc_verification,
        )

    if endpoint_url and api_key:
        return LiveIdentityVerificationService(
            endpoint_url=endpoint_url,
            api_key=api_key,
            http_client=http_client or get_shared_http_client(),
            timeout_seconds=timeout_seconds,
            vc_verifier=vc_verifier,
            enable_vc_verification=enable_vc_verification,
        )

    return MockIdentityVerificationService(
        vc_verifier=vc_verifier,
        enable_vc_verification=enable_vc_verification,
    )
