"""Layer 3 Public Agent HTTP Server & Webhook Entrypoint.

Exposes the ASGI FastAPI application binding Layer 1 carrier edge connectors
(WhatsApp, IVR, USSD, SMS), Layer 2 perimeter authentication & Zero-Trust tokenization,
Layer 3 intake extraction, Layer 4 governance orchestration, District Caseworker review
queues, and CAG statutory audit endpoints.

See: decisions/step3.4_layer3_intake_gateway_and_connectors.md
See: decisions/step3.2_security_and_ingestion_firewalls.md
See: decisions/step4.5_database_persistence_and_analytical_deduplication.md
"""

from __future__ import annotations

import json
import logging
import math
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any, Final, NoReturn

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from pydantic import ValidationError

from src.config import (
    get_active_crop_season,
    get_audit_api_token,
    get_carrier_bearer_token,
    get_caseworker_api_token,
    get_enable_sandbox_ui,
    get_whatsapp_app_secret,
    is_production,
    validate_production_security_settings,
)
from src.connectors import (
    IvrConnector,
    SmsConnector,
    UssdConnector,
    WhatsAppConnector,
)
from src.data_models.caseworker import (
    CaseworkerCaseReviewPayload,
    CaseworkerReviewOutcomePayload,
)
from src.data_models.common import (
    MAX_AUDIO_DURATION_SECONDS,
    ApplicationStatus,
    DomainEntityKey,
    EligibilityStatus,
    GovernanceAction,
    LanguageLocale,
)
from src.data_models.disbursement import DisbursementCallbackPayload
from src.data_models.raw_ingress import (
    IvrIngressPayload,
    SmsIngressPayload,
    UssdIngressPayload,
    WhatsAppIngressPayload,
)
from src.domain.taxonomy import (
    build_legacy_claim_id,
    clean_optional_text,
    generate_disbursement_txn_id,
    normalize_required_claim_id,
)
from src.errors import (
    AudioPayloadTooLargeError,
    SessionOwnershipMismatchError,
    validation_exception_handler,
)
from src.gateway import CarrierAuthValidator, PiiPurgeGuard, PromptInjectionClassifier
from src.orchestrator import CaseManagementService, ClaimAdjudicator, ClaimOrchestrator
from src.public_agent.http_observability import (
    CASEWORKER_REVIEW_OPENAPI_EXAMPLE,
    IVR_OPENAPI_EXAMPLE,
    OPENAPI_TAGS_METADATA,
    PAYMENT_CALLBACK_OPENAPI_EXAMPLE,
    PROMETHEUS_CONTENT_TYPE,
    SMS_OPENAPI_EXAMPLE,
    TAG_CASEWORKER_AND_AUDIT,
    TAG_DISBURSEMENT_CALLBACKS,
    TAG_MULTICHANNEL_WEBHOOKS,
    TAG_SYSTEM_READINESS,
    USSD_OPENAPI_EXAMPLE,
    WHATSAPP_OPENAPI_EXAMPLE,
    PrometheusMetricsRegistry,
    build_request_body_openapi_extra,
)
from src.public_agent.intake_entity_extractor import IntakeEntityExtractor
from src.public_agent.officer_case_presenter import OfficerCasePresenter
from src.public_agent.public_agent_api import PublicAgentApi, PublicAgentIntakeResult
from src.public_agent.public_agent_sandbox_renderer import PublicAgentSandboxRenderer
from src.public_agent.sandbox_audio_store import SandboxAudioStore
from src.services.ai.bhashini_service import (
    BhashiniService,
    LiveBhashiniService,
    MockBhashiniService,
    create_bhashini_service,
)
from src.services.dpi import (
    FakeBeneficiaryRegistryService,
    FakeCropAndCalamityService,
    FakeFarmerRegistryService,
    FakeLandRegistryService,
    FakePaymentRailService,
    FakeSovereignRegistryStore,
    SchemePolicyService,
    build_default_fake_sovereign_registry_store,
    create_scheme_policy_service,
)
from src.services.notification.multichannel_notification_service import (
    MultichannelNotificationService,
)
from src.services.persistence import LedgerPersistenceService

logger = logging.getLogger(__name__)

__all__ = [
    "PublicAgentHttpServer",
    "create_public_agent_http_app",
]

_ROOT_UI_PATH: Final[str] = "/"
_HEALTH_PATH: Final[str] = "/healthz"
_READY_PATH: Final[str] = "/readyz"
_METRICS_PATH: Final[str] = "/metrics"
_SANDBOX_UI_PATH: Final[str] = "/sandbox"
_DEBUGGER_UI_PATH: Final[str] = "/debugger"
_DEBUG_RECORDS_PATH: Final[str] = "/v1/debug/records"
_DEBUG_REGISTRIES_PATH: Final[str] = "/v1/debug/registries"
_SANDBOX_MEDIA_UPLOAD_PATH: Final[str] = "/sandbox/media"
_SANDBOX_MEDIA_DOWNLOAD_PATH: Final[str] = "/sandbox/media/{media_id}.wav"
_WHATSAPP_WEBHOOK_PATH: Final[str] = "/v1/webhooks/whatsapp"
_IVR_WEBHOOK_PATH: Final[str] = "/v1/webhooks/ivr"
_USSD_WEBHOOK_PATH: Final[str] = "/v1/webhooks/ussd"
_SMS_WEBHOOK_PATH: Final[str] = "/v1/webhooks/sms"
_PAYMENT_CALLBACK_WEBHOOK_PATH: Final[str] = "/v1/webhooks/payments/callback"
_CASEWORKER_LIST_PATH: Final[str] = "/v1/caseworker/cases"
_CASEWORKER_REVIEW_PATH: Final[str] = "/v1/caseworker/cases/{escalation_case_id}/review"
_AUDIT_FUNNEL_PATH: Final[str] = "/v1/audit/funnel"
_AUDIT_HISTORY_PATH: Final[str] = "/v1/audit/history/{claim_id}"

_SIGNATURE_HEADER_NAME: Final[str] = "X-Hub-Signature-256"
_AUTHORIZATION_HEADER_NAME: Final[str] = "Authorization"
_LANGUAGE_HEADER_NAME: Final[str] = "X-Language-Locale"
_REQUEST_ID_HEADER_NAME: Final[str] = "X-Request-ID"
_MAX_REQUEST_ID_LENGTH: Final[int] = 128
_UNMATCHED_ROUTE_LABEL: Final[str] = "unmatched"


