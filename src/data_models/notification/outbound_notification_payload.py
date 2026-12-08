"""Outbound multichannel notification delivery payload schema (Step 12).

See: decisions/step2.0_canonical_domain_schemas.md
See: decisions/step3.5_adaptive_multichannel_confirmation_delivery.md
"""

from typing import Final

from pydantic import Field, HttpUrl, field_validator, model_validator

from src.data_models.common import (
    ChannelType,
    GovernanceAction,
    LanguageLocale,
    NotificationDeliveryStatus,
    SessionId,
    StrictBaseModel,
    UtcTimestamp,
)

# GSM 7-bit SS7/SIGTRAN maximum plain text character ceiling for USSD menus
MAX_USSD_CHARACTERS: Final[int] = 160
_DATA_AUDIO_URI_PREFIX: Final[str] = "data:audio/"
_BASE64_MARKER: Final[str] = ";base64,"

__all__ = [
    "MAX_USSD_CHARACTERS",
    "OutboundNotificationPayload",
]


class OutboundNotificationPayload(StrictBaseModel):
    """Data model representing a channel-adapted outbound notification message.

    Encapsulates the rendered message text and optional audio playback stream for outbound
    dispatch.

    Invariants:
    - `formatted_message` must contain non-empty, non-whitespace content.
    - For `ChannelType.USSD`, `formatted_message` length is strictly capped at 160
      characters.

    See: decisions/step3.5_adaptive_multichannel_confirmation_delivery.md
    """

    session_id: SessionId
    channel_type: ChannelType
    governance_action: GovernanceAction
    formatted_message: str = Field(
        ...,
        min_length=1,
        max_length=5000,
        description="Channel-adapted plain text, rich markdown card, or menu response",
    )
    delivered_at: UtcTimestamp = Field(
        ...,
        description="UTC timestamp when notification receipt was generated and dispatched",
    )
    language_locale: LanguageLocale = LanguageLocale.ENGLISH
    delivery_status: NotificationDeliveryStatus = NotificationDeliveryStatus.DELIVERED
    audio_playback_url: HttpUrl | str | None = Field(
        default=None,
        description=(
            "Synthesized TTS audio stream URL (HTTP/HTTPS) or inline base64 data:audio URI "
            "for IVR voice playback"
        ),
    )

    @field_validator("audio_playback_url", mode="after")
    @classmethod
    def validate_audio_playback_url(cls, raw_value: HttpUrl | str | None) -> HttpUrl | str | None:
        """Accepts HTTP/HTTPS audio URLs or inline BHASHINI base64 `data:audio/...` URIs."""
        if raw_value is None or isinstance(raw_value, HttpUrl):
            return raw_value
        stripped = raw_value.strip()
        if stripped.startswith(_DATA_AUDIO_URI_PREFIX) and _BASE64_MARKER in stripped:
            encoded_part = stripped.split(_BASE64_MARKER, maxsplit=1)[1].strip()
            if not encoded_part:
                raise ValueError("Inline data:audio URI must contain non-empty base64 audio data.")
            return stripped
        return HttpUrl(stripped)

    @model_validator(mode="after")
    def validate_ussd_character_ceiling(self) -> "OutboundNotificationPayload":
        """Enforces 160-character ceiling for USSD channel to prevent carrier signaling errors."""
        if (
            self.channel_type == ChannelType.USSD
            and len(self.formatted_message) > MAX_USSD_CHARACTERS
        ):
            raise ValueError(
                f"USSD message length ({len(self.formatted_message)}) exceeds "
                f"maximum {MAX_USSD_CHARACTERS} character limit"
            )
        return self
