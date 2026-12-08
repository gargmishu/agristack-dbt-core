"""Authoritative DPI (Digital Public Infrastructure) Registry Connectors."""

from src.services.dpi.beneficiary_registry_service import (
    BeneficiaryRegistryService,
    LiveBeneficiaryRegistryService,
    create_beneficiary_registry_service,
)
from src.services.dpi.crop_verification_service import (
    CropVerificationService,
    LiveCropVerificationService,
    create_crop_verification_service,
)
from src.services.dpi.fake_sovereign_registry import (
    FakeBeneficiaryRegistryService,
    FakeCropAndCalamityService,
    FakeDcsCalamityRecord,
    FakeFarmerRecord,
    FakeFarmerRegistryService,
    FakeLandParcelRecord,
    FakeLandRegistryService,
    FakePaymentRailService,
    FakePolicyNotificationRecord,
    FakeSchemePolicyService,
    FakeSovereignRegistryStore,
    build_default_fake_sovereign_registry_store,
    tokenize_citizen_identifier,
)
from src.services.dpi.identity_verification_service import (
    IdentityVerificationService,
    LiveIdentityVerificationService,
    create_identity_verification_service,
)
from src.services.dpi.land_registry_service import (
    LandRegistryService,
    LiveLandRegistryService,
    create_land_registry_service,
)
from src.services.dpi.payment_rail_service import (
    LivePaymentRailService,
    PaymentRailService,
    create_payment_rail_service,
)
from src.services.dpi.scheme_policy_service import (
    LiveSchemePolicyService,
    SchemePolicyRuntimePreflight,
    SchemePolicyService,
    create_scheme_policy_service,
    inspect_scheme_policy_runtime_preflight,
)
from src.services.dpi.verifiable_credential_verifier import (
    DEFAULT_FAKE_VC_REVOKED_CREDENTIAL_IDS,
    DEFAULT_FAKE_VC_SIGNING_SECRET,
    DEFAULT_FAKE_VC_TRUSTED_ISSUER_DIDS,
    FakeVerifiableCredentialVerifier,
    LiveVerifiableCredentialVerifier,
    VerifiableCredentialVerifierProtocol,
    build_fake_selective_disclosure_proof,
    compute_fake_vc_proof_value,
    create_verifiable_credential_verifier,
)

__all__ = [
    "DEFAULT_FAKE_VC_REVOKED_CREDENTIAL_IDS",
    "DEFAULT_FAKE_VC_SIGNING_SECRET",
    "DEFAULT_FAKE_VC_TRUSTED_ISSUER_DIDS",
    "BeneficiaryRegistryService",
    "CropVerificationService",
    "FakeBeneficiaryRegistryService",
    "FakeCropAndCalamityService",
    "FakeDcsCalamityRecord",
    "FakeFarmerRecord",
    "FakeFarmerRegistryService",
    "FakeLandParcelRecord",
    "FakeLandRegistryService",
    "FakePaymentRailService",
    "FakePolicyNotificationRecord",
    "FakeSchemePolicyService",
    "FakeSovereignRegistryStore",
    "FakeVerifiableCredentialVerifier",
    "IdentityVerificationService",
    "LandRegistryService",
    "LiveBeneficiaryRegistryService",
    "LiveCropVerificationService",
    "LiveIdentityVerificationService",
    "LiveLandRegistryService",
    "LivePaymentRailService",
    "LiveSchemePolicyService",
    "LiveVerifiableCredentialVerifier",
    "PaymentRailService",
    "SchemePolicyRuntimePreflight",
    "SchemePolicyService",
    "VerifiableCredentialVerifierProtocol",
    "build_default_fake_sovereign_registry_store",
    "build_fake_selective_disclosure_proof",
    "compute_fake_vc_proof_value",
    "create_beneficiary_registry_service",
    "create_crop_verification_service",
    "create_identity_verification_service",
    "create_land_registry_service",
    "create_payment_rail_service",
    "create_scheme_policy_service",
    "create_verifiable_credential_verifier",
    "inspect_scheme_policy_runtime_preflight",
    "tokenize_citizen_identifier",
]
