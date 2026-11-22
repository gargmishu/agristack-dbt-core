"""Unit tests for SandboxAudioStore Zero-Trust RAM-only voice clip storage."""

import base64

import pytest

from src.public_agent.sandbox_audio_store import SandboxAudioStore


def test_store_audio_clip_redacts_pii_and_generates_fallback_wav() -> None:
    store = SandboxAudioStore(max_entries=4)
    stored_clip = store.store_audio_clip(
        transcript_text="Mera phone +919876543210 aur Sangrur mein chawal kharab",
        audio_base64=None,
        duration_seconds=7,
    )
    assert stored_clip.media_id.startswith("clip-")
    assert "+919876543210" not in stored_clip.sanitized_transcript
    assert "Sangrur" in stored_clip.sanitized_transcript
    assert stored_clip.audio_bytes.startswith(b"RIFF")
    assert stored_clip.media_type == "audio/wav"
    assert stored_clip.duration_seconds == 7  # noqa: PLR2004
    assert store.get_audio_clip(stored_clip.media_id) == stored_clip


def test_store_audio_clip_decodes_data_uri_and_evicts_oldest_fifo() -> None:
    store = SandboxAudioStore(max_entries=2)
    raw_bytes = b"OggS-simulated-voice-bytes"
    encoded_uri = f"data:audio/ogg;codecs=opus;base64,{base64.b64encode(raw_bytes).decode()}"

    first_clip = store.store_audio_clip(
        transcript_text="Karnal mein gehu",
        audio_base64=encoded_uri,
        media_type="audio/ogg;codecs=opus",
        duration_seconds=4,
    )
    second_clip = store.store_audio_clip(transcript_text="Pune mein chawal")
    third_clip = store.store_audio_clip(transcript_text="Meerut mein ganna")

    assert first_clip.audio_bytes == raw_bytes
    assert first_clip.media_type == "audio/ogg"
    assert store.clip_count == 2  # noqa: PLR2004
    assert store.get_audio_clip(first_clip.media_id) is None
    assert store.get_audio_clip(second_clip.media_id) is not None
    assert store.get_audio_clip(third_clip.media_id) is not None


def test_store_audio_clip_rejects_invalid_configuration_and_malformed_base64() -> None:
    with pytest.raises(ValueError, match="max_entries"):
        SandboxAudioStore(max_entries=0)

    store = SandboxAudioStore()
    with pytest.raises(ValueError, match="Invalid base64"):
        store.store_audio_clip(transcript_text="Chawal", audio_base64="%%%not-base64%%%")
