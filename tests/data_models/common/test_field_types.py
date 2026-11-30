from decimal import Decimal

import pytest
from pydantic import Field, TypeAdapter, ValidationError

from src.data_models.common.base import StrictBaseModel
from src.data_models.common.enums import DomainEntityKey
from src.data_models.common.field_types import (
    AiConfidenceScore,
    AudioDurationSeconds,
    ClaimId,
    CropSeason,
    DomainEntities,
    HmacCitizenToken,
    PhoneNumberE164,
    PositiveSdrfAmountInr,
    SdrfApprovalAmountInr,
    SdrfRatePerHectareInr,
    SessionId,
    UnprocessedInputContent,
    VerifiedLandAreaHectares,
)


class DummyValidatorModel(StrictBaseModel):
    """Test model used to verify common field types and custom validators."""

    session_id: SessionId
    phone: PhoneNumberE164
    hmac_token: HmacCitizenToken
    claim_id: ClaimId | None = None
    input_content: UnprocessedInputContent = "default content"
    season: CropSeason = "KHARIF-2026"
    entities: DomainEntities = Field(default_factory=dict)


def test_validators_valid() -> None:
    expected_acres = 2.5
    expected_survey_num = 102
    model = DummyValidatorModel(
        session_id="sess_12345678",
        phone="+919876543210",
        hmac_token="a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e",  # noqa: S106
        input_content="Gehu subsidy registration",
        entities={
            DomainEntityKey.DISTRICT: "Pune",
            DomainEntityKey.LAND_SIZE_ACRES: expected_acres,
            DomainEntityKey.SURVEY_NUMBER: expected_survey_num,
        },
    )
    assert model.session_id == "sess_12345678"
    assert model.input_content == "Gehu subsidy registration"
    assert model.entities[DomainEntityKey.DISTRICT] == "Pune"
    assert model.entities[DomainEntityKey.LAND_SIZE_ACRES] == expected_acres
    assert model.entities[DomainEntityKey.SURVEY_NUMBER] == expected_survey_num


def test_domain_entities_default_empty() -> None:
    model = DummyValidatorModel(
        session_id="sess_12345678",
        phone="+919876543210",
        hmac_token="a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e",  # noqa: S106
    )
    assert model.entities == {}


def test_domain_entities_invalid_key_rejected() -> None:
    with pytest.raises(ValidationError):
        DummyValidatorModel(
            session_id="sess_12345678",
            phone="+919876543210",
            hmac_token="a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e",  # noqa: S106
            entities={"invalid_key": "some_value"},  # type: ignore[dict-item]
        )


def test_domain_entities_invalid_nested_value_rejected() -> None:
    with pytest.raises(ValidationError):
        DummyValidatorModel(
            session_id="sess_12345678",
            phone="+919876543210",
            hmac_token="a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e",  # noqa: S106
            entities={DomainEntityKey.DISTRICT: {"nested": "dict"}},  # type: ignore[dict-item]
        )


def test_validators_invalid_phone() -> None:
    with pytest.raises(ValidationError):
        DummyValidatorModel(
            session_id="sess_12345678",
            phone="9876543210",  # Invalid phone format
            hmac_token="a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e",  # noqa: S106
        )


def test_validators_invalid_unprocessed_input_content_length() -> None:
    with pytest.raises(ValidationError):
        DummyValidatorModel(
            session_id="sess_12345678",
            phone="+919876543210",
            hmac_token="a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e",  # noqa: S106
            input_content="x" * 5001,  # Exceeds max_length=5000
        )


def test_validators_invalid_season_pattern() -> None:
    with pytest.raises(ValidationError):
        DummyValidatorModel(
            session_id="sess_12345678",
            phone="+919876543210",
            hmac_token="a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e",  # noqa: S106
            season="invalid season with spaces!",
        )


@pytest.mark.parametrize(
    "invalid_entity_value",
    [
        True,
        False,
        float("inf"),
        float("-inf"),
        float("nan"),
        -1.5,
        -2,
        Decimal("-5.0"),
        Decimal("NaN"),
        Decimal("Infinity"),
    ],
)
def test_domain_entities_rejects_booleans_non_finite_and_negative_numbers(
    invalid_entity_value: object,
) -> None:
    """Verifies DomainEntities blocks booleans, Infinity/NaN, and negative numeric scalars."""
    with pytest.raises(ValidationError):
        DummyValidatorModel(
            session_id="sess_12345678",
            phone="+919876543210",
            hmac_token="a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e",  # noqa: S106
            entities={DomainEntityKey.LAND_SIZE_ACRES: invalid_entity_value},  # type: ignore[dict-item]
        )


def test_domain_entities_handles_large_arbitrary_precision_int_without_overflow() -> None:
    """Verifies large Python ints (>= 2**1024) never trigger math.isfinite OverflowError."""
    large_integer = 10**400

    model = DummyValidatorModel(
        session_id="sess_12345678",
        phone="+919876543210",
        hmac_token="a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e",  # noqa: S106
        entities={DomainEntityKey.SURVEY_NUMBER: large_integer},
    )

    assert model.entities[DomainEntityKey.SURVEY_NUMBER] == large_integer


