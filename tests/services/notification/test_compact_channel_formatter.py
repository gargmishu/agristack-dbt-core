"""Unit tests for IVR voice TTS and compact GSM-7 (USSD/SMS) channel formatters."""

from dataclasses import dataclass

import pytest

from src.config import get_helpline_number
from src.data_models.common import (
    ChannelType,
    DisbursementStatus,
    GovernanceAction,
    LanguageLocale,
)
from src.data_models.notification import MAX_USSD_CHARACTERS, NotificationRequestPayload
from src.services.notification.compact_channel_formatter import (
    format_ivr_voice_text,
    format_plain_text_message,
)


def test_format_ivr_voice_text_uses_spaced_digits_and_devanagari() -> None:
    """Verifies Hindi IVR approval renders pure Devanagari with spaced TTS reference digits."""
    spoken = format_ivr_voice_text(
        NotificationRequestPayload(
            session_id="sess-ivr-fmt-1",
            channel_type=ChannelType.IVR_VOICE,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.HINDI,
            disbursement_txn_id="TXN-2026-505088",
            approved_amount=23800.0,
            verified_district="Sangrur",
            verified_crop_name="Rice",
            verified_survey_number="104/2",
        )
    )
    assert "संगरूर" in spoken
    assert "2026, 5 0 5 0 8 8" in spoken


def test_format_plain_text_message_stays_within_gsm_character_limit() -> None:
    """Verifies USSD/SMS plain-text formatting enforces MAX_USSD_CHARACTERS bound."""
    sms_text = format_plain_text_message(
        NotificationRequestPayload(
            session_id="sess-sms-fmt-1",
            channel_type=ChannelType.SMS,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.ENGLISH,
            disbursement_txn_id="TXN-2026-101010",
            approved_amount=23800.0,
            verified_district="Sangrur",
            verified_crop_name="Rice",
            verified_survey_number="104/2",
        )
    )
    assert len(sms_text) <= MAX_USSD_CHARACTERS
    assert "Rs.23800" in sms_text


def test_compact_and_ivr_approval_omit_currency_when_amount_absent() -> None:
    """Verifies absent approved_amount omits currency tokens and uses neutral Hindi IVR copy."""
    plain = format_plain_text_message(
        NotificationRequestPayload(
            session_id="sess-fmt-none-1",
            channel_type=ChannelType.USSD,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.ENGLISH,
            disbursement_txn_id="TXN-2026-UNONE111_2222AAAA",
            approved_amount=None,
        )
    )
    ivr_en = format_ivr_voice_text(
        NotificationRequestPayload(
            session_id="sess-fmt-none-2",
            channel_type=ChannelType.IVR_VOICE,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.ENGLISH,
            disbursement_txn_id="TXN-2026-UNONE111_2222AAAA",
            approved_amount=None,
            verified_land_area_ha=1.5,
        )
    )
    ivr_hi = format_ivr_voice_text(
        NotificationRequestPayload(
            session_id="sess-fmt-none-3",
            channel_type=ChannelType.IVR_VOICE,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.HINDI,
            disbursement_txn_id="TXN-2026-UNONE111_2222AAAA",
            approved_amount=None,
            verified_land_area_ha=1.5,
        )
    )

    assert "Rs." not in plain
    assert "rupees" not in ivr_en
    assert "irrigated" not in ivr_en
    assert "under MHA SDRF norms" in ivr_en
    assert "रुपये" not in ivr_hi
    assert "राहत राशि " in ivr_hi
    assert "सिंचित" not in ivr_hi


