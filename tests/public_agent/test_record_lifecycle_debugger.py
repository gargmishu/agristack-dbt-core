"""End-to-end tests for the Zero-PII Record Lifecycle Debugger API & UI."""

from datetime import UTC, datetime
from http import HTTPStatus
from typing import Final

import pytest
from httpx import ASGITransport, AsyncClient

from src.public_agent.public_agent_http_server import PublicAgentHttpServer
from src.services.persistence import LedgerPersistenceService

BASE_TEST_URL: Final[str] = "http://testserver"
EXPECTED_MULTITURN_COUNT: Final[int] = 3
MIN_EXPECTED_GATE3_CHECKS: Final[int] = 8


@pytest.mark.asyncio
async def test_record_lifecycle_debugger_tracks_multiturn_checks_settlement_and_audit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies /v1/debug/records exposes turns, Gate-3 checks, settlement, and CAG history."""
    monkeypatch.setenv("SANDBOX_STRICT_REGISTRY_MODE", "true")
    persistence_service = LedgerPersistenceService(database_url="sqlite:///:memory:")
    try:
        server = PublicAgentHttpServer(
            ledger_persistence_service=persistence_service,
            enable_sandbox_ui=True,
        )
        async with AsyncClient(
            transport=ASGITransport(app=server.app), base_url=BASE_TEST_URL
        ) as client:
            farmer_phone = "+919812099801"
            session_id = "sess-debug-life-001"
            for turn_index, reply_text in enumerate(("sangrur", "rice", "104/2"), start=1):
                turn_response = await client.post(
                    "/v1/webhooks/whatsapp",
                    headers={"X-Language-Locale": "hi-IN"},
                    json={
                        "session_id": session_id,
                        "originating_phone_number": farmer_phone,
                        "channel_message_id": f"wamid.dbg.{turn_index}",
                        "payload_type": "text",
                        "text_body": reply_text,
                        "received_at": datetime.now(UTC).isoformat(),
                    },
                )
                assert turn_response.status_code == HTTPStatus.OK

            final_body = turn_response.json()
            approved_message = final_body["outbound_notification"]["formatted_message"]
            assert "₹23,800" in approved_message
            assert "AgriStack DCS ✓" not in approved_message
            assert "≥33%" not in approved_message
            assert "Aadhaar Farmer ID" not in approved_message

            txn_id = final_body["governance_outcome"]["disbursement_txn_id"]
            assert txn_id is not None

            settle_response = await client.post(
                "/v1/webhooks/payments/callback",
                json={
                    "disbursement_txn_id": txn_id,
                    "disbursement_status": "SUCCESS",
                    "bank_reference_id": "UTR-DBG-9901",
                    "cleared_at": datetime.now(UTC).isoformat(),
                },
            )
            assert settle_response.status_code == HTTPStatus.OK

            debugger_html = await client.get("/debugger")
            assert debugger_html.status_code == HTTPStatus.OK
            assert "Record Lifecycle Debugger" in debugger_html.text

            debug_payload = (await client.get("/v1/debug/records")).json()
            assert debug_payload["summary"]["approved"] == 1
            assert debug_payload["summary"]["disbursement_success"] == 1
            assert debug_payload["readiness"]["immutable_audit_triggers_verified"] is True

            record = debug_payload["records"][0]
            assert record["turn_count"] == EXPECTED_MULTITURN_COUNT
            assert len(record["extraction_turns"]) == EXPECTED_MULTITURN_COUNT
            assert farmer_phone not in str(record)

            claim = record["governance_claim"]
            checks = claim["governance_metadata"]["verification_checks"]
            assert len(checks) >= MIN_EXPECTED_GATE3_CHECKS
            check_by_name = {item["check_name"]: item for item in checks}
            assert check_by_name["Identity Registry (MOSIP / Farmer ID)"]["mode"] == "MOCK"
            assert check_by_name["WINDS Weather Trigger & >=33% Crop Loss"]["mode"] == "GAP"

            stage_states = {stage["stage"]: stage["state"] for stage in record["lifecycle_stages"]}
            assert stage_states["5. NPCI / PFMS Payout"] == "DONE"
            assert stage_states["6. CAG Audit Trail"] == "DONE"
    finally:
        persistence_service.dispose()


@pytest.mark.asyncio
async def test_record_lifecycle_debugger_filters_and_enforces_audit_bearer_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies query filtering and Bearer auth enforcement on /v1/debug/records."""
    monkeypatch.setenv("SANDBOX_STRICT_REGISTRY_MODE", "true")
    persistence_service = LedgerPersistenceService(database_url="sqlite:///:memory:")
    expected_bearer = "-".join(("audit", "bearer", "998877"))
    try:
        server = PublicAgentHttpServer(
            ledger_persistence_service=persistence_service,
            audit_api_token=expected_bearer,
            enable_sandbox_ui=True,
        )
        async with AsyncClient(
            transport=ASGITransport(app=server.app), base_url=BASE_TEST_URL
        ) as client:
            await client.post(
                "/v1/webhooks/whatsapp",
                json={
                    "session_id": "sess-debug-filter-1",
                    "originating_phone_number": "+919812099802",
                    "channel_message_id": "wamid.dbg.filt1",
                    "payload_type": "text",
                    "text_body": "Barnala, Wheat, 432",
                    "received_at": datetime.now(UTC).isoformat(),
                },
            )
            unauthorized = await client.get("/v1/debug/records")
            assert unauthorized.status_code == HTTPStatus.UNAUTHORIZED

            auth_headers = {"Authorization": f"Bearer {expected_bearer}"}
            matched = await client.get(
                "/v1/debug/records",
                headers=auth_headers,
                params={"channel": "WHATSAPP", "status": "REJECTED", "search": "432"},
            )
            assert matched.status_code == HTTPStatus.OK
            assert len(matched.json()["records"]) == 1

            missed = await client.get(
                "/v1/debug/records",
                headers=auth_headers,
                params={"status": "APPROVED"},
            )
            assert missed.status_code == HTTPStatus.OK
            assert missed.json()["records"] == []
    finally:
        persistence_service.dispose()
