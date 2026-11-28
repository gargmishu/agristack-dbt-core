"""Ephemeral RAM-only audio clip store for non-production citizen voice testing.

Hosts browser-recorded voice notes (WhatsApp audio) and live helpline speech turns (IVR voice)
at transient HTTP URLs so carrier webhook connectors validate real `HttpUrl` audio pointers
without persisting raw citizen voice recordings to disk.

Zero-Trust Invariants:
- Strictly bounded in-memory ring buffer (`max_entries=64`, max 2 MiB per clip).
- Immediate in-RAM PII scrubbing via `PiiPurgeGuard.redact_all` on any speech transcript.
- Strictly disabled when `enable_sandbox_ui=False` (including `ENVIRONMENT=production`).

See: decisions/step3.2_security_and_ingestion_firewalls.md
See: decisions/step3.4_layer3_intake_gateway_and_connectors.md
"""

from __future__ import annotations

import base64
import binascii
import struct
import uuid
from dataclasses import dataclass
from typing import Final

from src.errors.service_errors import AudioPayloadTooLargeError
from src.gateway.pii_purge_guard import PiiPurgeGuard

__all__ = [
    "SandboxAudioClip",
    "SandboxAudioStore",
]

_DEFAULT_MAX_AUDIO_CLIPS: Final[int] = 64
_MAX_AUDIO_CLIP_BYTES: Final[int] = 2 * 1024 * 1024
_MIN_DURATION_SECONDS: Final[int] = 1
_MAX_DURATION_SECONDS: Final[int] = 600
_ALLOWED_AUDIO_MEDIA_TYPES: Final[frozenset[str]] = frozenset(
    {
        "audio/wav",
        "audio/webm",
        "audio/ogg",
        "audio/mp4",
        "audio/mpeg",
    }
)


@dataclass(frozen=True)
class SandboxAudioClip:
    """Immutable in-memory voice recording and Zero-PII sanitized speech transcript."""

    media_id: str
    audio_bytes: bytes
    media_type: str
    duration_seconds: int
    sanitized_transcript: str


