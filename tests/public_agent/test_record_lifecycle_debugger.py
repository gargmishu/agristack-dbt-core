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
    monkeypatch.setenv("SANDBOX_ASYNC_SETTLEMENT", "true")
    persistence_service = LedgerPersistenceService(database_url="sqlite:///:memory:")
    try:
        server = PublicAgentHttpServer(
            ledger_persistence_service=persistence_service,
            enable_sandbox_ui=True,
        )
        async with AsyncClient(
            transport=ASGITransport(app=server.app), base_url=BASE_TEST_URL
        ) as client:
            farmer_phone = "+919812044102"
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
            assert check_by_name["Identity Registry (MOSIP / Farmer ID)"]["mode"] == "FAKE_REGISTRY"
            assert (
                check_by_name["WINDS Weather Trigger & >=33% Crop Loss"]["mode"] == "FAKE_REGISTRY"
            )
            assert check_by_name["WINDS Weather Trigger & >=33% Crop Loss"]["status"] == "PASS"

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


@pytest.mark.asyncio
async def test_fake_sovereign_registries_enforce_all_four_hardened_approval_gates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies owner binding, >=33% loss, bank seeding, parcel dedup, and DB officer queue."""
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
            # 1. Seeded Registries inspector returns Zero-PII directory
            reg_response = await client.get("/v1/debug/registries")
            assert reg_response.status_code == HTTPStatus.OK
            reg_body = reg_response.json()
            assert reg_body["mode"] == "FAKE_SOVEREIGN_REGISTRY"
            assert "+919812044102" not in str(reg_body)

            # 2. Unregistered caller fails Farmer Registry identity check
            unregistered_resp = await client.post(
                "/v1/webhooks/whatsapp",
                json={
                    "session_id": "sess-fake-unreg-1",
                    "originating_phone_number": "+919812044199",
                    "channel_message_id": "wamid.fake.1",
                    "payload_type": "text",
                    "text_body": "Sangrur, Rice, 104/2",
                    "received_at": datetime.now(UTC).isoformat(),
                },
            )
            assert unregistered_resp.status_code == HTTPStatus.OK
            assert (
                unregistered_resp.json()["governance_outcome"]["rejection_reason"]
                == "IDENTITY_NOT_VERIFIED"
            )

            # 3. Wrong owner (+4103 Rajesh claiming Harpreet's 104/2) fails strict owner binding
            wrong_owner_resp = await client.post(
                "/v1/webhooks/whatsapp",
                json={
                    "session_id": "sess-fake-owner-2",
                    "originating_phone_number": "+919812044103",
                    "channel_message_id": "wamid.fake.2",
                    "payload_type": "text",
                    "text_body": "Sangrur, Rice, 104/2",
                    "received_at": datetime.now(UTC).isoformat(),
                },
            )
            wrong_owner_outcome = wrong_owner_resp.json()["governance_outcome"]
            assert wrong_owner_outcome["rejection_reason"] == "LAND_RECORD_NOT_FOUND"
            assert any(
                "OWNER_MISMATCH" in chk["detail"]
                for chk in wrong_owner_outcome["verification_checks"]
            )

            # 4. Vikram (+4105 Nashik 99/4C) has 18% loss < 33% statutory MHA SDRF threshold
            low_loss_resp = await client.post(
                "/v1/webhooks/whatsapp",
                json={
                    "session_id": "sess-fake-loss-3",
                    "originating_phone_number": "+919812044105",
                    "channel_message_id": "wamid.fake.3",
                    "payload_type": "text",
                    "text_body": "Nashik, Onion, 99/4C",
                    "received_at": datetime.now(UTC).isoformat(),
                },
            )
            low_loss_outcome = low_loss_resp.json()["governance_outcome"]
            assert low_loss_outcome["rejection_reason"] == "POLICY_EXCLUSION"
            assert any("18.0%" in chk["detail"] for chk in low_loss_outcome["verification_checks"])

            # 5. Kavita (+4106 Karnal 88/3A) has unseeded NPCI APBS bank account -> reject
            unseeded_resp = await client.post(
                "/v1/webhooks/whatsapp",
                json={
                    "session_id": "sess-fake-bank-4",
                    "originating_phone_number": "+919812044106",
                    "channel_message_id": "wamid.fake.4",
                    "payload_type": "text",
                    "text_body": "Karnal, Rice, 88/3A",
                    "received_at": datetime.now(UTC).isoformat(),
                },
            )
            assert (
                unseeded_resp.json()["governance_outcome"]["rejection_reason"] == "POLICY_EXCLUSION"
            )

            # 6. Harpreet (+4102 Sangrur 104/2 Rice, 48% loss) -> AUTO_APPROVE with FAKE_REGISTRY
            harpreet_resp = await client.post(
                "/v1/webhooks/whatsapp",
                json={
                    "session_id": "sess-fake-approve-5",
                    "originating_phone_number": "+919812044102",
                    "channel_message_id": "wamid.fake.5",
                    "payload_type": "text",
                    "text_body": "Sangrur, Rice, 104/2",
                    "received_at": datetime.now(UTC).isoformat(),
                },
            )
            harpreet_outcome = harpreet_resp.json()["governance_outcome"]
            assert harpreet_outcome["governance_action"] == "AUTO_APPROVE"
            checks_by_step = {chk["step"]: chk for chk in harpreet_outcome["verification_checks"]}
            assert checks_by_step["3"]["mode"] == "FAKE_REGISTRY"
            assert checks_by_step["4"]["mode"] == "FAKE_REGISTRY"
            assert checks_by_step["5"]["mode"] == "FAKE_REGISTRY"
            assert checks_by_step["6"]["status"] == "PASS"
            assert "48.0%" in checks_by_step["6"]["detail"]

            # 7. Cross-SIM parcel dedup: even if another farmer claims Sangrur 104/2 -> DUPLICATE
            cross_sim_resp = await client.post(
                "/v1/webhooks/whatsapp",
                json={
                    "session_id": "sess-fake-xsim-6",
                    "originating_phone_number": "+919812044104",
                    "channel_message_id": "wamid.fake.6",
                    "payload_type": "text",
                    "text_body": "Sangrur, Rice, 104/2",
                    "received_at": datetime.now(UTC).isoformat(),
                },
            )
            assert (
                cross_sim_resp.json()["governance_outcome"]["rejection_reason"]
                == "DUPLICATE_CLAIM_ACTIVE_SEASON"
            )

            # 8. DB-backed Officer Review Queue survives fresh PublicAgentHttpServer restart
            pending_resp = await client.post(
                "/v1/webhooks/whatsapp",
                json={
                    "session_id": "sess-fake-hitl-7",
                    "originating_phone_number": "+919812044103",
                    "channel_message_id": "wamid.fake.7",
                    "payload_type": "text",
                    "text_body": "Karnal, Rice, 202/1B",
                    "received_at": datetime.now(UTC).isoformat(),
                },
            )
            case_id = pending_resp.json()["governance_outcome"]["escalation_case_id"]
            assert case_id is not None

        restarted_server = PublicAgentHttpServer(
            ledger_persistence_service=persistence_service,
            enable_sandbox_ui=True,
        )
        async with AsyncClient(
            transport=ASGITransport(app=restarted_server.app), base_url=BASE_TEST_URL
        ) as restarted_client:
            staged_list = (await restarted_client.get("/v1/caseworker/cases")).json()[
                "staged_cases"
            ]
            assert any(item["escalation_case_id"] == case_id for item in staged_list)
    finally:
        persistence_service.dispose()
