"""Unit tests for canonical AgriStack domain taxonomy helpers."""

from src.domain.taxonomy import (
    canonicalize_crop_key,
    canonicalize_district_key,
    format_masked_farmer_id,
    is_recognized_crop_name,
    is_restart_application_reply,
    resolve_citizen_survey_display,
)


def test_canonicalize_crop_and_recognition_handles_multilingual_aliases() -> None:
    """Verifies English, Hinglish, Devanagari, and numeric crop codes normalize cleanly."""
    assert canonicalize_crop_key("धान") == "RICE"
    assert canonicalize_crop_key("Paddy") == "RICE"
    assert canonicalize_crop_key("गेहूं") == "WHEAT"
    assert canonicalize_crop_key("0701") == "ONION"
    assert is_recognized_crop_name("प्याज़") is True
    assert is_recognized_crop_name("INELIGIBLE_CROP_TOBACCO") is True
    assert is_recognized_crop_name("whwat") is False
    assert is_recognized_crop_name("") is False


def test_canonicalize_district_and_restart_commands() -> None:
    """Verifies district normalization and Devanagari/English restart command detection."""
    assert canonicalize_district_key("संगरूर") == "sangrur"
    assert canonicalize_district_key("Karnal") == "karnal"
    assert is_restart_application_reply("नया") is True
    assert is_restart_application_reply("१") is True
    assert is_restart_application_reply("Sangrur") is False


def test_masked_farmer_id_and_citizen_survey_display() -> None:
    """Verifies deterministic Zero-PII masked Farmer ID and citizen parcel display."""
    masked = format_masked_farmer_id("a" * 64)
    assert masked.startswith("AGRI-••••")
    assert format_masked_farmer_id("not-hex") == "AGRI-••••0000"
    assert resolve_citizen_survey_display("LAND-REC-2004") == "45/1B"
    assert resolve_citizen_survey_display("104/2") == "104/2"
    assert resolve_citizen_survey_display("  ") is None
