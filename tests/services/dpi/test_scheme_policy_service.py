"""Unit tests for Fake & Live Scheme Policy Metadata (Data DHARA) services."""

import json
from http import HTTPStatus

import httpx
import pytest
from scripts.verify_dhara_mcp_integration import (
    DEFAULT_SAMPLE_METADATA_PATH,
    build_local_dhara_mcp_app,
    load_sample_gr_rows,
)

from src.data_models.common import (
    ApplicationIntent,
    DomainEntityKey,
    GovernanceAction,
    RejectionReasonCode,
)
from src.data_models.governance import ClaimEvaluationPayload, ExtractedEntityPayload
from src.errors.service_errors import (
    ServiceAuthenticationError,
    ServiceConfigurationError,
    ServiceRequestPayloadError,
    ServiceResponsePayloadError,
    ServiceUnavailableError,
)
from src.orchestrator.claim_adjudicator import ClaimAdjudicator
from src.services.dpi import (
    FakeBeneficiaryRegistryService,
    FakeCropAndCalamityService,
    FakeFarmerRegistryService,
    FakeLandRegistryService,
    FakePolicyNotificationRecord,
    FakeSchemePolicyService,
    FakeSovereignRegistryStore,
    LiveSchemePolicyService,
    build_default_fake_sovereign_registry_store,
    create_scheme_policy_service,
    inspect_scheme_policy_runtime_preflight,
    tokenize_citizen_identifier,
)


@pytest.mark.asyncio
async def test_fake_scheme_policy_service_checks_active_gazette_coverage() -> None:
    store = FakeSovereignRegistryStore()
    store.register_policy(
        FakePolicyNotificationRecord(
            gazette_id="MH-SDRF-2026-NASHIK",
            district="Nashik",
            season="KHARIF-2026",
            covered_crops=("ONION", "SOYBEAN"),
            sdrf_rate_per_ha_inr=17000.0,
            is_active=True,
        )
    )
    store.register_policy(
        FakePolicyNotificationRecord(
            gazette_id="MH-SDRF-2026-INACTIVE",
            district="Pune",
            season="KHARIF-2026",
            covered_crops=("ONION",),
            sdrf_rate_per_ha_inr=17000.0,
            is_active=False,
        )
    )
    service = FakeSchemePolicyService(store)

    assert await service.verify_scheme_policy_coverage("Nashik", "Onion", "KHARIF-2026") is True
    assert await service.verify_scheme_policy_coverage("नासिक", "प्याज", "KHARIF-2026") is True
    assert await service.verify_scheme_policy_coverage("Nashik", "Tobacco", "KHARIF-2026") is False
    assert await service.verify_scheme_policy_coverage("Pune", "Onion", "KHARIF-2026") is False
    assert await service.verify_scheme_policy_coverage("Barnala", "Onion", "KHARIF-2026") is False
    assert await service.verify_scheme_policy_coverage("   ", "Onion", "KHARIF-2026") is False