class PublicAgentHttpServer:
    """ASGI HTTP server coordinating multichannel webhooks, caseworker reviews, and audit trails."""

    def __init__(  # noqa: PLR0913
        self,
        *,
        public_agent_api: PublicAgentApi | None = None,
        case_management_service: CaseManagementService | None = None,
        ledger_persistence_service: LedgerPersistenceService | None = None,
        fake_registry_store: FakeSovereignRegistryStore | None = None,
        bhashini_service: BhashiniService | None = None,
        scheme_policy_service: SchemePolicyService | None = None,
        semantic_classifier: PromptInjectionClassifier | None = None,
        sandbox_audio_store: SandboxAudioStore | None = None,
        whatsapp_connector: WhatsAppConnector | None = None,
        ivr_connector: IvrConnector | None = None,
        ussd_connector: UssdConnector | None = None,
        sms_connector: SmsConnector | None = None,
        sandbox_renderer: PublicAgentSandboxRenderer | None = None,
        whatsapp_app_secret: str | None = None,
        carrier_bearer_token: str | None = None,
        caseworker_api_token: str | None = None,
        audit_api_token: str | None = None,
        enable_sandbox_ui: bool | None = None,
    ) -> None:
        """Initializes the Public Agent HTTP server and wires all Layer 1-4 collaborators."""
        security_settings = _resolve_http_security_settings(
            whatsapp_app_secret=whatsapp_app_secret,
            carrier_bearer_token=carrier_bearer_token,
            caseworker_api_token=caseworker_api_token,
            audit_api_token=audit_api_token,
            enable_sandbox_ui=enable_sandbox_ui,
        )
        self._ledger_persistence_service = ledger_persistence_service or LedgerPersistenceService(
            database_url="sqlite:///:memory:"
        )
        if fake_registry_store is not None:
            self._fake_registry_store: FakeSovereignRegistryStore | None = fake_registry_store
        elif not is_production():
            self._fake_registry_store = build_default_fake_sovereign_registry_store()
        else:
            self._fake_registry_store = None

        self._case_management_service = case_management_service or CaseManagementService(
            beneficiary_service=(
                FakeBeneficiaryRegistryService(self._fake_registry_store)
                if self._fake_registry_store is not None
                else None
            ),
            ledger_persistence_service=self._ledger_persistence_service,
        )
        self._officer_case_presenter = OfficerCasePresenter(
            ledger_persistence_service=self._ledger_persistence_service,
            fake_registry_store=self._fake_registry_store,
        )
        self._bhashini_service: BhashiniService | None = bhashini_service
        self._sandbox_audio_store = sandbox_audio_store or SandboxAudioStore()
        if public_agent_api is not None:
            self._public_agent_api = public_agent_api
        else:
            resolved_bhashini_service = self._bhashini_service or create_bhashini_service(
                local_audio_resolver=self._resolve_sandbox_audio_clip,
            )
            if isinstance(resolved_bhashini_service, LiveBhashiniService):
                resolved_bhashini_service.bind_local_audio_resolver(
                    self._resolve_sandbox_audio_clip
                )
            self._bhashini_service = resolved_bhashini_service
            resolved_scheme_policy_service = scheme_policy_service or create_scheme_policy_service(
                store=self._fake_registry_store
            )
            claim_adjudicator = (
                ClaimAdjudicator(
                    identity_service=FakeFarmerRegistryService(self._fake_registry_store),
                    land_service=FakeLandRegistryService(self._fake_registry_store),
                    crop_service=FakeCropAndCalamityService(self._fake_registry_store),
                    scheme_policy_service=resolved_scheme_policy_service,
                    beneficiary_service=FakeBeneficiaryRegistryService(self._fake_registry_store),
                    fake_registry_store=self._fake_registry_store,
                )
                if self._fake_registry_store is not None
                else ClaimAdjudicator(scheme_policy_service=resolved_scheme_policy_service)
            )
            payment_rail_service = (
                FakePaymentRailService(self._fake_registry_store)
                if self._fake_registry_store is not None
                else None
            )
            orchestrator = ClaimOrchestrator(
                claim_adjudicator=claim_adjudicator,
                case_management_service=self._case_management_service,
                payment_rail_service=payment_rail_service,
                ledger_persistence_service=self._ledger_persistence_service,
                fake_registry_store=self._fake_registry_store,
            )
            extractor = IntakeEntityExtractor(
                bhashini_service=resolved_bhashini_service,
                semantic_classifier=semantic_classifier,
            )
            delivery_service = MultichannelNotificationService(
                bhashini_service=resolved_bhashini_service
            )
            self._public_agent_api = PublicAgentApi(
                extractor=extractor,
                orchestrator=orchestrator,
                delivery_service=delivery_service,
            )

        self._whatsapp_connector = whatsapp_connector or WhatsAppConnector()
        self._ivr_connector = ivr_connector or IvrConnector()
        self._ussd_connector = ussd_connector or UssdConnector()
        self._sms_connector = sms_connector or SmsConnector()
        self._sandbox_renderer = sandbox_renderer or PublicAgentSandboxRenderer()
        self._whatsapp_app_secret = security_settings.whatsapp_app_secret
        self._carrier_bearer_token = security_settings.carrier_bearer_token
        self._caseworker_api_token = security_settings.caseworker_api_token
        self._audit_api_token = security_settings.audit_api_token
        self._enable_sandbox_ui = security_settings.enable_sandbox_ui
        self._metrics_registry = PrometheusMetricsRegistry()
        self._app = self._build_fastapi_app()

    # -------------------------------------------------------------------------
    # Primary Public Workflow Entrypoints
    # -------------------------------------------------------------------------

    @property
    def app(self) -> FastAPI:
        """Returns the configured FastAPI ASGI application instance."""
        return self._app

    @property
    def fake_registry_store(self) -> FakeSovereignRegistryStore | None:
        """Returns the live in-memory FakeSovereignRegistryStore in non-production mode."""
        return self._fake_registry_store

    # -------------------------------------------------------------------------
    # Private Route Handlers & Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    async def _handle_health_check(self) -> JSONResponse:
        """Returns liveness status for State Data Centre and load balancer health probes."""
        return JSONResponse(
            status_code=HTTPStatus.OK,
            content={"status": "healthy", "service": "agristack-dbt-core"},
        )

    async def _handle_readiness_check(self) -> JSONResponse:
        """Verifies DB connectivity (SELECT 1) and immutable governance audit tables/triggers."""
        readiness_report = self._ledger_persistence_service.check_readiness()
        database_status: dict[str, object] = {
            "dialect": readiness_report.dialect,
            "reachable": readiness_report.db_reachable,
            "immutable_audit_triggers_verified": readiness_report.is_ready,
        }
        if readiness_report.is_ready:
            return JSONResponse(
                status_code=HTTPStatus.OK,
                content={
                    "status": "ready",
                    "service": "agristack-dbt-core",
                    "database": database_status,
                },
            )

        database_status["missing_tables"] = list(readiness_report.missing_tables)
        database_status["missing_triggers"] = list(readiness_report.missing_triggers)
        return JSONResponse(
            status_code=HTTPStatus.SERVICE_UNAVAILABLE,
            content={
                "type": "https://api.agristack.gov.in/errors/service-not-ready",
                "title": "Service Not Ready",
                "status": int(HTTPStatus.SERVICE_UNAVAILABLE),
                "detail": (
                    readiness_report.error_detail or "Database readiness verification failed."
                ),
                "database": database_status,
            },
        )

    async def _handle_metrics(self, incoming_request: Request) -> Response:
        """Returns dependency-free Prometheus text metrics (protected by AUDIT_API_TOKEN)."""
        auth_error_response = self._verify_endpoint_bearer_token(
            incoming_request=incoming_request,
            expected_token=self._audit_api_token,
            endpoint_role="Observability Metrics API",
        )
        if auth_error_response is not None:
            return auth_error_response

        return PlainTextResponse(
            content=self._metrics_registry.render_prometheus_text(),
            status_code=HTTPStatus.OK,
            media_type=PROMETHEUS_CONTENT_TYPE,
        )

    async def _handle_sandbox_dashboard(self) -> HTMLResponse:
        """Renders the interactive citizen multichannel webapp (non-production)."""
        rendered_html = self._sandbox_renderer.render_sandbox_html(
            whatsapp_auth_enabled=self._whatsapp_app_secret is not None,
            bearer_auth_enabled=self._carrier_bearer_token is not None,
            live_bhashini_enabled=isinstance(self._bhashini_service, LiveBhashiniService),
        )
        return HTMLResponse(status_code=HTTPStatus.OK, content=rendered_html)

    async def _handle_record_debugger(self) -> HTMLResponse:
        """Renders the standalone Record Lifecycle Debugger UI (non-production)."""
        rendered_html = self._sandbox_renderer.render_debugger_html(
            audit_auth_enabled=self._audit_api_token is not None,
        )
        return HTMLResponse(status_code=HTTPStatus.OK, content=rendered_html)

    async def _handle_sandbox_media_upload(self, incoming_request: Request) -> JSONResponse:
        """Stores an ephemeral RAM-only voice recording and registers its Zero-PII transcript."""
        payload_mapping = await self._parse_json_mapping(incoming_request)
        raw_transcript = payload_mapping.get("transcript_text", "")
        transcript_text = raw_transcript if isinstance(raw_transcript, str) else ""
        raw_audio_base64 = payload_mapping.get("audio_base64")
        audio_base64 = raw_audio_base64 if isinstance(raw_audio_base64, str) else None
        raw_media_type = payload_mapping.get("media_type", "audio/wav")
        media_type = raw_media_type if isinstance(raw_media_type, str) else "audio/wav"
        raw_duration = payload_mapping.get("duration_seconds", 5)

        try:
            # Guard math.isfinite with isinstance(..., float): arbitrary-precision ints >= 2**1024
            # raise OverflowError when implicitly converted to C double by math.isfinite().
            if (
                isinstance(raw_duration, bool)
                or not isinstance(raw_duration, (int, float))
                or (isinstance(raw_duration, float) and not math.isfinite(raw_duration))
                or raw_duration < 0
                or raw_duration > MAX_AUDIO_DURATION_SECONDS
            ):
                raise ValueError(
                    "duration_seconds must be a finite number between 0 and "
                    f"{MAX_AUDIO_DURATION_SECONDS}."
                )
            duration_seconds = int(raw_duration)
            audio_clip = self._sandbox_audio_store.store_audio_clip(
                transcript_text=transcript_text,
                audio_base64=audio_base64,
                media_type=media_type,
                duration_seconds=duration_seconds,
            )
        except AudioPayloadTooLargeError as oversized_audio_error:
            return JSONResponse(
                status_code=HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                content=oversized_audio_error.to_problem_details(),
            )
        except ValueError as upload_error:
            return self._build_problem_response(
                http_status=HTTPStatus.BAD_REQUEST,
                error_type="https://api.agristack.gov.in/errors/invalid-audio-upload",
                title="Invalid Sandbox Audio Upload",
                detail=str(upload_error),
            )

        base_url_prefix = str(incoming_request.base_url).rstrip("/")
        audio_recording_url = f"{base_url_prefix}/sandbox/media/{audio_clip.media_id}.wav"
        if isinstance(self._bhashini_service, MockBhashiniService):
            self._bhashini_service.register_audio_transcript(
                audio_url=audio_recording_url,
                sanitized_transcript=audio_clip.sanitized_transcript,
            )

        return JSONResponse(
            status_code=HTTPStatus.CREATED,
            content={
                "media_id": audio_clip.media_id,
                "audio_recording_url": audio_recording_url,
                "audio_duration_seconds": audio_clip.duration_seconds,
                "sanitized_transcript": audio_clip.sanitized_transcript,
            },
        )

    async def _handle_sandbox_media_download(self, media_id: str) -> Response:
        """Streams an ephemeral RAM-only voice clip by media_id for browser audio playback."""
        audio_clip = self._sandbox_audio_store.get_audio_clip(media_id)
        if audio_clip is None:
            return self._build_problem_response(
                http_status=HTTPStatus.NOT_FOUND,
                error_type="https://api.agristack.gov.in/errors/media-not-found",
                title="Sandbox Audio Clip Not Found",
                detail=f"Audio clip '{media_id}' is not present in memory.",
            )
        return Response(
            content=audio_clip.audio_bytes,
            media_type=audio_clip.media_type,
            status_code=HTTPStatus.OK,
        )

    async def _handle_whatsapp_webhook(self, incoming_request: Request) -> JSONResponse:
        """Processes inbound Meta WhatsApp Business API webhook events."""
        raw_body_bytes = await incoming_request.body()
        if self._whatsapp_app_secret is not None:
            signature_header = incoming_request.headers.get(_SIGNATURE_HEADER_NAME)
            is_valid_signature = CarrierAuthValidator.validate_hmac_signature(
                payload_bytes=raw_body_bytes,
                signature_header=signature_header,
                app_secret=self._whatsapp_app_secret,
            )
            if not is_valid_signature:
                return self._build_unauthorized_response(
                    "Invalid or missing X-Hub-Signature-256 webhook signature."
                )

        payload_mapping = await self._parse_json_mapping(incoming_request)
        validated_payload = await self._whatsapp_connector.process_webhook(payload_mapping)
        return await self._execute_ingress_pipeline(incoming_request, validated_payload)

    async def _handle_ivr_webhook(self, incoming_request: Request) -> JSONResponse:
        """Processes inbound SIP telephony IVR voice session webhooks."""
        auth_error_response = self._verify_bearer_token_if_configured(incoming_request)
        if auth_error_response is not None:
            return auth_error_response

        payload_mapping = await self._parse_json_mapping(incoming_request)
        validated_payload = await self._ivr_connector.process_call_session(payload_mapping)
        return await self._execute_ingress_pipeline(incoming_request, validated_payload)

    async def _handle_ussd_webhook(self, incoming_request: Request) -> JSONResponse:
        """Processes inbound SS7/SIGTRAN USSD menu signaling webhooks."""
        auth_error_response = self._verify_bearer_token_if_configured(incoming_request)
        if auth_error_response is not None:
            return auth_error_response

        payload_mapping = await self._parse_json_mapping(incoming_request)
        validated_payload = await self._ussd_connector.process_ussd_session(payload_mapping)
        return await self._execute_ingress_pipeline(incoming_request, validated_payload)

    async def _handle_sms_webhook(self, incoming_request: Request) -> JSONResponse:
        """Processes inbound TRAI DLT transactional SMS webhooks."""
        auth_error_response = self._verify_bearer_token_if_configured(incoming_request)
        if auth_error_response is not None:
            return auth_error_response

        payload_mapping = await self._parse_json_mapping(incoming_request)
        validated_payload = await self._sms_connector.process_inbound_sms(payload_mapping)
        return await self._execute_ingress_pipeline(incoming_request, validated_payload)

    async def _handle_list_staged_cases(self, incoming_request: Request) -> JSONResponse:
        """Lists all escalated claims currently staged in the district caseworker queue."""
        auth_error_response = self._verify_endpoint_bearer_token(
            incoming_request=incoming_request,
            expected_token=self._caseworker_api_token,
            endpoint_role="Caseworker API",
        )
        if auth_error_response is not None:
            return auth_error_response

        staged_cases = [
            self._officer_case_presenter.present_staged_case(case_item).model_dump(mode="json")
            for case_item in self._case_management_service.list_staged_cases()
        ]
        return JSONResponse(
            status_code=HTTPStatus.OK,
            content={"staged_cases": staged_cases},
        )

    async def _handle_caseworker_review(
        self, escalation_case_id: str, incoming_request: Request
    ) -> JSONResponse:
        """Processes a district officer manual review decision on a staged escalation ticket."""
        auth_error_response = self._verify_endpoint_bearer_token(
            incoming_request=incoming_request,
            expected_token=self._caseworker_api_token,
            endpoint_role="Caseworker API",
        )
        if auth_error_response is not None:
            return auth_error_response

        payload_mapping = await self._parse_json_mapping(incoming_request)
        review_outcome = CaseworkerReviewOutcomePayload.model_validate(payload_mapping)
        if review_outcome.escalation_case_id != escalation_case_id:
            return self._build_problem_response(
                http_status=HTTPStatus.BAD_REQUEST,
                error_type="https://api.agristack.gov.in/errors/case-id-mismatch",
                title="Escalation Case ID Mismatch",
                detail="Path escalation_case_id does not match payload escalation_case_id.",
            )

        staged_case = self._case_management_service.get_staged_case(escalation_case_id)
        was_processed = await self._case_management_service.process_officer_review(review_outcome)
        if not was_processed or staged_case is None:
            return self._build_problem_response(
                http_status=HTTPStatus.NOT_FOUND,
                error_type="https://api.agristack.gov.in/errors/case-not-found",
                title="Staged Case Not Found",
                detail=f"Escalation ticket '{escalation_case_id}' is not staged for review.",
            )

        updated_status = self._case_management_service.get_case_status(escalation_case_id)
        disbursement_txn_id: str | None = None
        if updated_status is not None:
            disbursement_txn_id = self._persist_caseworker_review_decision(
                staged_case=staged_case,
                application_status=updated_status,
                review_outcome=review_outcome,
            )

        response_payload: dict[str, object] = {
            "escalation_case_id": escalation_case_id,
            "application_status": updated_status,
            "governance_action": review_outcome.governance_action,
            "reviewer_id": review_outcome.reviewer_id,
        }
        if disbursement_txn_id is not None:
            response_payload["disbursement_txn_id"] = disbursement_txn_id
            response_payload["disbursement_status"] = "PENDING"

        return JSONResponse(
            status_code=HTTPStatus.OK,
            content=response_payload,
        )

    async def _handle_payment_callback(self, incoming_request: Request) -> JSONResponse:
        """Processes asynchronous NPCI APBS / PFMS payment clearing callback webhooks."""
        auth_error_response = self._verify_bearer_token_if_configured(incoming_request)
        if auth_error_response is not None:
            return auth_error_response

        payload_mapping = await self._parse_json_mapping(incoming_request)
        callback_payload = DisbursementCallbackPayload.model_validate(payload_mapping)
        return self._reconcile_and_build_callback_response(callback_payload)

    async def _handle_audit_funnel(self, incoming_request: Request) -> JSONResponse:
        """Returns the window-deduplicated Citizen Journey Funnel analytical rows."""
        auth_error_response = self._verify_endpoint_bearer_token(
            incoming_request=incoming_request,
            expected_token=self._audit_api_token,
            endpoint_role="CAG Audit API",
        )
        if auth_error_response is not None:
            return auth_error_response

        funnel_rows = self._ledger_persistence_service.fetch_deduplicated_citizen_journey_funnel()
        return JSONResponse(
            status_code=HTTPStatus.OK,
            content={"funnel_rows": funnel_rows},
        )

    async def _handle_audit_history(self, claim_id: str, incoming_request: Request) -> JSONResponse:
        """Returns the immutable SQL trigger governance audit trail for a specific claim."""
        auth_error_response = self._verify_endpoint_bearer_token(
            incoming_request=incoming_request,
            expected_token=self._audit_api_token,
            endpoint_role="CAG Audit API",
        )
        if auth_error_response is not None:
            return auth_error_response

        try:
            normalized_claim_id = normalize_required_claim_id(claim_id)
        except ValueError as validation_error:
            reason_text = str(validation_error)
            return self._build_problem_response(
                http_status=HTTPStatus.UNPROCESSABLE_ENTITY,
                error_type="https://api.agristack.gov.in/errors/invalid-payload",
                title="Invalid Claim Identifier",
                detail=f"Path parameter {reason_text}",
                invalid_params=[{"field": "claim_id", "reason": reason_text}],
            )

        audit_history = self._ledger_persistence_service.fetch_governance_audit_history(
            claim_id=normalized_claim_id
        )
        return JSONResponse(
            status_code=HTTPStatus.OK,
            content={"claim_id": normalized_claim_id, "audit_history": audit_history},
        )

    async def _handle_debug_records(self, incoming_request: Request) -> JSONResponse:
        """Returns full Zero-PII lifecycle snapshots across all 4 ledger tables for debugging."""
        auth_error_response = self._verify_endpoint_bearer_token(
            incoming_request=incoming_request,
            expected_token=self._audit_api_token,
            endpoint_role="CAG Audit API",
        )
        if auth_error_response is not None:
            return auth_error_response

        raw_limit = incoming_request.query_params.get("limit", "200")
        try:
            limit_value = max(1, min(int(raw_limit), 500))
        except ValueError:
            limit_value = 200

        channel_filter = (incoming_request.query_params.get("channel") or "").strip().upper()
        status_filter = (incoming_request.query_params.get("status") or "").strip().upper()
        search_query = (incoming_request.query_params.get("search") or "").strip().lower()

        all_records = self._ledger_persistence_service.fetch_all_record_lifecycles(
            limit=limit_value
        )
        summary = self._summarize_debug_records(all_records)
        filtered_records = [
            record
            for record in all_records
            if self._record_matches_debug_filters(
                record=record,
                channel_filter=channel_filter,
                status_filter=status_filter,
                search_query=search_query,
            )
        ]
        readiness = self._ledger_persistence_service.check_readiness()
        return JSONResponse(
            status_code=HTTPStatus.OK,
            content={
                "summary": summary,
                "readiness": {
                    "is_ready": readiness.is_ready,
                    "dialect": readiness.dialect,
                    "immutable_audit_triggers_verified": not readiness.missing_triggers,
                },
                "records": filtered_records,
            },
        )

    async def _handle_debug_registries(self, incoming_request: Request) -> JSONResponse:
        """Returns a Zero-PII directory of active Fake Sovereign Registries for inspection."""
        auth_error_response = self._verify_endpoint_bearer_token(
            incoming_request=incoming_request,
            expected_token=self._audit_api_token,
            endpoint_role="CAG Audit API",
        )
        if auth_error_response is not None:
            return auth_error_response

        if self._fake_registry_store is not None:
            return JSONResponse(
                status_code=HTTPStatus.OK,
                content=self._fake_registry_store.describe_public_sandbox_roster(),
            )
        return JSONResponse(
            status_code=HTTPStatus.OK,
            content={
                "mode": "LIVE_SOVEREIGN_DPI",
                "farmers": [],
                "parcels": [],
                "dcs_calamity_records": [],
                "policy_gazette": [],
                "disbursements_recorded": 0,
            },
        )

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    def _build_fastapi_app(self) -> FastAPI:
        """Constructs the FastAPI application, registers exception handlers, and mounts routes."""
        fastapi_app = FastAPI(
            title="AgriStack DBT Core — Sovereign Zero-Trust DPI Orchestrator",
            description=(
                "Zero-Trust Direct Benefit Transfer (DBT) intake, 3-Gate deterministic "
                "governance, AgriStack UFSI/DCS & NPCI APBS/PFMS orchestration engine "
                "(DPGA Nomination GID0094462)."
            ),
            version="0.1.0",
            license_info={
                "name": "MIT License",
                "url": "https://opensource.org/licenses/MIT",
            },
            openapi_tags=OPENAPI_TAGS_METADATA,
        )
        fastapi_app.add_exception_handler(
            ValidationError,
            validation_exception_handler,  # type: ignore[arg-type]
        )
        fastapi_app.add_exception_handler(
            json.JSONDecodeError,
            self._handle_malformed_json_exception,
        )
        fastapi_app.add_exception_handler(
            UnicodeDecodeError,
            self._handle_malformed_json_exception,
        )

        fastapi_app.middleware("http")(self._request_observability_middleware)

        fastapi_app.add_api_route(
            _HEALTH_PATH,
            self._handle_health_check,
            methods=["GET"],
            tags=[TAG_SYSTEM_READINESS],
            summary="Verify State Data Centre & container liveness",
        )
        fastapi_app.add_api_route(
            _READY_PATH,
            self._handle_readiness_check,
            methods=["GET"],
            tags=[TAG_SYSTEM_READINESS],
            summary="Verify DB connectivity (SELECT 1) and immutable CAG audit tables/triggers",
        )
        fastapi_app.add_api_route(
            _METRICS_PATH,
            self._handle_metrics,
            methods=["GET"],
            tags=[TAG_SYSTEM_READINESS],
            summary="Export Prometheus metrics for requests, Gate-3, firewall, and latency",
        )
        if self._enable_sandbox_ui:
            fastapi_app.add_api_route(
                _ROOT_UI_PATH,
                self._handle_sandbox_dashboard,
                methods=["GET"],
                response_class=HTMLResponse,
                include_in_schema=False,
            )
            fastapi_app.add_api_route(
                _SANDBOX_UI_PATH,
                self._handle_sandbox_dashboard,
                methods=["GET"],
                tags=[TAG_SYSTEM_READINESS],
                response_class=HTMLResponse,
                summary="Interactive Citizen Multichannel Experience & Zero-Trust Sandbox UI",
            )
            fastapi_app.add_api_route(
                _DEBUGGER_UI_PATH,
                self._handle_record_debugger,
                methods=["GET"],
                tags=[TAG_CASEWORKER_AND_AUDIT],
                response_class=HTMLResponse,
                summary="Interactive Zero-PII Record Lifecycle Debugger UI",
            )
            fastapi_app.add_api_route(
                _SANDBOX_MEDIA_UPLOAD_PATH,
                self._handle_sandbox_media_upload,
                methods=["POST"],
                include_in_schema=False,
            )
            fastapi_app.add_api_route(
                _SANDBOX_MEDIA_DOWNLOAD_PATH,
                self._handle_sandbox_media_download,
                methods=["GET"],
                include_in_schema=False,
            )
        fastapi_app.add_api_route(
            _WHATSAPP_WEBHOOK_PATH,
            self._handle_whatsapp_webhook,
            methods=["POST"],
            tags=[TAG_MULTICHANNEL_WEBHOOKS],
            summary="Process Glific / Meta WhatsApp Cloud API citizen webhook",
            openapi_extra=build_request_body_openapi_extra(
                schema=WhatsAppIngressPayload.model_json_schema(),
                example=WHATSAPP_OPENAPI_EXAMPLE,
            ),
        )
        fastapi_app.add_api_route(
            _IVR_WEBHOOK_PATH,
            self._handle_ivr_webhook,
            methods=["POST"],
            tags=[TAG_MULTICHANNEL_WEBHOOKS],
            summary="Process SIP telephony IVR voice session webhook",
            openapi_extra=build_request_body_openapi_extra(
                schema=IvrIngressPayload.model_json_schema(),
                example=IVR_OPENAPI_EXAMPLE,
            ),
        )
        fastapi_app.add_api_route(
            _USSD_WEBHOOK_PATH,
            self._handle_ussd_webhook,
            methods=["POST"],
            tags=[TAG_MULTICHANNEL_WEBHOOKS],
            summary="Process SS7/SIGTRAN USSD (*99# / *147#) fast-path menu webhook",
            openapi_extra=build_request_body_openapi_extra(
                schema=UssdIngressPayload.model_json_schema(),
                example=USSD_OPENAPI_EXAMPLE,
            ),
        )
        fastapi_app.add_api_route(
            _SMS_WEBHOOK_PATH,
            self._handle_sms_webhook,
            methods=["POST"],
            tags=[TAG_MULTICHANNEL_WEBHOOKS],
            summary="Process TRAI DLT transactional SMS citizen webhook",
            openapi_extra=build_request_body_openapi_extra(
                schema=SmsIngressPayload.model_json_schema(),
                example=SMS_OPENAPI_EXAMPLE,
            ),
        )
        fastapi_app.add_api_route(
            _PAYMENT_CALLBACK_WEBHOOK_PATH,
            self._handle_payment_callback,
            methods=["POST"],
            tags=[TAG_DISBURSEMENT_CALLBACKS],
            summary="Reconcile asynchronous NPCI APBS / PFMS settlement callback",
            openapi_extra=build_request_body_openapi_extra(
                schema=DisbursementCallbackPayload.model_json_schema(),
                example=PAYMENT_CALLBACK_OPENAPI_EXAMPLE,
            ),
        )
        fastapi_app.add_api_route(
            _CASEWORKER_LIST_PATH,
            self._handle_list_staged_cases,
            methods=["GET"],
            tags=[TAG_CASEWORKER_AND_AUDIT],
            summary="List staged OpenG2P / OpenSPP caseworker escalation tickets",
        )
        fastapi_app.add_api_route(
            _CASEWORKER_REVIEW_PATH,
            self._handle_caseworker_review,
            methods=["POST"],
            tags=[TAG_CASEWORKER_AND_AUDIT],
            summary="Submit district officer manual adjudication for an escalated claim",
            openapi_extra=build_request_body_openapi_extra(
                schema=CaseworkerReviewOutcomePayload.model_json_schema(),
                example=CASEWORKER_REVIEW_OPENAPI_EXAMPLE,
            ),
        )
        fastapi_app.add_api_route(
            _AUDIT_FUNNEL_PATH,
            self._handle_audit_funnel,
            methods=["GET"],
            tags=[TAG_CASEWORKER_AND_AUDIT],
            summary="Export window-deduplicated Zero-PII Citizen Journey Funnel rows",
        )
        fastapi_app.add_api_route(
            _AUDIT_HISTORY_PATH,
            self._handle_audit_history,
            methods=["GET"],
            tags=[TAG_CASEWORKER_AND_AUDIT],
            summary="Export append-only SQL trigger CAG audit history for a claim",
        )
        fastapi_app.add_api_route(
            _DEBUG_RECORDS_PATH,
            self._handle_debug_records,
            methods=["GET"],
            tags=[TAG_CASEWORKER_AND_AUDIT],
            summary="Inspect complete cross-table Zero-PII lifecycle snapshots for all records",
        )
        fastapi_app.add_api_route(
            _DEBUG_REGISTRIES_PATH,
            self._handle_debug_registries,
            methods=["GET"],
            tags=[TAG_CASEWORKER_AND_AUDIT],
            summary="Inspect seeded Zero-PII Fake Sovereign Registries (Farmer, Land, DCS, Policy)",
        )
        return fastapi_app

    def _reconcile_and_build_callback_response(
        self, callback_payload: DisbursementCallbackPayload
    ) -> JSONResponse:
        """Reconciles a validated DisbursementCallbackPayload in the ledger and formats response."""
        was_reconciled = self._ledger_persistence_service.reconcile_disbursement_callback(
            callback_payload
        )
        if not was_reconciled:
            return self._build_problem_response(
                http_status=HTTPStatus.CONFLICT,
                error_type="https://api.agristack.gov.in/errors/payment-reconciliation-failed",
                title="Payment Callback Reconciliation Failed",
                detail=(
                    f"Disbursement transaction '{callback_payload.disbursement_txn_id}' was not "
                    "found or violated monotonic state progression."
                ),
            )

        return JSONResponse(
            status_code=HTTPStatus.OK,
            content={
                "disbursement_txn_id": callback_payload.disbursement_txn_id,
                "disbursement_status": callback_payload.disbursement_status,
                "bank_reference_id": callback_payload.bank_reference_id,
                "reconciled": True,
            },
        )

    def _verify_bearer_token_if_configured(self, incoming_request: Request) -> JSONResponse | None:
        """Verifies Authorization Bearer token when carrier_bearer_token is configured."""
        return self._verify_endpoint_bearer_token(
            incoming_request=incoming_request,
            expected_token=self._carrier_bearer_token,
            endpoint_role="Carrier",
            is_webhook=True,
        )

    def _verify_endpoint_bearer_token(
        self,
        *,
        incoming_request: Request,
        expected_token: str | None,
        endpoint_role: str,
        is_webhook: bool = False,
    ) -> JSONResponse | None:
        """Verifies timing-safe Authorization Bearer token when configured or in production."""
        error_type = (
            "https://api.agristack.gov.in/errors/unauthorized-webhook"
            if is_webhook
            else "https://api.agristack.gov.in/errors/unauthorized-api-request"
        )
        error_title = "Unauthorized Carrier Webhook" if is_webhook else "Unauthorized API Request"
        if expected_token is None:
            if is_production():
                return self._build_problem_response(
                    http_status=HTTPStatus.UNAUTHORIZED,
                    error_type=error_type,
                    title=error_title,
                    detail=f"{endpoint_role} authentication token is not configured in production.",
                )
            return None

        auth_header = incoming_request.headers.get(_AUTHORIZATION_HEADER_NAME)
        is_valid_token = CarrierAuthValidator.validate_carrier_bearer_token(
            auth_header=auth_header,
            expected_token=expected_token,
        )
        if not is_valid_token:
            return self._build_problem_response(
                http_status=HTTPStatus.UNAUTHORIZED,
                error_type=error_type,
                title=error_title,
                detail=f"Invalid or missing {endpoint_role} Bearer token in Authorization header.",
            )
        return None

    async def _execute_ingress_pipeline(
        self,
        incoming_request: Request,
        validated_payload: (
            WhatsAppIngressPayload | IvrIngressPayload | UssdIngressPayload | SmsIngressPayload
        ),
    ) -> JSONResponse:
        """Runs the Layer 2-4 intake pipeline and maps security errors to RFC 7807 responses."""
        language_locale = self._resolve_language_locale(incoming_request, validated_payload)

        try:
            intake_result = await self._public_agent_api.process_raw_ingress(
                raw_payload=validated_payload,
                language_locale=language_locale,
            )
        except SessionOwnershipMismatchError as ownership_error:
            return self._build_problem_response(
                http_status=HTTPStatus.FORBIDDEN,
                error_type="https://api.agristack.gov.in/errors/session-ownership-mismatch",
                title="Session Ownership Mismatch",
                detail=str(ownership_error),
            )
        except PermissionError as rate_limit_error:
            return self._build_problem_response(
                http_status=HTTPStatus.TOO_MANY_REQUESTS,
                error_type="https://api.agristack.gov.in/errors/rate-limit-exceeded",
                title="Rate Limit Exceeded",
                detail=str(rate_limit_error),
            )
        except AudioPayloadTooLargeError as oversized_audio_error:
            return JSONResponse(
                status_code=HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                content=oversized_audio_error.to_problem_details(),
            )
        except ValueError as security_error:
            return self._build_problem_response(
                http_status=HTTPStatus.BAD_REQUEST,
                error_type="https://api.agristack.gov.in/errors/security-validation-failed",
                title="Security or Intake Validation Failed",
                detail=str(security_error),
            )

        self._metrics_registry.record_intake_outcome(intake_result)
        return JSONResponse(
            status_code=HTTPStatus.OK,
            content=self._serialize_intake_result(intake_result),
        )

    async def _request_observability_middleware(
        self,
        incoming_request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Propagates/generates X-Request-ID, updates metrics, and emits Zero-PII JSON logs."""
        request_id = self._resolve_sanitized_request_id(incoming_request)
        incoming_request.state.request_id = request_id
        started_at = time.perf_counter()

        try:
            outgoing_response = await call_next(incoming_request)
        except Exception:
            duration_seconds = time.perf_counter() - started_at
            route_label = self._resolve_route_label(incoming_request)
            self._metrics_registry.record_http_request(
                method=incoming_request.method,
                route_label=route_label,
                status_code=int(HTTPStatus.INTERNAL_SERVER_ERROR),
                duration_seconds=duration_seconds,
            )
            self._emit_zero_pii_access_log(
                request_id=request_id,
                method=incoming_request.method,
                raw_path=incoming_request.url.path,
                route_label=route_label,
                status_code=int(HTTPStatus.INTERNAL_SERVER_ERROR),
                duration_seconds=duration_seconds,
            )
            raise

        duration_seconds = time.perf_counter() - started_at
        route_label = self._resolve_route_label(incoming_request)
        self._metrics_registry.record_http_request(
            method=incoming_request.method,
            route_label=route_label,
            status_code=outgoing_response.status_code,
            duration_seconds=duration_seconds,
        )
        outgoing_response.headers[_REQUEST_ID_HEADER_NAME] = request_id
        self._emit_zero_pii_access_log(
            request_id=request_id,
            method=incoming_request.method,
            raw_path=incoming_request.url.path,
            route_label=route_label,
            status_code=outgoing_response.status_code,
            duration_seconds=duration_seconds,
        )
        return outgoing_response

    @staticmethod
    def _resolve_sanitized_request_id(incoming_request: Request) -> str:
        """Propagates a sanitized caller X-Request-ID or generates a fresh UUID4 identifier."""
        raw_header = incoming_request.headers.get(_REQUEST_ID_HEADER_NAME)
        if raw_header is None or not raw_header.strip():
            return str(uuid.uuid4())
        single_line_id = raw_header.replace("\r", "").replace("\n", "").strip()
        bounded_id = single_line_id[:_MAX_REQUEST_ID_LENGTH]
        return PiiPurgeGuard.redact_all(bounded_id, session_id="request-id")

    @staticmethod
    def _resolve_route_label(incoming_request: Request) -> str:
        """Returns normalized FastAPI route template path to avoid high-cardinality PII labels."""
        matched_route = incoming_request.scope.get("route")
        route_path = getattr(matched_route, "path", None)
        if isinstance(route_path, str) and route_path:
            return route_path
        return _UNMATCHED_ROUTE_LABEL

    @staticmethod
    def _emit_zero_pii_access_log(  # noqa: PLR0913
        *,
        request_id: str,
        method: str,
        raw_path: str,
        route_label: str,
        status_code: int,
        duration_seconds: float,
    ) -> None:
        """Emits a structured JSON access/audit log strictly scrubbed via PiiPurgeGuard."""
        safe_path = PiiPurgeGuard.redact_all(raw_path, session_id=request_id)
        log_record = {
            "duration_ms": round(duration_seconds * 1000.0, 3),
            "event": "http_request",
            "method": method.upper(),
            "path": safe_path,
            "request_id": request_id,
            "route": route_label,
            "status_code": status_code,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        serialized_record = json.dumps(log_record, separators=(",", ":"), sort_keys=True)
        scrubbed_record = PiiPurgeGuard.redact_all(serialized_record, session_id=request_id)
        logger.info("%s", scrubbed_record)

    def _persist_caseworker_review_decision(
        self,
        staged_case: CaseworkerCaseReviewPayload,
        application_status: ApplicationStatus,
        review_outcome: CaseworkerReviewOutcomePayload,
    ) -> str | None:
        """Updates application_governance_ledger with officer review outcome and fires trigger."""
        eligibility_status = EligibilityStatus.REQUIRES_REVIEW
        disbursement_txn_id: str | None = None
        disbursement_status: str | None = None
        if review_outcome.governance_action == GovernanceAction.MANUAL_APPROVE:
            eligibility_status = EligibilityStatus.ELIGIBLE
            disbursement_txn_id = generate_disbursement_txn_id(review_outcome.reviewed_at)
            disbursement_status = "PENDING"
        if review_outcome.governance_action == GovernanceAction.MANUAL_REJECT:
            eligibility_status = EligibilityStatus.INELIGIBLE

        existing_claim = self._ledger_persistence_service.fetch_claim_for_ticket(
            claim_id=staged_case.claim_id,
            session_id=str(staged_case.session_id),
            tokenized_identity_hash=staged_case.tokenized_citizen_id,
        )
        raw_existing_metadata = (
            existing_claim.get("governance_metadata") if existing_claim is not None else None
        )
        metadata = self._merge_caseworker_review_metadata(
            raw_existing_metadata=raw_existing_metadata,
            staged_case=staged_case,
            review_outcome=review_outcome,
            disbursement_txn_id=disbursement_txn_id,
        )

        # Fallback to linked claim_id or legacy claim-{session_id} only for upgraded rows where
        # caseworker_review_queue.claim_id was not populated before UUID4 claim IDs.
        resolved_claim_id = (
            staged_case.claim_id
            or (str(existing_claim["claim_id"]) if existing_claim is not None else None)
            or build_legacy_claim_id(staged_case.session_id)
        )
        self._ledger_persistence_service.record_governance_decision(
            claim_id=resolved_claim_id,
            session_id=staged_case.session_id,
            payload_id=staged_case.payload_id,
            tokenized_identity_hash=staged_case.tokenized_citizen_id,
            application_status=str(application_status),
            claimant_eligibility_status=str(eligibility_status),
            governance_action=str(review_outcome.governance_action),
            evaluated_at=review_outcome.reviewed_at.isoformat(),
            disbursement_status=disbursement_status,
            governance_metadata=metadata,
        )
        return disbursement_txn_id

    @staticmethod
    def _merge_caseworker_review_metadata(
        *,
        raw_existing_metadata: object,
        staged_case: CaseworkerCaseReviewPayload,
        review_outcome: CaseworkerReviewOutcomePayload,
        disbursement_txn_id: str | None,
    ) -> dict[str, object]:
        """Merges officer review fields onto persisted cadastral/SDRF metadata without wiping it."""
        # Preserve persisted cadastral evidence, SDRF rate/bounds flags, DCS status, and
        # verification checks across officer REQUEST_MORE_INFO / MANUAL_APPROVE / MANUAL_REJECT
        # updates rather than overwriting governance_metadata with a sparse review-only dict.
        metadata: dict[str, object] = (
            dict(raw_existing_metadata) if isinstance(raw_existing_metadata, dict) else {}
        )
        metadata["reviewer_id"] = review_outcome.reviewer_id
        metadata["escalation_case_id"] = review_outcome.escalation_case_id
        metadata["review_notes"] = review_outcome.review_notes
        if clean_optional_text(metadata.get("active_season")) is None:
            metadata["active_season"] = get_active_crop_season(review_outcome.reviewed_at)
        for entity_key, metadata_key in (
            (DomainEntityKey.DISTRICT, "verified_district"),
            (DomainEntityKey.CROP_NAME, "verified_crop_name"),
            (DomainEntityKey.SURVEY_NUMBER, "verified_survey_number"),
        ):
            if clean_optional_text(metadata.get(metadata_key)) is not None:
                continue
            cleaned_entity = clean_optional_text(staged_case.extracted_entities.get(entity_key))
            if cleaned_entity is not None:
                metadata[metadata_key] = cleaned_entity
        if disbursement_txn_id is not None:
            metadata["disbursement_txn_id"] = disbursement_txn_id
        if review_outcome.approved_amount is not None:
            metadata["approval_amount"] = review_outcome.approved_amount
        if review_outcome.rejection_reason is not None:
            metadata["rejection_reason"] = str(review_outcome.rejection_reason)
        return metadata

    @classmethod
    def _handle_malformed_json_exception(
        cls,
        _incoming_request: Request,
        _decode_error: Exception,
    ) -> JSONResponse:
        """Returns RFC 7807 HTTP 400 Bad Request for syntactically invalid JSON payloads."""
        return cls._build_problem_response(
            http_status=HTTPStatus.BAD_REQUEST,
            error_type="https://api.agristack.gov.in/errors/malformed-json",
            title="Malformed JSON Payload",
            detail="Request body must be valid UTF-8 encoded JSON.",
        )

    @staticmethod
    async def _parse_json_mapping(incoming_request: Request) -> Mapping[str, object]:
        """Parses HTTP request JSON body into a dictionary mapping, rejecting NaN/Infinity."""
        raw_body_bytes = await incoming_request.body()
        parsed_body: Any = json.loads(
            raw_body_bytes.decode("utf-8"),
            parse_constant=_reject_non_finite_json_constant,
        )
        if not isinstance(parsed_body, Mapping):
            return {}
        return parsed_body

    @staticmethod
    def _resolve_language_locale(
        incoming_request: Request,
        validated_payload: (
            WhatsAppIngressPayload
            | IvrIngressPayload
            | UssdIngressPayload
            | SmsIngressPayload
            | None
        ) = None,
    ) -> LanguageLocale:
        """Resolves locale from X-Language-Locale header, auto-detecting Devanagari user input."""
        raw_locale = incoming_request.headers.get(_LANGUAGE_HEADER_NAME)
        resolved = LanguageLocale.HINDI
        if raw_locale is not None:
            try:
                resolved = LanguageLocale(raw_locale.strip())
            except ValueError:
                resolved = LanguageLocale.HINDI

        if resolved == LanguageLocale.ENGLISH and validated_payload is not None:
            candidate_text = getattr(validated_payload, "text_body", None) or ""
            if any("\u0900" <= char <= "\u097f" for char in candidate_text):
                return LanguageLocale.HINDI
        return resolved

    @staticmethod
    def _serialize_intake_result(intake_result: PublicAgentIntakeResult) -> dict[str, object]:
        """Serializes PublicAgentIntakeResult into a JSON-compatible dictionary."""
        orchestration_outcome = intake_result.orchestration_result
        outbound_payload = (
            intake_result.outbound_notification.model_dump(mode="json")
            if intake_result.outbound_notification is not None
            else None
        )
        disbursement_payload = (
            orchestration_outcome.disbursement_callback.model_dump(mode="json")
            if orchestration_outcome.disbursement_callback is not None
            else None
        )
        return {
            "session_id": intake_result.session_id,
            "claim_id": orchestration_outcome.claim_id,
            "channel_type": intake_result.channel_type,
            "tokenized_citizen_id": intake_result.intake_payload.tokenized_citizen_id,
            "detected_threat_category": intake_result.intake_payload.detected_threat_category,
            "requires_reprompt": orchestration_outcome.requires_reprompt,
            "reprompt_message": orchestration_outcome.reprompt_message,
            "approved_amount": orchestration_outcome.approved_amount,
            "disbursement_callback": disbursement_payload,
            "extracted_entities": orchestration_outcome.extracted_entities.model_dump(mode="json"),
            "governance_outcome": orchestration_outcome.governance_outcome.model_dump(mode="json"),
            "outbound_notification": outbound_payload,
            "transmission_ack": intake_result.transmission_ack.model_dump(mode="json"),
        }

    @staticmethod
    def _summarize_debug_records(records: list[dict[str, object]]) -> dict[str, int]:
        """Aggregates top-level KPI counters across all lifecycle records."""
        counts: dict[str, int] = {
            "total_sessions": len(records),
            "total_claims": 0,
            "approved": 0,
            "under_review": 0,
            "rejected": 0,
            "pending_input": 0,
            "disbursement_success": 0,
            "disbursement_pending": 0,
            "disbursement_failed": 0,
            "audit_events": 0,
        }
        for record in records:
            audit_rows = record.get("audit_history")
            if isinstance(audit_rows, list):
                counts["audit_events"] += len(audit_rows)
            claim = record.get("governance_claim")
            if not isinstance(claim, dict):
                counts["pending_input"] += 1
                continue
            counts["total_claims"] += 1
            application_status = str(claim.get("application_status") or "").upper()
            if application_status == "APPROVED":
                counts["approved"] += 1
            elif application_status == "UNDER_REVIEW":
                counts["under_review"] += 1
            elif application_status == "REJECTED":
                counts["rejected"] += 1
            disbursement_status = str(claim.get("disbursement_status") or "").upper()
            if disbursement_status == "SUCCESS":
                counts["disbursement_success"] += 1
            elif disbursement_status in {"PENDING", "INITIATED"}:
                counts["disbursement_pending"] += 1
            elif disbursement_status in {"FAILED", "RETURNED"}:
                counts["disbursement_failed"] += 1
        return counts

    @staticmethod
    def _record_matches_debug_filters(
        *,
        record: dict[str, object],
        channel_filter: str,
        status_filter: str,
        search_query: str,
    ) -> bool:
        """Evaluates optional channel, status, and substring search filters for a record."""
        if channel_filter and str(record.get("ingress_channel") or "").upper() != channel_filter:
            return False
        claim = record.get("governance_claim")
        claim_dict = claim if isinstance(claim, dict) else None
        effective_status = (
            str(claim_dict.get("application_status") or "").upper()
            if claim_dict is not None
            else "PENDING_INPUT"
        )
        if status_filter and effective_status != status_filter:
            return False
        if not search_query:
            return True
        serialized = json.dumps(record, default=str).lower()
        return search_query in serialized

    @classmethod
    def _build_unauthorized_response(cls, detail: str) -> JSONResponse:
        """Constructs an RFC 7807 401 Unauthorized JSONResponse."""
        return cls._build_problem_response(
            http_status=HTTPStatus.UNAUTHORIZED,
            error_type="https://api.agristack.gov.in/errors/unauthorized-webhook",
            title="Unauthorized Carrier Webhook",
            detail=detail,
        )

    @staticmethod
    def _build_problem_response(
        http_status: HTTPStatus,
        error_type: str,
        title: str,
        detail: str,
        *,
        invalid_params: list[dict[str, str]] | None = None,
    ) -> JSONResponse:
        """Constructs a standardized RFC 7807 Problem Details JSONResponse."""
        content: dict[str, object] = {
            "type": error_type,
            "title": title,
            "status": int(http_status),
            "detail": detail,
        }
        if invalid_params is not None:
            content["invalid_params"] = invalid_params
        return JSONResponse(
            status_code=http_status,
            content=content,
        )

    def _resolve_sandbox_audio_clip(self, audio_url: str) -> tuple[bytes, str] | None:
        """Resolves a local /sandbox/media/<media_id>.wav URL into in-RAM audio bytes."""
        marker = "/sandbox/media/"
        if marker not in audio_url:
            return None
        tail = audio_url.split(marker, maxsplit=1)[1].split("?", maxsplit=1)[0].strip()
        if not tail:
            return None
        media_id = tail.removesuffix(".wav")
        audio_clip = self._sandbox_audio_store.get_audio_clip(media_id)
        if audio_clip is None:
            return None
        return audio_clip.audio_bytes, audio_clip.media_type


def create_public_agent_http_app(  # noqa: PLR0913
    *,
    whatsapp_app_secret: str | None = None,
    carrier_bearer_token: str | None = None,
    database_url: str | None = None,
    enable_sandbox_ui: bool | None = None,
    caseworker_api_token: str | None = None,
    audit_api_token: str | None = None,
    fake_registry_store: FakeSovereignRegistryStore | None = None,
    scheme_policy_service: SchemePolicyService | None = None,
) -> FastAPI:
    """Factory function constructing the FastAPI application for Uvicorn ASGI workers.

    Loads WHATSAPP_APP_SECRET, CARRIER_BEARER_TOKEN, CASEWORKER_API_TOKEN, AUDIT_API_TOKEN,
    and ENABLE_SANDBOX_UI from environment variables when explicit keyword arguments are omitted,
    and enforces fail-closed startup security invariants before initializing persistence or
    collaborators in production.
    """
    security_settings = _resolve_http_security_settings(
        whatsapp_app_secret=whatsapp_app_secret,
        carrier_bearer_token=carrier_bearer_token,
        caseworker_api_token=caseworker_api_token,
        audit_api_token=audit_api_token,
        enable_sandbox_ui=enable_sandbox_ui,
    )
    persistence_service = LedgerPersistenceService(database_url=database_url)
    server = PublicAgentHttpServer(
        ledger_persistence_service=persistence_service,
        fake_registry_store=fake_registry_store,
        scheme_policy_service=scheme_policy_service,
        whatsapp_app_secret=security_settings.whatsapp_app_secret,
        carrier_bearer_token=security_settings.carrier_bearer_token,
        caseworker_api_token=security_settings.caseworker_api_token,
        audit_api_token=security_settings.audit_api_token,
        enable_sandbox_ui=security_settings.enable_sandbox_ui,
    )
    return server.app


@dataclass(frozen=True)
class _ResolvedHttpSecuritySettings:
    """Resolved HTTP authentication secrets and sandbox UI flag after env/kwarg reconciliation."""

    whatsapp_app_secret: str | None
    carrier_bearer_token: str | None
    caseworker_api_token: str | None
    audit_api_token: str | None
    enable_sandbox_ui: bool


def _reject_non_finite_json_constant(constant_token: str) -> NoReturn:
    """Rejects non-RFC-8259 JSON constants (NaN, Infinity, -Infinity) during body parsing."""
    raise json.JSONDecodeError(
        f"Non-finite JSON constant '{constant_token}' is not permitted",
        constant_token,
        0,
    )


def _resolve_http_security_settings(
    *,
    whatsapp_app_secret: str | None,
    carrier_bearer_token: str | None,
    caseworker_api_token: str | None,
    audit_api_token: str | None,
    enable_sandbox_ui: bool | None,
) -> _ResolvedHttpSecuritySettings:
    """Resolves HTTP auth and sandbox UI settings from kwargs or env with fail-closed checks."""
    resolved_whatsapp_secret = (
        (whatsapp_app_secret.strip() or None)
        if whatsapp_app_secret is not None
        else get_whatsapp_app_secret()
    )
    resolved_carrier_token = (
        (carrier_bearer_token.strip() or None)
        if carrier_bearer_token is not None
        else get_carrier_bearer_token()
    )
    resolved_caseworker_token = (
        (caseworker_api_token.strip() or None)
        if caseworker_api_token is not None
        else get_caseworker_api_token()
    )
    resolved_audit_token = (
        (audit_api_token.strip() or None) if audit_api_token is not None else get_audit_api_token()
    )
    resolved_enable_sandbox_ui = (
        enable_sandbox_ui if enable_sandbox_ui is not None else get_enable_sandbox_ui()
    )
    validate_production_security_settings(
        whatsapp_app_secret=resolved_whatsapp_secret or "",
        carrier_bearer_token=resolved_carrier_token or "",
        caseworker_api_token=resolved_caseworker_token or "",
        audit_api_token=resolved_audit_token or "",
        enable_sandbox_ui=resolved_enable_sandbox_ui,
    )
    return _ResolvedHttpSecuritySettings(
        whatsapp_app_secret=resolved_whatsapp_secret,
        carrier_bearer_token=resolved_carrier_token,
        caseworker_api_token=resolved_caseworker_token,
        audit_api_token=resolved_audit_token,
        enable_sandbox_ui=resolved_enable_sandbox_ui,
    )
