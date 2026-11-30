"""Unit tests for canonical AgriStack domain taxonomy helpers."""

from datetime import UTC, datetime

import pytest
from pydantic import TypeAdapter

from src.data_models.common.field_types import DisbursementTxnId, EscalationCaseId
from src.domain.taxonomy import (
    MAX_LAND_AREA_HECTARES,
    MAX_SDRF_APPROVAL_AMOUNT_INR,
    MAX_SDRF_RATE_PER_HA_INR,
    EscalationReasonHint,
    build_canonical_parcel_key,
    build_legacy_claim_id,
    canonicalize_crop_key,
    canonicalize_district_key,
    canonicalize_survey_key,
    clean_optional_text,
    coerce_bounded_land_area_ha,
    coerce_optional_float,
    format_masked_farmer_id,
    generate_claim_id,
    generate_disbursement_txn_id,
    generate_escalation_case_id,
    is_recognized_crop_name,
    is_restart_application_reply,
    normalize_optional_claim_id,
    normalize_required_claim_id,
    resolve_citizen_survey_display,
    resolve_statutory_sdrf_amount_inr,
)
from src.gateway.pii_purge_guard import PiiPurgeGuard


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


def test_build_canonical_parcel_key_unifies_scripts_and_internal_keys() -> None:
    """Verifies Devanagari scripts/digits and LAND-REC keys canonicalize identically."""
    devanagari_key = build_canonical_parcel_key("संगरूर", "LAND-REC-4008", "kharif-2026")
    english_key = build_canonical_parcel_key(" Sangrur ", "104/2", " KHARIF-2026 ")
    devanagari_digits_key = build_canonical_parcel_key("पुणे", "१२४/२A", "KHARIF-2026")

    assert canonicalize_survey_key("land-rec-4008") == "104/2"
    assert canonicalize_survey_key("१२४/२A") == "124/2A"
    assert devanagari_key == ("sangrur", "104/2", "KHARIF-2026")
    assert english_key == devanagari_key
    assert devanagari_digits_key == ("pune", "124/2A", "KHARIF-2026")
    assert build_canonical_parcel_key("", "104/2", "KHARIF-2026") is None
    assert build_canonical_parcel_key("Sangrur", "  ", "KHARIF-2026") is None
    assert build_canonical_parcel_key("Sangrur", "104/2", None) is None


def test_statutory_sdrf_helper_legacy_claim_id_and_escalation_hints() -> None:
    """Verifies resolve_statutory_sdrf_amount_inr, legacy claim IDs, and EscalationReasonHint."""
    expected_explicit_amount = 12750.0
    expected_irrigated_amount = 34000.0
    expected_rainfed_amount = 12750.0
    assert (
        resolve_statutory_sdrf_amount_inr(
            explicit_relief_amount_inr=12750.0,
            land_area_hectares=None,
        )
        == expected_explicit_amount
    )
    assert (
        resolve_statutory_sdrf_amount_inr(
            explicit_relief_amount_inr=None,
            land_area_hectares=2.0,
        )
        == expected_irrigated_amount
    )
    assert (
        resolve_statutory_sdrf_amount_inr(
            explicit_relief_amount_inr=None,
            land_area_hectares=1.5,
            rate_per_hectare_inr=8500.0,
        )
        == expected_rainfed_amount
    )
    assert (
        resolve_statutory_sdrf_amount_inr(
            explicit_relief_amount_inr=None,
            land_area_hectares=None,
        )
        is None
    )
    assert build_legacy_claim_id("sess-legacy-01") == "claim-sess-legacy-01"
    assert EscalationReasonHint.MISSING_STATUTORY_PAYOUT_BASIS == "MISSING_STATUTORY_PAYOUT_BASIS"


def test_generated_ids_are_unique_dynamic_year_and_zero_pii_safe() -> None:
    """Verifies claim, TXN, and case IDs are high-entropy, dynamic-year, and Zero-PII clean."""
    sample_size = 100
    txn_adapter: TypeAdapter[str] = TypeAdapter(DisbursementTxnId)
    case_adapter: TypeAdapter[str] = TypeAdapter(EscalationCaseId)
    year_2027 = datetime(2027, 4, 15, 10, 0, tzinfo=UTC)

    claim_ids = [generate_claim_id() for _ in range(sample_size)]
    txn_ids = [generate_disbursement_txn_id(year_2027) for _ in range(sample_size)]
    case_ids = [generate_escalation_case_id(year_2027) for _ in range(sample_size)]

    assert len(set(claim_ids)) == sample_size
    assert len(set(txn_ids)) == sample_size
    assert len(set(case_ids)) == sample_size
    for identifier in (*claim_ids, *txn_ids, *case_ids):
        assert PiiPurgeGuard.redact_all(identifier, session_id="test-ids") == identifier
    for txn_identifier in txn_ids:
        assert txn_identifier.startswith("TXN-2027-")
        assert txn_adapter.validate_python(txn_identifier) == txn_identifier
    for case_identifier in case_ids:
        assert case_identifier.startswith("SPP-CASE-2027-")
        assert case_adapter.validate_python(case_identifier) == case_identifier


