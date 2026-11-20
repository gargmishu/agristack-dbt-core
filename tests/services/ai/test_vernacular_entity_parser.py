"""Unit tests for VernacularEntityParser across Hindi, Romanized Hinglish, and English."""

from typing import Final

from src.data_models.common import ApplicationIntent, DomainEntityKey
from src.services.ai import VernacularEntityParser

_EXPECTED_HINDI_ACREAGE: Final[float] = 2.5
_EXPECTED_ENGLISH_ACREAGE: Final[float] = 3.0


def test_parse_hinglish_sangrur_rice_without_fabricated_fields() -> None:
    parsed = VernacularEntityParser.parse_citizen_text(
        "meri chawal ki kheti kharab ho gayi sangrur mein"
    )
    assert parsed is not None
    assert parsed.application_intent == ApplicationIntent.APPLY_SUBSIDY
    assert parsed.domain_entities == {
        DomainEntityKey.DISTRICT: "Sangrur",
        DomainEntityKey.CROP_NAME: "Rice",
    }


def test_parse_devanagari_hindi_speech_transcript() -> None:
    parsed = VernacularEntityParser.parse_citizen_text(
        "मेरी चावल की खेती संगरूर में खराब हो गई, खसरा नंबर १०१/२, २.५ एकड़"
    )
    assert parsed is not None
    assert parsed.application_intent == ApplicationIntent.APPLY_SUBSIDY
    assert parsed.domain_entities[DomainEntityKey.DISTRICT] == "Sangrur"
    assert parsed.domain_entities[DomainEntityKey.CROP_NAME] == "Rice"
    assert parsed.domain_entities[DomainEntityKey.SURVEY_NUMBER] == "101/2"
    assert parsed.domain_entities[DomainEntityKey.LAND_SIZE_ACRES] == _EXPECTED_HINDI_ACREAGE


def test_parse_partial_district_only_omits_unstated_crop() -> None:
    parsed = VernacularEntityParser.parse_citizen_text("Meri fasal Sangrur mein kharab ho gayi")
    assert parsed is not None
    assert parsed.application_intent == ApplicationIntent.APPLY_SUBSIDY
    assert parsed.domain_entities == {DomainEntityKey.DISTRICT: "Sangrur"}


def test_parse_single_word_crop_reply_for_multiturn_followup() -> None:
    parsed = VernacularEntityParser.parse_citizen_text("Chawal")
    assert parsed is not None
    assert parsed.application_intent == ApplicationIntent.APPLY_SUBSIDY
    assert parsed.domain_entities == {DomainEntityKey.CROP_NAME: "Rice"}


def test_parse_english_taluka_village_and_bank_last4() -> None:
    parsed = VernacularEntityParser.parse_citizen_text(
        "My wheat crop was damaged in district Karnal taluka Gharaunda village Kutail "
        "survey 45/1B 3 acres bank account ending 4821"
    )
    assert parsed is not None
    assert parsed.application_intent == ApplicationIntent.APPLY_SUBSIDY
    assert parsed.domain_entities[DomainEntityKey.DISTRICT] == "Karnal"
    assert parsed.domain_entities[DomainEntityKey.TALUKA] == "Gharaunda"
    assert parsed.domain_entities[DomainEntityKey.VILLAGE] == "Kutail"
    assert parsed.domain_entities[DomainEntityKey.CROP_NAME] == "Wheat"
    assert parsed.domain_entities[DomainEntityKey.SURVEY_NUMBER] == "45/1B"
    assert parsed.domain_entities[DomainEntityKey.LAND_SIZE_ACRES] == _EXPECTED_ENGLISH_ACREAGE
    assert parsed.domain_entities[DomainEntityKey.BANK_ACCOUNT_LAST4] == "4821"


def test_parse_status_appeal_and_greeting_intents() -> None:
    status_parsed = VernacularEntityParser.parse_citizen_text("Mera claim status kya hai?")
    assert status_parsed is not None
    assert status_parsed.application_intent == ApplicationIntent.CHECK_STATUS

    appeal_parsed = VernacularEntityParser.parse_citizen_text(
        "Mera claim galat reject hua hai, mujhe appeal karni hai"
    )
    assert appeal_parsed is not None
    assert appeal_parsed.application_intent == ApplicationIntent.SUBMIT_APPEAL

    greeting_parsed = VernacularEntityParser.parse_citizen_text("Namaste")
    assert greeting_parsed is not None
    assert greeting_parsed.application_intent == ApplicationIntent.SCHEME_INQUIRY


def test_parse_unrecognized_generic_sentence_returns_none() -> None:
    assert VernacularEntityParser.parse_citizen_text("   ") is None
    assert VernacularEntityParser.parse_citizen_text("Random general farming inquiry text") is None
