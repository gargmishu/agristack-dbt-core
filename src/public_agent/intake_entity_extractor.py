"""Layer 3 Intake Entity Extractor (Modality Transcription & SLM Extraction).

Converts Layer 2 canonical intake payloads into structured domain entities:
1. Fast-path deterministic mapping for structured inputs (USSD / DTMF menu keypresses).
2. Speech-to-text transcription via Bhashini ASR for audio streams.
3. Natural language domain entity extraction via sovereign Small Language Models (SLM).

See: decisions/step3.4_layer3_intake_gateway_and_connectors.md
See: decisions/step2.0_canonical_domain_schemas.md (Section 4.2)
See: decisions/step3.3_layer4_orchestrator_brain.md
"""

import logging
from typing import Final

from httpx import AsyncClient

from src.config.service_settings import (
    get_max_audio_payload_bytes,
    get_sandbox_strict_registry_mode,
    get_semantic_injection_fail_closed,
)
from src.data_models.common import (
    ApplicationIntent,
    DomainEntities,
    DomainEntityKey,
)
from src.data_models.governance import ExtractedEntityPayload
from src.data_models.public_agent import PublicAgentStandardizedIntakePayload
from src.errors.service_errors import AudioPayloadTooLargeError
from src.gateway.adversarial_prompt_firewall import AdversarialPromptFirewall
from src.gateway.pii_purge_guard import PiiPurgeGuard
from src.gateway.semantic_prompt_injection_classifier import (
    PromptInjectionClassifier,
    create_prompt_injection_classifier,
)
from src.services.ai import (
    BhashiniService,
    SlmExtractionContext,
    SlmExtractor,
    create_bhashini_service,
    create_slm_extractor,
    probe_remote_audio_size,
    validate_audio_payload_size,
)

logger = logging.getLogger(__name__)

__all__ = ["IntakeEntityExtractor"]

_FALLBACK_CONFIDENCE_SCORE: Final[float] = 0.40

_STRUCTURED_INTENT_MAP: Final[dict[str, ApplicationIntent]] = {
    "1": ApplicationIntent.APPLY_SUBSIDY,
    "2": ApplicationIntent.CHECK_STATUS,
    "3": ApplicationIntent.SUBMIT_APPEAL,
    "4": ApplicationIntent.SCHEME_INQUIRY,
}

_STRUCTURED_CROP_MAP: Final[dict[str, str]] = {
    "1": "Rice",
    "2": "Wheat",
    "3": "Sugarcane",
    "4": "Cotton",
    "5": "Onion",
    "6": "Soybean",
    "7": "Maize",
}

_STRUCTURED_PARCEL_MAP: Final[dict[str, tuple[str, str]]] = {
    "101": ("Karnal", "LAND-REC-2004"),
    "104": ("Sangrur", "LAND-REC-4008"),
    "124": ("Pune", "LAND-REC-1002"),
    "202": ("Karnal", "202/1B"),
    "204": ("Karnal", "LAND-REC-2004"),
    "306": ("Nashik", "LAND-REC-3006"),
    "000": ("Karnal", "000/0"),
}

_STRUCTURED_UNKNOWN_PARCEL_DISTRICTS: Final[dict[str, str]] = {
    "901": "Karnal",
    "904": "Sangrur",
    "924": "Pune",
    "999": "Karnal",
}

_STRUCTURED_DISTRICT_MAP: Final[dict[str, str]] = {
    "1": "Sangrur",
    "2": "Karnal",
    "3": "Pune",
}
_FOUR_SEGMENT_USSD_LENGTH: Final[int] = 4


