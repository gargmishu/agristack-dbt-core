"""Unit tests for the interactive E2E sandbox webapp launcher preflight and banner."""

import os
import socket
from typing import Final

import pytest
from scripts.run_e2e_webapp import (
    _configure_sandbox_environment,
    _print_startup_banner,
    _probe_slm_endpoint_reachability,
)

from src.services.ai.bhashini_service import BhashiniRuntimePreflight
from src.services.ai.slm_extractor import SlmRuntimePreflight
from src.services.dpi.scheme_policy_service import SchemePolicyRuntimePreflight

DEFAULT_TEST_PORT: Final[int] = 8000
CUSTOM_SANDBOX_TIMEOUT: Final[float] = 15.0


def test_configure_sandbox_environment_applies_slm_timeout_and_strict_registry_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    managed_env_keys = (
        "SLM_TIMEOUT_SECONDS",
        "SANDBOX_STRICT_REGISTRY_MODE",
        "SANDBOX_ASYNC_SETTLEMENT",
    )
    for env_key in managed_env_keys:
        monkeypatch.setenv(env_key, "")
        os.environ.pop(env_key, None)

    _configure_sandbox_environment(slm_timeout=CUSTOM_SANDBOX_TIMEOUT)

    assert os.environ["SLM_TIMEOUT_SECONDS"] == "15.0"
    assert os.environ["SANDBOX_STRICT_REGISTRY_MODE"] == "true"
    assert os.environ["SANDBOX_ASYNC_SETTLEMENT"] == "true"

    _configure_sandbox_environment(permissive_mock_registry=True)

    assert os.environ["SANDBOX_STRICT_REGISTRY_MODE"] == "false"


def test_probe_slm_endpoint_reachability_detects_live_and_closed_loopback_ports() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        open_port = listener.getsockname()[1]

        is_reachable, reachable_status = _probe_slm_endpoint_reachability(
            f"http://127.0.0.1:{open_port}/v1/chat/completions",
            probe_timeout_seconds=0.5,
        )

    assert is_reachable is True
    assert "REACHABLE" in reachable_status
    assert f"127.0.0.1:{open_port}" in reachable_status

    is_closed_reachable, unreachable_status = _probe_slm_endpoint_reachability(
        f"http://127.0.0.1:{open_port}/v1/chat/completions",
        probe_timeout_seconds=0.2,
    )

    assert is_closed_reachable is False
    assert "UNREACHABLE" in unreachable_status


def test_print_startup_banner_displays_live_and_mock_slm_preflight(
    capsys: pytest.CaptureFixture[str],
) -> None:
    live_preflight = SlmRuntimePreflight(
        mode="LIVE",
        endpoint_url="http://127.0.0.1:11434/v1/chat/completions",
        model_name="sovereign-indic-slm-7b",
        timeout_seconds=CUSTOM_SANDBOX_TIMEOUT,
        residency_policy="SOVEREIGN_LOOPBACK (Zero External Egress)",
    )

    _print_startup_banner(
        host="127.0.0.1",
        port=DEFAULT_TEST_PORT,
        database_url="sqlite:///:memory:",
        slm_preflight=live_preflight,
        slm_connectivity_status="REACHABLE (127.0.0.1:11434)",
    )
    live_output = capsys.readouterr().out

    assert "LIVE (model=sovereign-indic-slm-7b, timeout=15s)" in live_output
    assert "http://127.0.0.1:11434/v1/chat/completions" in live_output
    assert "SOVEREIGN_LOOPBACK" in live_output
    assert "REACHABLE (127.0.0.1:11434)" in live_output

    mock_preflight = SlmRuntimePreflight(
        mode="MOCK",
        endpoint_url=None,
        model_name=None,
        timeout_seconds=2.0,
        residency_policy="OFFLINE_HERMETIC (Zero Network Egress)",
    )

    _print_startup_banner(
        host="127.0.0.1",
        port=DEFAULT_TEST_PORT,
        database_url="sqlite:///:memory:",
        slm_preflight=mock_preflight,
    )
    mock_output = capsys.readouterr().out

    assert "MOCK (offline parser" in mock_output
    assert "OFFLINE_HERMETIC" in mock_output

    bhashini_live_preflight = BhashiniRuntimePreflight(
        mode="LIVE",
        endpoint_url="https://dhruva-api.bhashini.gov.in/services/inference/pipeline",
        timeout_seconds=10.0,
        asr_service_ids=("bhashini/bharatgen/asr",),
        nmt_service_ids=("bhashini/cdac-noida/nmt",),
        tts_service_ids=("bhashini/bodhan/indic-tts",),
        activation_policy="SANDBOX_OPT_IN (ENABLE_LIVE_BHASHINI=true)",
    )
    _print_startup_banner(
        host="127.0.0.1",
        port=DEFAULT_TEST_PORT,
        database_url="sqlite:///:memory:",
        slm_preflight=mock_preflight,
        bhashini_preflight=bhashini_live_preflight,
        bhashini_connectivity_status="REACHABLE (dhruva-api.bhashini.gov.in:443)",
    )
    bhashini_output = capsys.readouterr().out
    assert "BHASHINI Speech Runtime    : LIVE" in bhashini_output
    assert "SANDBOX_OPT_IN" in bhashini_output
    assert "REACHABLE (dhruva-api.bhashini.gov.in:443)" in bhashini_output

    dhara_live_preflight = SchemePolicyRuntimePreflight(
        mode="LIVE",
        endpoint_url="http://127.0.0.1:8010",
        dataset_id="mh_hr_pb_calamity_gr_kharif_2026",
        timeout_seconds=3.0,
        auth_mode="OPEN_LOOPBACK (MCP_HTTP_AUTH=off)",
        activation_policy="SANDBOX_OPT_IN (ENABLE_LIVE_DHARA)",
    )
    _print_startup_banner(
        host="127.0.0.1",
        port=DEFAULT_TEST_PORT,
        database_url="sqlite:///:memory:",
        slm_preflight=mock_preflight,
        dhara_preflight=dhara_live_preflight,
        dhara_connectivity_status="REACHABLE (127.0.0.1:8010)",
    )
    dhara_output = capsys.readouterr().out
    assert "Data DHARA Policy MCP      : LIVE" in dhara_output
    assert "http://127.0.0.1:8010/mcp" in dhara_output
    assert "REACHABLE (127.0.0.1:8010)" in dhara_output