@pytest.mark.parametrize(
    ("approved_amount", "expected_plain", "expected_ivr_en", "expected_ivr_hi"),
    [
        (0.25, "Rs.0.25 ", "0.25 rupees", "0.25 रुपये"),
        (0.75, "Rs.0.75 ", "0.75 rupees", "0.75 रुपये"),
        (1234.50, "Rs.1234.50 ", "1234.50 rupees", "1234.50 रुपये"),
    ],
)
def test_compact_and_ivr_approval_format_fractional_amounts(
    approved_amount: float,
    expected_plain: str,
    expected_ivr_en: str,
    expected_ivr_hi: str,
) -> None:
    """Verifies fractional INR retains exact 2-decimal paise across plain-text and IVR."""
    plain = format_plain_text_message(
        NotificationRequestPayload(
            session_id="sess-fmt-frac-1",
            channel_type=ChannelType.USSD,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.ENGLISH,
            disbursement_txn_id="TXN-2026-UFRAC111_2222AAAA",
            approved_amount=approved_amount,
        )
    )
    ivr_en = format_ivr_voice_text(
        NotificationRequestPayload(
            session_id="sess-fmt-frac-2",
            channel_type=ChannelType.IVR_VOICE,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.ENGLISH,
            disbursement_txn_id="TXN-2026-UFRAC111_2222AAAA",
            approved_amount=approved_amount,
        )
    )
    ivr_hi = format_ivr_voice_text(
        NotificationRequestPayload(
            session_id="sess-fmt-frac-3",
            channel_type=ChannelType.IVR_VOICE,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.HINDI,
            disbursement_txn_id="TXN-2026-UFRAC111_2222AAAA",
            approved_amount=approved_amount,
        )
    )

    assert expected_plain in plain
    assert expected_ivr_en in ivr_en
    assert expected_ivr_hi in ivr_hi


@dataclass(frozen=True)
class _GsmCompactionCase:
    """Parameterized fixture for one GSM-7 progressive compaction tier."""

    disbursement_status: DisbursementStatus
    txn_id: str
    district: str
    survey_number: str
    expect_parcel_kept: bool
    expect_area_kept: bool
    expect_note_kept: bool
    expect_body_kept: bool
    expected_body: str