@pytest.mark.asyncio
async def test_live_scheme_policy_mcp_tools_and_coverage() -> None:
    def mcp_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer dhara_key"
        assert str(request.url) == "https://datadhara.ekstep.org/mcp"
        body = json.loads(request.content.decode("utf-8"))
        assert body["jsonrpc"] == "2.0"
        assert body["method"] == "tools/call"
        tool_name = body["params"]["name"]
        args = body["params"]["arguments"]

        if tool_name == "get_table":
            assert args["dataset_id"] == "KHARIF-2026"
            assert args["column"] == "district"
            if args["equals"] == "Nashik":
                table_data = {
                    "dataset_id": "KHARIF-2026",
                    "title": "Maharashtra Hailstorm & Unseasonal Rain Notification",
                    "total": 1,
                    "rows": [
                        {
                            "sl_no": 1,
                            "row_index": 0,
                            "data": {
                                "district": "Nashik",
                                "crop_name": "Onion",
                                "active_season": "KHARIF-2026",
                            },
                        }
                    ],
                }
            else:
                table_data = {"dataset_id": "KHARIF-2026", "total": 0, "rows": []}
            return httpx.Response(
                HTTPStatus.OK,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(table_data)}],
                        "isError": False,
                    },
                },
            )

        if tool_name == "search_datasets":
            return httpx.Response(
                HTTPStatus.OK,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {"total": 1, "datasets": [{"id": "KHARIF-2026"}]}
                                ),
                            }
                        ],
                        "isError": False,
                    },
                },
            )

        if tool_name == "get_metadata":
            return httpx.Response(
                HTTPStatus.OK,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {
                                        "dataset": {
                                            "id": args["dataset_id"],
                                            "metadata_standard": "NMDS 2.0",
                                        }
                                    }
                                ),
                            }
                        ],
                        "isError": False,
                    },
                },
            )

        return httpx.Response(HTTPStatus.BAD_REQUEST)

    client = httpx.AsyncClient(transport=httpx.MockTransport(mcp_handler))
    service = LiveSchemePolicyService(
        endpoint_url="https://datadhara.ekstep.org",
        api_key="dhara_key",
        http_client=client,
    )
    assert await service.verify_scheme_policy_coverage("Nashik", "Onion", "KHARIF-2026") is True
    assert (
        await service.verify_scheme_policy_coverage("Nashik", "Dragonfruit", "KHARIF-2026") is False
    )
    assert await service.verify_scheme_policy_coverage("Pune", "Onion", "KHARIF-2026") is False

    datasets_response = await service.search_datasets(query="KHARIF-2026")
    assert datasets_response["total"] == 1
    metadata_response = await service.get_metadata("KHARIF-2026")
    assert metadata_response["dataset"]["metadata_standard"] == "NMDS 2.0"


@pytest.mark.asyncio
async def test_live_scheme_policy_direct_boolean_and_invalid_schemas() -> None:
    def direct_boolean_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            HTTPStatus.OK,
            json={"result": {"is_policy_covered": True}},
        )

    direct_client = httpx.AsyncClient(transport=httpx.MockTransport(direct_boolean_handler))
    direct_service = LiveSchemePolicyService(
        endpoint_url="https://datadhara.ekstep.org",
        api_key="dhara_key",
        http_client=direct_client,
    )
    assert (
        await direct_service.verify_scheme_policy_coverage("Nashik", "Onion", "KHARIF-2026") is True
    )

    def invalid_policy_schema_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.OK, json={"status": "ok"})

    bad_client = httpx.AsyncClient(transport=httpx.MockTransport(invalid_policy_schema_handler))
    bad_service = LiveSchemePolicyService(
        endpoint_url="https://datadhara.ekstep.org",
        api_key="dhara_key",
        http_client=bad_client,
    )
    with pytest.raises(ServiceResponsePayloadError, match="invalid schema"):
        await bad_service.verify_scheme_policy_coverage("Nashik", "Onion", "KHARIF-2026")

    def mcp_error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            HTTPStatus.OK,
            json={"jsonrpc": "2.0", "result": {"isError": True, "content": []}},
        )

    mcp_error_client = httpx.AsyncClient(transport=httpx.MockTransport(mcp_error_handler))
    mcp_error_service = LiveSchemePolicyService(
        endpoint_url="https://datadhara.ekstep.org",
        api_key="dhara_key",
        http_client=mcp_error_client,
    )
    with pytest.raises(ServiceResponsePayloadError, match="MCP tool execution failed"):
        await mcp_error_service.verify_scheme_policy_coverage("Nashik", "Onion", "KHARIF-2026")


