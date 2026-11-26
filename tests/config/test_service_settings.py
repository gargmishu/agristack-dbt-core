"""Unit tests for external service settings, dynamic crop season, and fail-fast validators."""

from datetime import UTC, datetime

import pytest

from src.config.service_settings import (
    get_active_crop_season,
    get_agristack_api_key,
    get_agristack_dcs_api_key,
    get_agristack_dcs_endpoint,
    get_agristack_endpoint,
    get_bhashini_api_key,
    get_bhashini_endpoint,
    get_environment,
    get_identity_endpoint,
    get_openspp_endpoint,
    get_payment_endpoint,
    get_scheme_policy_api_key,
    get_scheme_policy_endpoint,
    get_slm_endpoint,
    get_slm_model_name,
    is_production,
)
from src.errors.service_errors import ServiceConfigurationError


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