def test_hmac_citizen_token_normalizes_uppercase_and_mixed_case_to_lowercase() -> None:
    """Verifies HmacCitizenToken canonicalizes uppercase and mixed-case 64-hex tokens."""
    mixed_case_digest = "A1B2c3D4E5f60718293A4b5C6d7E8f9A0b1C2d3E4f5A6b7C8d9E0f1A2b3C4d5E"

    model = DummyValidatorModel(
        session_id="sess_12345678",
        phone="+919876543210",
        hmac_token=mixed_case_digest,
    )

    assert model.hmac_token == mixed_case_digest.lower()


@pytest.mark.parametrize(
    ("field_type", "valid_sample"),
    [
        (SdrfApprovalAmountInr, 17_000.0),
        (PositiveSdrfAmountInr, 17_000.0),
        (VerifiedLandAreaHectares, 2.5),
        (SdrfRatePerHectareInr, 8_500.0),
        (AiConfidenceScore, 0.95),
        (AudioDurationSeconds, 12),
    ],
)
@pytest.mark.parametrize(("bool_value", "json_literal"), [(True, "true"), (False, "false")])
def test_statutory_numeric_types_reject_python_and_json_booleans(
    field_type: object,
    valid_sample: float | int,
    bool_value: bool,
    json_literal: str,
) -> None:
    """Verifies constrained numeric field types reject booleans instead of coercing to 1/0."""
    adapter: TypeAdapter[object] = TypeAdapter(field_type)

    assert adapter.validate_python(valid_sample) == valid_sample
    with pytest.raises(ValidationError, match="boolean"):
        adapter.validate_python(bool_value)
    with pytest.raises(ValidationError, match="boolean"):
        adapter.validate_json(json_literal)


def test_claim_id_trims_leading_and_trailing_whitespace() -> None:
    """Verifies ClaimId normalizes standard leading and trailing whitespace."""
    adapter: TypeAdapter[str] = TypeAdapter(ClaimId)

    validated_claim_id = adapter.validate_python("  \tclaim-valid-0001\r\n ")

    assert validated_claim_id == "claim-valid-0001"


@pytest.mark.parametrize(
    "invalid_claim_id",
    [
        "\x00claim-12345678",
        "claim-12345678\x00",
        "\x1cclaim-12345678",
        "claim-12345678\x1f",
        "claim-1234\n5678",
        "claim-12345678\x7f",
    ],
    ids=["leading-nul", "trailing-nul", "leading-fs", "trailing-us", "embedded-lf", "del"],
)
def test_claim_id_rejects_ascii_control_and_separator_characters(invalid_claim_id: str) -> None:
    """Verifies ClaimId rejects NUL, DEL, embedded control bytes, and \\x1c-\\x1f separators."""
    adapter: TypeAdapter[str] = TypeAdapter(ClaimId)

    with pytest.raises(ValidationError, match="ASCII control characters"):
        adapter.validate_python(invalid_claim_id)


@pytest.mark.parametrize("non_string_claim_id", [12345678, None], ids=["int", "none"])
def test_claim_id_rejects_non_string_values(non_string_claim_id: object) -> None:
    """Verifies ClaimId passes non-str inputs through for standard Pydantic string type errors."""
    adapter: TypeAdapter[str] = TypeAdapter(ClaimId)

    with pytest.raises(ValidationError, match="string_type"):
        adapter.validate_python(non_string_claim_id)


@pytest.mark.parametrize(
    "separator_claim_id",
    ["\x1cclaim-12345678", "claim-12345678\x1f", "\x1c\x1d\x1e\x1f"],
    ids=["leading-fs", "trailing-us", "separators-only"],
)
def test_strict_model_claim_id_rejects_separator_bytes_before_stripping(
    separator_claim_id: str,
) -> None:
    """Verifies ClaimId BeforeValidator rejects \\x1c-\\x1f before StrictBaseModel strips."""
    with pytest.raises(ValidationError, match="ASCII control characters"):
        DummyValidatorModel(
            session_id="sess_12345678",
            phone="+919876543210",
            hmac_token="a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e",  # noqa: S106
            claim_id=separator_claim_id,
        )


def test_strict_model_claim_id_enforces_min_length_after_trimming() -> None:
    """Verifies padded sub-minimum ClaimId values fail min_length=8 after trimming."""
    with pytest.raises(ValidationError, match="too_short"):
        DummyValidatorModel(
            session_id="sess_12345678",
            phone="+919876543210",
            hmac_token="a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e",  # noqa: S106
            claim_id="  1234567  ",
        )


def test_strict_model_claim_id_accepts_padded_max_length_after_trimming() -> None:
    """Verifies padded 128-char ClaimId trims before max_length=128 enforcement."""
    expected_claim_id = "a" * 128

    model = DummyValidatorModel(
        session_id="sess_12345678",
        phone="+919876543210",
        hmac_token="a1b2c3d4e5f60718293a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e",  # noqa: S106
        claim_id=f" {expected_claim_id} ",
    )

    assert model.claim_id == expected_claim_id
