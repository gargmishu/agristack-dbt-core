"""Unit tests for open-vocabulary VernacularEntityParser across Hindi, Hinglish, and English."""

from typing import Final

import pytest

from src.data_models.common import ApplicationIntent, DomainEntityKey
from src.services.ai import VernacularEntityParser

_EXPECTED_HINDI_ACREAGE: Final[float] = 2.5
_EXPECTED_ENGLISH_ACREAGE: Final[float] = 3.0


def test_parse_open_vocabulary_hinglish_without_hardcoded_lists() -> None:
    parsed = VernacularEntityParser.parse_citizen_text(
        "meri makhana ki kheti kharab ho gayi barabanki mein"
    )
    assert parsed is not None
    assert parsed.application_intent == ApplicationIntent.APPLY_SUBSIDY
    assert parsed.domain_entities == {
        DomainEntityKey.DISTRICT: "Barabanki",
        DomainEntityKey.CROP_NAME: "Makhana",
    }


def test_parse_devanagari_hindi_speech_transcript() -> None:
    parsed = VernacularEntityParser.parse_citizen_text(
        "मेरी चावल की खेती संगरूर में खराब हो गई, खसरा नंबर १०१/२, २.५ एकड़"
    )
    assert parsed is not None
    assert parsed.application_intent == ApplicationIntent.APPLY_SUBSIDY
    assert parsed.domain_entities[DomainEntityKey.DISTRICT] == "संगरूर"
    assert parsed.domain_entities[DomainEntityKey.CROP_NAME] == "चावल"
    assert parsed.domain_entities[DomainEntityKey.SURVEY_NUMBER] == "101/2"
    assert parsed.domain_entities[DomainEntityKey.LAND_SIZE_ACRES] == _EXPECTED_HINDI_ACREAGE


def test_parse_partial_district_only_omits_unstated_crop() -> None:
    parsed = VernacularEntityParser.parse_citizen_text("Meri fasal Sangrur mein kharab ho gayi")
    assert parsed is not None
    assert parsed.application_intent == ApplicationIntent.APPLY_SUBSIDY
    assert parsed.domain_entities == {DomainEntityKey.DISTRICT: "Sangrur"}


def test_resolve_pending_slot_reply_supports_any_open_vocabulary_district_crop_or_khasra() -> None:
    assert VernacularEntityParser.parse_citizen_text("Chawal") is None
    assert (
        VernacularEntityParser.resolve_pending_slot_reply(
            "uttar dinajpur", DomainEntityKey.DISTRICT
        )
        == "Uttar Dinajpur"
    )
    assert (
        VernacularEntityParser.resolve_pending_slot_reply("makhana", DomainEntityKey.CROP_NAME)
        == "Makhana"
    )
    assert (
        VernacularEntityParser.resolve_pending_slot_reply("धान", DomainEntityKey.CROP_NAME) == "धान"
    )
    assert (
        VernacularEntityParser.resolve_pending_slot_reply("२०४/२", DomainEntityKey.SURVEY_NUMBER)
        == "204/2"
    )
    assert (
        VernacularEntityParser.resolve_pending_slot_reply("204", DomainEntityKey.DISTRICT) is None
    )
    assert (
        VernacularEntityParser.resolve_pending_slot_reply("makhana", DomainEntityKey.SURVEY_NUMBER)
        is None
    )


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


def test_parse_status_appeal_greeting_menu_shortcuts_and_unknown_replies() -> None:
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

    menu_apply = VernacularEntityParser.parse_citizen_text("1")
    assert menu_apply is not None
    assert menu_apply.application_intent == ApplicationIntent.APPLY_SUBSIDY

    menu_status = VernacularEntityParser.parse_citizen_text("2")
    assert menu_status is not None
    assert menu_status.application_intent == ApplicationIntent.CHECK_STATUS

    menu_appeal = VernacularEntityParser.parse_citizen_text("3")
    assert menu_appeal is not None
    assert menu_appeal.application_intent == ApplicationIntent.SUBMIT_APPEAL

    assert VernacularEntityParser.is_unknown_entity_reply("pata nahi") is True
    assert VernacularEntityParser.is_unknown_entity_reply("I don't know") is True
    assert VernacularEntityParser.is_unknown_entity_reply("पता नहीं") is True
    assert VernacularEntityParser.is_unknown_entity_reply("204/1") is False


def test_parse_unrecognized_generic_sentence_returns_none() -> None:
    assert VernacularEntityParser.parse_citizen_text("   ") is None
    assert VernacularEntityParser.parse_citizen_text("Random general farming inquiry text") is None


def test_unrecognized_or_misspelled_crops_are_rejected_for_clarification() -> None:
    assert VernacularEntityParser.is_recognized_crop("whwat") is False
    assert VernacularEntityParser.is_recognized_crop("Wheat") is True
    assert VernacularEntityParser.is_recognized_crop("चावल") is True
    assert VernacularEntityParser.canonicalize_crop_key("चावल") == "RICE"
    assert VernacularEntityParser.canonicalize_crop_key("गेहूं") == "WHEAT"

    assert (
        VernacularEntityParser.resolve_pending_slot_reply("whwat", DomainEntityKey.CROP_NAME)
        is None
    )

    parsed_typo_sentence = VernacularEntityParser.parse_citizen_text(
        "Meri whwat ki fasal Sangrur mein kharab ho gayi"
    )
    assert parsed_typo_sentence is not None
    assert parsed_typo_sentence.domain_entities == {DomainEntityKey.DISTRICT: "Sangrur"}


@pytest.mark.parametrize(
    "polite_phrase",
    [
        "good morning",
        "thanks",
        "thank you",
        "dhanyawad",
        "शुक्रिया",
        "धन्यवाद",
        "ok",
        "bye",
    ],
)
def test_vernacular_parser_treats_polite_greetings_as_inquiry_not_district(
    polite_phrase: str,
) -> None:
    parsed = VernacularEntityParser.parse_citizen_text(polite_phrase)
    assert parsed is not None
    assert parsed.application_intent == ApplicationIntent.SCHEME_INQUIRY
    assert parsed.domain_entities == {}
    assert VernacularEntityParser.is_bare_nominal_reply(polite_phrase) is False