@pytest.mark.parametrize(
    "case",
    [
        # Pending Tier 1: full message fits <= 160 chars
        _GsmCompactionCase(
            disbursement_status=DisbursementStatus.PENDING,
            txn_id="TXN-2026-U12345678_90ABCDEF",
            district="Karnal",
            survey_number="1248/12B",
            expect_parcel_kept=True,
            expect_area_kept=True,
            expect_note_kept=True,
            expect_body_kept=True,
            expected_body="Rs.25500 1.5ha SDRF DBT",
        ),
        # Pending Tier 2: long district + survey drops parcel_tag while keeping area & note
        _GsmCompactionCase(
            disbursement_status=DisbursementStatus.PENDING,
            txn_id="TXN-2026-U12345678_90ABCDEF",
            district="Chhatrapati Sambhajinagar",
            survey_number="1248/12B-SOUTH",
            expect_parcel_kept=False,
            expect_area_kept=True,
            expect_note_kept=True,
            expect_body_kept=True,
            expected_body="Rs.25500 1.5ha SDRF DBT",
        ),
        # Pending Tier 3: 82-char TXN drops parcel_tag & area_tag while keeping note_suffix
        _GsmCompactionCase(
            disbursement_status=DisbursementStatus.PENDING,
            txn_id="TXN-2026-" + "A" * 73,
            district="Karnal",
            survey_number="1248/12B",
            expect_parcel_kept=False,
            expect_area_kept=False,
            expect_note_kept=True,
            expect_body_kept=True,
            expected_body="Rs.25500 SDRF DBT",
        ),
        # Pending Tier 4: 89-char TXN drops note_suffix while STILL keeping amount & body
        _GsmCompactionCase(
            disbursement_status=DisbursementStatus.PENDING,
            txn_id="TXN-2026-" + "A" * 80,
            district="Karnal",
            survey_number="1248/12B",
            expect_parcel_kept=False,
            expect_area_kept=False,
            expect_note_kept=False,
            expect_body_kept=True,
            expected_body="Rs.25500 SDRF DBT",
        ),
        # Pending Tier 5: max 128-char TXN uses minimal 'AgriStack: Ref: <txn_id>.' envelope
        _GsmCompactionCase(
            disbursement_status=DisbursementStatus.PENDING,
            txn_id="TXN-2026-" + "A" * 119,
            district="Karnal",
            survey_number="1248/12B",
            expect_parcel_kept=False,
            expect_area_kept=False,
            expect_note_kept=False,
            expect_body_kept=False,
            expected_body="Rs.25500",
        ),
        # Credited Tier 1: full credited receipt keeps parcel & body
        _GsmCompactionCase(
            disbursement_status=DisbursementStatus.SUCCESS,
            txn_id="TXN-2026-U12345678_90ABCDEF",
            district="Karnal",
            survey_number="1248/12B",
            expect_parcel_kept=True,
            expect_area_kept=False,
            expect_note_kept=False,
            expect_body_kept=True,
            expected_body="Jama! Rs.25500 DBT bank me aaya",
        ),
        # Credited Tier 2: 80-char TXN drops parcel_tag while keeping credited body
        _GsmCompactionCase(
            disbursement_status=DisbursementStatus.SUCCESS,
            txn_id="TXN-2026-" + "B" * 71,
            district="Chhatrapati Sambhajinagar",
            survey_number="1248/12B-SOUTH",
            expect_parcel_kept=False,
            expect_area_kept=False,
            expect_note_kept=False,
            expect_body_kept=True,
            expected_body="Jama! Rs.25500 DBT bank me aaya",
        ),
        # Credited Tier 3: max 128-char TXN falls back to minimal Ref envelope
        _GsmCompactionCase(
            disbursement_status=DisbursementStatus.SUCCESS,
            txn_id="TXN-2026-" + "B" * 119,
            district="Karnal",
            survey_number="1248/12B",
            expect_parcel_kept=False,
            expect_area_kept=False,
            expect_note_kept=False,
            expect_body_kept=False,
            expected_body="Jama! Rs.25500 DBT bank me aaya",
        ),
    ],
)
def test_plain_text_approval_progressive_compaction_preserves_up_to_128_char_txn_id(
    case: _GsmCompactionCase,
) -> None:
    """Verifies every progressive GSM-7 compaction tier preserves TXN IDs up to 128 chars."""
    rendered = format_plain_text_message(
        NotificationRequestPayload(
            session_id="sess-fmt-tier-1",
            channel_type=ChannelType.USSD,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=LanguageLocale.HINDI,
            disbursement_txn_id=case.txn_id,
            disbursement_status=case.disbursement_status,
            approved_amount=25500.0,
            verified_district=case.district,
            verified_crop_name="Sugarcane",
            verified_survey_number=case.survey_number,
            verified_land_area_ha=1.5,
        )
    )

    assert len(rendered) <= MAX_USSD_CHARACTERS
    assert rendered.isascii()
    assert rendered.endswith(".")
    assert f"Ref: {case.txn_id}" in rendered
    assert (case.district in rendered) is case.expect_parcel_kept
    assert ("1.5ha" in rendered) is case.expect_area_kept
    assert ("(SMS bheja)" in rendered) is case.expect_note_kept
    assert (case.expected_body in rendered) is case.expect_body_kept


@dataclass(frozen=True)
class _FailedGsmCompactionCase:
    """Parameterized fixture for one DisbursementStatus.FAILED GSM-7 compaction tier."""

    language_locale: LanguageLocale
    txn_id: str
    expect_helpline_kept: bool
    expect_aadhaar_guidance_kept: bool
    expect_full_tier_phrase: str | None
    expected_compact_prefix: str