@pytest.mark.parametrize(
    ("explicit_amount", "area_hectares", "rate_per_ha"),
    [
        (0.0, None, None),
        (-500.0, None, None),
        (float("nan"), None, None),
        (float("inf"), None, None),
        (None, 0.0, None),
        (None, -1.5, None),
        (None, float("nan"), None),
        (None, float("inf"), None),
        (None, 2.0, 0.0),
        (None, 2.0, -8500.0),
        (None, 2.0, float("nan")),
        (None, 2.0, float("inf")),
        (None, 1e-6, 1.0),
        (MAX_SDRF_APPROVAL_AMOUNT_INR + 0.01, None, None),
        (None, 100.0, 17_000.0),
        (None, 200.0, 10_000.0),
        (None, MAX_LAND_AREA_HECTARES + 0.01, 100.0),
        (None, 1.0, MAX_SDRF_RATE_PER_HA_INR + 0.01),
        (12_750.0, 1.5, MAX_SDRF_RATE_PER_HA_INR + 0.01),
        (12_750.0, 1.5, "corrupted-rate"),
        (12_750.0, MAX_LAND_AREA_HECTARES + 0.01, None),
        (12_750.0, -2.0, None),
        (12_750.0, "corrupted-area", None),
        (True, None, None),
        (10**400, 1.5, None),
    ],
)
def test_resolve_statutory_sdrf_amount_rejects_zero_negative_and_non_finite_inputs(
    explicit_amount: object,
    area_hectares: object,
    rate_per_ha: object,
) -> None:
    """Verifies non-positive, non-finite, or above-ceiling SDRF inputs return None."""
    assert (
        resolve_statutory_sdrf_amount_inr(
            explicit_relief_amount_inr=explicit_amount,
            land_area_hectares=area_hectares,
            rate_per_hectare_inr=rate_per_ha,
        )
        is None
    )


def test_resolve_statutory_sdrf_amount_accepts_exact_statutory_ceiling() -> None:
    """Verifies exact statutory amount, area, and rate ceilings are accepted."""
    expected_max_area_payout = MAX_LAND_AREA_HECTARES * 1_000.0
    expected_max_rate_payout = 2.0 * MAX_SDRF_RATE_PER_HA_INR
    assert (
        resolve_statutory_sdrf_amount_inr(
            explicit_relief_amount_inr=MAX_SDRF_APPROVAL_AMOUNT_INR,
            land_area_hectares=None,
        )
        == MAX_SDRF_APPROVAL_AMOUNT_INR
    )
    assert (
        resolve_statutory_sdrf_amount_inr(
            explicit_relief_amount_inr=None,
            land_area_hectares=100.0,
            rate_per_hectare_inr=10_000.0,
        )
        == MAX_SDRF_APPROVAL_AMOUNT_INR
    )
    assert (
        resolve_statutory_sdrf_amount_inr(
            explicit_relief_amount_inr=None,
            land_area_hectares=MAX_LAND_AREA_HECTARES,
            rate_per_hectare_inr=1_000.0,
        )
        == expected_max_area_payout
    )
    assert (
        resolve_statutory_sdrf_amount_inr(
            explicit_relief_amount_inr=None,
            land_area_hectares=2.0,
            rate_per_hectare_inr=MAX_SDRF_RATE_PER_HA_INR,
        )
        == expected_max_rate_payout
    )


def test_escalation_reason_hint_coerce_normalizes_whitespace_and_casing() -> None:
    """Verifies EscalationReasonHint.coerce trims, uppercases, and returns None on unknown."""
    assert (
        EscalationReasonHint.coerce("  missing_statutory_payout_basis  ")
        == EscalationReasonHint.MISSING_STATUTORY_PAYOUT_BASIS
    )
    assert EscalationReasonHint.coerce(EscalationReasonHint.DCS_PENDING) == (
        EscalationReasonHint.DCS_PENDING
    )
    assert EscalationReasonHint.coerce("   ") is None
    assert EscalationReasonHint.coerce("UNKNOWN_REASON") is None
    assert EscalationReasonHint.coerce(None) is None


