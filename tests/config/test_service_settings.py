"""Unit tests for external service settings, dynamic crop season, and fail-fast validators."""

from datetime import UTC, datetime
from typing import Final

import pytest

from src.config.service_settings import (
    DEFAULT_MAX_AUDIO_PAYLOAD_BYTES,
    DEFAULT_SLM_TIMEOUT_SECONDS,
    DEV_DEFAULT_PEPPER_SECRET,
    get_active_crop_season,
    get_agristack_api_key,
    get_agristack_dcs_api_key,
    get_agristack_dcs_endpoint,
    get_agristack_endpoint,
    get_allow_external_llm_egress,
    get_audit_api_token,
    get_bhashini_api_key,
    get_bhashini_endpoint,
    get_carrier_bearer_token,
    get_caseworker_api_token,
    get_enable_sandbox_ui,
    get_enable_vc_proof_verification,
    get_environment,
    get_fake_sovereign_registry_mode,
    get_identity_endpoint,
    get_max_audio_payload_bytes,
    get_openspp_endpoint,
    get_payment_endpoint,
    get_sandbox_strict_registry_mode,
    get_scheme_policy_api_key,
    get_scheme_policy_endpoint,
    get_slm_allowed_hosts,
    get_slm_endpoint,
    get_slm_model_name,
    get_slm_timeout_seconds,
    get_vc_verifier_api_key,
    get_vc_verifier_endpoint,
    get_whatsapp_app_secret,
    is_production,
    validate_production_security_settings,
)
from src.errors.service_errors import ServiceConfigurationError

PRODUCTION_PEPPER_SECRET: Final[str] = "prod_rotated_hsm_pepper_secret_2026_unique"  # noqa: S105
PRODUCTION_WHATSAPP_SECRET: Final[str] = "prod_whatsapp_hmac_secret_2026"  # noqa: S105
PRODUCTION_CARRIER_TOKEN: Final[str] = "prod_carrier_bearer_token_2026"  # noqa: S105
PRODUCTION_CASEWORKER_TOKEN: Final[str] = "prod_caseworker_bearer_token_2026"  # noqa: S105
PRODUCTION_AUDIT_TOKEN: Final[str] = "prod_audit_bearer_token_2026"  # noqa: S105
CUSTOM_AUDIO_LIMIT_BYTES: Final[int] = 1024 * 1024


def test_environment_default_and_is_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    assert get_environment() == "development"
    assert is_production() is False

    monkeypatch.setenv("ENVIRONMENT", "production")
    assert get_environment() == "production"
    assert is_production() is True


def test_service_settings_non_production_returns_none_when_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("BHASHINI_API_ENDPOINT", raising=False)
    monkeypatch.delenv("BHASHINI_API_KEY", raising=False)
    monkeypatch.delenv("AGRISTACK_REGISTRY_API_ENDPOINT", raising=False)
    monkeypatch.delenv("AGRISTACK_REGISTRY_API_KEY", raising=False)
    monkeypatch.delenv("AGRISTACK_DCS_API_ENDPOINT", raising=False)
    monkeypatch.delenv("AGRISTACK_DCS_API_KEY", raising=False)
    monkeypatch.delenv("SCHEME_POLICY_API_ENDPOINT", raising=False)
    monkeypatch.delenv("SCHEME_POLICY_API_KEY", raising=False)
    monkeypatch.delenv("SLM_MODEL_NAME", raising=False)

    assert get_bhashini_endpoint() is None
    assert get_bhashini_api_key() is None
    assert get_agristack_endpoint() is None
    assert get_agristack_api_key() is None
    assert get_agristack_dcs_endpoint() is None
    assert get_agristack_dcs_api_key() is None
    assert get_scheme_policy_endpoint() is None
    assert get_scheme_policy_api_key() is None
    assert get_slm_model_name() is None


