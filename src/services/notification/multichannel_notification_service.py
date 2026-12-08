"""Adaptive Multichannel Notification Delivery Service (Step 3.5 / Step 12).

Coordinates outbound notification formatting across channel-specific modules (WhatsApp
Markdown cards, Bhashini TTS IVR Voice scripts, and GSM-7 USSD/SMS plain text) and
dispatches payloads through the corresponding Layer 1 carrier edge connector.

See: decisions/step3.5_adaptive_multichannel_confirmation_delivery.md
See: roadmap.md (Phase 3 Step 3.5)
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from pydantic import HttpUrl

from src.connectors import (
    IvrConnector,
    SmsConnector,
    UssdConnector,
    WhatsAppConnector,
)
from src.data_models.common import (
    ChannelType,
    DomainEntityKey,
    NotificationDeliveryStatus,
)
from src.data_models.notification import (
    NotificationRequestPayload,
    OutboundNotificationPayload,
    TransmissionAck,
)
from src.services.ai.bhashini_service import BhashiniService, create_bhashini_service
from src.services.notification.compact_channel_formatter import (
    format_ivr_voice_text,
    format_plain_text_message,
)
from src.services.notification.notification_localization import format_entity_label
from src.services.notification.whatsapp_card_formatter import format_whatsapp_card

logger = logging.getLogger(__name__)

__all__ = ["MultichannelNotificationService"]


class MultichannelNotificationService:
    """Outbound notification engine adapting messages and coordinating multi-channel delivery.

    Renders channel-specific message formats via dedicated channel formatter modules and
    dispatches them to configured carrier connectors:
    - WhatsApp: Bilingual Markdown cards via `whatsapp_card_formatter`.
    - IVR Voice: Spoken Devanagari Hindi / English TTS via `compact_channel_formatter` + Bhashini.
    - USSD & SMS: Compact GSM-7 Hinglish/English strings (<= 160 chars).

    See: decisions/step3.5_adaptive_multichannel_confirmation_delivery.md
    """

    def __init__(
        self,
        bhashini_service: BhashiniService | None = None,
        whatsapp_connector: WhatsAppConnector | None = None,
        ivr_connector: IvrConnector | None = None,
        ussd_connector: UssdConnector | None = None,
        sms_connector: SmsConnector | None = None,
    ) -> None:
        """Initializes multi-channel notification delivery service with injected dependencies."""
        self._bhashini_service = bhashini_service or create_bhashini_service()
        self._whatsapp_connector = whatsapp_connector or WhatsAppConnector()
        self._ivr_connector = ivr_connector or IvrConnector()
        self._ussd_connector = ussd_connector or UssdConnector()
        self._sms_connector = sms_connector or SmsConnector()

    # -------------------------------------------------------------------------
    # Primary Public Workflow Entrypoints
    # -------------------------------------------------------------------------

    async def prepare_and_dispatch_notification(
        self, request: NotificationRequestPayload
    ) -> tuple[OutboundNotificationPayload, TransmissionAck]:
        """Prepares the channel-formatted notification payload and dispatches it via connector."""
        payload = await self._prepare_notification(request)
        transmission_ack = await self._dispatch_to_connector(payload)

        logger.info(
            "Dispatched notification for session=%s across channel=%s with status=%s",
            payload.session_id,
            payload.channel_type,
            payload.delivery_status,
        )
        return payload, transmission_ack

    async def dispatch_notification(self, request: NotificationRequestPayload) -> TransmissionAck:
        """Prepares and dispatches notification through the appropriate edge connector."""
        _, transmission_ack = await self.prepare_and_dispatch_notification(request)
        return transmission_ack

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    async def _prepare_notification(
        self, request: NotificationRequestPayload
    ) -> OutboundNotificationPayload:
        """Prepares channel-adapted OutboundNotificationPayload with synthesized audio if voice."""
        logger.info(
            "Preparing outbound notification for session=%s, channel=%s, action=%s, locale=%s",
            request.session_id,
            request.channel_type,
            request.governance_action,
            request.language_locale,
        )

        audio_playback_url: HttpUrl | str | None = None

        if request.channel_type == ChannelType.WHATSAPP:
            message = format_whatsapp_card(request)
        elif request.channel_type == ChannelType.IVR_VOICE:
            spoken_text = format_ivr_voice_text(request)
            raw_url = await self._bhashini_service.synthesize_speech(
                spoken_text, str(request.language_locale)
            )
            cleaned_url = raw_url.strip()
            audio_playback_url = (
                cleaned_url if cleaned_url.startswith("data:audio/") else HttpUrl(cleaned_url)
            )
            message = spoken_text
        else:
            message = format_plain_text_message(request)

        return OutboundNotificationPayload(
            session_id=request.session_id,
            channel_type=request.channel_type,
            language_locale=request.language_locale,
            governance_action=request.governance_action,
            delivery_status=NotificationDeliveryStatus.DELIVERED,
            formatted_message=message,
            audio_playback_url=audio_playback_url,
            delivered_at=datetime.now(UTC),
        )

    async def _dispatch_to_connector(self, payload: OutboundNotificationPayload) -> TransmissionAck:
        """Dispatches outbound payload to the appropriate channel connector."""
        if payload.channel_type == ChannelType.WHATSAPP:
            return await self._whatsapp_connector.send_outbound_notification(payload)
        if payload.channel_type == ChannelType.IVR_VOICE:
            return await self._ivr_connector.send_outbound_notification(payload)
        if payload.channel_type == ChannelType.USSD:
            return await self._ussd_connector.send_outbound_notification(payload)
        return await self._sms_connector.send_outbound_notification(payload)

    @staticmethod
    def _format_entity_label(
        entity_key: DomainEntityKey | None,
        *,
        district: str | None = None,
        is_hindi: bool,
    ) -> str:
        """Delegates canonical entity label lookup to `notification_localization`."""
        return format_entity_label(entity_key, district=district, is_hindi=is_hindi)
