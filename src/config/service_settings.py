"""External DPI and Sovereign AI service configuration settings.

Defines environment variable bindings, fail-fast production validators, and service
endpoint settings for live digital public infrastructure and AI integrations.

See: decisions/step3.7_live_service_integration.md
See: .agents/skills/zero-trust-security/SKILL.md (Section 2: Fail-Fast Configuration)
"""

import math
import os
import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final
from zoneinfo import ZoneInfo

from src.domain.taxonomy import CROP_SEASON_REGEX
from src.errors.service_errors import ServiceConfigurationError

# Denylisted development-only pepper secret used by local sandbox scripts and Docker dev
# defaults; strictly rejected when ENVIRONMENT=production (never used as a runtime fallback).
DEV_DEFAULT_PEPPER_SECRET: Final[str] = "sovereign_karnal_pilot_hmac_pepper_2026_secret_key"  # noqa: S105
DEFAULT_BHASHINI_PIPELINE_ID: Final[str] = "64392f96daac500b55c543cd"
DEFAULT_BHASHINI_TIMEOUT_SECONDS: Final[float] = 10.0
DEFAULT_MAX_AUDIO_PAYLOAD_BYTES: Final[int] = 5 * 1024 * 1024
DEFAULT_SCHEME_POLICY_TIMEOUT_SECONDS: Final[float] = 3.0
DEFAULT_SEMANTIC_INJECTION_THRESHOLD: Final[float] = 0.70
DEFAULT_SLM_MAX_RETRIES: Final[int] = 2
DEFAULT_SLM_TIMEOUT_SECONDS: Final[float] = 2.0

_DEFAULT_ENVIRONMENT: Final[str] = "development"
_PRODUCTION_ENVIRONMENT: Final[str] = "production"
_STAGING_ENVIRONMENT: Final[str] = "staging"
_DEFAULT_DATABASE_URL: Final[str] = "sqlite:///./agristack_pilot.db"
_IST_TIMEZONE: Final[ZoneInfo] = ZoneInfo("Asia/Kolkata")
_CROP_SEASON_PATTERN: Final[re.Pattern[str]] = re.compile(CROP_SEASON_REGEX)
_KHARIF_START_MONTH: Final[int] = 6
_KHARIF_END_MONTH: Final[int] = 11
_ZAID_START_MONTH: Final[int] = 4
_ZAID_END_MONTH: Final[int] = 5
_RABI_DECEMBER_MONTH: Final[int] = 12
_TRUTHY_BOOLEAN_VALUES: Final[frozenset[str]] = frozenset({"1", "true", "yes", "on"})
_FALSY_BOOLEAN_VALUES: Final[frozenset[str]] = frozenset({"0", "false", "no", "off"})
_VALID_SEMANTIC_CLASSIFIER_BACKENDS: Final[frozenset[str]] = frozenset(
    {"none", "disabled", "shieldgemma", "model_armor"}
)

__all__ = [
    "CROP_SEASON_REGEX",
    "DEFAULT_BHASHINI_PIPELINE_ID",
    "DEFAULT_BHASHINI_TIMEOUT_SECONDS",
    "DEFAULT_MAX_AUDIO_PAYLOAD_BYTES",
    "DEFAULT_SCHEME_POLICY_TIMEOUT_SECONDS",
    "DEFAULT_SEMANTIC_INJECTION_THRESHOLD",
    "DEFAULT_SLM_MAX_RETRIES",
    "DEFAULT_SLM_TIMEOUT_SECONDS",
    "DEV_DEFAULT_PEPPER_SECRET",
    "get_active_crop_season",
    "get_agristack_api_key",
    "get_agristack_dcs_api_key",
    "get_agristack_dcs_endpoint",
    "get_agristack_endpoint",
    "get_allow_external_llm_egress",
    "get_audit_api_token",
    "get_bhashini_api_key",
    "get_bhashini_endpoint",
    "get_bhashini_pipeline_id",
    "get_bhashini_timeout_seconds",
    "get_bhashini_ulca_api_key",
    "get_bhashini_user_id",
    "get_carrier_bearer_token",
    "get_caseworker_api_token",
    "get_database_url",
    "get_enable_live_bhashini",
    "get_enable_live_dhara",
    "get_enable_sandbox_ui",
    "get_enable_vc_proof_verification",
    "get_environment",
    "get_identity_api_key",
    "get_identity_endpoint",
    "get_max_audio_payload_bytes",
    "get_model_armor_api_key",
    "get_model_armor_endpoint",
    "get_model_armor_template_id",
    "get_openspp_api_key",
    "get_openspp_endpoint",
    "get_payment_api_key",
    "get_payment_endpoint",
    "get_sandbox_async_settlement",
    "get_sandbox_strict_registry_mode",
    "get_scheme_policy_api_key",
    "get_scheme_policy_dataset_id",
    "get_scheme_policy_endpoint",
    "get_scheme_policy_timeout_seconds",
    "get_semantic_injection_classifier_backend",
    "get_semantic_injection_fail_closed",
    "get_shieldgemma_api_key",
    "get_shieldgemma_endpoint",
    "get_shieldgemma_model_name",
    "get_shieldgemma_threshold",
    "get_slm_allowed_hosts",
    "get_slm_api_key",
    "get_slm_endpoint",
    "get_slm_max_retries",
    "get_slm_model_name",
    "get_slm_timeout_seconds",
    "get_slm_zero_data_retention_enabled",
    "get_vc_verifier_api_key",
    "get_vc_verifier_endpoint",
    "get_whatsapp_app_secret",
    "is_live_only_environment",
    "is_production",
    "is_staging",
    "validate_production_security_settings",
]


