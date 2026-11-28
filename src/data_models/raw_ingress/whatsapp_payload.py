"""WhatsApp messaging carrier ingress payload schema (Layer 1 -> Layer 2).

See: decisions/step2.0_canonical_domain_schemas.md
See: decisions/step4.1_multichannel_ingress_and_modality_convergence.md
"""

from pydantic import Field, HttpUrl, model_validator

from src.data_models.common import (
    AudioDurationSeconds,
    ChannelMessageId,
    PayloadType,
    PhoneNumberE164,
    SessionId,
    StrictBaseModel,
    UtcTimestamp,
)

__all__ = ["WhatsAppIngressPayload"]


class WhatsAppIngressPayload(StrictBaseModel):
    """Data model representing a WhatsApp messaging ingress payload.

    Captures incoming message content (text or voice note audio) and metadata from WhatsApp
    webhooks.

    Invariants:
    - Enforces mutual exclusivity between audio fields (`audio_recording_url`,
      `audio_duration_seconds`)
      and text fields (`text_body`) based on `payload_type`.

    See: decisions/step2.0_canonical_domain_schemas.md#whatsapp-ingress-payload
    See: decisions/step3.2_security_and_ingestion_firewalls.md
    """

    session_id: SessionId
    originating_phone_number: PhoneNumberE164
    channel_message_id: ChannelMessageId
    payload_type: PayloadType = Field(
        ..., description="Ingress payload modality: audio, text, image, document"
    )
    received_at: UtcTimestamp = Field(
        ..., description="UTC timestamp when Meta webhook payload arrived"
    )
    audio_recording_url: HttpUrl | None = Field(
        None, description="Signed URL for .ogg audio file (populated for AUDIO)"
    )
    audio_duration_seconds: AudioDurationSeconds | None = Field(
        None, description="Voice note audio duration in seconds (1 to 600s; populated for AUDIO)"
    )
    audio_payload_bytes: int | None = Field(
        default=None,
        ge=0,
        description="Optional voice note payload size in bytes reported by WhatsApp media API",
    )
    # min_length=1 allows single-digit menu selections or quick affirmative replies
    # (e.g., "1", "2", "Y", "हाँ") while empty strings are stripped and rejected.
    text_body: str | None = Field(
        None,
        min_length=1,
        max_length=1000,
        description="Raw text message (populated for TEXT)",
    )

    @model_validator(mode="after")
    def validate_audio_modality_fields(self) -> "WhatsAppIngressPayload":
        """Enforces mandatory voice parameters and excludes text when modality is AUDIO.

        Why strictly separate audio URLs from text messages?
        Carrier webhooks must present a single unambiguous modality to Layer 2
        canonicalization
        services. Requiring both signed audio recording URLs and voice note durations while
        rejecting text bodies avoids multi-modal parsing complexity and prevents silent
        attribute
        truncation during ASR audio transcription staging.
        """
        if self.payload_type.is_audio:
            if self.audio_recording_url is None:
                raise ValueError("audio_recording_url is required when payload_type is AUDIO")
            if self.audio_duration_seconds is None:
                raise ValueError("audio_duration_seconds is required when payload_type is AUDIO")
            if self.text_body is not None:
                raise ValueError("text_body must be None when payload_type is AUDIO")
        return self

    @model_validator(mode="after")
    def validate_text_modality_fields(self) -> "WhatsAppIngressPayload":
        """Enforces non-empty text body and excludes audio pointers when modality is TEXT.

        Why strictly exclude audio attributes on text webhooks?
        Guaranteeing that text payloads carry zero acoustic references prevents edge
        connectors
        from accidentally invoking expensive ASR translation workers on text interactions,
        ensuring
        optimal CPU/GPU resource utilization and deterministic routing.
        """
        if self.payload_type.is_text:
            if self.text_body is None:
                raise ValueError("text_body is required when payload_type is TEXT")
            if self.audio_recording_url is not None:
                raise ValueError("audio_recording_url must be None when payload_type is TEXT")
            if self.audio_duration_seconds is not None:
                raise ValueError("audio_duration_seconds must be None when payload_type is TEXT")
            if self.audio_payload_bytes is not None:
                raise ValueError("audio_payload_bytes must be None when payload_type is TEXT")
        return self