@pytest.mark.asyncio
async def test_live_scheme_policy_error_handling() -> None:
    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.INTERNAL_SERVER_ERROR, text="Policy Gateway Outage")

    client = httpx.AsyncClient(transport=httpx.MockTransport(error_handler))
    service = LiveSchemePolicyService(
        endpoint_url="https://datadhara.ekstep.org",
        api_key="valid_key",
        http_client=client,
    )
    with pytest.raises(ServiceUnavailableError, match="status=500"):
        await service.verify_scheme_policy_coverage("Nashik", "Onion", "KHARIF-2026")

    def auth_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.FORBIDDEN, text="Forbidden")

    auth_client = httpx.AsyncClient(transport=httpx.MockTransport(auth_handler))
    auth_service = LiveSchemePolicyService(
        endpoint_url="https://datadhara.ekstep.org",
        api_key="invalid_key",
        http_client=auth_client,
    )
    with pytest.raises(
        ServiceAuthenticationError, match="Scheme Policy Metadata authentication failed"
    ):
        await auth_service.verify_scheme_policy_coverage("Nashik", "Onion", "KHARIF-2026")

    def bad_request_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(HTTPStatus.UNPROCESSABLE_ENTITY, text="Invalid LGD district code")

    bad_req_client = httpx.AsyncClient(transport=httpx.MockTransport(bad_request_handler))
    bad_req_service = LiveSchemePolicyService(
        endpoint_url="https://datadhara.ekstep.org",
        api_key="valid_key",
        http_client=bad_req_client,
    )
    with pytest.raises(ServiceRequestPayloadError, match="Invalid LGD district code"):
        await bad_req_service.verify_scheme_policy_coverage("INVALID", "Onion", "KHARIF-2026")


@pytest.mark.asyncio
async def test_create_scheme_policy_service_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("SCHEME_POLICY_API_ENDPOINT", raising=False)
    monkeypatch.delenv("SCHEME_POLICY_API_KEY", raising=False)

    service = create_scheme_policy_service()
    assert isinstance(service, FakeSchemePolicyService)

    explicit_live = create_scheme_policy_service(
        endpoint_url="https://datadhara.ekstep.org",
        api_key="explicit_key",
    )
    assert isinstance(explicit_live, LiveSchemePolicyService)

    monkeypatch.setenv("ENVIRONMENT", "production")
    with pytest.raises(ServiceConfigurationError, match="SCHEME_POLICY_API_ENDPOINT"):
        create_scheme_policy_service()

    monkeypatch.setenv("SCHEME_POLICY_API_ENDPOINT", "https://datadhara.ekstep.org")
    monkeypatch.setenv("SCHEME_POLICY_API_KEY", "prod_token")
    live_service = create_scheme_policy_service()
    assert isinstance(live_service, LiveSchemePolicyService)