def get_environment() -> str:
    """Returns the configured runtime application environment.

    Returns:
        Lowercase environment identifier string (e.g., 'development', 'production', 'test').
    """
    return os.getenv("ENVIRONMENT", _DEFAULT_ENVIRONMENT).strip().lower()


def is_production() -> bool:
    """Determines whether the system is running in production mode.

    Returns:
        True if running in production, False otherwise.
    """
    return get_environment() == _PRODUCTION_ENVIRONMENT


def is_staging() -> bool:
    """Determines whether the system is running in sovereign staging mode."""
    return get_environment() == _STAGING_ENVIRONMENT


def is_live_only_environment() -> bool:
    """Returns True in production or staging where mock AI fallbacks are prohibited."""
    return is_production() or is_staging()


def get_bhashini_endpoint() -> str | None:
    """Returns Bhashini Speech & Translation API endpoint URL.

    Raises:
        ServiceConfigurationError: In production if 'BHASHINI_API_ENDPOINT' is missing or empty.
    """
    return _get_service_setting("BHASHINI_API_ENDPOINT", "Bhashini API Endpoint")


def get_bhashini_api_key() -> str | None:
    """Returns Bhashini Speech & Translation API key.

    Raises:
        ServiceConfigurationError: In production if 'BHASHINI_API_KEY' is missing or empty.
    """
    return _get_service_setting("BHASHINI_API_KEY", "Bhashini API Key")


def get_enable_live_bhashini() -> bool:
    """Returns whether non-production sandbox runtimes explicitly opt into live BHASHINI APIs."""
    return _parse_optional_boolean_env(
        "ENABLE_LIVE_BHASHINI",
        default=False,
        service_name="bhashini",
    )


def get_bhashini_timeout_seconds() -> float:
    """Returns per-request HTTP timeout in seconds for live BHASHINI ULCA inference calls."""
    return _parse_positive_float_env(
        "BHASHINI_TIMEOUT_SECONDS",
        default=DEFAULT_BHASHINI_TIMEOUT_SECONDS,
        service_name="bhashini",
    )


def get_bhashini_user_id() -> str | None:
    """Returns optional ULCA userID used for getModelsPipeline inference-key refresh."""
    raw_user_id = os.getenv("BHASHINI_USER_ID")
    return raw_user_id.strip() if raw_user_id and raw_user_id.strip() else None


def get_bhashini_ulca_api_key() -> str | None:
    """Returns optional ULCA API key used for getModelsPipeline inference-key refresh."""
    raw_key = os.getenv("BHASHINI_ULCA_API_KEY")
    return raw_key.strip() if raw_key and raw_key.strip() else None


def get_bhashini_pipeline_id() -> str:
    """Returns configured BHASHINI pipelineId (defaults to public MeitY Master Pipeline ID)."""
    raw_pipeline_id = os.getenv("BHASHINI_PIPELINE_ID")
    return (
        raw_pipeline_id.strip()
        if raw_pipeline_id and raw_pipeline_id.strip()
        else DEFAULT_BHASHINI_PIPELINE_ID
    )


def get_slm_endpoint() -> str | None:
    """Returns Sovereign SLM inference endpoint URL.

    Raises:
        ServiceConfigurationError: In production if 'SLM_API_ENDPOINT' is missing or empty.
    """
    return _get_service_setting("SLM_API_ENDPOINT", "Sovereign SLM Endpoint")


def get_slm_api_key() -> str | None:
    """Returns Sovereign SLM API key.

    Raises:
        ServiceConfigurationError: In production if 'SLM_API_KEY' is missing or empty.
    """
    # TODO(docs/live_llm_production_hardening.md#LLM-01): Load live external LLM API keys
    # from a managed secret vault.
    return _get_service_setting("SLM_API_KEY", "Sovereign SLM API Key")


def get_agristack_endpoint() -> str | None:
    """Returns AgriStack Land & Farmer Registry Gateway endpoint URL.

    Raises:
        ServiceConfigurationError: In production if 'AGRISTACK_REGISTRY_API_ENDPOINT' is missing.
    """
    return _get_service_setting(
        "AGRISTACK_REGISTRY_API_ENDPOINT", "AgriStack Registry API Endpoint"
    )


def get_agristack_api_key() -> str | None:
    """Returns AgriStack Land & Farmer Registry Gateway API key.

    Raises:
        ServiceConfigurationError: In production if 'AGRISTACK_REGISTRY_API_KEY' is missing.
    """
    return _get_service_setting("AGRISTACK_REGISTRY_API_KEY", "AgriStack Registry API Key")


def get_agristack_dcs_endpoint() -> str | None:
    """Returns AgriStack Digital Crop Survey (DCS via UFSI) API endpoint URL.

    Raises:
        ServiceConfigurationError: In production if 'AGRISTACK_DCS_API_ENDPOINT' is missing.
    """
    return _get_service_setting("AGRISTACK_DCS_API_ENDPOINT", "AgriStack DCS (UFSI) API Endpoint")


def get_agristack_dcs_api_key() -> str | None:
    """Returns AgriStack Digital Crop Survey (DCS via UFSI) API key.

    Raises:
        ServiceConfigurationError: In production if 'AGRISTACK_DCS_API_KEY' is missing.
    """
    return _get_service_setting("AGRISTACK_DCS_API_KEY", "AgriStack DCS (UFSI) API Key")


