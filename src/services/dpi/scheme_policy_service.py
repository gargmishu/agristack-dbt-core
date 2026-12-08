"""Authoritative DPI Registry: Scheme Policy & Calamity Notification Service (Data DHARA MCP).

Connects to harmonized NMDS 2.0 scheme policy catalogues via Data DHARA's stateless
Streamable HTTP Model Context Protocol (MCP) endpoint (`POST /mcp`) using JSON-RPC 2.0
(`initialize`, `tools/list`, and `tools/call` for `search_datasets`, `get_metadata`,
and `get_table`) to verify whether a district and crop variety are covered under active
calamity relief and subsidy Government Resolutions (GRs).

Wire-protocol guarantees verified against upstream `Project-Dhara/Dhara`:
- Sends `Accept: application/json, text/event-stream` on every `/mcp` POST (required by
  FastMCP Streamable HTTP ASGI handlers to avoid HTTP 406 rejections).
- Supports both `application/json` and `text/event-stream` SSE response frames.
- Supports all three upstream DHARA auth modes: open local demos (`MCP_HTTP_AUTH=off`
  on loopback only in non-production), static bearer tokens (`MCP_HTTP_AUTH=token`),
  and Console Bearer JWTs (`MCP_HTTP_AUTH=jwt`).
- Normalizes regional vernacular districts/crops before querying LGD-harmonized tables
  and fails closed on inactive/expired GR rows or schema violations.

In production environments, LiveSchemePolicyService enforces live HTTPS communication with
strict fail-fast configuration and fail-closed error handling (no fake fallback).
In non-production, LiveSchemePolicyService activates when explicitly opted in via
`ENABLE_LIVE_DHARA=true` (or direct endpoint arguments); otherwise FakeSchemePolicyService
evaluates active relief gazettes backed by FakeSovereignRegistryStore.

See: decisions/step2.0_canonical_domain_schemas.md (Section 4.3)
See: decisions/step2.3_governance_flows_and_state_transitions.md
See: decisions/step3.7_live_service_integration.md
See: docs/data_dhara_integration_guide.md
See: roadmap.md (Phase 3 Step 3.1 Service Abstractions)
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Final, Protocol, Self
from urllib.parse import urlsplit

from httpx import AsyncClient

from src.config.service_settings import (
    DEFAULT_SCHEME_POLICY_TIMEOUT_SECONDS,
    get_active_crop_season,
    get_enable_live_dhara,
    get_scheme_policy_api_key,
    get_scheme_policy_dataset_id,
    get_scheme_policy_endpoint,
    get_scheme_policy_timeout_seconds,
    is_production,
)
from src.domain.taxonomy import canonicalize_crop_key, canonicalize_district_key
from src.errors.service_errors import ServiceConfigurationError, ServiceResponsePayloadError
from src.services.dpi.fake_sovereign_registry import (
    FakeSchemePolicyService,
    FakeSovereignRegistryStore,
)
from src.services.http_transport import (
    ServiceHttpTransport,
    ServiceTransportConfig,
    get_shared_http_client,
)

logger = logging.getLogger(__name__)

__all__ = [
    "LiveSchemePolicyService",
    "SchemePolicyRuntimePreflight",
    "SchemePolicyService",
    "create_scheme_policy_service",
    "inspect_scheme_policy_runtime_preflight",
]

_DEFAULT_DPI_TIMEOUT_SECONDS: Final[float] = DEFAULT_SCHEME_POLICY_TIMEOUT_SECONDS
_MCP_ENDPOINT_PATH: Final[str] = "/mcp"
_JSONRPC_VERSION: Final[str] = "2.0"
_MCP_PROTOCOL_VERSION: Final[str] = "2025-03-26"
_MCP_INITIALIZE_METHOD: Final[str] = "initialize"
_MCP_TOOLS_LIST_METHOD: Final[str] = "tools/list"
_MCP_TOOLS_CALL_METHOD: Final[str] = "tools/call"
_MCP_TOOL_SEARCH_DATASETS: Final[str] = "search_datasets"
_MCP_TOOL_GET_METADATA: Final[str] = "get_metadata"
_MCP_TOOL_GET_TABLE: Final[str] = "get_table"
_MCP_STREAMABLE_HTTP_HEADERS: Final[dict[str, str]] = {
    "Accept": "application/json, text/event-stream",
}
_PLACEHOLDER_KEY_PREFIX: Final[str] = "mock_"
_LOOPBACK_HOSTS: Final[frozenset[str]] = frozenset({"127.0.0.1", "localhost", "::1"})
_INACTIVE_STATUS_VALUES: Final[frozenset[str]] = frozenset(
    {"INACTIVE", "EXPIRED", "REVOKED", "CLOSED", "SUSPENDED", "FALSE", "0", "NO", "DISABLED"}
)
_CROP_LIST_SPLIT_PATTERN: Final[re.Pattern[str]] = re.compile(r"[,;/|]+")


@dataclass(frozen=True, slots=True)
class SchemePolicyRuntimePreflight:
    """Resolved runtime preflight summary for Data DHARA MCP scheme policy verification."""

    mode: str
    endpoint_url: str | None
    dataset_id: str | None
    timeout_seconds: float
    auth_mode: str
    activation_policy: str


class SchemePolicyService(Protocol):
    """Protocol contract for machine-readable scheme policy and calamity coverage verification."""

    async def verify_scheme_policy_coverage(
        self,
        district: str,
        crop_name: str,
        active_season: str | None = None,
    ) -> bool:
        """Queries harmonized scheme policy metadata to verify district and crop coverage."""
        ...


class LiveSchemePolicyService:
    """Production live client executing MCP JSON-RPC 2.0 calls to Data DHARA (`/mcp`).

    Communicates with Data DHARA's stateless Streamable HTTP MCP server (`POST /mcp`)
    using tools `search_datasets`, `get_metadata`, and `get_table`. Sends the mandatory
    FastMCP `Accept: application/json, text/event-stream` header, normalizes vernacular
    district and crop names prior to querying, and fails closed on upstream errors or
    inactive policy notifications.
    """

    def __init__(  # noqa: PLR0913
        self,
        endpoint_url: str,
        api_key: str,
        http_client: AsyncClient,
        timeout_seconds: float = _DEFAULT_DPI_TIMEOUT_SECONDS,
        *,
        dataset_id: str | None = None,
        allow_open_loopback_auth: bool = False,
    ) -> None:
        """Initializes live scheme policy MCP client with transport and optional dataset ID."""
        cleaned_endpoint = endpoint_url.strip() if endpoint_url else ""
        cleaned_key = api_key.strip() if api_key else ""
        allow_empty_key = (
            allow_open_loopback_auth
            and not is_production()
            and _is_loopback_endpoint(cleaned_endpoint)
        )
        self._transport = ServiceHttpTransport(
            http_client=http_client,
            api_key=cleaned_key,
            config=ServiceTransportConfig(
                service_name="scheme_policy",
                service_title="Scheme Policy Metadata",
                timeout_seconds=timeout_seconds,
                allow_empty_api_key=allow_empty_key,
            ),
            base_url=cleaned_endpoint,
        )
        cleaned_dataset = dataset_id.strip() if dataset_id else ""
        self._dataset_id: str | None = cleaned_dataset or None

    @classmethod
    def from_env(  # noqa: PLR0913
        cls,
        endpoint_url: str | None = None,
        api_key: str | None = None,
        http_client: AsyncClient | None = None,
        timeout_seconds: float | None = None,
        *,
        dataset_id: str | None = None,
        allow_open_loopback_auth: bool = False,
    ) -> Self:
        """Factory constructor building live instance from environment settings or overrides."""
        resolved_endpoint = endpoint_url or get_scheme_policy_endpoint() or ""
        resolved_key = api_key if api_key is not None else (get_scheme_policy_api_key() or "")
        resolved_timeout = (
            timeout_seconds if timeout_seconds is not None else get_scheme_policy_timeout_seconds()
        )
        resolved_dataset = dataset_id if dataset_id is not None else get_scheme_policy_dataset_id()
        return cls(
            endpoint_url=resolved_endpoint,
            api_key=resolved_key,
            http_client=http_client or get_shared_http_client(),
            timeout_seconds=resolved_timeout,
            dataset_id=resolved_dataset,
            allow_open_loopback_auth=allow_open_loopback_auth,
        )

    # -------------------------------------------------------------------------
    # Primary Public Workflow Entrypoints
    # -------------------------------------------------------------------------

    async def initialize_mcp_session(self) -> dict[str, Any]:
        """Performs an MCP JSON-RPC 2.0 `initialize` handshake against `/mcp`."""
        return await self._post_mcp_rpc(
            method=_MCP_INITIALIZE_METHOD,
            rpc_id="dhara-initialize",
            params={
                "protocolVersion": _MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "agristack-dbt-core", "version": "0.1.0"},
            },
            context_label="initialize",
        )

    async def list_mcp_tools(self) -> list[str]:
        """Lists published MCP tool names exposed by the connected Data DHARA endpoint."""
        result = await self._post_mcp_rpc(
            method=_MCP_TOOLS_LIST_METHOD,
            rpc_id="dhara-tools-list",
            params={},
            context_label="tools/list",
        )
        raw_tools = result.get("tools")
        if not isinstance(raw_tools, list):
            target_url = self._transport.resolve_url(_MCP_ENDPOINT_PATH)
            raise ServiceResponsePayloadError(
                f"Live scheme policy tools/list returned invalid schema from {target_url}.",
                service_name="scheme_policy",
            )
        return [
            str(tool["name"])
            for tool in raw_tools
            if isinstance(tool, dict) and isinstance(tool.get("name"), str)
        ]

    async def verify_scheme_policy_coverage(
        self,
        district: str,
        crop_name: str,
        active_season: str | None = None,
    ) -> bool:
        """Verifies whether a district and crop are covered under active scheme policy rules."""
        resolved_season = get_active_crop_season() if active_season is None else active_season
        query_district = _resolve_query_district(district)
        target_dataset_id = self._dataset_id or resolved_season
        logger.info(
            "Live querying Data DHARA MCP scheme policy coverage for "
            "district=%s crop=%s season=%s dataset=%s",
            query_district,
            crop_name,
            resolved_season,
            target_dataset_id,
        )

        table_payload = await self._fetch_policy_table_for_district(
            dataset_id=target_dataset_id,
            district_value=query_district,
            resolved_season=resolved_season,
        )
        if table_payload is None:
            return False

        return self._evaluate_policy_coverage(
            table_payload,
            district=district,
            crop_name=crop_name,
            resolved_season=resolved_season,
        )

    async def search_datasets(
        self,
        query: str = "",
        metadata_id: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Searches published NMDS 2.0 datasets via Data DHARA's `search_datasets` MCP tool."""
        return await self._call_mcp_tool(
            tool_name=_MCP_TOOL_SEARCH_DATASETS,
            arguments={
                "q": query,
                "metadata_id": metadata_id,
                "limit": limit,
                "offset": offset,
            },
            context_label=query or metadata_id or "all_datasets",
        )

    async def get_metadata(self, dataset_id: str) -> dict[str, Any]:
        """Retrieves NMDS 2.0 metadata and classifications via Data DHARA's `get_metadata` tool."""
        return await self._call_mcp_tool(
            tool_name=_MCP_TOOL_GET_METADATA,
            arguments={"dataset_id": dataset_id},
            context_label=dataset_id,
        )

    async def get_table(  # noqa: PLR0913
        self,
        dataset_id: str,
        *,
        column: str = "",
        equals: str = "",
        contains: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Queries harmonized dataset rows via Data DHARA's `get_table` MCP tool."""
        return await self._call_mcp_tool(
            tool_name=_MCP_TOOL_GET_TABLE,
            arguments={
                "dataset_id": dataset_id,
                "limit": limit,
                "offset": offset,
                "column": column,
                "equals": equals,
                "contains": contains,
            },
            context_label=f"{dataset_id}:{column}={equals or contains}",
        )

    # -------------------------------------------------------------------------
    # Private Helper Routines
    # -------------------------------------------------------------------------

    async def _fetch_policy_table_for_district(
        self,
        *,
        dataset_id: str,
        district_value: str,
        resolved_season: str,
    ) -> dict[str, Any] | None:
        """Fetches district rows with season auto-discovery and case-insensitive fallback."""
        table_payload = await self._call_mcp_tool(
            tool_name=_MCP_TOOL_GET_TABLE,
            arguments={
                "dataset_id": dataset_id,
                "limit": 100,
                "offset": 0,
                "column": "district",
                "equals": district_value,
                "contains": "",
            },
            context_label=f"{dataset_id}:district={district_value}",
            allow_not_found_error=True,
        )
        effective_dataset_id = dataset_id

        if table_payload.get("error") == "not_found":
            discovered_dataset_id = await self._discover_season_dataset_id(resolved_season)
            if discovered_dataset_id is None:
                logger.info(
                    "Data DHARA catalogue has no published dataset matching season=%s",
                    resolved_season,
                )
                return None
            effective_dataset_id = discovered_dataset_id
            table_payload = await self.get_table(
                dataset_id=effective_dataset_id,
                column="district",
                equals=district_value,
            )

        rows = table_payload.get("rows")
        if (
            "is_policy_covered" not in table_payload
            and isinstance(rows, list)
            and not rows
            and district_value
        ):
            table_payload = await self.get_table(
                dataset_id=effective_dataset_id,
                column="district",
                equals="",
                contains=district_value,
            )
        return table_payload

    async def _discover_season_dataset_id(self, resolved_season: str) -> str | None:
        """Searches Data DHARA catalogue for a dataset ID matching the active season."""
        search_payload = await self.search_datasets(query=resolved_season, limit=10)
        datasets = search_payload.get("datasets")
        if not isinstance(datasets, list):
            return None
        for dataset_entry in datasets:
            if not isinstance(dataset_entry, dict):
                continue
            candidate_id = dataset_entry.get("id") or dataset_entry.get("dataset_id")
            if isinstance(candidate_id, str) and candidate_id.strip():
                return candidate_id.strip()
        return None

    async def _post_mcp_rpc(
        self,
        *,
        method: str,
        rpc_id: str,
        params: dict[str, Any],
        context_label: str,
        allow_not_found_error: bool = False,
    ) -> dict[str, Any]:
        """Executes a JSON-RPC 2.0 POST against Data DHARA's `/mcp` endpoint."""
        rpc_payload: dict[str, Any] = {
            "jsonrpc": _JSONRPC_VERSION,
            "id": rpc_id,
            "method": method,
            "params": params,
        }
        response_data = await self._transport.post_json(
            _MCP_ENDPOINT_PATH,
            payload=rpc_payload,
            context_label=context_label,
            extra_headers=_MCP_STREAMABLE_HTTP_HEADERS,
        )
        return self._unwrap_mcp_response(
            response_data,
            allow_not_found_error=allow_not_found_error,
        )

    async def _call_mcp_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        context_label: str,
        *,
        allow_not_found_error: bool = False,
    ) -> dict[str, Any]:
        """Executes a JSON-RPC 2.0 `tools/call` POST against `/mcp`."""
        return await self._post_mcp_rpc(
            method=_MCP_TOOLS_CALL_METHOD,
            rpc_id=f"dhara-{tool_name}",
            params={"name": tool_name, "arguments": arguments},
            context_label=context_label,
            allow_not_found_error=allow_not_found_error,
        )

    def _unwrap_mcp_response(
        self,
        response_data: dict[str, Any],
        *,
        allow_not_found_error: bool = False,
    ) -> dict[str, Any]:
        """Unwraps FastMCP JSON-RPC 2.0 `result.content[0].text` or direct result dicts."""
        target_url = self._transport.resolve_url(_MCP_ENDPOINT_PATH)
        if "error" in response_data:
            raise ServiceResponsePayloadError(
                f"Live scheme policy MCP check returned error payload from {target_url}.",
                service_name="scheme_policy",
            )

        result = response_data.get("result", response_data)
        if not isinstance(result, dict):
            raise ServiceResponsePayloadError(
                f"Live scheme policy check returned invalid schema from {target_url}.",
                service_name="scheme_policy",
            )

        if result.get("isError") is True:
            raise ServiceResponsePayloadError(
                f"Live scheme policy MCP tool execution failed from {target_url}.",
                service_name="scheme_policy",
            )

        content = result.get("content")
        if isinstance(content, list) and content:
            first_block = content[0]
            if isinstance(first_block, dict) and isinstance(first_block.get("text"), str):
                try:
                    parsed = json.loads(first_block["text"])
                except json.JSONDecodeError as error:
                    raise ServiceResponsePayloadError(
                        f"Live scheme policy MCP text block is not valid JSON from {target_url}.",
                        service_name="scheme_policy",
                    ) from error
                if isinstance(parsed, dict) and (
                    "error" not in parsed
                    or (allow_not_found_error and parsed.get("error") == "not_found")
                ):
                    return parsed
                raise ServiceResponsePayloadError(
                    f"Live scheme policy check returned invalid schema from {target_url}.",
                    service_name="scheme_policy",
                )

        return result

    def _evaluate_policy_coverage(
        self,
        table_payload: dict[str, Any],
        *,
        district: str,
        crop_name: str,
        resolved_season: str,
    ) -> bool:
        """Evaluates whether returned Data DHARA table rows cover the claimed district and crop."""
        if "is_policy_covered" in table_payload:
            return _coerce_policy_boolean(table_payload["is_policy_covered"])

        rows = table_payload.get("rows")
        if isinstance(rows, list):
            target_district_key = canonicalize_district_key(district)
            target_crop_key = canonicalize_crop_key(crop_name)
            target_season_key = resolved_season.strip().upper()
            for row in rows:
                if not isinstance(row, dict):
                    continue
                row_data = row.get("data", row)
                if not isinstance(row_data, dict):
                    continue
                if not _row_matches_district(row_data, target_district_key):
                    continue
                if not _row_matches_season(row_data, target_season_key):
                    continue
                if not _row_matches_crop(row_data, target_crop_key):
                    continue
                return _row_is_policy_active(row_data)
            return False

        target_url = self._transport.resolve_url(_MCP_ENDPOINT_PATH)
        raise ServiceResponsePayloadError(
            f"Live scheme policy check returned invalid schema from {target_url}.",
            service_name="scheme_policy",
        )