class SandboxAudioStore:
    """Bounded RAM-only audio store backing `/sandbox/media` voice upload and playback."""

    def __init__(self, max_entries: int = _DEFAULT_MAX_AUDIO_CLIPS) -> None:
        """Initializes the bounded in-memory audio store.

        Args:
            max_entries: Maximum number of clips retained in RAM before FIFO eviction.

        Raises:
            ValueError: If max_entries is less than 1.
        """
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1.")
        self._max_entries = max_entries
        self._clips: dict[str, SandboxAudioClip] = {}

    @property
    def clip_count(self) -> int:
        """Returns the current number of audio clips held in RAM."""
        return len(self._clips)

    def store_audio_clip(
        self,
        *,
        transcript_text: str,
        audio_base64: str | None = None,
        media_type: str = "audio/wav",
        duration_seconds: int = 5,
    ) -> SandboxAudioClip:
        """Stores a voice recording in RAM after scrubbing PII from its transcript.

        Args:
            transcript_text: Captured speech text from the citizen's voice turn.
            audio_base64: Optional base64-encoded audio bytes (or data URI) from MediaRecorder.
            media_type: Audio MIME type (defaults to 'audio/wav').
            duration_seconds: Recording duration in seconds (clamped to [1, 600]).

        Returns:
            SandboxAudioClip containing generated media_id and sanitized transcript.

        Raises:
            ValueError: If decoded audio exceeds 2 MiB or base64 encoding is malformed.
        """
        media_id = f"clip-{uuid.uuid4().hex[:12]}"
        sanitized_transcript = PiiPurgeGuard.redact_all(
            transcript_text.strip(),
            session_id=media_id,
        )
        decoded_audio_bytes, normalized_media_type = self._decode_audio_payload(
            audio_base64=audio_base64,
            requested_media_type=media_type,
        )
        clamped_duration = max(
            _MIN_DURATION_SECONDS,
            min(_MAX_DURATION_SECONDS, int(duration_seconds)),
        )
        audio_clip = SandboxAudioClip(
            media_id=media_id,
            audio_bytes=decoded_audio_bytes,
            media_type=normalized_media_type,
            duration_seconds=clamped_duration,
            sanitized_transcript=sanitized_transcript,
        )

        if len(self._clips) >= self._max_entries:
            oldest_media_id = next(iter(self._clips))
            del self._clips[oldest_media_id]

        self._clips[media_id] = audio_clip
        return audio_clip

    def get_audio_clip(self, media_id: str) -> SandboxAudioClip | None:
        """Retrieves an in-memory audio clip by media_id, or None if absent/evicted."""
        return self._clips.get(media_id)

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    @classmethod
    def _decode_audio_payload(
        cls,
        *,
        audio_base64: str | None,
        requested_media_type: str,
    ) -> tuple[bytes, str]:
        """Decodes optional base64 audio bytes or returns a silent WAV buffer fallback."""
        normalized_media_type = cls._normalize_media_type(requested_media_type)
        if audio_base64 is None or not audio_base64.strip():
            return _MINIMAL_SILENT_WAV_BYTES, "audio/wav"

        cleaned_base64 = audio_base64.strip()
        if cleaned_base64.startswith("data:") and "," in cleaned_base64:
            header_part, cleaned_base64 = cleaned_base64.split(",", maxsplit=1)
            mime_candidate = header_part[5:].split(";", maxsplit=1)[0].strip().lower()
            if mime_candidate in _ALLOWED_AUDIO_MEDIA_TYPES:
                normalized_media_type = mime_candidate

        try:
            decoded_bytes = base64.b64decode(cleaned_base64, validate=True)
        except binascii.Error as decode_error:
            raise ValueError("Invalid base64 audio encoding.") from decode_error

        if not decoded_bytes:
            return _MINIMAL_SILENT_WAV_BYTES, "audio/wav"
        if len(decoded_bytes) > _MAX_AUDIO_CLIP_BYTES:
            raise AudioPayloadTooLargeError(
                f"Audio clip ({len(decoded_bytes)} bytes) exceeds maximum size of "
                f"{_MAX_AUDIO_CLIP_BYTES} bytes.",
                actual_bytes=len(decoded_bytes),
                max_bytes=_MAX_AUDIO_CLIP_BYTES,
                service_name="sandbox_media",
            )
        return decoded_bytes, normalized_media_type

    @staticmethod
    def _normalize_media_type(raw_media_type: str) -> str:
        """Normalizes browser MediaRecorder MIME types (e.g. 'audio/webm;codecs=opus')."""
        base_mime = raw_media_type.split(";", maxsplit=1)[0].strip().lower()
        if base_mime in _ALLOWED_AUDIO_MEDIA_TYPES:
            return base_mime
        return "audio/wav"


# -----------------------------------------------------------------------------
# Private Module Helpers (Strictly at Bottom)
# -----------------------------------------------------------------------------


def _build_minimal_silent_wav_bytes() -> bytes:
    """Builds a valid 16-bit 8kHz mono PCM WAV buffer containing 0.1s of silence."""
    sample_rate_hz = 8000
    sample_count = 800
    bits_per_sample = 16
    channel_count = 1
    byte_rate = sample_rate_hz * channel_count * (bits_per_sample // 8)
    block_align = channel_count * (bits_per_sample // 8)
    pcm_data = b"\x00\x00" * sample_count
    data_size = len(pcm_data)
    riff_chunk_size = 36 + data_size
    wav_header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        riff_chunk_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        channel_count,
        sample_rate_hz,
        byte_rate,
        block_align,
        bits_per_sample,
        b"data",
        data_size,
    )
    return wav_header + pcm_data


_MINIMAL_SILENT_WAV_BYTES: Final[bytes] = _build_minimal_silent_wav_bytes()
