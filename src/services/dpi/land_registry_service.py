"""Authoritative DPI Registry: Cadastral Land Records Service.

Connects to the sovereign land registry Digital Public Infrastructure to cross-match
farmer identity tokens against cadastral land parcels and survey numbers.

In production environments, LiveLandRegistryService enforces live HTTPS communication with
strict fail-fast configuration and fail-closed error handling (no fake fallback).
In non-production, FakeLandRegistryService enforces strict parcel-to-owner HMAC binding
backed by FakeSovereignRegistryStore.

See: decisions/step2.0_canonical_domain_schemas.md (Section 4.3)
See: decisions/step2.3_governance_flows_and_state_transitions.md
See: decisions/step3.7_live_service_integration.md
See: roadmap.md (Phase 3 Step 3.1 Service Abstractions)
"""

import logging
from typing import Any, Final, Protocol, Self

from httpx import AsyncClient

from src.config.service_settings import (
    get_agristack_api_key,
    get_agristack_endpoint,
    get_enable_vc_proof_verification,
    is_production,
)
from src.data_models.dpi.verifiable_credential_proof import (
    SelectiveDisclosurePredicate,
    SelectiveDisclosureProofPayload,
    VerifiableCredentialVerifierProtocol,
)
from src.data_models.governance import LandVerificationResult
from src.errors.service_errors import ServiceResponsePayloadError
from src.services.dpi.fake_sovereign_registry import (
    FakeLandRegistryService,
    FakeSovereignRegistryStore,
)
from src.services.dpi.verifiable_credential_verifier import (
    create_verifiable_credential_verifier,
)
from src.services.http_transport import (
    ServiceHttpTransport,
    ServiceTransportConfig,
    get_shared_http_client,
)

logger = logging.getLogger(__name__)

__all__ = [
    "LandRegistryService",
    "LiveLandRegistryService",
    "create_land_registry_service",
]

_DEFAULT_DPI_TIMEOUT_SECONDS: Final[float] = 3.0
_LAND_VERIFY_PATH: Final[str] = "/v1/land/cadastral/verify"


class LandRegistryService(Protocol):
    """Protocol contract for cadastral land ownership registry operations."""

    async def verify_land_record(
        self,
        tokenized_citizen_id: str,
        land_record_id: str,
        *,
        district: str | None = None,
        vc_proof: SelectiveDisclosureProofPayload | None = None,
    ) -> bool:
        """Cross-matches citizen identity token against cadastral land record ID or VC proof."""
        ...

    async def resolve_land_record(
        self,
        tokenized_citizen_id: str,
        land_record_id: str,
        *,
        district: str | None = None,
        vc_proof: SelectiveDisclosureProofPayload | None = None,
    ) -> LandVerificationResult:
        """Resolves rich cadastral parcel verification metadata (owner, taluka, village, SDRF)."""
        ...