def inspect_scheme_policy_runtime_preflight(
    endpoint_url: str | None = None,
    api_key: str | None = None,
    *,
    dataset_id: str | None = None,
    timeout_seconds: float | None = None,
    require_live: bool | None = None,
) -> SchemePolicyRuntimePreflight:
    """Inspects effective Data DHARA MCP activation mode, auth posture, and dataset override."""
    resolved_timeout = (
        timeout_seconds if timeout_seconds is not None else get_scheme_policy_timeout_seconds()
    )
    resolved_dataset = dataset_id if dataset_id is not None else get_scheme_policy_dataset_id()
    resolved_endpoint = (
        endpoint_url.strip() if endpoint_url is not None else (get_scheme_policy_endpoint() or "")
    )
    resolved_key = api_key.strip() if api_key is not None else (get_scheme_policy_api_key() or "")
    must_be_live = is_production() if require_live is None else require_live

    if must_be_live:
        _validate_live_dhara_credentials(
            endpoint_url=resolved_endpoint,
            api_key=resolved_key,
            allow_open_loopback_auth=False,
        )
        return SchemePolicyRuntimePreflight(
            mode="LIVE",
            endpoint_url=resolved_endpoint,
            dataset_id=resolved_dataset,
            timeout_seconds=resolved_timeout,
            auth_mode="BEARER_TOKEN",
            activation_policy="PRODUCTION_MANDATORY_LIVE",
        )

    explicit_live = bool(endpoint_url) and (
        bool(api_key) or _is_loopback_endpoint(resolved_endpoint)
    )
    opt_in_live = get_enable_live_dhara()
    if explicit_live or opt_in_live:
        _validate_live_dhara_credentials(
            endpoint_url=resolved_endpoint,
            api_key=resolved_key,
            allow_open_loopback_auth=True,
        )
        auth_mode = "BEARER_TOKEN" if resolved_key else "OPEN_LOOPBACK (MCP_HTTP_AUTH=off)"
        policy_label = (
            "EXPLICIT_LIVE_PARAMETERS" if explicit_live else "SANDBOX_OPT_IN (ENABLE_LIVE_DHARA)"
        )
        return SchemePolicyRuntimePreflight(
            mode="LIVE",
            endpoint_url=resolved_endpoint,
            dataset_id=resolved_dataset,
            timeout_seconds=resolved_timeout,
            auth_mode=auth_mode,
            activation_policy=policy_label,
        )

    return SchemePolicyRuntimePreflight(
        mode="FAKE",
        endpoint_url=None,
        dataset_id=resolved_dataset,
        timeout_seconds=resolved_timeout,
        auth_mode="OFFLINE_FAKE_REGISTRY",
        activation_policy="OFFLINE_FAKE_DEFAULT",
    )