def test_clean_optional_text_and_coerce_optional_float_handle_edge_values() -> None:
    """Verifies shared optional text and finite float coercion utilities reject invalid inputs."""
    expected_float_value = 12.5
    assert clean_optional_text("  Karnal  ") == "Karnal"
    assert clean_optional_text("   ") is None
    assert clean_optional_text(None) is None

    assert coerce_optional_float(12.5) == expected_float_value
    assert coerce_optional_float(0) == 0.0
    assert coerce_optional_float(True) is None
    assert coerce_optional_float(False) is None
    assert coerce_optional_float(float("nan")) is None
    assert coerce_optional_float(float("inf")) is None
    assert coerce_optional_float(10**400) is None
    assert coerce_optional_float("12.5") is None
    assert coerce_optional_float(None) is None

    expected_area_ha = 2.5
    assert coerce_bounded_land_area_ha(2.5) == expected_area_ha
    assert coerce_bounded_land_area_ha(MAX_LAND_AREA_HECTARES) == MAX_LAND_AREA_HECTARES
    assert coerce_bounded_land_area_ha(0.0) is None
    assert coerce_bounded_land_area_ha(-1.5) is None
    assert coerce_bounded_land_area_ha(MAX_LAND_AREA_HECTARES + 0.01) is None
    assert coerce_bounded_land_area_ha(10**400) is None


def test_normalize_claim_id_trims_standard_and_unicode_whitespace() -> None:
    """Verifies claim_id normalizers trim leading/trailing whitespace identically."""
    padded_claim_id = "  \t\n\v\f\r\u00a0\u3000claim-normalized-01\u2003\r\n\t "

    required_result = normalize_required_claim_id(padded_claim_id)
    optional_result = normalize_optional_claim_id(padded_claim_id)

    assert required_result == "claim-normalized-01"
    assert optional_result == "claim-normalized-01"


@pytest.mark.parametrize(
    "blank_claim_id",
    ["", "   ", "\t\n\r", "\v\f\u00a0", "\u2003", "\u3000"],
    ids=["empty", "spaces", "tab-nl-cr", "vt-ff-nbsp", "em-space", "ideographic-space"],
)
def test_normalize_optional_claim_id_returns_none_for_blank_inputs(blank_claim_id: str) -> None:
    """Verifies optional claim_id normalizer maps empty and Unicode whitespace to None."""
    optional_result = normalize_optional_claim_id(blank_claim_id)

    assert optional_result is None


@pytest.mark.parametrize(
    "blank_claim_id",
    ["", "   ", "\t\n\r", "\v\f\u00a0", "\u2003", "\u3000"],
    ids=["empty", "spaces", "tab-nl-cr", "vt-ff-nbsp", "em-space", "ideographic-space"],
)
def test_normalize_required_claim_id_rejects_blank_inputs(blank_claim_id: str) -> None:
    """Verifies required claim_id normalizer rejects empty and Unicode whitespace inputs."""
    with pytest.raises(ValueError, match="claim_id must be a non-empty string"):
        normalize_required_claim_id(blank_claim_id)


@pytest.mark.parametrize(
    "control_claim_id",
    [
        "\x00",
        "claim-1\x00",
        "\x1c",
        "\x1d",
        "\x1e",
        "\x1f",
        "\x1cclaim-1",
        "claim-1\x1f",
        "claim-1\n2",
        "claim-1\t2",
        "claim-1\x7f",
    ],
    ids=[
        "nul-only",
        "trailing-nul",
        "fs-only",
        "gs-only",
        "rs-only",
        "us-only",
        "leading-fs",
        "trailing-us",
        "embedded-lf",
        "embedded-tab",
        "del",
    ],
)
def test_normalize_claim_id_rejects_ascii_control_and_separator_characters(
    control_claim_id: str,
) -> None:
    """Verifies both claim_id normalizers reject NUL, DEL, embedded, and \\x1c-\\x1f bytes."""
    with pytest.raises(ValueError, match="ASCII control characters"):
        normalize_optional_claim_id(control_claim_id)
    with pytest.raises(ValueError, match="ASCII control characters"):
        normalize_required_claim_id(control_claim_id)