def test_service_settings_returns_configured_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("BHASHINI_API_ENDPOINT", "https://bhashini.gov.in/api")
    monkeypatch.setenv("BHASHINI_API_KEY", "secret_bhashini_token")
    monkeypatch.setenv("AGRISTACK_DCS_API_ENDPOINT", "https://ufsi.agristack.gov.in")
    monkeypatch.setenv("AGRISTACK_DCS_API_KEY", "secret_dcs_token")
    monkeypatch.setenv("SLM_MODEL_NAME", "sovereign-indic-slm-7b")

    assert get_bhashini_endpoint() == "https://bhashini.gov.in/api"
    assert get_bhashini_api_key() == "secret_bhashini_token"
    assert get_agristack_dcs_endpoint() == "https://ufsi.agristack.gov.in"
    assert get_agristack_dcs_api_key() == "secret_dcs_token"
    assert get_slm_model_name() == "sovereign-indic-slm-7b"


def test_get_active_crop_season_derives_calendar_seasons_and_honors_env_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ACTIVE_CROP_SEASON", raising=False)
    assert get_active_crop_season(datetime(2026, 8, 15, tzinfo=UTC)) == "KHARIF-2026"
    assert get_active_crop_season(datetime(2026, 4, 20, tzinfo=UTC)) == "ZAID-2026"
    assert get_active_crop_season(datetime(2026, 12, 10, tzinfo=UTC)) == "RABI-2026"
    assert get_active_crop_season(datetime(2027, 2, 5, tzinfo=UTC)) == "RABI-2027"

    monkeypatch.setenv("ACTIVE_CROP_SEASON", "rabi-2027")
    assert get_active_crop_season(datetime(2026, 8, 15, tzinfo=UTC)) == "RABI-2027"


def test_service_settings_production_fail_fast_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("BHASHINI_API_ENDPOINT", raising=False)

    with pytest.raises(ServiceConfigurationError, match="BHASHINI_API_ENDPOINT"):
        get_bhashini_endpoint()