def create_scheme_policy_service(  # noqa: PLR0913
    endpoint_url: str | None = None,
    api_key: str | None = None,
    http_client: AsyncClient | None = None,
    timeout_seconds: float | None = None,
    require_live: bool | None = None,
    *,
    dataset_id: str | None = None,
    store: FakeSovereignRegistryStore | None = None,
) -> SchemePolicyService:
    """Factory creating appropriate scheme policy service implementation based on environment.

    Resolution follows a 4-tier precedence model:
    1. Mandatory Production: If require_live=True (or ENVIRONMENT='production' is set),
       constructs LiveSchemePolicyService via environment settings, failing fast if credentials
       are missing or placeholder `mock_*`.
    2. Explicit Parameters: If endpoint_url (with api_key or loopback open-mode endpoint) is
       provided directly as arguments, constructs LiveSchemePolicyService.
    3. Sandbox Live Opt-In: If ENABLE_LIVE_DHARA=true in non-production, constructs
       LiveSchemePolicyService using SCHEME_POLICY_API_ENDPOINT (with optional loopback open
       auth or non-placeholder SCHEME_POLICY_API_KEY).
    4. Offline Fake Registry: Otherwise returns stateful FakeSchemePolicyService backed by
       FakeSovereignRegistryStore.
    """
    preflight = inspect_scheme_policy_runtime_preflight(
        endpoint_url=endpoint_url,
        api_key=api_key,
        dataset_id=dataset_id,
        timeout_seconds=timeout_seconds,
        require_live=require_live,
    )
    if preflight.mode == "LIVE" and preflight.endpoint_url is not None:
        resolved_key = (
            api_key.strip() if api_key is not None else (get_scheme_policy_api_key() or "")
        )
        return LiveSchemePolicyService(
            endpoint_url=preflight.endpoint_url,
            api_key=resolved_key,
            http_client=http_client or get_shared_http_client(),
            timeout_seconds=preflight.timeout_seconds,
            dataset_id=preflight.dataset_id,
            allow_open_loopback_auth=not is_production(),
        )

    return FakeSchemePolicyService(store=store)