def get_identity_endpoint() -> str | None:
    """Returns MOSIP / Sovereign Identity Verification API endpoint URL.

    Raises:
        ServiceConfigurationError: In production if 'MOSIP_API_ENDPOINT' is missing or empty.
    """
    return _get_service_setting("MOSIP_API_ENDPOINT", "MOSIP Identity API Endpoint")


def get_identity_api_key() -> str | None:
    """Returns MOSIP / Sovereign Identity Verification API key.

    Raises:
        ServiceConfigurationError: In production if 'MOSIP_API_KEY' is missing or empty.
    """
    return _get_service_setting("MOSIP_API_KEY", "MOSIP Identity API Key")


def get_openspp_endpoint() -> str | None:
    """Returns OpenSPP Social Protection Platform endpoint URL.

    Raises:
        ServiceConfigurationError: In production if 'OPENSPP_API_ENDPOINT' is missing or empty.
    """
    return _get_service_setting("OPENSPP_API_ENDPOINT", "OpenSPP API Endpoint")


def get_openspp_api_key() -> str | None:
    """Returns OpenSPP Social Protection Platform API key.

    Raises:
        ServiceConfigurationError: In production if 'OPENSPP_API_KEY' is missing or empty.
    """
    return _get_service_setting("OPENSPP_API_KEY", "OpenSPP API Key")


def get_scheme_policy_endpoint() -> str | None:
    """Returns Scheme Policy & Calamity Notification Metadata API endpoint URL.

    Raises:
        ServiceConfigurationError: In production if 'SCHEME_POLICY_API_ENDPOINT' is missing.
    """
    return _get_service_setting("SCHEME_POLICY_API_ENDPOINT", "Scheme Policy Metadata API Endpoint")


def get_scheme_policy_api_key() -> str | None:
    """Returns Scheme Policy & Calamity Notification Metadata API key.

    Raises:
        ServiceConfigurationError: In production if 'SCHEME_POLICY_API_KEY' is missing.
    """
    return _get_service_setting("SCHEME_POLICY_API_KEY", "Scheme Policy Metadata API Key")


def get_enable_live_dhara() -> bool:
    """Returns whether live Data DHARA MCP scheme policy lookup is opted in for non-production."""
    return _parse_optional_boolean_env(
        "ENABLE_LIVE_DHARA",
        default=False,
        service_name="scheme_policy",
    )


def get_scheme_policy_dataset_id() -> str | None:
    """Returns optional explicit Data DHARA catalogue dataset ID overriding season lookup."""
    return _get_service_setting(
        "SCHEME_POLICY_DATASET_ID",
        "Data DHARA Scheme Policy Dataset ID",
        is_required_in_production=False,
    )


def get_scheme_policy_timeout_seconds() -> float:
    """Returns Data DHARA MCP HTTP timeout in seconds (defaults to 3.0)."""
    return _parse_positive_float_env(
        "SCHEME_POLICY_TIMEOUT_SECONDS",
        default=DEFAULT_SCHEME_POLICY_TIMEOUT_SECONDS,
        service_name="scheme_policy",
    )


def get_payment_endpoint() -> str | None:
    """Returns NPCI APBS / PFMS Payment Rail endpoint URL.

    Raises:
        ServiceConfigurationError: In production if 'NPCI_APBS_API_ENDPOINT' is missing or empty.
    """
    return _get_service_setting("NPCI_APBS_API_ENDPOINT", "NPCI APBS Payment Rail Endpoint")


def get_payment_api_key() -> str | None:
    """Returns NPCI APBS / PFMS Payment Rail API key.

    Raises:
        ServiceConfigurationError: In production if 'NPCI_APBS_API_KEY' is missing or empty.
    """
    return _get_service_setting("NPCI_APBS_API_KEY", "NPCI APBS Payment Rail API Key")


def get_database_url() -> str:
    """Returns the configured relational database connection URL.

    In production mode, requires 'DATABASE_URL' to be explicitly set.
    In development/pilot mode, defaults to local SQLite ('sqlite:///./agristack_pilot.db')
    when 'DATABASE_URL' is not specified.

    Returns:
        Database connection URI string (e.g., 'postgresql+psycopg://...' or 'sqlite:///...').

    Raises:
        ServiceConfigurationError: In production if 'DATABASE_URL' is missing or empty.
    """
    configured_url = _get_service_setting(
        "DATABASE_URL", "Relational Database Connection URL", is_required_in_production=True
    )
    return configured_url or _DEFAULT_DATABASE_URL


def get_slm_model_name() -> str | None:
    """Returns optional SLM model identifier for structured chat-completions extraction."""
    # TODO(docs/live_llm_production_hardening.md#LLM-01): Validate configured model
    # identifiers against approved sovereign or zero-retention hosted LLM model allowlists
    # in production deployments.
    raw_model = os.getenv("SLM_MODEL_NAME")
    return raw_model.strip() if raw_model and raw_model.strip() else None


def get_slm_timeout_seconds() -> float:
    """Returns per-request HTTP timeout in seconds for live SLM extraction calls.

    Reads the optional 'SLM_TIMEOUT_SECONDS' environment variable and defaults to
    DEFAULT_SLM_TIMEOUT_SECONDS (2.0s). Increase (for example 10.0-15.0s) when running
    local air-gapped workstation inference engines on CPU or unified-memory hardware.

    Raises:
        ServiceConfigurationError: If 'SLM_TIMEOUT_SECONDS' is not a finite positive float.
    """
    return _parse_positive_float_env(
        "SLM_TIMEOUT_SECONDS",
        default=DEFAULT_SLM_TIMEOUT_SECONDS,
        service_name="sovereign_slm",
    )