def test_service_settings_production_fail_fast_all_services(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("SLM_API_ENDPOINT", raising=False)
    monkeypatch.delenv("AGRISTACK_REGISTRY_API_ENDPOINT", raising=False)
    monkeypatch.delenv("AGRISTACK_DCS_API_ENDPOINT", raising=False)
    monkeypatch.delenv("AGRISTACK_DCS_API_KEY", raising=False)
    monkeypatch.delenv("MOSIP_API_ENDPOINT", raising=False)
    monkeypatch.delenv("OPENSPP_API_ENDPOINT", raising=False)
    monkeypatch.delenv("SCHEME_POLICY_API_ENDPOINT", raising=False)
    monkeypatch.delenv("NPCI_APBS_API_ENDPOINT", raising=False)

    with pytest.raises(ServiceConfigurationError, match="SLM_API_ENDPOINT"):
        get_slm_endpoint()

    with pytest.raises(ServiceConfigurationError, match="AGRISTACK_REGISTRY_API_ENDPOINT"):
        get_agristack_endpoint()

    with pytest.raises(ServiceConfigurationError, match="AGRISTACK_DCS_API_ENDPOINT"):
        get_agristack_dcs_endpoint()

    with pytest.raises(ServiceConfigurationError, match="AGRISTACK_DCS_API_KEY"):
        get_agristack_dcs_api_key()

    with pytest.raises(ServiceConfigurationError, match="MOSIP_API_ENDPOINT"):
        get_identity_endpoint()

    with pytest.raises(ServiceConfigurationError, match="OPENSPP_API_ENDPOINT"):
        get_openspp_endpoint()

    with pytest.raises(ServiceConfigurationError, match="SCHEME_POLICY_API_ENDPOINT"):
        get_scheme_policy_endpoint()

    with pytest.raises(ServiceConfigurationError, match="NPCI_APBS_API_ENDPOINT"):
        get_payment_endpoint()


def test_webhook_and_endpoint_auth_settings_non_production_and_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("WHATSAPP_APP_SECRET", raising=False)
    monkeypatch.delenv("CARRIER_BEARER_TOKEN", raising=False)
    monkeypatch.delenv("CASEWORKER_API_TOKEN", raising=False)
    monkeypatch.delenv("AUDIT_API_TOKEN", raising=False)
    assert get_whatsapp_app_secret() is None
    assert get_carrier_bearer_token() is None
    assert get_caseworker_api_token() is None
    assert get_audit_api_token() is None

    monkeypatch.setenv("WHATSAPP_APP_SECRET", f"  {PRODUCTION_WHATSAPP_SECRET}  ")
    monkeypatch.setenv("CARRIER_BEARER_TOKEN", f"  {PRODUCTION_CARRIER_TOKEN}  ")
    monkeypatch.setenv("CASEWORKER_API_TOKEN", f"  {PRODUCTION_CASEWORKER_TOKEN}  ")
    monkeypatch.setenv("AUDIT_API_TOKEN", f"  {PRODUCTION_AUDIT_TOKEN}  ")
    assert get_whatsapp_app_secret() == PRODUCTION_WHATSAPP_SECRET
    assert get_carrier_bearer_token() == PRODUCTION_CARRIER_TOKEN
    assert get_caseworker_api_token() == PRODUCTION_CASEWORKER_TOKEN
    assert get_audit_api_token() == PRODUCTION_AUDIT_TOKEN

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("WHATSAPP_APP_SECRET", raising=False)
    monkeypatch.setenv("CARRIER_BEARER_TOKEN", "   ")
    monkeypatch.delenv("CASEWORKER_API_TOKEN", raising=False)
    monkeypatch.setenv("AUDIT_API_TOKEN", "   ")
    with pytest.raises(ServiceConfigurationError, match="WHATSAPP_APP_SECRET"):
        get_whatsapp_app_secret()
    with pytest.raises(ServiceConfigurationError, match="CARRIER_BEARER_TOKEN"):
        get_carrier_bearer_token()
    with pytest.raises(ServiceConfigurationError, match="CASEWORKER_API_TOKEN"):
        get_caseworker_api_token()
    with pytest.raises(ServiceConfigurationError, match="AUDIT_API_TOKEN"):
        get_audit_api_token()


@pytest.mark.parametrize(
    ("raw_value", "expected_result"),
    [
        ("true", True),
        ("TRUE", True),
        ("1", True),
        ("yes", True),
        ("on", True),
        ("false", False),
        ("FALSE", False),
        ("0", False),
        ("no", False),
        ("off", False),
    ],
)
def test_get_enable_sandbox_ui_parses_boolean_values_in_development(
    monkeypatch: pytest.MonkeyPatch,
    raw_value: str,
    expected_result: bool,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_SANDBOX_UI", raw_value)
    assert get_enable_sandbox_ui() is expected_result


def test_get_enable_sandbox_ui_defaults_and_fail_closed_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("ENABLE_SANDBOX_UI", raising=False)
    assert get_enable_sandbox_ui() is True

    monkeypatch.setenv("ENABLE_SANDBOX_UI", "not_a_boolean")
    with pytest.raises(ServiceConfigurationError, match="ENABLE_SANDBOX_UI"):
        get_enable_sandbox_ui()

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("ENABLE_SANDBOX_UI", raising=False)
    assert get_enable_sandbox_ui() is False

    monkeypatch.setenv("ENABLE_SANDBOX_UI", "false")
    assert get_enable_sandbox_ui() is False

    monkeypatch.setenv("ENABLE_SANDBOX_UI", "true")
    with pytest.raises(ServiceConfigurationError, match="ENABLE_SANDBOX_UI"):
        get_enable_sandbox_ui()


def test_validate_production_security_settings_noop_in_development(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("AGRISTACK_PEPPER_SECRET", DEV_DEFAULT_PEPPER_SECRET)
    monkeypatch.delenv("WHATSAPP_APP_SECRET", raising=False)
    monkeypatch.delenv("CARRIER_BEARER_TOKEN", raising=False)
    monkeypatch.delenv("CASEWORKER_API_TOKEN", raising=False)
    monkeypatch.delenv("AUDIT_API_TOKEN", raising=False)
    monkeypatch.setenv("ENABLE_SANDBOX_UI", "true")

    validate_production_security_settings()


def test_validate_production_security_settings_passes_when_hardened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("AGRISTACK_PEPPER_SECRET", PRODUCTION_PEPPER_SECRET)
    monkeypatch.setenv("WHATSAPP_APP_SECRET", PRODUCTION_WHATSAPP_SECRET)
    monkeypatch.setenv("CARRIER_BEARER_TOKEN", PRODUCTION_CARRIER_TOKEN)
    monkeypatch.setenv("CASEWORKER_API_TOKEN", PRODUCTION_CASEWORKER_TOKEN)
    monkeypatch.setenv("AUDIT_API_TOKEN", PRODUCTION_AUDIT_TOKEN)
    monkeypatch.delenv("ENABLE_SANDBOX_UI", raising=False)

    validate_production_security_settings()


@pytest.mark.parametrize(
    ("override_variable", "override_value", "expected_match"),
    [
        ("AGRISTACK_PEPPER_SECRET", None, "AGRISTACK_PEPPER_SECRET"),
        ("AGRISTACK_PEPPER_SECRET", "   ", "AGRISTACK_PEPPER_SECRET"),
        ("AGRISTACK_PEPPER_SECRET", DEV_DEFAULT_PEPPER_SECRET, "AGRISTACK_PEPPER_SECRET"),
        ("WHATSAPP_APP_SECRET", None, "WHATSAPP_APP_SECRET"),
        ("CARRIER_BEARER_TOKEN", None, "CARRIER_BEARER_TOKEN"),
        ("CASEWORKER_API_TOKEN", None, "CASEWORKER_API_TOKEN"),
        ("AUDIT_API_TOKEN", None, "AUDIT_API_TOKEN"),
        ("ENABLE_SANDBOX_UI", "true", "ENABLE_SANDBOX_UI"),
    ],
)
def test_validate_production_security_settings_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    override_variable: str,
    override_value: str | None,
    expected_match: str,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("AGRISTACK_PEPPER_SECRET", PRODUCTION_PEPPER_SECRET)
    monkeypatch.setenv("WHATSAPP_APP_SECRET", PRODUCTION_WHATSAPP_SECRET)
    monkeypatch.setenv("CARRIER_BEARER_TOKEN", PRODUCTION_CARRIER_TOKEN)
    monkeypatch.setenv("CASEWORKER_API_TOKEN", PRODUCTION_CASEWORKER_TOKEN)
    monkeypatch.setenv("AUDIT_API_TOKEN", PRODUCTION_AUDIT_TOKEN)
    monkeypatch.setenv("ENABLE_SANDBOX_UI", "false")

    if override_value is None:
        monkeypatch.delenv(override_variable, raising=False)
    else:
        monkeypatch.setenv(override_variable, override_value)

    with pytest.raises(ServiceConfigurationError, match=expected_match):
        validate_production_security_settings()


def test_get_allow_external_llm_egress_defaults_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("ALLOW_EXTERNAL_LLM_EGRESS", raising=False)
    assert get_allow_external_llm_egress() is False

    monkeypatch.setenv("ALLOW_EXTERNAL_LLM_EGRESS", "true")
    assert get_allow_external_llm_egress() is True

    monkeypatch.setenv("ALLOW_EXTERNAL_LLM_EGRESS", "false")
    assert get_allow_external_llm_egress() is False

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("ALLOW_EXTERNAL_LLM_EGRESS", raising=False)
    assert get_allow_external_llm_egress() is True

    monkeypatch.setenv("ALLOW_EXTERNAL_LLM_EGRESS", "invalid_bool")
    with pytest.raises(ServiceConfigurationError, match="ALLOW_EXTERNAL_LLM_EGRESS"):
        get_allow_external_llm_egress()


def test_get_slm_allowed_hosts_parsing_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SLM_ALLOWED_HOSTS", raising=False)
    assert get_slm_allowed_hosts() == ()

    monkeypatch.setenv(
        "SLM_ALLOWED_HOSTS",
        " SLM.Sovereign.Gov.In , *.nic.in, ,api.approved-llm.example ",
    )
    assert get_slm_allowed_hosts() == (
        "slm.sovereign.gov.in",
        "*.nic.in",
        "api.approved-llm.example",
    )

    for invalid_entry in (
        "*",
        "*.",
        "*.com",
        "https://slm.sovereign.gov.in",
        "slm.sovereign.gov.in/v1",
        "slm.sovereign.gov.in:443",
        "bad host.gov.in",
        "slm.*.gov.in",
    ):
        monkeypatch.setenv("SLM_ALLOWED_HOSTS", invalid_entry)
        with pytest.raises(ServiceConfigurationError, match="SLM_ALLOWED_HOSTS"):
            get_slm_allowed_hosts()


def test_get_max_audio_payload_bytes_default_override_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MAX_AUDIO_PAYLOAD_BYTES", raising=False)
    assert get_max_audio_payload_bytes() == DEFAULT_MAX_AUDIO_PAYLOAD_BYTES

    monkeypatch.setenv("MAX_AUDIO_PAYLOAD_BYTES", f"  {CUSTOM_AUDIO_LIMIT_BYTES}  ")
    assert get_max_audio_payload_bytes() == CUSTOM_AUDIO_LIMIT_BYTES

    for invalid_limit in ("0", "-100", "5mb", "not_an_int"):
        monkeypatch.setenv("MAX_AUDIO_PAYLOAD_BYTES", invalid_limit)
        with pytest.raises(ServiceConfigurationError, match="MAX_AUDIO_PAYLOAD_BYTES"):
            get_max_audio_payload_bytes()


def test_vc_proof_verification_settings_default_opt_out_and_production_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("ENABLE_VC_PROOF_VERIFICATION", raising=False)
    monkeypatch.delenv("VC_VERIFIER_API_ENDPOINT", raising=False)
    monkeypatch.delenv("VC_VERIFIER_API_KEY", raising=False)

    assert get_enable_vc_proof_verification() is False
    assert get_vc_verifier_endpoint() is None
    assert get_vc_verifier_api_key() is None

    monkeypatch.setenv("ENABLE_VC_PROOF_VERIFICATION", "invalid_bool")
    with pytest.raises(ServiceConfigurationError, match="ENABLE_VC_PROOF_VERIFICATION"):
        get_enable_vc_proof_verification()

    monkeypatch.setenv("ENABLE_VC_PROOF_VERIFICATION", "true")
    with pytest.raises(ServiceConfigurationError, match="VC_VERIFIER_API_ENDPOINT"):
        get_vc_verifier_endpoint()

    monkeypatch.setenv("VC_VERIFIER_API_ENDPOINT", "https://inji-verify.mosip.gov.in")
    monkeypatch.setenv("VC_VERIFIER_API_KEY", "vc_prod_key")
    assert get_vc_verifier_endpoint() == "https://inji-verify.mosip.gov.in"
    assert get_vc_verifier_api_key() == "vc_prod_key"


def test_get_slm_timeout_seconds_default_override_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_custom_timeout = 12.5
    monkeypatch.delenv("SLM_TIMEOUT_SECONDS", raising=False)

    assert get_slm_timeout_seconds() == DEFAULT_SLM_TIMEOUT_SECONDS

    monkeypatch.setenv("SLM_TIMEOUT_SECONDS", "  12.5  ")
    assert get_slm_timeout_seconds() == expected_custom_timeout

    for invalid_timeout in ("0", "-2.5", "nan", "inf", "-inf", "fast"):
        monkeypatch.setenv("SLM_TIMEOUT_SECONDS", invalid_timeout)
        with pytest.raises(ServiceConfigurationError, match="SLM_TIMEOUT_SECONDS"):
            get_slm_timeout_seconds()


def test_get_sandbox_strict_registry_mode_defaults_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SANDBOX_STRICT_REGISTRY_MODE", raising=False)
    assert get_sandbox_strict_registry_mode() is False

    monkeypatch.setenv("SANDBOX_STRICT_REGISTRY_MODE", "true")
    assert get_sandbox_strict_registry_mode() is True

    monkeypatch.setenv("SANDBOX_STRICT_REGISTRY_MODE", "false")
    assert get_sandbox_strict_registry_mode() is False

    monkeypatch.setenv("SANDBOX_STRICT_REGISTRY_MODE", "maybe")
    with pytest.raises(ServiceConfigurationError, match="SANDBOX_STRICT_REGISTRY_MODE"):
        get_sandbox_strict_registry_mode()


def test_get_fake_sovereign_registry_mode_defaults_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("FAKE_SOVEREIGN_REGISTRY_MODE", raising=False)
    assert get_fake_sovereign_registry_mode() is False

    monkeypatch.setenv("FAKE_SOVEREIGN_REGISTRY_MODE", "true")
    assert get_fake_sovereign_registry_mode() is True

    monkeypatch.setenv("FAKE_SOVEREIGN_REGISTRY_MODE", "false")
    assert get_fake_sovereign_registry_mode() is False

    monkeypatch.setenv("FAKE_SOVEREIGN_REGISTRY_MODE", "invalid")
    with pytest.raises(ServiceConfigurationError, match="FAKE_SOVEREIGN_REGISTRY_MODE"):
        get_fake_sovereign_registry_mode()