# -----------------------------------------------------------------------------
# Private Module Helpers (Strictly at Bottom)
# -----------------------------------------------------------------------------


def _is_loopback_endpoint(endpoint_url: str) -> bool:
    """Returns True when the endpoint URL targets a local loopback host."""
    hostname = (urlsplit(endpoint_url).hostname or "").strip().lower()
    return hostname in _LOOPBACK_HOSTS


def _is_placeholder_key(api_key: str) -> bool:
    """Returns True when an API key uses the development placeholder prefix."""
    return api_key.strip().lower().startswith(_PLACEHOLDER_KEY_PREFIX)


def _validate_live_dhara_credentials(
    *,
    endpoint_url: str,
    api_key: str,
    allow_open_loopback_auth: bool,
) -> None:
    """Validates Data DHARA endpoint and credentials before instantiating a live MCP client."""
    if not endpoint_url:
        raise ServiceConfigurationError(
            "Required environment variable 'SCHEME_POLICY_API_ENDPOINT' "
            "(Data DHARA MCP Endpoint URL) is missing or empty.",
            service_name="scheme_policy",
        )
    if _is_placeholder_key(api_key):
        raise ServiceConfigurationError(
            "Placeholder 'SCHEME_POLICY_API_KEY' ('mock_*') cannot be used with live Data DHARA "
            "MCP mode. Provide a real Bearer token/JWT, or leave SCHEME_POLICY_API_KEY blank "
            "only for local loopback open-mode demos (MCP_HTTP_AUTH=off).",
            service_name="scheme_policy",
        )
    if not api_key and not (allow_open_loopback_auth and _is_loopback_endpoint(endpoint_url)):
        raise ServiceConfigurationError(
            "Required environment variable 'SCHEME_POLICY_API_KEY' "
            "(Scheme Policy Metadata API Key) is missing or empty.",
            service_name="scheme_policy",
        )