@pytest.mark.asyncio
async def test_live_dhara_opt_in_preflight_open_loopback_and_mock_key_rejection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies ENABLE_LIVE_DHARA opt-in, open loopback mode, and mock_* key rejection."""
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("ENABLE_LIVE_DHARA", raising=False)
    monkeypatch.delenv("SCHEME_POLICY_API_ENDPOINT", raising=False)
    monkeypatch.delenv("SCHEME_POLICY_API_KEY", raising=False)
    monkeypatch.delenv("SCHEME_POLICY_DATASET_ID", raising=False)

    fake_preflight = inspect_scheme_policy_runtime_preflight()
    assert fake_preflight.mode == "FAKE"
    assert isinstance(create_scheme_policy_service(), FakeSchemePolicyService)

    # ENABLE_LIVE_DHARA=true on loopback permits empty key (upstream MCP_HTTP_AUTH=off)
    monkeypatch.setenv("ENABLE_LIVE_DHARA", "true")
    monkeypatch.setenv("SCHEME_POLICY_API_ENDPOINT", "http://127.0.0.1:8010")
    monkeypatch.setenv("SCHEME_POLICY_DATASET_ID", "mh_hr_pb_calamity_gr_kharif_2026")
    loopback_preflight = inspect_scheme_policy_runtime_preflight()
    assert loopback_preflight.mode == "LIVE"
    assert "OPEN_LOOPBACK" in loopback_preflight.auth_mode
    assert loopback_preflight.dataset_id == "mh_hr_pb_calamity_gr_kharif_2026"
    assert isinstance(create_scheme_policy_service(), LiveSchemePolicyService)

    # Placeholder mock_* key is rejected when live DHARA is enabled
    monkeypatch.setenv("SCHEME_POLICY_API_KEY", "mock_scheme_policy_key_dev")
    with pytest.raises(ServiceConfigurationError, match="Placeholder 'SCHEME_POLICY_API_KEY'"):
        inspect_scheme_policy_runtime_preflight()

    # Non-loopback live DHARA still requires a real non-empty Bearer token
    monkeypatch.setenv("SCHEME_POLICY_API_ENDPOINT", "https://datadhara.ekstep.org")
    monkeypatch.delenv("SCHEME_POLICY_API_KEY", raising=False)
    with pytest.raises(ServiceConfigurationError, match="SCHEME_POLICY_API_KEY"):
        inspect_scheme_policy_runtime_preflight()


@pytest.mark.asyncio
async def test_live_dhara_fastmcp_headers_sse_fallback_and_case_insensitive_lookup() -> None:
    """Verifies Accept Streamable HTTP headers, SSE decoding, and ILIKE contains fallback."""
    rows = load_sample_gr_rows()
    # Force uppercase district in one row to prove case-insensitive `contains` fallback works
    uppercase_rows = [
        {**row, "district": row["district"].upper()} if row["district"] == "Nashik" else row
        for row in rows
    ]
    metadata = json.loads(DEFAULT_SAMPLE_METADATA_PATH.read_text(encoding="utf-8"))
    dhara_app = build_local_dhara_mcp_app(
        dataset_id=str(metadata["dataset_id"]),
        rows=uppercase_rows,
        metadata=metadata,
        required_bearer_token="dhara_live_token_2026",  # noqa: S106
        use_sse_responses=True,
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=dhara_app),
        base_url="http://127.0.0.1:8010",
    ) as client:
        # Missing Accept header on upstream FastMCP must return 406 Not Acceptable
        rejected = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Authorization": "Bearer dhara_live_token_2026"},
        )
        assert rejected.status_code == HTTPStatus.NOT_ACCEPTABLE

        service = LiveSchemePolicyService(
            endpoint_url="http://127.0.0.1:8010",
            api_key="dhara_live_token_2026",
            http_client=client,
        )
        init_result = await service.initialize_mcp_session()
        assert init_result["serverInfo"]["name"] == "DHARA Catalogue"
        assert await service.list_mcp_tools() == ["search_datasets", "get_metadata", "get_table"]

        # Auto-discovers dataset via search_datasets(q="KHARIF-2026"), normalizes Devanagari,
        # falls back to ILIKE `contains` on uppercase NASHIK row, and excludes inactive Pune GR.
        assert await service.verify_scheme_policy_coverage("Nashik", "Onion", "KHARIF-2026") is True
        assert await service.verify_scheme_policy_coverage("नासिक", "प्याज", "KHARIF-2026") is True
        assert await service.verify_scheme_policy_coverage("करनाल", "धान", "KHARIF-2026") is True
        assert (
            await service.verify_scheme_policy_coverage("Nashik", "Dragonfruit", "KHARIF-2026")
            is False
        )
        assert await service.verify_scheme_policy_coverage("Pune", "Onion", "KHARIF-2026") is False


@pytest.mark.asyncio
async def test_gate3_claim_adjudicator_end_to_end_with_live_dhara_mcp_server() -> None:
    """Validates Gate 3 adjudication executes LIVE Data DHARA MCP queries for policy approval."""
    rows = load_sample_gr_rows()
    metadata = json.loads(DEFAULT_SAMPLE_METADATA_PATH.read_text(encoding="utf-8"))
    dhara_app = build_local_dhara_mcp_app(
        dataset_id=str(metadata["dataset_id"]),
        rows=rows,
        metadata=metadata,
    )
    registry_store = build_default_fake_sovereign_registry_store()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=dhara_app),
        base_url="http://127.0.0.1:8010",
    ) as dhara_client:
        live_policy_service = LiveSchemePolicyService(
            endpoint_url="http://127.0.0.1:8010",
            api_key="",
            http_client=dhara_client,
            allow_open_loopback_auth=True,
        )
        adjudicator = ClaimAdjudicator(
            identity_service=FakeFarmerRegistryService(registry_store),
            land_service=FakeLandRegistryService(registry_store),
            crop_service=FakeCropAndCalamityService(registry_store),
            scheme_policy_service=live_policy_service,
            beneficiary_service=FakeBeneficiaryRegistryService(registry_store),
            fake_registry_store=registry_store,
        )

        sangrur_token = tokenize_citizen_identifier(
            "+919812044102",
            "test_default_conftest_pepper_key",
        )
        approved_outcome = await adjudicator.evaluate_claim(
            ClaimEvaluationPayload(
                payload_id="pay-dhara-live-ok",
                session_id="sess-dhara-live-ok",
                tokenized_citizen_id=sangrur_token,
                extracted_payload=ExtractedEntityPayload(
                    application_intent=ApplicationIntent.APPLY_SUBSIDY,
                    ai_confidence_score=0.95,
                    domain_entities={
                        DomainEntityKey.DISTRICT: "Sangrur",
                        DomainEntityKey.CROP_NAME: "Rice",
                        DomainEntityKey.SURVEY_NUMBER: "104/2",
                    },
                    is_adversarial_attempt=False,
                    is_structured_menu_bypass=False,
                ),
                active_season="KHARIF-2026",
            )
        )
        assert approved_outcome.governance_action == GovernanceAction.AUTO_APPROVE
        dhara_checks = [
            check
            for check in approved_outcome.verification_checks
            if "Data DHARA" in check["check_name"]
        ]
        assert len(dhara_checks) == 1
        assert dhara_checks[0]["status"] == "PASS"
        assert dhara_checks[0]["mode"] == "LIVE"

    # Now deactivate Sangrur's GR row in Data DHARA and prove Gate 3 rejects via LIVE policy gate
    deactivated_rows = [
        {**row, "status": "INACTIVE", "is_active": "false"} if row["district"] == "Sangrur" else row
        for row in rows
    ]
    inactive_dhara_app = build_local_dhara_mcp_app(
        dataset_id=str(metadata["dataset_id"]),
        rows=deactivated_rows,
        metadata=metadata,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=inactive_dhara_app),
        base_url="http://127.0.0.1:8010",
    ) as inactive_client:
        inactive_adjudicator = ClaimAdjudicator(
            identity_service=FakeFarmerRegistryService(registry_store),
            land_service=FakeLandRegistryService(registry_store),
            crop_service=FakeCropAndCalamityService(registry_store),
            scheme_policy_service=LiveSchemePolicyService(
                endpoint_url="http://127.0.0.1:8010",
                api_key="",
                http_client=inactive_client,
                allow_open_loopback_auth=True,
            ),
            beneficiary_service=FakeBeneficiaryRegistryService(registry_store),
            fake_registry_store=registry_store,
        )
        excluded_outcome = await inactive_adjudicator.evaluate_claim(
            ClaimEvaluationPayload(
                payload_id="pay-dhara-live-excluded",
                session_id="sess-dhara-live-excluded",
                tokenized_citizen_id=sangrur_token,
                extracted_payload=ExtractedEntityPayload(
                    application_intent=ApplicationIntent.APPLY_SUBSIDY,
                    ai_confidence_score=0.95,
                    domain_entities={
                        DomainEntityKey.DISTRICT: "Sangrur",
                        DomainEntityKey.CROP_NAME: "Rice",
                        DomainEntityKey.SURVEY_NUMBER: "104/2",
                    },
                    is_adversarial_attempt=False,
                    is_structured_menu_bypass=False,
                ),
                active_season="KHARIF-2026",
            )
        )
        assert excluded_outcome.governance_action == GovernanceAction.AUTO_REJECT
        assert excluded_outcome.rejection_reason == RejectionReasonCode.POLICY_EXCLUSION
        failed_dhara_checks = [
            check
            for check in excluded_outcome.verification_checks
            if "Data DHARA" in check["check_name"]
        ]
        assert len(failed_dhara_checks) == 1
        assert failed_dhara_checks[0]["status"] == "FAIL"
        assert failed_dhara_checks[0]["mode"] == "LIVE"