def get_slm_zero_data_retention_enabled() -> bool:
    """Returns whether live external SLM calls must send zero-data-retention headers."""
    return _parse_optional_boolean_env(
        "SLM_ENFORCE_ZERO_DATA_RETENTION",
        default=True,
        service_name="sovereign_slm",
    )


def get_slm_max_retries() -> int:
    """Returns bounded retry attempt budget for transient HTTP 429/5xx live SLM failures."""
    raw_retries = os.getenv("SLM_MAX_RETRIES")
    if raw_retries is None or not raw_retries.strip():
        return DEFAULT_SLM_MAX_RETRIES

    try:
        parsed_retries = int(raw_retries.strip())
    except ValueError as error:
        raise ServiceConfigurationError(
            "Environment variable 'SLM_MAX_RETRIES' must be a positive integer, "
            f"got '{raw_retries.strip()}'.",
            service_name="sovereign_slm",
        ) from error

    if parsed_retries < 1:
        raise ServiceConfigurationError(
            f"Environment variable 'SLM_MAX_RETRIES' must be at least 1, got {parsed_retries}.",
            service_name="sovereign_slm",
        )
    return parsed_retries


def get_semantic_injection_classifier_backend() -> str:
    """Returns Layer 2B semantic prompt-injection backend ('none', 'shieldgemma', 'model_armor')."""
    raw_backend = os.getenv("SEMANTIC_INJECTION_CLASSIFIER_BACKEND")
    if raw_backend is None or not raw_backend.strip():
        return "none"
    normalized_backend = raw_backend.strip().lower()
    if normalized_backend not in _VALID_SEMANTIC_CLASSIFIER_BACKENDS:
        raise ServiceConfigurationError(
            "Environment variable 'SEMANTIC_INJECTION_CLASSIFIER_BACKEND' has invalid value "
            f"'{raw_backend.strip()}'.",
            service_name="semantic_guard",
        )
    return "none" if normalized_backend == "disabled" else normalized_backend


def get_semantic_injection_fail_closed() -> bool:
    """Returns whether Layer 2B classifier timeouts/errors fail closed into manual review."""
    return _parse_optional_boolean_env(
        "SEMANTIC_GUARD_FAIL_CLOSED",
        default=is_production(),
        service_name="semantic_guard",
    )


def get_shieldgemma_endpoint() -> str | None:
    """Returns sovereign ShieldGemma safety classifier HTTP endpoint URL."""
    is_active_backend = get_semantic_injection_classifier_backend() == "shieldgemma"
    return _get_service_setting(
        "SHIELDGEMMA_API_ENDPOINT",
        "ShieldGemma Semantic Guard Endpoint",
        is_required_in_production=is_active_backend,
    )


def get_shieldgemma_api_key() -> str | None:
    """Returns sovereign ShieldGemma safety classifier API key."""
    is_active_backend = get_semantic_injection_classifier_backend() == "shieldgemma"
    return _get_service_setting(
        "SHIELDGEMMA_API_KEY",
        "ShieldGemma Semantic Guard API Key",
        is_required_in_production=is_active_backend,
    )


def get_shieldgemma_model_name() -> str | None:
    """Returns optional ShieldGemma model identifier for chat-completions safety classification."""
    raw_model = os.getenv("SHIELDGEMMA_MODEL_NAME")
    return raw_model.strip() if raw_model and raw_model.strip() else None


def get_shieldgemma_threshold() -> float:
    """Returns probability threshold in (0.0, 1.0] above which ShieldGemma blocks input."""
    parsed_threshold = _parse_positive_float_env(
        "SHIELDGEMMA_THRESHOLD",
        default=DEFAULT_SEMANTIC_INJECTION_THRESHOLD,
        service_name="semantic_guard",
    )
    if parsed_threshold > 1.0:
        raise ServiceConfigurationError(
            "Environment variable 'SHIELDGEMMA_THRESHOLD' must be in (0.0, 1.0], "
            f"got {parsed_threshold}.",
            service_name="semantic_guard",
        )
    return parsed_threshold


def get_model_armor_endpoint() -> str | None:
    """Returns optional Google Cloud Model Armor REST base endpoint URL."""
    raw_endpoint = os.getenv("MODEL_ARMOR_API_ENDPOINT")
    return raw_endpoint.strip() if raw_endpoint and raw_endpoint.strip() else None


def get_model_armor_api_key() -> str | None:
    """Returns optional Google Cloud Model Armor Bearer credential/token."""
    is_active_backend = get_semantic_injection_classifier_backend() == "model_armor"
    return _get_service_setting(
        "MODEL_ARMOR_API_KEY",
        "Google Cloud Model Armor API Token",
        is_required_in_production=is_active_backend,
    )


def get_model_armor_template_id() -> str | None:
    """Returns optional Google Cloud Model Armor template resource name."""
    is_active_backend = get_semantic_injection_classifier_backend() == "model_armor"
    return _get_service_setting(
        "MODEL_ARMOR_TEMPLATE_ID",
        "Google Cloud Model Armor Template ID",
        is_required_in_production=is_active_backend,
    )