class IntakeEntityExtractor:
    """Extracts structured domain entities from standardized public agent intake payloads.

    Coordinates acoustic speech transcription (Bhashini), unified cross-surface prompt-injection
    screening, and Small Language Model entity parsing (SLM) for unstructured modalities, or
    executes zero-latency fast-path bypass for structured menu selections.
    """

    def __init__(  # noqa: PLR0913
        self,
        bhashini_service: BhashiniService | None = None,
        slm_extractor: SlmExtractor | None = None,
        max_audio_payload_bytes: int | None = None,
        audio_probe_client: AsyncClient | None = None,
        *,
        semantic_classifier: PromptInjectionClassifier | None = None,
        semantic_guard_fail_closed: bool | None = None,
    ) -> None:
        """Initializes the entity extractor with AI and Layer 2B security dependencies.

        Args:
            bhashini_service: Optional Bhashini ASR/NMT client (defaults to standard client).
            slm_extractor: Optional sovereign SLM extraction client (defaults to SlmExtractor).
            max_audio_payload_bytes: Optional voice payload size ceiling override (defaults to
                MAX_AUDIO_PAYLOAD_BYTES / 5 MiB).
            audio_probe_client: Optional AsyncClient used to HEAD-probe remote audio URLs for
                Content-Length prior to live ASR transcription.
            semantic_classifier: Optional Layer 2B async semantic prompt-injection classifier
                (ShieldGemma 2 or Model Armor); defaults to environment factory when omitted.
            semantic_guard_fail_closed: Optional override controlling whether Layer 2B errors
                zero confidence and route to manual review (defaults to production policy).
        """
        self._bhashini = bhashini_service or create_bhashini_service()
        self._slm_extractor = slm_extractor or create_slm_extractor()
        self._max_audio_payload_bytes = max_audio_payload_bytes
        self._audio_probe_client = audio_probe_client
        self._semantic_classifier = (
            semantic_classifier
            if semantic_classifier is not None
            else create_prompt_injection_classifier()
        )
        self._semantic_guard_fail_closed = semantic_guard_fail_closed

    # -------------------------------------------------------------------------
    # Primary Public Workflow Entrypoint
    # -------------------------------------------------------------------------

    async def extract_entities(
        self,
        intake: PublicAgentStandardizedIntakePayload,
        *,
        extraction_context: SlmExtractionContext | None = None,
    ) -> ExtractedEntityPayload:
        """Extracts structured domain entities from standardized public agent intake.

        Args:
            intake: Validated PublicAgentStandardizedIntakePayload from Layer 2.
            extraction_context: Optional read-only non-PII pending-slot metadata (LLM-02).

        Returns:
            ExtractedEntityPayload containing parsed intent, domain entities, and confidence score.
        """
        # 1. Fast-Path: Structured USSD or Menu Selection Bypass
        if intake.structure_level.is_structured:
            logger.info(
                "Structured menu bypass applied for session=%s, channel=%s",
                intake.session_id,
                intake.channel_type,
            )
            return self._parse_structured_menu_input(intake.unprocessed_input_content)

        # 2. Layer 2 Perimeter Verdict Short-Circuit (Text Channels)
        if intake.detected_threat_category is not None:
            logger.warning(
                "Short-circuiting SLM extraction on Layer 2 threat for session=%s category=%s",
                intake.session_id,
                intake.detected_threat_category,
            )
            return AdversarialPromptFirewall.build_security_zeroed_payload()

        # 3. Audio Modality: Enforce size cap, transcribe via Bhashini ASR, redact PII in RAM
        text_to_extract = intake.unprocessed_input_content
        if intake.payload_type.is_audio:
            await self._enforce_audio_payload_size_cap(intake)
            try:
                raw_transcript = await self._bhashini.transcribe_audio(
                    audio_url=intake.unprocessed_input_content,
                    language_locale=intake.language_locale,
                )
                text_to_extract = PiiPurgeGuard.redact_all(
                    raw_transcript, session_id=intake.session_id
                )
            except AudioPayloadTooLargeError:
                raise
            except Exception as error:
                logger.warning(
                    "Audio transcription failed for session=%s: %s; using fallback",
                    intake.session_id,
                    error,
                )
                return self._create_fallback_extracted_payload()

        return await self._extract_from_sanitized_text(
            intake=intake,
            text_to_extract=text_to_extract,
            extraction_context=extraction_context,
        )

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    async def _enforce_audio_payload_size_cap(
        self,
        intake: PublicAgentStandardizedIntakePayload,
    ) -> None:
        """Enforces MAX_AUDIO_PAYLOAD_BYTES prior to live speech-to-text inference (HTTP 413)."""
        effective_max_bytes = (
            self._max_audio_payload_bytes
            if self._max_audio_payload_bytes is not None
            else get_max_audio_payload_bytes()
        )
        validate_audio_payload_size(
            intake.unprocessed_input_content,
            max_bytes=effective_max_bytes,
            audio_size_bytes=intake.audio_payload_bytes,
        )
        if self._audio_probe_client is not None and intake.audio_payload_bytes is None:
            await probe_remote_audio_size(
                intake.unprocessed_input_content,
                http_client=self._audio_probe_client,
                max_bytes=effective_max_bytes,
            )

    async def _extract_from_sanitized_text(
        self,
        *,
        intake: PublicAgentStandardizedIntakePayload,
        text_to_extract: str,
        extraction_context: SlmExtractionContext | None = None,
    ) -> ExtractedEntityPayload:
        """Runs Layer 2A/2B firewalls, SLM extraction, and post-extraction entity scan."""
        detected_threat = AdversarialPromptFirewall.inspect(text_to_extract)
        if detected_threat is not None:
            logger.warning(
                "Unified Layer 2A/3 firewall blocked prompt injection for session=%s "
                "channel=%s category=%s",
                intake.session_id,
                intake.channel_type,
                detected_threat,
            )
            return AdversarialPromptFirewall.build_security_zeroed_payload()

        if await self._is_blocked_by_semantic_guard(
            intake=intake,
            sanitized_text=text_to_extract,
        ):
            return AdversarialPromptFirewall.build_security_zeroed_payload()

        if extraction_context is not None:
            extracted_entities = await self._slm_extractor.extract_entities(
                session_id=intake.session_id,
                unprocessed_content=text_to_extract,
                language_locale=intake.language_locale,
                extraction_context=extraction_context,
            )
        else:
            extracted_entities = await self._slm_extractor.extract_entities(
                session_id=intake.session_id,
                unprocessed_content=text_to_extract,
                language_locale=intake.language_locale,
            )

        if extracted_entities is None:
            logger.warning(
                "SLM extraction failed for session=%s; applying low-confidence fallback",
                intake.session_id,
            )
            return self._create_fallback_extracted_payload()

        if (
            not extracted_entities.is_adversarial_attempt
            and AdversarialPromptFirewall.inspect_extracted_entities(
                extracted_entities.domain_entities
            )
            is not None
        ):
            return AdversarialPromptFirewall.build_security_zeroed_payload()

        if intake.payload_type.is_audio and text_to_extract.strip():
            return extracted_entities.model_copy(
                update={"resolved_transcript": text_to_extract.strip()}
            )
        return extracted_entities

    async def _is_blocked_by_semantic_guard(
        self,
        *,
        intake: PublicAgentStandardizedIntakePayload,
        sanitized_text: str,
    ) -> bool:
        """Evaluates scrubbed text with optional Layer 2B semantic classifier (fail-closed)."""
        if self._semantic_classifier is None or not sanitized_text.strip():
            return False

        fail_closed = (
            self._semantic_guard_fail_closed
            if self._semantic_guard_fail_closed is not None
            else get_semantic_injection_fail_closed()
        )
        try:
            assessment = await self._semantic_classifier.evaluate_sanitized_text(
                sanitized_text,
                session_id=str(intake.session_id),
                language_locale=str(intake.language_locale),
            )
        except Exception as error:
            logger.warning(
                "Layer 2B semantic guard error for session=%s (fail_closed=%s): %s",
                intake.session_id,
                fail_closed,
                error,
            )
            return fail_closed

        if assessment.is_injection:
            logger.warning(
                "Layer 2B semantic guard (%s) blocked prompt injection for session=%s "
                "category=%s score=%.2f",
                assessment.classifier_name,
                intake.session_id,
                assessment.threat_category,
                assessment.confidence_score,
            )
            return True
        return False

    @staticmethod
    def _parse_structured_menu_input(raw_menu_input: str) -> ExtractedEntityPayload:
        """Parses USSD or DTMF keypad sequences (e.g. '1*2*101' or '1*1*1*445') into entities.

        Menu sequence formats:
        - 3-segment: '<intent_code>*<crop_code>*<parcel_code>'
        - 4-segment: '<intent_code>*<crop_code>*<district_code>*<parcel_code>'
        """
        normalized_menu_text = raw_menu_input.strip().rstrip("#")
        menu_segments = [
            segment.strip() for segment in normalized_menu_text.split("*") if segment.strip()
        ]

        intent_code = menu_segments[0] if menu_segments else "1"
        crop_code = menu_segments[1] if len(menu_segments) > 1 else "2"
        explicit_district: str | None = None
        if (
            len(menu_segments) >= _FOUR_SEGMENT_USSD_LENGTH
            and menu_segments[2] in _STRUCTURED_DISTRICT_MAP
        ):
            explicit_district = _STRUCTURED_DISTRICT_MAP[menu_segments[2]]
            parcel_code = menu_segments[3]
        else:
            parcel_segment_index = 2
            parcel_code = (
                menu_segments[parcel_segment_index]
                if len(menu_segments) > parcel_segment_index
                else "101"
            )

        resolved_intent = _STRUCTURED_INTENT_MAP.get(intent_code, ApplicationIntent.APPLY_SUBSIDY)
        resolved_crop = _STRUCTURED_CROP_MAP.get(crop_code, "Wheat")
        if parcel_code in _STRUCTURED_UNKNOWN_PARCEL_DISTRICTS:
            return ExtractedEntityPayload(
                application_intent=resolved_intent,
                ai_confidence_score=0.60,
                domain_entities={
                    DomainEntityKey.DISTRICT: (
                        explicit_district or _STRUCTURED_UNKNOWN_PARCEL_DISTRICTS[parcel_code]
                    ),
                    DomainEntityKey.CROP_NAME: resolved_crop,
                },
                is_adversarial_attempt=False,
                is_structured_menu_bypass=True,
            )
        fallback_district = explicit_district or "Karnal"
        default_parcel = (
            (fallback_district, parcel_code)
            if get_sandbox_strict_registry_mode()
            else (fallback_district, "LAND-REC-2004")
        )
        mapped_parcel = _STRUCTURED_PARCEL_MAP.get(parcel_code)
        if explicit_district is not None and mapped_parcel is not None:
            resolved_district, resolved_survey_number = explicit_district, mapped_parcel[1]
        elif mapped_parcel is not None:
            resolved_district, resolved_survey_number = mapped_parcel
        else:
            resolved_district, resolved_survey_number = default_parcel

        entities: DomainEntities = {
            DomainEntityKey.DISTRICT: resolved_district,
            DomainEntityKey.CROP_NAME: resolved_crop,
            DomainEntityKey.SURVEY_NUMBER: resolved_survey_number,
        }
        return ExtractedEntityPayload(
            application_intent=resolved_intent,
            ai_confidence_score=1.0,
            domain_entities=entities,
            is_adversarial_attempt=False,
            is_structured_menu_bypass=True,
        )

    @staticmethod
    def _create_fallback_extracted_payload() -> ExtractedEntityPayload:
        """Constructs a deterministic fallback payload for failed transcription or extraction.

        Returns:
            ExtractedEntityPayload with UNKNOWN intent and low confidence (0.40).
        """
        return ExtractedEntityPayload(
            application_intent=ApplicationIntent.UNKNOWN,
            ai_confidence_score=_FALLBACK_CONFIDENCE_SCORE,
            domain_entities={},
            is_adversarial_attempt=False,
            is_structured_menu_bypass=False,
        )
