"""Interactive End-to-End Zero-Trust Sandbox Webapp Launcher.

Starts the local FastAPI ASGI server with offline mock sovereign AI/DPI blocks and an
in-memory (or user-specified) SQLite relational audit ledger, exposing the 3-pane
End-to-End Sandbox UI at `/sandbox` alongside Swagger OpenAPI docs at `/docs`.

Usage:
    PYTHONPATH=. .venv/bin/python scripts/run_e2e_webapp.py
    PYTHONPATH=. .venv/bin/python scripts/run_e2e_webapp.py --port 8080
"""

from __future__ import annotations

import argparse
import os
import socket
from typing import Final
from urllib.parse import urlsplit

import uvicorn

from src.config.service_settings import get_sandbox_strict_registry_mode
from src.public_agent import create_public_agent_http_app
from src.services.ai.bhashini_service import (
    BhashiniRuntimePreflight,
    inspect_bhashini_runtime_preflight,
)
from src.services.ai.slm_extractor import SlmRuntimePreflight, inspect_slm_runtime_preflight
from src.services.dpi.scheme_policy_service import (
    SchemePolicyRuntimePreflight,
    inspect_scheme_policy_runtime_preflight,
)

SANDBOX_PEPPER_SECRET: Final[str] = "sovereign_karnal_pilot_hmac_pepper_2026_secret_key"  # noqa: S105
DEFAULT_HOST: Final[str] = "127.0.0.1"
DEFAULT_PORT: Final[int] = 8000
DEFAULT_DATABASE_URL: Final[str] = "sqlite:///:memory:"
BANNER_WIDTH: Final[int] = 84
PREFLIGHT_PROBE_TIMEOUT_SECONDS: Final[float] = 1.0
DEFAULT_HTTP_PORT: Final[int] = 80
DEFAULT_HTTPS_PORT: Final[int] = 443