def get_allow_external_llm_egress() -> bool:
    """Returns whether outbound live calls to non-sovereign external LLM hosts are permitted.

    Reads the optional 'ALLOW_EXTERNAL_LLM_EGRESS' boolean environment variable. Defaults to
    False in ENVIRONMENT=production to enforce sovereign data residency by default, and True
    in non-production environments when unset.

    Raises:
        ServiceConfigurationError: If 'ALLOW_EXTERNAL_LLM_EGRESS' is not a valid boolean string.
    """
    raw_flag = os.getenv("ALLOW_EXTERNAL_LLM_EGRESS")
    if raw_flag is None or not raw_flag.strip():
        return not is_production()

    normalized_flag = raw_flag.strip().lower()
    if normalized_flag in _TRUTHY_BOOLEAN_VALUES:
        return True
    if normalized_flag in _FALSY_BOOLEAN_VALUES:
        return False

    raise ServiceConfigurationError(
        "Environment variable 'ALLOW_EXTERNAL_LLM_EGRESS' has invalid boolean value "
        f"'{raw_flag.strip()}'.",
        service_name="sovereign_slm",
    )


def get_slm_allowed_hosts() -> tuple[str, ...]:
    """Returns normalized comma-separated outbound host allowlist from 'SLM_ALLOWED_HOSTS'.

    Each entry must be an exact hostname (e.g. 'slm.sovereign.gov.in') or a bounded
    subdomain wildcard (e.g. '*.gov.in'). Unbounded wildcards ('*') or URLs with schemes,
    paths, ports, or whitespace are rejected fail-closed.

    Raises:
        ServiceConfigurationError: If any entry in 'SLM_ALLOWED_HOSTS' is malformed.
    """
    raw_hosts = os.getenv("SLM_ALLOWED_HOSTS")
    if raw_hosts is None or not raw_hosts.strip():
        return ()

    normalized_hosts: list[str] = []
    for raw_entry in raw_hosts.split(","):
        cleaned_entry = raw_entry.strip().lower()
        if not cleaned_entry:
            continue
        _validate_allowed_host_entry(cleaned_entry)
        normalized_hosts.append(cleaned_entry)
    return tuple(normalized_hosts)


def get_max_audio_payload_bytes() -> int:
    """Returns maximum permitted voice audio payload size in bytes before live ASR inference.

    Reads the optional 'MAX_AUDIO_PAYLOAD_BYTES' integer environment variable and defaults to
    5 MiB (5,242,880 bytes).

    Raises:
        ServiceConfigurationError: If 'MAX_AUDIO_PAYLOAD_BYTES' is not a positive integer.
    """
    raw_limit = os.getenv("MAX_AUDIO_PAYLOAD_BYTES")
    if raw_limit is None or not raw_limit.strip():
        return DEFAULT_MAX_AUDIO_PAYLOAD_BYTES

    try:
        parsed_limit = int(raw_limit.strip())
    except ValueError as error:
        raise ServiceConfigurationError(
            "Environment variable 'MAX_AUDIO_PAYLOAD_BYTES' must be a positive integer, "
            f"got '{raw_limit.strip()}'.",
            service_name="bhashini",
        ) from error

    if parsed_limit <= 0:
        raise ServiceConfigurationError(
            "Environment variable 'MAX_AUDIO_PAYLOAD_BYTES' must be a positive integer, "
            f"got {parsed_limit}.",
            service_name="bhashini",
        )
    return parsed_limit


def get_sandbox_strict_registry_mode() -> bool:
    """Returns whether sandbox SLM/USSD intake enforces strict parsing without synthetic defaults.

    Reads the optional 'SANDBOX_STRICT_REGISTRY_MODE' boolean environment variable and defaults
    to False for backward compatibility with unit tests and synthetic replay benchmarks. The
    interactive sandbox launcher enables strict mode by default so unrecognized chatter and
    unknown USSD parcel codes do not synthesize fallback claims.

    Raises:
        ServiceConfigurationError: If 'SANDBOX_STRICT_REGISTRY_MODE' is not a valid boolean.
    """
    raw_flag = os.getenv("SANDBOX_STRICT_REGISTRY_MODE")
    if raw_flag is None or not raw_flag.strip():
        return False

    normalized_flag = raw_flag.strip().lower()
    if normalized_flag in _TRUTHY_BOOLEAN_VALUES:
        return True
    if normalized_flag in _FALSY_BOOLEAN_VALUES:
        return False

    raise ServiceConfigurationError(
        "Environment variable 'SANDBOX_STRICT_REGISTRY_MODE' has invalid boolean value "
        f"'{raw_flag.strip()}'.",
        service_name="agristack_sandbox",
    )


def get_sandbox_async_settlement() -> bool:
    """Returns whether FakePaymentRailService leaves initial disbursements PENDING for async NPCI.

    Reads the optional 'SANDBOX_ASYNC_SETTLEMENT' boolean environment variable and defaults to
    False for backward compatibility with existing unit tests. Enabled by the interactive sandbox
    launcher so citizen status checks show 'queued/processing' until the Officer/NPCI clearing
    webhook settles the transfer.
    """
    raw_flag = os.getenv("SANDBOX_ASYNC_SETTLEMENT")
    if raw_flag is None or not raw_flag.strip():
        return False

    normalized_flag = raw_flag.strip().lower()
    if normalized_flag in _TRUTHY_BOOLEAN_VALUES:
        return True
    if normalized_flag in _FALSY_BOOLEAN_VALUES:
        return False

    raise ServiceConfigurationError(
        "Environment variable 'SANDBOX_ASYNC_SETTLEMENT' has invalid boolean value "
        f"'{raw_flag.strip()}'.",
        service_name="agristack_sandbox",
    )


