"""Authoritative DPI (Digital Public Infrastructure) Registry Connectors."""

from src.services.dpi.beneficiary_registry_service import (
    BeneficiaryRegistryService,
    LiveBeneficiaryRegistryService,
    MockBeneficiaryRegistryService,
    create_beneficiary_registry_service,
)
from src.services.dpi.crop_verification_service import (
    CropVerificationService,
    LiveCropVerificationService,
    MockCropVerificationService,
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
    FakePolicyNotificationRecord,
    FakeSchemePolicyService,
    FakeSovereignRegistryStore,
    build_default_fake_sovereign_registry_store,
)
from src.services.dpi.identity_verification_service import (
    IdentityVerificationService,
    LiveIdentityVerificationService,
    MockIdentityVerificationService,
    create_identity_verification_service,
)
from src.services.dpi.land_registry_service import (
    LandRegistryService,
    LiveLandRegistryService,
    MockLandRegistryService,
    create_land_registry_service,
)
from src.services.dpi.payment_rail_service import (
    LivePaymentRailService,
    MockPaymentRailService,
    PaymentRailService,
    create_payment_rail_service,
)
from src.services.dpi.scheme_policy_service import (
    LiveSchemePolicyService,
    MockSchemePolicyService,
    SchemePolicyService,
    create_scheme_policy_service,
)
from src.services.dpi.verifiable_credential_verifier import (
    LiveVerifiableCredentialVerifier,
    MockVerifiableCredentialVerifier,
    VerifiableCredentialVerifierProtocol,
    build_mock_selective_disclosure_proof,
    compute_mock_vc_proof_value,
    create_verifiable_credential_verifier,
)

__all__ = [
    "BeneficiaryRegistryService",
    "CropVerificationService",
    "FakeBeneficiaryRegistryService",
    "FakeCropAndCalamityService",
    "FakeDcsCalamityRecord",
    "FakeFarmerRecord",
    "FakeFarmerRegistryService",
    "FakeLandParcelRecord",
    "FakeLandRegistryService",
    "FakePolicyNotificationRecord",
    "FakeSchemePolicyService",
    "FakeSovereignRegistryStore",
    "IdentityVerificationService",
    "LandRegistryService",
    "LiveBeneficiaryRegistryService",
    "LiveCropVerificationService",
    "LiveIdentityVerificationService",
    "LiveLandRegistryService",
    "LivePaymentRailService",
    "LiveSchemePolicyService",
    "LiveVerifiableCredentialVerifier",
    "MockBeneficiaryRegistryService",
    "MockCropVerificationService",
    "MockIdentityVerificationService",
    "MockLandRegistryService",
    "MockPaymentRailService",
    "MockSchemePolicyService",
    "MockVerifiableCredentialVerifier",
    "PaymentRailService",
    "SchemePolicyService",
    "VerifiableCredentialVerifierProtocol",
    "build_default_fake_sovereign_registry_store",
    "build_mock_selective_disclosure_proof",
    "compute_mock_vc_proof_value",
    "create_beneficiary_registry_service",
    "create_crop_verification_service",
    "create_identity_verification_service",
    "create_land_registry_service",
    "create_payment_rail_service",
    "create_scheme_policy_service",
    "create_verifiable_credential_verifier",
]