def _resolve_query_district(raw_district: str) -> str:
    """Normalizes vernacular district names to canonical English labels for DHARA queries."""
    stripped = raw_district.strip()
    if not stripped:
        return ""
    canonical_key = canonicalize_district_key(stripped)
    if stripped.isascii() and stripped.lower() == canonical_key:
        return stripped
    return canonical_key.title()


def _coerce_policy_boolean(raw_value: Any) -> bool:
    """Coerces JSON boolean or string truthy/falsy flags returned in DHARA table cells."""
    if isinstance(raw_value, bool):
        return raw_value
    normalized = str(raw_value or "").strip().upper()
    return normalized not in _INACTIVE_STATUS_VALUES and bool(normalized)


def _row_matches_district(row_data: dict[str, Any], target_district_key: str) -> bool:
    """Verifies optional row district column matches the claimed canonical district."""
    raw_district = row_data.get("district") or row_data.get("district_name")
    if raw_district is None or not str(raw_district).strip():
        return True
    return canonicalize_district_key(str(raw_district)) == target_district_key


def _row_matches_season(row_data: dict[str, Any], target_season_key: str) -> bool:
    """Verifies optional row season column matches the active agricultural season."""
    raw_season = row_data.get("active_season") or row_data.get("season")
    if raw_season is None or not str(raw_season).strip():
        return True
    return str(raw_season).strip().upper() == target_season_key


