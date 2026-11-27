"""Vendor-Neutral W3C Verifiable Credential & Selective-Disclosure Proof Contracts.

Defines immutable Pydantic v2 schemas and the verifier protocol for privacy-preserving
boolean predicate proofs compatible with CDPI, MOSIP Inji, and India Stack IDIF
selective-disclosure profiles (W3C VC Data Model v2.0 Data Integrity / BBS+, IETF
SD-JWT VC, and Zero-Knowledge Predicate proofs).

Zero-Trust Privacy Invariants:
- Strictly accepts boolean selective-disclosure predicates (`is_verified_adult_farmer`
  and `is_entitled_to_land_parcel`); raw identity attributes (farmer name, father's name,
  caste, date of birth, Aadhaar number) and full 7/12 land title deeds are structurally
  forbidden by `extra="forbid"` and typed predicate maps.
- Binds every proof strictly to the Layer 2 64-character SHA-256 HMAC citizen token.
- Verifier responses emit pure non-PII boolean verdicts so VC payloads never reach the
  AI extraction layer or SQL audit persistence.

See: docs/dpg_standard_compliance.md (Indicator 7 Privacy & Indicator 8 Open Standards)
See: decisions/step0.3_zero_trust_tokenization.md
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Final, Protocol, runtime_checkable

from pydantic import Field, model_validator

from src.data_models.common import HmacCitizenToken, StrictBaseModel

__all__ = [
    "SelectiveDisclosurePredicate",
    "SelectiveDisclosureProofPayload",
    "VerifiableCredentialFormat",
    "VerifiableCredentialVerificationResult",
    "VerifiableCredentialVerificationStatus",
    "VerifiableCredentialVerifierProtocol",
]

_ALLOWED_ISSUER_PREFIXES: Final[tuple[str, ...]] = ("did:", "https://")
_CLEARTEXT_AADHAAR_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?<!\d)\d{4}[\s\-]?\d{4}[\s\-]?\d{4}(?!\d)"
)
_CLEARTEXT_PHONE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:\+[1-9]\d{7,14}|(?<!\d)(?:\+91|91)?[6-9]\d{9}(?!\d))"
)
_CLEARTEXT_IFSC_PATTERN: Final[re.Pattern[str]] = re.compile(r"\b[A-Za-z]{4}0[A-Za-z0-9]{6}\b")
_CLEARTEXT_BANK_ACCOUNT_PATTERN: Final[re.Pattern[str]] = re.compile(r"(?<![\w+])\d{13,18}(?!\w)")


class SelectiveDisclosurePredicate(StrEnum):
    """Supported privacy-preserving boolean predicates for sovereign agricultural DBT."""

    IS_VERIFIED_ADULT_FARMER = "is_verified_adult_farmer"
    IS_ENTITLED_TO_LAND_PARCEL = "is_entitled_to_land_parcel"


class VerifiableCredentialFormat(StrEnum):
    """Vendor-neutral W3C and sovereign selective-disclosure proof envelope formats."""

    W3C_VC_DATA_MODEL_V2 = "w3c_vc_dm_2.0"
    SD_JWT_VC = "sd_jwt_vc"
    ANONCREDS_ZKP = "anoncreds_zkp"
    MOSIP_INJI_VC = "mosip_inji_vc"


class VerifiableCredentialVerificationStatus(StrEnum):
    """Deterministic verification statuses emitted by the VC verifier boundary."""

    VALID = "VALID"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"
    TAMPERED = "TAMPERED"
    UNTRUSTED_ISSUER = "UNTRUSTED_ISSUER"
    PREDICATE_MISMATCH = "PREDICATE_MISMATCH"
    SUBJECT_MISMATCH = "SUBJECT_MISMATCH"
    MALFORMED = "MALFORMED"


class SelectiveDisclosureProofPayload(StrictBaseModel):
    """Zero-PII W3C Verifiable Credential selective-disclosure boolean proof envelope.

    Carries only cryptographic verification metadata and boolean predicate assertions
    bound to a Layer 2 HMAC citizen token—never raw farmer names, father's names, caste,
    Aadhaar UIDs, phone numbers, or full 7/12 cadastral land titles.
    """

    credential_id: str = Field(
        ...,
        min_length=4,
        max_length=256,
        description="Non-PII credential URI or URN identifier (e.g., urn:uuid:...)",
    )
    issuer_did: str = Field(
        ...,
        min_length=6,
        max_length=256,
        description="Authoritative sovereign issuer DID or HTTPS issuer URI",
    )
    subject_tokenized_id: HmacCitizenToken
    credential_format: VerifiableCredentialFormat = Field(
        default=VerifiableCredentialFormat.W3C_VC_DATA_MODEL_V2,
        description="Selective-disclosure VC wire profile",
    )
    disclosed_predicates: dict[SelectiveDisclosurePredicate, bool] = Field(
        ...,
        description="Boolean selective-disclosure predicate assertions only (no raw PII claims)",
    )
    scoped_land_record_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="Cadastral survey/parcel reference when proving land parcel entitlement",
    )
    proof_type: str = Field(
        ...,
        min_length=3,
        max_length=128,
        description="Cryptographic proof suite (e.g., DataIntegrityProof, BBS+, sd-jwt+kb)",
    )
    verification_method: str = Field(
        ...,
        min_length=6,
        max_length=256,
        description="Issuer public-key DID verification method URI",
    )
    proof_value: str = Field(
        ...,
        min_length=16,
        max_length=4096,
        description="Opaque cryptographic selective-disclosure signature or zero-knowledge proof",
    )
    status_list_id: str | None = Field(
        default=None,
        min_length=4,
        max_length=256,
        description="Optional W3C Bitstring Status List revocation registry reference",
    )
    issued_at: datetime = Field(..., description="UTC timestamp when the credential was issued")
    expires_at: datetime = Field(..., description="UTC timestamp when the credential expires")

    @model_validator(mode="after")
    def validate_predicates_non_empty(self) -> SelectiveDisclosureProofPayload:
        """Ensures at least one strict boolean selective-disclosure predicate is disclosed."""
        if not self.disclosed_predicates:
            raise ValueError("disclosed_predicates must contain at least one boolean predicate.")
        for predicate_key, predicate_value in self.disclosed_predicates.items():
            if not isinstance(predicate_value, bool):
                raise ValueError(f"disclosed_predicates[{predicate_key}] must be a boolean value.")
        return self

    @model_validator(mode="after")
    def validate_issuer_and_timestamps(self) -> SelectiveDisclosureProofPayload:
        """Validates sovereign issuer URI scheme and timezone-aware credential validity window."""
        if not self.issuer_did.startswith(_ALLOWED_ISSUER_PREFIXES):
            raise ValueError("issuer_did must start with 'did:' or 'https://'.")
        if self.issued_at.tzinfo is None or self.expires_at.tzinfo is None:
            raise ValueError("issued_at and expires_at must be timezone-aware UTC timestamps.")
        if self.expires_at <= self.issued_at:
            raise ValueError("expires_at must be strictly later than issued_at.")
        return self

    @model_validator(mode="after")
    def validate_land_scope_and_zero_pii_metadata(self) -> SelectiveDisclosureProofPayload:
        """Enforces parcel scoping for land proofs and rejects cleartext PII in metadata fields."""
        if (
            SelectiveDisclosurePredicate.IS_ENTITLED_TO_LAND_PARCEL in self.disclosed_predicates
            and (self.scoped_land_record_id is None or not self.scoped_land_record_id.strip())
        ):
            raise ValueError(
                "scoped_land_record_id is required when disclosing 'is_entitled_to_land_parcel'."
            )

        inspected_fields = (
            ("credential_id", self.credential_id),
            ("issuer_did", self.issuer_did),
            ("verification_method", self.verification_method),
            ("scoped_land_record_id", self.scoped_land_record_id or ""),
            ("status_list_id", self.status_list_id or ""),
        )
        for field_name, field_value in inspected_fields:
            if field_value and _contains_cleartext_pii(field_value):
                raise ValueError(f"Cleartext PII pattern detected in VC field '{field_name}'.")
        return self


class VerifiableCredentialVerificationResult(StrictBaseModel):
    """Pure non-PII boolean verification verdict returned by the VC verifier boundary."""

    is_valid: bool = Field(..., description="True strictly when cryptographic verification passes")
    status: VerifiableCredentialVerificationStatus = Field(
        ...,
        description="Deterministic verification outcome code",
    )
    verified_predicate: SelectiveDisclosurePredicate = Field(
        ...,
        description="Selective-disclosure boolean predicate evaluated",
    )
    issuer_did: str = Field(..., min_length=6, max_length=256)
    verified_at: datetime = Field(..., description="UTC timestamp when verification completed")

    @model_validator(mode="after")
    def validate_status_validity_consistency(self) -> VerifiableCredentialVerificationResult:
        """Guarantees fail-closed consistency between status and is_valid boolean."""
        if self.verified_at.tzinfo is None:
            raise ValueError("verified_at must be a timezone-aware UTC timestamp.")
        expected_valid = self.status == VerifiableCredentialVerificationStatus.VALID
        if self.is_valid != expected_valid:
            raise ValueError(f"is_valid={self.is_valid} is inconsistent with status={self.status}.")
        return self


@runtime_checkable
class VerifiableCredentialVerifierProtocol(Protocol):
    """Vendor-neutral W3C Verifiable Credential / selective-disclosure proof verifier protocol.

    Implementations verify cryptographic signatures, issuer DID trust, subject HMAC binding,
    expiration windows, revocation status lists, and predicate scope across CDPI, MOSIP Inji,
    and India Stack IDIF profiles, returning strictly non-PII boolean verdicts.
    """

    async def verify_predicate_proof(
        self,
        *,
        proof: SelectiveDisclosureProofPayload,
        expected_predicate: SelectiveDisclosurePredicate,
        expected_subject_token: str,
        expected_land_record_id: str | None = None,
    ) -> VerifiableCredentialVerificationResult:
        """Verifies a selective-disclosure boolean predicate proof fail-closed."""
        ...


def _contains_cleartext_pii(value: str) -> bool:
    """Returns True if a VC metadata field embeds raw Aadhaar, phone, IFSC, or bank numbers."""
    return bool(
        _CLEARTEXT_PHONE_PATTERN.search(value)
        or _CLEARTEXT_AADHAAR_PATTERN.search(value)
        or _CLEARTEXT_IFSC_PATTERN.search(value)
        or _CLEARTEXT_BANK_ACCOUNT_PATTERN.search(value)
    )