def get_enable_vc_proof_verification() -> bool:
    """Returns whether opt-in W3C Verifiable Credential selective-disclosure checks are enabled.

    Reads the optional 'ENABLE_VC_PROOF_VERIFICATION' boolean environment variable and defaults
    to False across all environments to preserve 100% backward compatibility with standard
    AgriStack UFSI and MOSIP registry flows unless explicitly enabled.

    Raises:
        ServiceConfigurationError: If 'ENABLE_VC_PROOF_VERIFICATION' is not a valid boolean.
    """
    raw_flag = os.getenv("ENABLE_VC_PROOF_VERIFICATION")
    if raw_flag is None or not raw_flag.strip():
        return False

    normalized_flag = raw_flag.strip().lower()
    if normalized_flag in _TRUTHY_BOOLEAN_VALUES:
        return True
    if normalized_flag in _FALSY_BOOLEAN_VALUES:
        return False

    raise ServiceConfigurationError(
        "Environment variable 'ENABLE_VC_PROOF_VERIFICATION' has invalid boolean value "
        f"'{raw_flag.strip()}'.",
        service_name="vc_verifier",
    )


def get_vc_verifier_endpoint() -> str | None:
    """Returns optional W3C Verifiable Credential / selective-disclosure verifier endpoint URL.

    Required in production strictly when ENABLE_VC_PROOF_VERIFICATION=true.
    """
    return _get_service_setting(
        "VC_VERIFIER_API_ENDPOINT",
        "W3C Verifiable Credential Verifier Endpoint",
        is_required_in_production=get_enable_vc_proof_verification(),
    )


def get_vc_verifier_api_key() -> str | None:
    """Returns optional W3C Verifiable Credential verifier API key.

    Required in production strictly when ENABLE_VC_PROOF_VERIFICATION=true.
    """
    return _get_service_setting(
        "VC_VERIFIER_API_KEY",
        "W3C Verifiable Credential Verifier API Key",
        is_required_in_production=get_enable_vc_proof_verification(),
    )


def get_active_crop_season(reference_timestamp: datetime | None = None) -> str:
    """Resolves the active agricultural season from ACTIVE_CROP_SEASON or the IST calendar.

    Follows Indian agricultural season boundaries in IST (`Asia/Kolkata`) when
    `ACTIVE_CROP_SEASON` is unset or whitespace-only:
    - Kharif: June–November (`KHARIF-<YYYY>`)
    - Zaid: April–May (`ZAID-<YYYY>`)
    - Rabi: December–March spanning the agricultural year (`RABI-<YYYY>-<YY>`, e.g.,
      Dec 2026 and Jan–Mar 2027 both resolve to `RABI-2026-27`)

    Args:
        reference_timestamp: Optional point-in-time timestamp used when `ACTIVE_CROP_SEASON`
            is unset or whitespace-only. Naive datetimes are interpreted as UTC before IST
            conversion; defaults to current UTC time.

    Raises:
        ServiceConfigurationError: If `ACTIVE_CROP_SEASON` is set to an invalid syntax.
    """
    configured_season = os.getenv("ACTIVE_CROP_SEASON")
    if configured_season and configured_season.strip():
        normalized_season = configured_season.strip().upper()
        if not _CROP_SEASON_PATTERN.fullmatch(normalized_season):
            raise ServiceConfigurationError(
                service_name="configuration",
                message=(
                    f"ACTIVE_CROP_SEASON must match {CROP_SEASON_REGEX}, "
                    f"got invalid value '{normalized_season}'."
                ),
            )
        return normalized_season

    raw_timestamp = reference_timestamp or datetime.now(UTC)
    aware_timestamp = (
        raw_timestamp if raw_timestamp.tzinfo is not None else raw_timestamp.replace(tzinfo=UTC)
    )
    ist_timestamp = aware_timestamp.astimezone(_IST_TIMEZONE)
    month = ist_timestamp.month
    year = ist_timestamp.year
    if _KHARIF_START_MONTH <= month <= _KHARIF_END_MONTH:
        return f"KHARIF-{year}"
    if _ZAID_START_MONTH <= month <= _ZAID_END_MONTH:
        return f"ZAID-{year}"
    rabi_start_year = year if month == _RABI_DECEMBER_MONTH else year - 1
    rabi_end_short = str(rabi_start_year + 1)[-2:]
    return f"RABI-{rabi_start_year}-{rabi_end_short}"


def get_whatsapp_app_secret() -> str | None:
    """Returns WhatsApp Business webhook HMAC signing secret from environment.

    Raises:
        ServiceConfigurationError: In production if 'WHATSAPP_APP_SECRET' is missing or empty.
    """
    return _get_service_setting("WHATSAPP_APP_SECRET", "WhatsApp Webhook App Secret")


def get_carrier_bearer_token() -> str | None:
    """Returns telecom carrier and payment callback webhook Bearer token from environment.

    Raises:
        ServiceConfigurationError: In production if 'CARRIER_BEARER_TOKEN' is missing or empty.
    """
    return _get_service_setting("CARRIER_BEARER_TOKEN", "Carrier Webhook Bearer Token")


def get_caseworker_api_token() -> str | None:
    """Returns district caseworker API Bearer token from environment.

    Raises:
        ServiceConfigurationError: In production if 'CASEWORKER_API_TOKEN' is missing or empty.
    """
    return _get_service_setting("CASEWORKER_API_TOKEN", "Caseworker API Bearer Token")


