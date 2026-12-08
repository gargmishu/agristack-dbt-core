"""Live Data DHARA MCP Integration Verifier & Local Self-Test Harness.

Validates live wire-protocol compatibility between AgriStack DBT Core's Gate 3
SchemePolicyService client and any Data DHARA (`Project-Dhara/Dhara`) Streamable HTTP
`/mcp` server:
  1. JSON-RPC 2.0 `initialize` handshake (strict `Accept: application/json, text/event-stream`).
  2. `tools/list` verifying `["search_datasets", "get_metadata", "get_table"]`.
  3. `search_datasets` + `get_metadata` (NMDS 2.0 catalogue verification).
  4. `get_table` + `verify_scheme_policy_coverage()` across positive English, vernacular
     Devanagari (`नासिक` / `प्याज`), ineligible crop, and inactive GR notifications.

Usage:
    # Self-test against a local FastMCP-strict in-process DHARA server loaded with sample GR CSV
    PYTHONPATH=. .venv/bin/python scripts/verify_dhara_mcp_integration.py --self-test

    # Verify against a running local or staging Project-Dhara/Dhara instance
    PYTHONPATH=. .venv/bin/python scripts/verify_dhara_mcp_integration.py \\
        --endpoint http://127.0.0.1:8010 --dataset-id KHARIF-2026
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import socket
import threading
import time
from http import HTTPStatus
from pathlib import Path
from typing import Any, Final

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from src.services.dpi.scheme_policy_service import LiveSchemePolicyService

DEFAULT_SAMPLE_CSV_PATH: Final[Path] = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "dhara_samples"
    / "maharashtra_haryana_calamity_gr_kharif_2026.csv"
)
DEFAULT_SAMPLE_METADATA_PATH: Final[Path] = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "dhara_samples"
    / "maharashtra_haryana_calamity_gr_kharif_2026.nmds_metadata.json"
)
EXPECTED_MCP_TOOLS: Final[tuple[str, ...]] = ("search_datasets", "get_metadata", "get_table")
DEFAULT_SELF_TEST_SEASON: Final[str] = "KHARIF-2026"
SELF_TEST_STARTUP_TIMEOUT_SECONDS: Final[float] = 5.0
SELF_TEST_POLL_INTERVAL_SECONDS: Final[float] = 0.05


def load_sample_gr_rows(csv_path: Path = DEFAULT_SAMPLE_CSV_PATH) -> list[dict[str, str]]:
    """Loads sample Maharashtra/Haryana/Punjab calamity GR rows from CSV."""
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def build_local_dhara_mcp_app(
    *,
    dataset_id: str,
    rows: list[dict[str, str]],
    metadata: dict[str, Any],
    required_bearer_token: str | None = None,
    use_sse_responses: bool = False,
) -> FastAPI:
    """Builds a FastMCP-strict Streamable HTTP `/mcp` app mirroring Project-Dhara/Dhara."""
    app = FastAPI(title="Local Data DHARA MCP Reference Harness")

    @app.get("/api/ready")
    async def ready() -> dict[str, str]:
        return {"status": "ready"}

    def _encode_mcp_response(payload: dict[str, Any]) -> Response:
        if use_sse_responses:
            sse_body = f"event: message\ndata: {json.dumps(payload)}\n\n"
            return Response(content=sse_body, media_type="text/event-stream")
        return JSONResponse(content=payload)

    def _tool_result(rpc_id: Any, payload: dict[str, Any]) -> Response:
        return _encode_mcp_response(
            {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload)}],
                    "isError": False,
                },
            }
        )

    def _filter_rows(
        column: str,
        equals: str,
        contains: str,
        limit: int,
        offset: int,
    ) -> list[dict[str, Any]]:
        matched: list[dict[str, Any]] = []
        for index, row in enumerate(rows):
            cell_value = str(row.get(column, ""))
            if column and equals not in ("", cell_value):
                continue
            if (
                column
                and equals == ""
                and contains != ""
                and contains.lower() not in cell_value.lower()
            ):
                continue
            matched.append({"sl_no": index + 1, "row_index": index, "data": row})
        return matched[offset : offset + max(1, limit)]

    def _dispatch_tool_call(
        rpc_id: Any,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> Response | None:
        if tool_name == "search_datasets":
            query = str(arguments.get("q") or "").strip().lower()
            haystack = " ".join(
                [
                    dataset_id,
                    str(metadata.get("title", "")),
                    str(metadata.get("time_period", "")),
                    " ".join(str(tag) for tag in metadata.get("tags", [])),
                ]
            ).lower()
            datasets = (
                [{"id": dataset_id, "title": metadata.get("title"), "row_count": len(rows)}]
                if (not query or query in haystack)
                else []
            )
            return _tool_result(
                rpc_id,
                {"total": len(datasets), "limit": 50, "offset": 0, "datasets": datasets},
            )
        if tool_name == "get_metadata":
            requested_id = str(arguments.get("dataset_id") or "")
            if requested_id != dataset_id:
                return _tool_result(rpc_id, {"error": "not_found", "dataset_id": requested_id})
            return _tool_result(
                rpc_id,
                {"dataset": {**metadata, "id": dataset_id, "row_count": len(rows)}},
            )
        if tool_name == "get_table":
            requested_id = str(arguments.get("dataset_id") or "")
            if requested_id != dataset_id:
                return _tool_result(rpc_id, {"error": "not_found", "dataset_id": requested_id})
            filtered_rows = _filter_rows(
                column=str(arguments.get("column") or ""),
                equals=str(arguments.get("equals") or ""),
                contains=str(arguments.get("contains") or ""),
                limit=int(arguments.get("limit") or 100),
                offset=int(arguments.get("offset") or 0),
            )
            return _tool_result(
                rpc_id,
                {
                    "dataset_id": dataset_id,
                    "title": metadata.get("title"),
                    "total": len(filtered_rows),
                    "rows": filtered_rows,
                },
            )
        return None

    @app.post("/mcp")
    @app.post("/mcp/")
    async def mcp_endpoint(request: Request) -> Response:
        accept_header = (request.headers.get("accept") or "").lower()
        if "application/json" not in accept_header or "text/event-stream" not in accept_header:
            return JSONResponse(
                status_code=HTTPStatus.NOT_ACCEPTABLE,
                content={
                    "jsonrpc": "2.0",
                    "id": "server-error",
                    "error": {
                        "code": -32600,
                        "message": (
                            "Not Acceptable: Client must accept both "
                            "application/json and text/event-stream"
                        ),
                    },
                },
            )

        if required_bearer_token:
            expected_header = f"Bearer {required_bearer_token}"
            if request.headers.get("authorization") != expected_header:
                return JSONResponse(
                    status_code=HTTPStatus.UNAUTHORIZED,
                    content={"error": "unauthorized", "message": "Bearer token required"},
                )

        body = await request.json()
        rpc_id = body.get("id")
        method = body.get("method")
        params = body.get("params") or {}

        if method == "initialize":
            return _encode_mcp_response(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "DHARA Catalogue", "version": "1.0.0"},
                    },
                }
            )

        if method == "tools/list":
            return _encode_mcp_response(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "result": {
                        "tools": [{"name": tool_name} for tool_name in EXPECTED_MCP_TOOLS],
                    },
                }
            )

        if method == "tools/call":
            tool_response = _dispatch_tool_call(
                rpc_id,
                str(params.get("name") or ""),
                params.get("arguments") or {},
            )
            if tool_response is not None:
                return tool_response

        return JSONResponse(
            status_code=HTTPStatus.BAD_REQUEST,
            content={"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32601, "message": "Bad"}},
        )

    return app


def _allocate_loopback_port() -> int:
    """Finds an ephemeral free TCP port on 127.0.0.1."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_port(port: int, timeout_seconds: float = SELF_TEST_STARTUP_TIMEOUT_SECONDS) -> None:
    """Blocks until a local TCP port starts accepting connections."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(SELF_TEST_POLL_INTERVAL_SECONDS)
    raise RuntimeError(f"Local DHARA self-test server did not start on port {port}.")


async def verify_dhara_endpoint(
    *,
    endpoint_url: str,
    api_key: str,
    dataset_id: str | None,
    season: str,
) -> dict[str, Any]:
    """Runs full MCP handshake, metadata inspection, and Gate 3 policy coverage checks."""
    async with httpx.AsyncClient() as http_client:
        service = LiveSchemePolicyService(
            endpoint_url=endpoint_url,
            api_key=api_key,
            http_client=http_client,
            dataset_id=dataset_id,
            allow_open_loopback_auth=True,
        )
        init_payload = await service.initialize_mcp_session()
        tool_names = await service.list_mcp_tools()
        missing_tools = [name for name in EXPECTED_MCP_TOOLS if name not in tool_names]
        if missing_tools:
            raise RuntimeError(f"Data DHARA /mcp missing required tools: {missing_tools}")

        search_payload = await service.search_datasets(query=season)
        discovered_datasets = search_payload.get("datasets") or []
        effective_dataset_id = dataset_id or (
            discovered_datasets[0]["id"] if discovered_datasets else season
        )
        metadata_payload = await service.get_metadata(effective_dataset_id)

        positive_english = await service.verify_scheme_policy_coverage("Nashik", "Onion", season)
        positive_vernacular = await service.verify_scheme_policy_coverage("नासिक", "प्याज", season)
        positive_haryana = await service.verify_scheme_policy_coverage("Karnal", "Rice", season)
        negative_ineligible_crop = await service.verify_scheme_policy_coverage(
            "Nashik", "Dragonfruit", season
        )
        negative_inactive_gr = await service.verify_scheme_policy_coverage("Pune", "Onion", season)

        return {
            "endpoint": f"{endpoint_url.rstrip('/')}/mcp",
            "server_info": init_payload.get("serverInfo", {}),
            "tools": tool_names,
            "discovered_dataset_count": len(discovered_datasets),
            "dataset_id": effective_dataset_id,
            "metadata_standard": (metadata_payload.get("dataset") or {}).get("metadata_standard"),
            "checks": {
                "nashik_onion_english": positive_english,
                "nashik_onion_devanagari": positive_vernacular,
                "karnal_rice_haryana": positive_haryana,
                "nashik_dragonfruit_excluded": not negative_ineligible_crop,
                "pune_onion_inactive_excluded": not negative_inactive_gr,
            },
        }


def _run_self_test(season: str) -> dict[str, Any]:
    """Starts an ephemeral FastMCP-strict local DHARA server and executes all E2E checks."""
    rows = load_sample_gr_rows()
    metadata = json.loads(DEFAULT_SAMPLE_METADATA_PATH.read_text(encoding="utf-8"))
    dataset_id = str(metadata["dataset_id"])
    port = _allocate_loopback_port()
    dhara_app = build_local_dhara_mcp_app(
        dataset_id=dataset_id,
        rows=rows,
        metadata=metadata,
    )
    server_config = uvicorn.Config(
        dhara_app,
        host="127.0.0.1",
        port=port,
        log_level="error",
    )
    server = uvicorn.Server(server_config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        _wait_for_port(port)
        return asyncio.run(
            verify_dhara_endpoint(
                endpoint_url=f"http://127.0.0.1:{port}",
                api_key="",
                dataset_id=None,
                season=season,
            )
        )
    finally:
        server.should_exit = True
        thread.join(timeout=3.0)


def main() -> None:
    """CLI entrypoint verifying live or local self-test Data DHARA `/mcp` integration."""
    parser = argparse.ArgumentParser(
        description="Verify live Data DHARA Streamable HTTP /mcp integration for Gate 3."
    )
    parser.add_argument(
        "--endpoint",
        default="http://127.0.0.1:8010",
        help="Base URL of the running Data DHARA server (default: http://127.0.0.1:8010).",
    )
    parser.add_argument(
        "--token",
        default="",
        help="Optional Bearer JWT or MCP_AUTH_TOKEN (leave blank for MCP_HTTP_AUTH=off).",
    )
    parser.add_argument(
        "--dataset-id",
        default=None,
        help="Optional published Data DHARA dataset ID (auto-discovers by season when omitted).",
    )
    parser.add_argument(
        "--season",
        default=DEFAULT_SELF_TEST_SEASON,
        help=f"Agricultural season to verify (default: {DEFAULT_SELF_TEST_SEASON}).",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Launch an ephemeral FastMCP-strict local DHARA server with sample GR CSV rows.",
    )
    arguments = parser.parse_args()

    if arguments.self_test:
        report = _run_self_test(arguments.season)
    else:
        report = asyncio.run(
            verify_dhara_endpoint(
                endpoint_url=arguments.endpoint,
                api_key=arguments.token,
                dataset_id=arguments.dataset_id,
                season=arguments.season,
            )
        )

    print(json.dumps(report, indent=2, ensure_ascii=False))
    if not all(report["checks"].values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