def _build_argument_parser() -> argparse.ArgumentParser:
    """Constructs the command-line argument parser for the sandbox webapp launcher."""
    parser = argparse.ArgumentParser(
        description="Launch the AgriStack DBT Core 4-Layer Zero-Trust E2E Sandbox Webapp."
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Network bind address (default: {DEFAULT_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"TCP listen port (default: {DEFAULT_PORT}).",
    )
    parser.add_argument(
        "--database-url",
        default=DEFAULT_DATABASE_URL,
        help=f"SQLAlchemy database URL (default: {DEFAULT_DATABASE_URL}).",
    )
    parser.add_argument(
        "--whatsapp-secret",
        default=None,
        help="Optional WhatsApp HMAC secret to enforce X-Hub-Signature-256 verification.",
    )
    parser.add_argument(
        "--bearer-token",
        default=None,
        help="Optional Carrier Bearer token to enforce Authorization header verification.",
    )
    parser.add_argument(
        "--slm-timeout",
        type=float,
        default=None,
        help=(
            "Optional live SLM request timeout in seconds (overrides SLM_TIMEOUT_SECONDS; "
            "recommended 10-15s for local workstation models)."
        ),
    )
    parser.add_argument(
        "--skip-slm-probe",
        action="store_true",
        help="Skip the startup TCP reachability probe when live SLM mode is configured.",
    )
    parser.add_argument(
        "--live-bhashini",
        action="store_true",
        help=(
            "Opt into live BHASHINI ULCA ASR/NMT/TTS inference (requires non-placeholder "
            "BHASHINI_API_ENDPOINT and BHASHINI_API_KEY)."
        ),
    )
    parser.add_argument(
        "--bhashini-timeout",
        type=float,
        default=None,
        help="Optional live BHASHINI HTTP timeout in seconds (overrides BHASHINI_TIMEOUT_SECONDS).",
    )
    parser.add_argument(
        "--skip-bhashini-probe",
        action="store_true",
        help="Skip the startup TCP reachability probe when live BHASHINI mode is enabled.",
    )
    parser.add_argument(
        "--live-dhara",
        action="store_true",
        help=(
            "Opt into live Data DHARA MCP scheme policy verification (requires "
            "SCHEME_POLICY_API_ENDPOINT or --dhara-endpoint)."
        ),
    )
    parser.add_argument(
        "--dhara-endpoint",
        default=None,
        help="Optional live Data DHARA base URL (e.g., http://127.0.0.1:8010).",
    )
    parser.add_argument(
        "--dhara-dataset-id",
        default=None,
        help="Optional published Data DHARA dataset ID overriding active-season lookup.",
    )
    parser.add_argument(
        "--dhara-timeout",
        type=float,
        default=None,
        help="Optional live Data DHARA HTTP timeout in seconds.",
    )
    parser.add_argument(
        "--skip-dhara-probe",
        action="store_true",
        help="Skip the startup TCP reachability probe when live Data DHARA mode is enabled.",
    )
    parser.add_argument(
        "--permissive-mock-registry",
        action="store_true",
        help="Disable strict seeded AgriStack mock registry mode and allow arbitrary survey IDs.",
    )
    return parser


def _configure_sandbox_environment(  # noqa: PLR0913
    *,
    slm_timeout: float | None = None,
    permissive_mock_registry: bool = False,
    live_bhashini: bool = False,
    bhashini_timeout: float | None = None,
    live_dhara: bool = False,
    dhara_endpoint: str | None = None,
    dhara_dataset_id: str | None = None,
    dhara_timeout: float | None = None,
) -> None:
    """Configures local sandbox environment defaults when variables are not already set."""
    os.environ.setdefault("AGRISTACK_PEPPER_SECRET", SANDBOX_PEPPER_SECRET)
    os.environ.setdefault("RATE_LIMIT_PER_MINUTE", "120")
    os.environ.setdefault("RATE_LIMIT_CAPACITY", "40")
    os.environ.setdefault("ENVIRONMENT", "development")
    os.environ.setdefault("SERVICE_RUNTIME_MODE", "MOCK")
    os.environ.setdefault("SANDBOX_ASYNC_SETTLEMENT", "true")
    if permissive_mock_registry:
        os.environ["SANDBOX_STRICT_REGISTRY_MODE"] = "false"
    else:
        os.environ.setdefault("SANDBOX_STRICT_REGISTRY_MODE", "true")
    if slm_timeout is not None:
        os.environ["SLM_TIMEOUT_SECONDS"] = str(slm_timeout)
    if live_bhashini:
        os.environ["ENABLE_LIVE_BHASHINI"] = "true"
    if bhashini_timeout is not None:
        os.environ["BHASHINI_TIMEOUT_SECONDS"] = str(bhashini_timeout)
    if live_dhara:
        os.environ["ENABLE_LIVE_DHARA"] = "true"
    if dhara_endpoint is not None:
        os.environ["SCHEME_POLICY_API_ENDPOINT"] = dhara_endpoint.strip()
    if dhara_dataset_id is not None:
        os.environ["SCHEME_POLICY_DATASET_ID"] = dhara_dataset_id.strip()
    if dhara_timeout is not None:
        os.environ["SCHEME_POLICY_TIMEOUT_SECONDS"] = str(dhara_timeout)


def _probe_slm_endpoint_reachability(
    endpoint_url: str,
    *,
    probe_timeout_seconds: float = PREFLIGHT_PROBE_TIMEOUT_SECONDS,
) -> tuple[bool, str]:
    """Performs a lightweight TCP connect check against the configured live SLM endpoint."""
    parsed_url = urlsplit(endpoint_url)
    target_host = parsed_url.hostname
    if not target_host:
        return False, "UNREACHABLE (invalid endpoint hostname)"

    default_port = DEFAULT_HTTPS_PORT if parsed_url.scheme.lower() == "https" else DEFAULT_HTTP_PORT
    target_port = parsed_url.port or default_port
    try:
        with socket.create_connection((target_host, target_port), timeout=probe_timeout_seconds):
            return True, f"REACHABLE ({target_host}:{target_port})"
    except OSError as error:
        return (
            False,
            f"UNREACHABLE ({target_host}:{target_port} — {error}; start local SLM before claims)",
        )


def _print_dhara_preflight_lines(
    dhara_preflight: SchemePolicyRuntimePreflight | None,
    dhara_connectivity_status: str | None,
) -> None:
    """Prints Data DHARA MCP scheme policy preflight status lines."""
    if dhara_preflight is None:
        return
    if dhara_preflight.mode == "LIVE":
        dataset_label = dhara_preflight.dataset_id or "auto-season"
        print(
            "  Data DHARA Policy MCP      : LIVE "
            f"(dataset={dataset_label}, timeout={dhara_preflight.timeout_seconds:g}s)"
        )
        print(f"  Data DHARA MCP Endpoint    : {dhara_preflight.endpoint_url}/mcp")
        print(
            f"  Data DHARA Auth / Policy   : {dhara_preflight.auth_mode} | "
            f"{dhara_preflight.activation_policy}"
        )
        if dhara_connectivity_status is not None:
            print(f"  Data DHARA Connectivity    : {dhara_connectivity_status}")
        return
    print(
        "  Data DHARA Policy MCP      : FAKE (offline gazette store; pass --live-dhara "
        "or ENABLE_LIVE_DHARA=true for live /mcp)"
    )


def _print_startup_banner(  # noqa: PLR0913
    *,
    host: str,
    port: int,
    database_url: str,
    slm_preflight: SlmRuntimePreflight,
    slm_connectivity_status: str | None = None,
    bhashini_preflight: BhashiniRuntimePreflight | None = None,
    bhashini_connectivity_status: str | None = None,
    dhara_preflight: SchemePolicyRuntimePreflight | None = None,
    dhara_connectivity_status: str | None = None,
) -> None:
    """Prints clickable local URLs and SLM + BHASHINI + Data DHARA preflight status."""
    base_url = f"http://{host}:{port}"
    print(f"\n{'=' * BANNER_WIDTH}")
    print("  AGRISTACK DBT CORE — CITIZEN MULTICHANNEL EXPERIENCE WEBAPP")
    print(f"{'=' * BANNER_WIDTH}")
    print(f"  Citizen Multichannel App   : {base_url}/  (also at {base_url}/sandbox)")
    print(f"  Record Lifecycle Debugger  : {base_url}/debugger")
    print(f"  Swagger OpenAPI Reference  : {base_url}/docs")
    print(f"  Container Readiness Probe  : {base_url}/readyz  (liveness: {base_url}/healthz)")
    print(f"  Relational Audit Ledger    : {database_url}")
    slm_strict_label = (
        "STRICT_SLM_INTAKE" if get_sandbox_strict_registry_mode() else "PERMISSIVE_SLM_INTAKE"
    )
    registry_mode_label = (
        "FAKE SOVEREIGN REGISTRIES "
        f"(Farmer, Owner-Bound Land, DCS+WINDS >=33%, Policy, Bank; {slm_strict_label})"
    )
    print(f"  AgriStack Demo Registry    : {registry_mode_label}")
    if slm_preflight.mode == "LIVE":
        model_label = slm_preflight.model_name or "rpc-default"
        print(
            f"  SLM Extraction Runtime     : LIVE (model={model_label}, "
            f"timeout={slm_preflight.timeout_seconds:g}s)"
        )
        print(f"  SLM Inference Endpoint     : {slm_preflight.endpoint_url}")
        print(f"  SLM Residency Policy       : {slm_preflight.residency_policy}")
        if slm_connectivity_status is not None:
            print(f"  SLM Connectivity Preflight : {slm_connectivity_status}")
    else:
        print(
            "  SLM Extraction Runtime     : MOCK (offline parser; set SLM_API_ENDPOINT + "
            "SLM_API_KEY + SLM_MODEL_NAME for live)"
        )
        print(f"  SLM Residency Policy       : {slm_preflight.residency_policy}")
    if bhashini_preflight is not None:
        if bhashini_preflight.mode == "LIVE":
            print(
                "  BHASHINI Speech Runtime    : LIVE "
                f"(timeout={bhashini_preflight.timeout_seconds:g}s, "
                f"asr={bhashini_preflight.asr_service_ids[0]})"
            )
            print(f"  BHASHINI ULCA Endpoint     : {bhashini_preflight.endpoint_url}")
            print(f"  BHASHINI Activation Policy : {bhashini_preflight.activation_policy}")
            if bhashini_connectivity_status is not None:
                print(f"  BHASHINI Connectivity      : {bhashini_connectivity_status}")
        else:
            print(
                "  BHASHINI Speech Runtime    : MOCK (offline simulator; pass --live-bhashini "
                "or ENABLE_LIVE_BHASHINI=true for live ULCA)"
            )
    _print_dhara_preflight_lines(dhara_preflight, dhara_connectivity_status)
    print(f"{'=' * BANNER_WIDTH}\n")


def launch_e2e_webapp() -> None:
    """Parses CLI flags, validates SLM + BHASHINI + Data DHARA preflight, and starts Uvicorn."""
    argument_parser = _build_argument_parser()
    parsed_arguments = argument_parser.parse_args()

    _configure_sandbox_environment(
        slm_timeout=parsed_arguments.slm_timeout,
        permissive_mock_registry=parsed_arguments.permissive_mock_registry,
        live_bhashini=parsed_arguments.live_bhashini,
        bhashini_timeout=parsed_arguments.bhashini_timeout,
        live_dhara=parsed_arguments.live_dhara,
        dhara_endpoint=parsed_arguments.dhara_endpoint,
        dhara_dataset_id=parsed_arguments.dhara_dataset_id,
        dhara_timeout=parsed_arguments.dhara_timeout,
    )
    slm_preflight = inspect_slm_runtime_preflight()
    slm_connectivity_status: str | None = None
    if slm_preflight.mode == "LIVE" and slm_preflight.endpoint_url:
        if parsed_arguments.skip_slm_probe:
            slm_connectivity_status = "SKIPPED (--skip-slm-probe)"
        else:
            _, slm_connectivity_status = _probe_slm_endpoint_reachability(
                slm_preflight.endpoint_url
            )

    bhashini_preflight = inspect_bhashini_runtime_preflight()
    bhashini_connectivity_status: str | None = None
    if bhashini_preflight.mode == "LIVE" and bhashini_preflight.endpoint_url:
        if parsed_arguments.skip_bhashini_probe:
            bhashini_connectivity_status = "SKIPPED (--skip-bhashini-probe)"
        else:
            _, bhashini_connectivity_status = _probe_slm_endpoint_reachability(
                bhashini_preflight.endpoint_url
            )

    dhara_preflight = inspect_scheme_policy_runtime_preflight()
    dhara_connectivity_status: str | None = None
    if dhara_preflight.mode == "LIVE" and dhara_preflight.endpoint_url:
        if parsed_arguments.skip_dhara_probe:
            dhara_connectivity_status = "SKIPPED (--skip-dhara-probe)"
        else:
            _, dhara_connectivity_status = _probe_slm_endpoint_reachability(
                dhara_preflight.endpoint_url
            )

    fastapi_app = create_public_agent_http_app(
        whatsapp_app_secret=parsed_arguments.whatsapp_secret,
        carrier_bearer_token=parsed_arguments.bearer_token,
        database_url=parsed_arguments.database_url,
        enable_sandbox_ui=True,
    )
    _print_startup_banner(
        host=parsed_arguments.host,
        port=parsed_arguments.port,
        database_url=parsed_arguments.database_url,
        slm_preflight=slm_preflight,
        slm_connectivity_status=slm_connectivity_status,
        bhashini_preflight=bhashini_preflight,
        bhashini_connectivity_status=bhashini_connectivity_status,
        dhara_preflight=dhara_preflight,
        dhara_connectivity_status=dhara_connectivity_status,
    )
    uvicorn.run(
        fastapi_app,
        host=parsed_arguments.host,
        port=parsed_arguments.port,
    )


if __name__ == "__main__":
    launch_e2e_webapp()
