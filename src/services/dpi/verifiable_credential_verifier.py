"""Authoritative DPI Boundary: W3C Verifiable Credential Selective-Disclosure Verifier.

Provides vendor-neutral cryptographic verification for privacy-preserving boolean
predicate proofs (`is_verified_adult_farmer` and `is_entitled_to_land_parcel`) aligned
with W3C Verifiable Credentials Data Model v2.0, IETF SD-JWT VC, MOSIP Inji, and India
Stack IDIF selective-disclosure profiles.

In production environments (when opt-in VC verification is enabled),
LiveVerifiableCredentialVerifier dispatches strictly Zero-PII proof envelopes over HTTPS
and fails closed on network, auth, or schema errors. In non-production,
FakeVerifiableCredentialVerifier performs stateful offline signature, expiration,
revocation, issuer-trust, subject-binding, and tamper checks.

See: docs/dpg_standard_compliance.md (Indicator 7 Privacy & Indicator 8 Open Standards)
See: decisions/step0.3_zero_trust_tokenization.md
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Self

from httpx import AsyncClient

from src.config.service_settings import (
    get_vc_verifier_api_key,
    get_vc_verifier_endpoint,
    is_production,
)
from src.data_models.dpi.verifiable_credential_proof import (
    SelectiveDisclosurePredicate,
    SelectiveDisclosureProofPayload,
    VerifiableCredentialFormat,
    VerifiableCredentialVerificationResult,
    VerifiableCredentialVerificationStatus,
    VerifiableCredentialVerifierProtocol,
)
from src.errors.service_errors import ServiceResponsePayloadError
from src.services.http_transport import (
    ServiceHttpTransport,
    ServiceTransportConfig,
    get_shared_http_client,
)

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_FAKE_VC_REVOKED_CREDENTIAL_IDS",
    "DEFAULT_FAKE_VC_SIGNING_SECRET",
    "DEFAULT_FAKE_VC_TRUSTED_ISSUER_DIDS",
    "FakeVerifiableCredentialVerifier",
    "LiveVerifiableCredentialVerifier",
    "VerifiableCredentialVerifierProtocol",
    "build_fake_selective_disclosure_proof",
    "compute_fake_vc_proof_value",
    "create_verifiable_credential_verifier",
]

DEFAULT_FAKE_VC_TRUSTED_ISSUER_DIDS: Final[frozenset[str]] = frozenset(
    {
        "did:web:farmer-registry.agristack.gov.in",
        "did:web:cadastral.agristack.gov.in",
        "did:web:inji.mosip.gov.in",
        "did:web:idif.gov.in",
    }
)
DEFAULT_FAKE_VC_SIGNING_SECRET: Final[str] = "offline_sovereign_vc_verifier_fake_hmac_key_2026"  # noqa: S105
DEFAULT_FAKE_VC_REVOKED_CREDENTIAL_IDS: Final[frozenset[str]] = frozenset(
    {
        "urn:uuid:vc-revoked-farmer-001",
        "urn:uuid:vc-revoked-land-001",
    }
)

_DEFAULT_VC_TIMEOUT_SECONDS: Final[float] = 3.0
_VC_VERIFY_PATH: Final[str] = "/v1/vc/verify"
_DEFAULT_PROOF_TYPE: Final[str] = "DataIntegrityProof"
_DEFAULT_FAKE_ISSUER_DID: Final[str] = "did:web:inji.mosip.gov.in"
_DEFAULT_PROOF_TTL_DAYS: Final[int] = 180
_REVOKED_STATUS_LIST_MARKER: Final[str] = "revoked"
_TAMPERED_PROOF_MARKER: Final[str] = "tampered"


def compute_fake_vc_proof_value(  # noqa: PLR0913
    *,
    credential_id: str,
    issuer_did: str,
    subject_tokenized_id: str,
    disclosed_predicates: dict[SelectiveDisclosurePredicate, bool],
    scoped_land_record_id: str | None,
    issued_at: datetime,
    expires_at: datetime,
    signing_secret: str = DEFAULT_FAKE_VC_SIGNING_SECRET,
) -> str:
    """Computes a deterministic offline HMAC-SHA256 proof digest for tamper detection."""
    sorted_predicates = ",".join(
        f"{predicate}={str(value).lower()}"
        for predicate, value in sorted(disclosed_predicates.items(), key=lambda item: str(item[0]))
    )
    canonical_signing_input = "|".join(
        [
            credential_id.strip(),
            issuer_did.strip(),
            subject_tokenized_id.strip(),
            sorted_predicates,
            (scoped_land_record_id or "").strip(),
            issued_at.astimezone(UTC).isoformat(),
            expires_at.astimezone(UTC).isoformat(),
        ]
    )
    digest = hmac.new(
        signing_secret.encode("utf-8"),
        canonical_signing_input.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"zFakeProof{digest}"


def build_fake_selective_disclosure_proof(  # noqa: PLR0913
    *,
    subject_tokenized_id: str,
    predicate: SelectiveDisclosurePredicate,
    predicate_value: bool = True,
    scoped_land_record_id: str | None = None,
    credential_id: str = "urn:uuid:vc-agristack-2026-0001",
    issuer_did: str = _DEFAULT_FAKE_ISSUER_DID,
    credential_format: VerifiableCredentialFormat = VerifiableCredentialFormat.W3C_VC_DATA_MODEL_V2,
    status_list_id: str | None = "https://status.agristack.gov.in/lists/2026#active",
    issued_at: datetime | None = None,
    expires_at: datetime | None = None,
    tampered: bool = False,
    signing_secret: str = DEFAULT_FAKE_VC_SIGNING_SECRET,
) -> SelectiveDisclosureProofPayload:
    """Builds a deterministic offline W3C VC selective-disclosure proof for tests and sandboxes."""
    now = datetime.now(UTC)
    resolved_issued_at = issued_at or (now - timedelta(days=1))
    resolved_expires_at = expires_at or (now + timedelta(days=_DEFAULT_PROOF_TTL_DAYS))
    disclosed_predicates = {predicate: predicate_value}
    proof_value = compute_fake_vc_proof_value(
        credential_id=credential_id,
        issuer_did=issuer_did,
        subject_tokenized_id=subject_tokenized_id,
        disclosed_predicates=disclosed_predicates,
        scoped_land_record_id=scoped_land_record_id,
        issued_at=resolved_issued_at,
        expires_at=resolved_expires_at,
        signing_secret=signing_secret,
    )
    if tampered:
        proof_value = f"zFakeProof_{_TAMPERED_PROOF_MARKER}_{'0' * 32}"

    return SelectiveDisclosureProofPayload(
        credential_id=credential_id,
        issuer_did=issuer_did,
        subject_tokenized_id=subject_tokenized_id,
        credential_format=credential_format,
        disclosed_predicates=disclosed_predicates,
        scoped_land_record_id=scoped_land_record_id,
        proof_type=_DEFAULT_PROOF_TYPE,
        verification_method=f"{issuer_did}#key-1",
        proof_value=proof_value,
        status_list_id=status_list_id,
        issued_at=resolved_issued_at,
        expires_at=resolved_expires_at,
    )


class LiveVerifiableCredentialVerifier:
    """Production HTTPS verifier client for sovereign W3C VC / Inji / IDIF verification APIs."""

    def __init__(
        self,
        endpoint_url: str,
        api_key: str,
        http_client: AsyncClient,
        timeout_seconds: float = _DEFAULT_VC_TIMEOUT_SECONDS,
    ) -> None:
        """Initializes live VC verifier with mandatory credentials and pooled transport."""
        self._transport = ServiceHttpTransport(
            http_client=http_client,
            api_key=api_key,
            config=ServiceTransportConfig(
                service_name="vc_verifier",
                service_title="W3C VC Verifier",
                timeout_seconds=timeout_seconds,
            ),
            base_url=endpoint_url,
        )

    @classmethod
    def from_env(
        cls,
        endpoint_url: str | None = None,
        api_key: str | None = None,
        http_client: AsyncClient | None = None,
        timeout_seconds: float = _DEFAULT_VC_TIMEOUT_SECONDS,
    ) -> Self:
        """Factory building live verifier from environment settings or explicit overrides."""
        return cls(
            endpoint_url=endpoint_url or get_vc_verifier_endpoint() or "",
            api_key=api_key or get_vc_verifier_api_key() or "",
            http_client=http_client or get_shared_http_client(),
            timeout_seconds=timeout_seconds,
        )

    async def verify_predicate_proof(
        self,
        *,
        proof: SelectiveDisclosureProofPayload,
        expected_predicate: SelectiveDisclosurePredicate,
        expected_subject_token: str,
        expected_land_record_id: str | None = None,
    ) -> VerifiableCredentialVerificationResult:
        """Verifies a selective-disclosure boolean proof against the live sovereign verifier."""
        logger.info(
            "Live verifying VC predicate=%s issuer=%s subject=%s...",
            expected_predicate,
            proof.issuer_did,
            expected_subject_token[:16],
        )
        payload: dict[str, Any] = {
            "proof": proof.model_dump(mode="json"),
            "expected_predicate": str(expected_predicate),
            "expected_subject_token": expected_subject_token,
            "expected_land_record_id": expected_land_record_id,
        }
        response_data = await self._transport.post_json(
            _VC_VERIFY_PATH,
            payload=payload,
            context_label=proof.credential_id,
        )
        try:
            return VerifiableCredentialVerificationResult.model_validate(response_data)
        except Exception as error:
            target_url = self._transport.resolve_url(_VC_VERIFY_PATH)
            raise ServiceResponsePayloadError(
                f"Live W3C VC Verifier response from {target_url} violated schema: {error}",
                service_name="vc_verifier",
            ) from error


class FakeVerifiableCredentialVerifier:
    """Stateful offline fake verifier supporting valid, expired, revoked, and tampered proofs."""

    def __init__(
        self,
        *,
        trusted_issuer_dids: frozenset[str] = DEFAULT_FAKE_VC_TRUSTED_ISSUER_DIDS,
        revoked_credential_ids: frozenset[str] = DEFAULT_FAKE_VC_REVOKED_CREDENTIAL_IDS,
        signing_secret: str = DEFAULT_FAKE_VC_SIGNING_SECRET,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """Initializes offline fake VC verifier with trust, revocation, and clock hooks."""
        self._trusted_issuer_dids = set(trusted_issuer_dids)
        self._revoked_credential_ids = set(revoked_credential_ids)
        self._signing_secret = signing_secret
        self._clock = clock or (lambda: datetime.now(UTC))

    def register_trusted_issuer(self, issuer_did: str) -> None:
        """Adds an issuer DID to the fake verifier trust registry."""
        self._trusted_issuer_dids.add(issuer_did.strip())

    def revoke_credential(self, credential_id: str) -> None:
        """Adds a credential ID to the fake verifier revocation registry."""
        self._revoked_credential_ids.add(credential_id.strip())

    async def verify_predicate_proof(
        self,
        *,
        proof: SelectiveDisclosureProofPayload,
        expected_predicate: SelectiveDisclosurePredicate,
        expected_subject_token: str,
        expected_land_record_id: str | None = None,
    ) -> VerifiableCredentialVerificationResult:
        """Runs fail-closed issuer, subject, predicate, tamper, expiry, and revocation checks."""
        verified_at = self._clock().astimezone(UTC)
        status = self._evaluate_proof_status(
            proof=proof,
            expected_predicate=expected_predicate,
            expected_subject_token=expected_subject_token,
            expected_land_record_id=expected_land_record_id,
            verified_at=verified_at,
        )
        return self._build_result(
            status=status,
            predicate=expected_predicate,
            issuer_did=proof.issuer_did,
            verified_at=verified_at,
        )

    def _evaluate_proof_status(
        self,
        *,
        proof: SelectiveDisclosureProofPayload,
        expected_predicate: SelectiveDisclosurePredicate,
        expected_subject_token: str,
        expected_land_record_id: str | None,
        verified_at: datetime,
    ) -> VerifiableCredentialVerificationStatus:
        """Evaluates binding, cryptographic integrity, expiry, and revocation rules."""
        binding_failure = self._check_issuer_subject_and_scope(
            proof=proof,
            expected_predicate=expected_predicate,
            expected_subject_token=expected_subject_token,
            expected_land_record_id=expected_land_record_id,
        )
        if binding_failure is not None:
            return binding_failure

        expected_proof_value = compute_fake_vc_proof_value(
            credential_id=proof.credential_id,
            issuer_did=proof.issuer_did,
            subject_tokenized_id=proof.subject_tokenized_id,
            disclosed_predicates=proof.disclosed_predicates,
            scoped_land_record_id=proof.scoped_land_record_id,
            issued_at=proof.issued_at,
            expires_at=proof.expires_at,
            signing_secret=self._signing_secret,
        )
        if _TAMPERED_PROOF_MARKER in proof.proof_value.lower() or not secrets.compare_digest(
            proof.proof_value, expected_proof_value
        ):
            return VerifiableCredentialVerificationStatus.TAMPERED

        if proof.expires_at.astimezone(UTC) <= verified_at:
            return VerifiableCredentialVerificationStatus.EXPIRED

        is_revoked_status_list = (
            proof.status_list_id is not None
            and _REVOKED_STATUS_LIST_MARKER in proof.status_list_id.lower()
        )
        if proof.credential_id in self._revoked_credential_ids or is_revoked_status_list:
            return VerifiableCredentialVerificationStatus.REVOKED

        return VerifiableCredentialVerificationStatus.VALID

    def _check_issuer_subject_and_scope(
        self,
        *,
        proof: SelectiveDisclosureProofPayload,
        expected_predicate: SelectiveDisclosurePredicate,
        expected_subject_token: str,
        expected_land_record_id: str | None,
    ) -> VerifiableCredentialVerificationStatus | None:
        """Checks issuer DID trust, HMAC subject binding, disclosed predicate, and parcel scope."""
        if proof.issuer_did not in self._trusted_issuer_dids:
            return VerifiableCredentialVerificationStatus.UNTRUSTED_ISSUER

        if not secrets.compare_digest(proof.subject_tokenized_id, expected_subject_token):
            return VerifiableCredentialVerificationStatus.SUBJECT_MISMATCH

        if proof.disclosed_predicates.get(expected_predicate) is not True:
            return VerifiableCredentialVerificationStatus.PREDICATE_MISMATCH

        if expected_land_record_id is not None and (
            proof.scoped_land_record_id is None
            or proof.scoped_land_record_id.strip() != expected_land_record_id.strip()
        ):
            return VerifiableCredentialVerificationStatus.PREDICATE_MISMATCH

        return None

    @staticmethod
    def _build_result(
        *,
        status: VerifiableCredentialVerificationStatus,
        predicate: SelectiveDisclosurePredicate,
        issuer_did: str,
        verified_at: datetime,
    ) -> VerifiableCredentialVerificationResult:
        """Constructs an immutable non-PII verification verdict."""
        return VerifiableCredentialVerificationResult(
            is_valid=status == VerifiableCredentialVerificationStatus.VALID,
            status=status,
            verified_predicate=predicate,
            issuer_did=issuer_did,
            verified_at=verified_at,
        )


def create_verifiable_credential_verifier(
    endpoint_url: str | None = None,
    api_key: str | None = None,
    http_client: AsyncClient | None = None,
    timeout_seconds: float = _DEFAULT_VC_TIMEOUT_SECONDS,
    require_live: bool | None = None,
) -> VerifiableCredentialVerifierProtocol:
    """Factory creating a live or deterministic offline W3C VC selective-disclosure verifier."""
    must_be_live = is_production() if require_live is None else require_live
    if must_be_live:
        return LiveVerifiableCredentialVerifier.from_env(
            endpoint_url=endpoint_url,
            api_key=api_key,
            http_client=http_client,
            timeout_seconds=timeout_seconds,
        )

    if endpoint_url and api_key:
        return LiveVerifiableCredentialVerifier(
            endpoint_url=endpoint_url,
            api_key=api_key,
            http_client=http_client or get_shared_http_client(),
            timeout_seconds=timeout_seconds,
        )

    return FakeVerifiableCredentialVerifier()