class LiveLandRegistryService:
    """Production live client executing HTTPS calls to sovereign cadastral land gateways.

    Strictly requires endpoint URL, API key, and pooled HTTP client. Fails closed with
    ServiceUnavailableError on network errors, timeouts, or remote outages, raises
    ServiceRequestPayloadError on malformed survey records or unprocessable payloads (400/422),
    and raises ServiceResponsePayloadError on schema contract violations (502).

    Supports strictly opt-in W3C Verifiable Credential selective-disclosure boolean proofs
    (`is_entitled_to_land_parcel`) when enabled via `ENABLE_VC_PROOF_VERIFICATION=true` or an
    injected verifier, preserving pure boolean outputs without exposing full 7/12 land titles.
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
        """Initializes live cadastral land registry client with mandatory credentials."""
        self._vc_verifier = vc_verifier
        self._enable_vc_verification = enable_vc_verification
        self._transport = ServiceHttpTransport(
            http_client=http_client,
            api_key=api_key,
            config=ServiceTransportConfig(
                service_name="agristack",
                service_title="AgriStack",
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
            endpoint_url=endpoint_url or get_agristack_endpoint() or "",
            api_key=api_key or get_agristack_api_key() or "",
            http_client=http_client or get_shared_http_client(),
            timeout_seconds=timeout_seconds,
            vc_verifier=vc_verifier,
            enable_vc_verification=enable_vc_verification,
        )

    # -------------------------------------------------------------------------
    # Primary Public Workflow Entrypoints
    # -------------------------------------------------------------------------

    async def verify_land_record(
        self,
        tokenized_citizen_id: str,
        land_record_id: str,
        *,
        district: str | None = None,
        vc_proof: SelectiveDisclosureProofPayload | None = None,
    ) -> bool:
        """Verifies cadastral land entitlement via opt-in VC proof or live AgriStack UFSI API."""
        resolution = await self.resolve_land_record(
            tokenized_citizen_id,
            land_record_id,
            district=district,
            vc_proof=vc_proof,
        )
        return resolution.is_entitled

    async def resolve_land_record(
        self,
        tokenized_citizen_id: str,
        land_record_id: str,
        *,
        district: str | None = None,
        vc_proof: SelectiveDisclosureProofPayload | None = None,
    ) -> LandVerificationResult:
        """Resolves rich cadastral parcel entitlement via W3C VC proof or live AgriStack UFSI."""
        if vc_proof is not None and self._is_vc_verification_enabled():
            if not land_record_id.strip():
                return LandVerificationResult(
                    is_entitled=False,
                    owner_verified=False,
                    land_record_id="UNSPECIFIED",
                    failure_reason="EMPTY_LAND_RECORD_ID",
                )
            verifier = self._vc_verifier or create_verifiable_credential_verifier(require_live=True)
            verification_result = await verifier.verify_predicate_proof(
                proof=vc_proof,
                expected_predicate=SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL,
                expected_subject_token=tokenized_citizen_id,
                expected_land_record_id=land_record_id,
            )
            logger.info(
                "Opt-in land VC verification completed record=%s token=%s... status=%s",
                land_record_id,
                tokenized_citizen_id[:16],
                verification_result.status,
            )
            return LandVerificationResult(
                is_entitled=verification_result.is_valid,
                owner_verified=verification_result.is_valid,
                land_record_id=land_record_id.strip(),
                citizen_survey_number=land_record_id.strip(),
                district=district.strip() if district and district.strip() else None,
                failure_reason=(
                    None if verification_result.is_valid else str(verification_result.status)
                ),
            )

        logger.info(
            "Live verifying land record=%s for token=%s...",
            land_record_id,
            tokenized_citizen_id[:16],
        )

        payload: dict[str, Any] = {
            "tokenized_citizen_id": tokenized_citizen_id,
            "land_record_id": land_record_id,
        }
        if district is not None and district.strip():
            payload["district"] = district.strip()

        data = await self._transport.post_json(
            _LAND_VERIFY_PATH,
            payload=payload,
            context_label=land_record_id,
        )
        if "is_entitled" in data:
            is_entitled = bool(data["is_entitled"])
            owner_verified = bool(data.get("owner_verified", is_entitled))
            raw_area = data.get("land_area_hectares")
            raw_amount = data.get("sdrf_relief_amount_inr")
            raw_rate = data.get("sdrf_rate_per_ha_inr")
            return LandVerificationResult(
                is_entitled=is_entitled,
                owner_verified=owner_verified,
                land_record_id=land_record_id.strip() or "UNSPECIFIED",
                citizen_survey_number=(
                    str(data["survey_number"]).strip()
                    if data.get("survey_number")
                    else land_record_id.strip() or None
                ),
                district=(
                    str(data["district"]).strip()
                    if data.get("district")
                    else (district.strip() if district and district.strip() else None)
                ),
                taluka=str(data["taluka"]).strip() if data.get("taluka") else None,
                village=str(data["village"]).strip() if data.get("village") else None,
                land_area_hectares=(
                    float(raw_area)
                    if isinstance(raw_area, (int, float)) and float(raw_area) > 0
                    else None
                ),
                sdrf_relief_amount_inr=(
                    float(raw_amount)
                    if isinstance(raw_amount, (int, float)) and float(raw_amount) > 0
                    else None
                ),
                sdrf_rate_per_ha_inr=(
                    float(raw_rate)
                    if isinstance(raw_rate, (int, float)) and float(raw_rate) > 0
                    else None
                ),
                failure_reason=(
                    None
                    if is_entitled
                    else str(data.get("failure_reason") or "LIVE_REGISTRY_NOT_ENTITLED")
                ),
            )

        target_url = self._transport.resolve_url(_LAND_VERIFY_PATH)
        raise ServiceResponsePayloadError(
            f"Live AgriStack verification returned invalid schema from {target_url}.",
            service_name="agristack",
        )

    def _is_vc_verification_enabled(self) -> bool:
        """Resolves whether opt-in VC selective-disclosure proof verification is active."""
        if self._enable_vc_verification is not None:
            return self._enable_vc_verification
        if self._vc_verifier is not None:
            return True
        return get_enable_vc_proof_verification()


def create_land_registry_service(  # noqa: PLR0913
    *,
    endpoint_url: str | None = None,
    api_key: str | None = None,
    http_client: AsyncClient | None = None,
    timeout_seconds: float = _DEFAULT_DPI_TIMEOUT_SECONDS,
    require_live: bool | None = None,
    vc_verifier: VerifiableCredentialVerifierProtocol | None = None,
    enable_vc_verification: bool | None = None,
    store: FakeSovereignRegistryStore | None = None,
) -> LandRegistryService:
    """Factory creating appropriate land registry service implementation based on environment.

    Resolution follows a 3-tier precedence model:
    1. Mandatory Production: If require_live=True (or ENVIRONMENT='production' is set),
       constructs LiveLandRegistryService via environment settings, failing fast if credentials
       are missing.
    2. Explicit Parameters: If endpoint_url and api_key are provided directly as arguments,
       constructs LiveLandRegistryService targeting those coordinates.
    3. Offline Fake Registry: Otherwise returns stateful FakeLandRegistryService backed by
       FakeSovereignRegistryStore enforcing strict parcel-to-owner HMAC binding.
    """
    must_be_live = is_production() if require_live is None else require_live
    if must_be_live:
        return LiveLandRegistryService.from_env(
            endpoint_url=endpoint_url,
            api_key=api_key,
            http_client=http_client,
            timeout_seconds=timeout_seconds,
            vc_verifier=vc_verifier,
            enable_vc_verification=enable_vc_verification,
        )

    if endpoint_url and api_key:
        return LiveLandRegistryService(
            endpoint_url=endpoint_url,
            api_key=api_key,
            http_client=http_client or get_shared_http_client(),
            timeout_seconds=timeout_seconds,
            vc_verifier=vc_verifier,
            enable_vc_verification=enable_vc_verification,
        )

    return FakeLandRegistryService(
        store=store,
        vc_verifier=vc_verifier,
        enable_vc_verification=enable_vc_verification,
    )