def get_audit_api_token() -> str | None:
    """Returns CAG statutory audit API Bearer token from environment.

    Raises:
        ServiceConfigurationError: In production if 'AUDIT_API_TOKEN' is missing or empty.
    """
    return _get_service_setting("AUDIT_API_TOKEN", "CAG Audit API Bearer Token")


def get_enable_sandbox_ui() -> bool:
    """Returns whether the interactive E2E sandbox UI routes should be mounted.

    Reads the optional 'ENABLE_SANDBOX_UI' boolean environment variable. Defaults to True in
    non-production environments and False in production when unset.

    Returns:
        True if sandbox UI routes should be mounted, False otherwise.

    Raises:
        ServiceConfigurationError: If 'ENABLE_SANDBOX_UI' is not a valid boolean string, or
            if sandbox UI is enabled when ENVIRONMENT=production.
    """
    raw_flag = os.getenv("ENABLE_SANDBOX_UI")
    if raw_flag is None or not raw_flag.strip():
        return not is_production()

    normalized_flag = raw_flag.strip().lower()
    if normalized_flag in _TRUTHY_BOOLEAN_VALUES:
        if is_production():
            raise ServiceConfigurationError(
                "Interactive sandbox UI ('ENABLE_SANDBOX_UI=true') cannot be enabled when "
                "ENVIRONMENT=production.",
                service_name="sandbox_ui",
            )
        return True

    if normalized_flag in _FALSY_BOOLEAN_VALUES:
        return False

    raise ServiceConfigurationError(
        f"Environment variable 'ENABLE_SANDBOX_UI' has invalid boolean value '{raw_flag.strip()}'.",
        service_name="sandbox_ui",
    )


def validate_production_security_settings(
    *,
    whatsapp_app_secret: str | None = None,
    carrier_bearer_token: str | None = None,
    caseworker_api_token: str | None = None,
    audit_api_token: str | None = None,
    enable_sandbox_ui: bool | None = None,
) -> None:
    """Enforces fail-closed startup security invariants when ENVIRONMENT=production.

    Validates that:
    1. 'AGRISTACK_PEPPER_SECRET' is configured and does not equal the development default.
    2. 'WHATSAPP_APP_SECRET' (or explicit override) is present and non-empty.
    3. 'CARRIER_BEARER_TOKEN' (or explicit override) is present and non-empty.
    4. 'CASEWORKER_API_TOKEN' (or explicit override) is present and non-empty.
    5. 'AUDIT_API_TOKEN' (or explicit override) is present and non-empty.
    6. Interactive sandbox UI is strictly disabled ('ENABLE_SANDBOX_UI' is not truthy and
       explicit override is not True).

    Args:
        whatsapp_app_secret: Optional explicit WhatsApp webhook HMAC secret override.
        carrier_bearer_token: Optional explicit carrier webhook Bearer token override.
        caseworker_api_token: Optional explicit caseworker API Bearer token override.
        audit_api_token: Optional explicit CAG audit API Bearer token override.
        enable_sandbox_ui: Optional explicit interactive sandbox UI toggle override.

    Raises:
        ServiceConfigurationError: If any mandatory production security invariant is violated.
    """
    if not is_production():
        return

    _validate_production_pepper_secret()
    _validate_required_production_secret(
        explicit_value=whatsapp_app_secret,
        environment_loader=get_whatsapp_app_secret,
        variable_name="WHATSAPP_APP_SECRET",
        display_name="WhatsApp Webhook App Secret",
        service_name="whatsapp",
    )
    _validate_required_production_secret(
        explicit_value=carrier_bearer_token,
        environment_loader=get_carrier_bearer_token,
        variable_name="CARRIER_BEARER_TOKEN",
        display_name="Carrier Webhook Bearer Token",
        service_name="carrier",
    )
    _validate_required_production_secret(
        explicit_value=caseworker_api_token,
        environment_loader=get_caseworker_api_token,
        variable_name="CASEWORKER_API_TOKEN",
        display_name="Caseworker API Bearer Token",
        service_name="caseworker",
    )
    _validate_required_production_secret(
        explicit_value=audit_api_token,
        environment_loader=get_audit_api_token,
        variable_name="AUDIT_API_TOKEN",
        display_name="CAG Audit API Bearer Token",
        service_name="audit",
    )

    resolved_sandbox_ui = (
        enable_sandbox_ui if enable_sandbox_ui is not None else get_enable_sandbox_ui()
    )
    if resolved_sandbox_ui:
        raise ServiceConfigurationError(
            "Interactive sandbox UI ('ENABLE_SANDBOX_UI=true') cannot be enabled when "
            "ENVIRONMENT=production.",
            service_name="sandbox_ui",
        )

    # Validate syntax of sovereign AI egress residency, host allowlist, and audio cap settings.
    get_allow_external_llm_egress()
    get_slm_allowed_hosts()
    get_slm_timeout_seconds()
    get_slm_zero_data_retention_enabled()
    get_slm_max_retries()
    get_enable_live_bhashini()
    get_bhashini_timeout_seconds()
    get_enable_live_dhara()
    get_scheme_policy_timeout_seconds()
    get_max_audio_payload_bytes()
    semantic_backend = get_semantic_injection_classifier_backend()
    get_semantic_injection_fail_closed()
    if semantic_backend == "shieldgemma":
        get_shieldgemma_endpoint()
        get_shieldgemma_api_key()
        get_shieldgemma_threshold()
    elif semantic_backend == "model_armor":
        get_model_armor_template_id()
        get_model_armor_api_key()
    if get_enable_vc_proof_verification():
        get_vc_verifier_endpoint()
        get_vc_verifier_api_key()