def _row_matches_crop(row_data: dict[str, Any], target_crop_key: str) -> bool:
    """Checks single-crop or delimited multi-crop GR columns against canonical crop taxonomy."""
    single_crop_value = (
        row_data.get("crop_name")
        or row_data.get("crop")
        or row_data.get("notified_crop")
        or row_data.get("commodity")
    )
    if (
        single_crop_value is not None
        and str(single_crop_value).strip()
        and canonicalize_crop_key(str(single_crop_value)) == target_crop_key
    ):
        return True

    covered_crops_value = row_data.get("covered_crops")
    if isinstance(covered_crops_value, list):
        candidates = [str(item) for item in covered_crops_value]
    elif covered_crops_value is not None and str(covered_crops_value).strip():
        candidates = _CROP_LIST_SPLIT_PATTERN.split(str(covered_crops_value))
    else:
        candidates = []

    return any(
        canonicalize_crop_key(candidate) == target_crop_key
        for candidate in candidates
        if candidate.strip()
    )


def _row_is_policy_active(row_data: dict[str, Any]) -> bool:
    """Returns True when GR row status/eligibility flags are active (fails closed on inactive)."""
    for boolean_field in ("is_policy_covered", "eligible", "is_active"):
        if (
            boolean_field in row_data
            and row_data[boolean_field] is not None
            and not _coerce_policy_boolean(row_data[boolean_field])
        ):
            return False
    raw_status = row_data.get("status") or row_data.get("notification_status")
    return not (
        raw_status is not None
        and str(raw_status).strip()
        and str(raw_status).strip().upper() in _INACTIVE_STATUS_VALUES
    )