@pytest.mark.parametrize(
    "case",
    [
        # Tier 1 Hindi (27-char TXN): full guidance + helpline
        _FailedGsmCompactionCase(
            language_locale=LanguageLocale.HINDI,
            txn_id="TXN-2026-U12345678_90ABCDEF",
            expect_helpline_kept=True,
            expect_aadhaar_guidance_kept=True,
            expect_full_tier_phrase="link karayen aur",
            expected_compact_prefix="AgriStack: Bhugtan FAIL (Ref ",
        ),
        # Tier 2 Hindi (72-char TXN): compact guidance + helpline, drops Tier-1 phrasing
        _FailedGsmCompactionCase(
            language_locale=LanguageLocale.HINDI,
            txn_id="TXN-2026-" + "F" * 63,
            expect_helpline_kept=True,
            expect_aadhaar_guidance_kept=True,
            expect_full_tier_phrase=None,
            expected_compact_prefix="AgriStack: Bhugtan FAIL (Ref ",
        ),
        # Tier 3 Hindi (128-char TXN): exact compact status + Ref without truncation
        _FailedGsmCompactionCase(
            language_locale=LanguageLocale.HINDI,
            txn_id="TXN-2026-" + "F" * 119,
            expect_helpline_kept=False,
            expect_aadhaar_guidance_kept=False,
            expect_full_tier_phrase=None,
            expected_compact_prefix="AgriStack: Bhugtan FAIL. Ref: ",
        ),
        # Tier 1 English (27-char TXN): full guidance + helpline
        _FailedGsmCompactionCase(
            language_locale=LanguageLocale.ENGLISH,
            txn_id="TXN-2026-U12345678_90ABCDEF",
            expect_helpline_kept=True,
            expect_aadhaar_guidance_kept=True,
            expect_full_tier_phrase="bank branch & call",
            expected_compact_prefix="AgriStack: Payment FAILED (Ref ",
        ),
        # Tier 2 English (72-char TXN): compact guidance + helpline, drops Tier-1 phrasing
        _FailedGsmCompactionCase(
            language_locale=LanguageLocale.ENGLISH,
            txn_id="TXN-2026-" + "E" * 63,
            expect_helpline_kept=True,
            expect_aadhaar_guidance_kept=True,
            expect_full_tier_phrase=None,
            expected_compact_prefix="AgriStack: Pay FAILED (Ref ",
        ),
        # Tier 3 English (128-char TXN): exact compact status + Ref without truncation
        _FailedGsmCompactionCase(
            language_locale=LanguageLocale.ENGLISH,
            txn_id="TXN-2026-" + "E" * 119,
            expect_helpline_kept=False,
            expect_aadhaar_guidance_kept=False,
            expect_full_tier_phrase=None,
            expected_compact_prefix="AgriStack: Pay FAIL. Ref: ",
        ),
    ],
)
def test_plain_text_failed_approval_compacts_progressively_across_all_three_tiers(
    case: _FailedGsmCompactionCase,
) -> None:
    """Verifies DisbursementStatus.FAILED exercises all 3 GSM-7 compaction tiers cleanly."""
    helpline = get_helpline_number()
    rendered = format_plain_text_message(
        NotificationRequestPayload(
            session_id="sess-fmt-fail-1",
            channel_type=ChannelType.USSD,
            governance_action=GovernanceAction.AUTO_APPROVE,
            language_locale=case.language_locale,
            disbursement_txn_id=case.txn_id,
            disbursement_status=DisbursementStatus.FAILED,
            approved_amount=25500.0,
        )
    )

    assert len(rendered) <= MAX_USSD_CHARACTERS
    assert rendered.isascii()
    assert rendered.endswith(".")
    assert rendered.startswith(case.expected_compact_prefix)
    assert case.txn_id in rendered
    assert (helpline in rendered) is case.expect_helpline_kept
    assert ("Aadhaar" in rendered) is case.expect_aadhaar_guidance_kept
    if case.expect_full_tier_phrase is not None:
        assert case.expect_full_tier_phrase in rendered