# -----------------------------------------------------------------------------
# Private Helpers
# -----------------------------------------------------------------------------


def _parse_optional_boolean_env(
    variable_name: str,
    *,
    default: bool,
    service_name: str,
) -> bool:
    """Parses an optional boolean environment variable fail-closed on invalid tokens."""
    raw_flag = os.getenv(variable_name)
    if raw_flag is None or not raw_flag.strip():
        return default
    normalized_flag = raw_flag.strip().lower()
    if normalized_flag in _TRUTHY_BOOLEAN_VALUES:
        return True
    if normalized_flag in _FALSY_BOOLEAN_VALUES:
        return False
    raise ServiceConfigurationError(
        f"Environment variable '{variable_name}' has invalid boolean value '{raw_flag.strip()}'.",
        service_name=service_name,
    )


def _parse_positive_float_env(
    variable_name: str,
    *,
    default: float,
    service_name: str,
) -> float:
    """Parses an optional finite positive float environment variable fail-closed."""
    raw_number = os.getenv(variable_name)
    if raw_number is None or not raw_number.strip():
        return default
    try:
        parsed_number = float(raw_number.strip())
    except ValueError as error:
        raise ServiceConfigurationError(
            f"Environment variable '{variable_name}' must be a positive number, "
            f"got '{raw_number.strip()}'.",
            service_name=service_name,
        ) from error
    if not math.isfinite(parsed_number) or parsed_number <= 0.0:
        raise ServiceConfigurationError(
            f"Environment variable '{variable_name}' must be a finite positive number, "
            f"got '{raw_number.strip()}'.",
            service_name=service_name,
        )
    return parsed_number


def _validate_allowed_host_entry(host_entry: str) -> None:
    """Validates a single normalized hostname or bounded subdomain wildcard allowlist entry."""
    if (
        host_entry in ("*", "*.")
        or "://" in host_entry
        or "/" in host_entry
        or ":" in host_entry
        or any(character.isspace() for character in host_entry)
    ):
        raise ServiceConfigurationError(
            f"Environment variable 'SLM_ALLOWED_HOSTS' contains invalid host entry '{host_entry}'.",
            service_name="sovereign_slm",
        )
    if host_entry.startswith("*."):
        wildcard_suffix = host_entry[2:]
        if not wildcard_suffix or "*" in wildcard_suffix or "." not in wildcard_suffix:
            raise ServiceConfigurationError(
                "Environment variable 'SLM_ALLOWED_HOSTS' contains invalid wildcard entry "
                f"'{host_entry}'.",
                service_name="sovereign_slm",
            )
        return
    if "*" in host_entry:
        raise ServiceConfigurationError(
            f"Environment variable 'SLM_ALLOWED_HOSTS' contains invalid wildcard '{host_entry}'.",
            service_name="sovereign_slm",
        )


def _validate_required_production_secret(
    *,
    explicit_value: str | None,
    environment_loader: Callable[[], str | None],
    variable_name: str,
    display_name: str,
    service_name: str,
) -> None:
    """Ensures a required production secret is non-empty via explicit override or environment."""
    resolved_value = (
        explicit_value.strip() if explicit_value is not None else (environment_loader() or "")
    )
    if not resolved_value:
        raise ServiceConfigurationError(
            f"Required production environment variable '{variable_name}' "
            f"({display_name}) is missing or empty.",
            service_name=service_name,
        )


def _validate_production_pepper_secret() -> None:
    """Verifies that AGRISTACK_PEPPER_SECRET is present and not the dev default in production."""
    raw_pepper = os.getenv("AGRISTACK_PEPPER_SECRET")
    stripped_pepper = raw_pepper.strip() if raw_pepper else ""
    if not stripped_pepper:
        raise ServiceConfigurationError(
            "Required production environment variable 'AGRISTACK_PEPPER_SECRET' "
            "(Zero-Trust HMAC Pepper Secret) is missing or empty.",
            service_name="security",
        )
    if secrets.compare_digest(stripped_pepper, DEV_DEFAULT_PEPPER_SECRET):
        raise ServiceConfigurationError(
            "Production environment variable 'AGRISTACK_PEPPER_SECRET' must not use the "
            "development default pepper secret.",
            service_name="security",
        )


def _get_service_setting(
    variable_name: str,
    display_name: str,
    is_required_in_production: bool = True,
) -> str | None:
    """Reads and validates an external service setting.

    In production mode, missing or empty values raise ServiceConfigurationError immediately
    to prevent unconfigured live service execution or silent degradation to mock fixtures.

    Args:
        variable_name: Environment variable key name.
        display_name: Human-readable service setting name for error messages.
        is_required_in_production: Whether the variable is mandatory in production mode.

    Returns:
        Configured string value if present, or None in non-production environments.

    Raises:
        ServiceConfigurationError: If variable is required in production but missing or empty.
    """
    raw_value = os.getenv(variable_name)
    stripped_value = raw_value.strip() if raw_value else None

    if is_production() and is_required_in_production and not stripped_value:
        # Extract service prefix (e.g., 'BHASHINI' from 'BHASHINI_API_KEY') to populate
        # the machine-readable service identifier for RFC 7807 problem details payloads.
        service_identifier = variable_name.split("_", maxsplit=1)[0].lower()
        raise ServiceConfigurationError(
            f"Required production environment variable '{variable_name}' "
            f"({display_name}) is missing or empty.",
            service_name=service_identifier,
        )

    return stripped_value
