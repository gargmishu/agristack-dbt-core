"""Outbound multichannel notification request payload schema.

See: decisions/step3.5_adaptive_multichannel_confirmation_delivery.md
"""

from pydantic import Field, model_validator

from src.data_models.common import (
    ChannelType,
    CropSeason,
    DisbursementStatus,
    DisbursementTxnId,
    DomainEntityKey,
    EscalationCaseId,
    GovernanceAction,
    LanguageLocale,
    RejectionReasonCode,
    SdrfApprovalAmountInr,
    SessionId,
    StrictBaseModel,
    VerifiedLandAreaHectares,
)

__all__ = ["NotificationRequestPayload"]


class NotificationRequestPayload(StrictBaseModel):
    """Data model representing a request to generate and dispatch an outbound notification.

    Encapsulates recipient channel targeting, governance determination outcome, and
    contextual parameters.

    Invariants:
    - Approvals require `disbursement_txn_id`.
    - Escalations require `escalation_case_id`.
    - Rejections require `rejection_reason`.
    - Clarifications (`REQUEST_MORE_INFO`) require `missing_entity` unless `is_greeting_menu=True`
      or `is_no_active_claim_status=True`.

    See: decisions/step3.5_adaptive_multichannel_confirmation_delivery.md
    """

    session_id: SessionId
    channel_type: ChannelType
    governance_action: GovernanceAction
    language_locale: LanguageLocale = LanguageLocale.ENGLISH
    disbursement_txn_id: DisbursementTxnId | None = Field(
        default=None,
        description="Populated for automated or manual approvals",
    )
    disbursement_status: DisbursementStatus | None = Field(
        default=None,
        description="Current NPCI APBS / PFMS settlement status (PENDING, SUCCESS, FAILED)",
    )
    escalation_case_id: EscalationCaseId | None = Field(
        default=None,
        description="Populated for caseworker escalation reviews",
    )
    rejection_reason: RejectionReasonCode | None = Field(
        default=None,
        description="Populated when governance action is AUTO_REJECT or MANUAL_REJECT",
    )
    missing_entity: DomainEntityKey | None = Field(
        default=None,
        description="Populated when governance action is REQUEST_MORE_INFO / clarification",
    )
    is_greeting_menu: bool = Field(
        default=False,
        description="True when responding to an initial citizen greeting with the service menu",
    )
    is_no_active_claim_status: bool = Field(
        default=False,
        description="True when a CHECK_STATUS inquiry finds no existing claim in the ledger",
    )
    is_polite_closing: bool = Field(
        default=False,
        description="True when responding warmly to citizen gratitude or closing words",
    )
    is_no_claim_to_appeal: bool = Field(
        default=False,
        description="True when an appeal menu keypress has no prior rejected claim to appeal",
    )
    previous_input_unrecognized: bool = Field(
        default=False,
        description="True when re-prompting immediately after an unrecognized slot reply",
    )
    is_fresh_restart: bool = Field(
        default=False,
        description="True when responding immediately after a citizen restart/start-over command",
    )
    is_security_block: bool = Field(
        default=False,
        description="True when zero-confidence security firewall blocked an adversarial payload",
    )
    approved_amount: SdrfApprovalAmountInr | None = Field(
        default=None,
        description="Approved relief payout amount in INR when available",
    )
    verified_by_officer: bool = Field(
        default=False,
        description="True when claim approval came from manual District Officer adjudication",
    )
    is_status_check: bool = Field(
        default=False,
        description="True when responding to a citizen CHECK_STATUS lookup on an existing claim",
    )
    is_appeal_submission: bool = Field(
        default=False,
        description="True when staging a citizen grievance appeal on a previously rejected claim",
    )
    escalation_reason_hint: str | None = Field(
        default=None,
        description="Human-readable escalation trigger code (DCS_PENDING, UNKNOWN_KHASRA, APPEAL)",
    )
    verified_village: str | None = Field(
        default=None,
        min_length=1,
        max_length=120,
        description="Verified revenue village and tehsil/taluka from AgriStack land registry",
    )
    verified_land_area_ha: VerifiedLandAreaHectares | None = Field(
        default=None,
        description="Verified parcel land area in hectares used to compute SDRF relief",
    )
    masked_farmer_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=32,
        description="Non-PII masked AgriStack Farmer ID suffix derived from HMAC token",
    )
    masked_mobile_number: str | None = Field(
        default=None,
        min_length=4,
        max_length=24,
        description="Non-PII masked citizen mobile suffix derived transiently in RAM (XXXXXX1234)",
    )
    additional_claim_records: tuple[dict[str, str], ...] = Field(
        default_factory=tuple,
        description="Additional claims found across all seasons for this mobile on status lookup",
    )
    verified_district: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="Verified administrative district from AgriStack registry cross-match",
    )
    verified_crop_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="Verified seasonal crop variety from Digital Crop Survey cross-match",
    )
    verified_survey_number: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Verified cadastral Khasra/survey parcel identifier",
    )
    verified_season: CropSeason | None = Field(
        default=None,
        description="Verified active scheme season covered by calamity policy",
    )

    @model_validator(mode="after")
    def validate_action_specific_requirements(self) -> "NotificationRequestPayload":
        """Enforces mandatory field matrix depending on governance action."""
        if self.governance_action.is_approval and not self.disbursement_txn_id:
            raise ValueError(
                f"disbursement_txn_id is required for approval action '{self.governance_action}'"
            )
        if self.governance_action.is_review and not self.escalation_case_id:
            raise ValueError(
                f"escalation_case_id is required for review action '{self.governance_action}'"
            )
        if self.governance_action.is_rejection and not self.rejection_reason:
            raise ValueError(
                f"rejection_reason is required for rejection action '{self.governance_action}'"
            )
        if (
            self.governance_action == GovernanceAction.REQUEST_MORE_INFO
            and not self.missing_entity
            and not self.is_greeting_menu
            and not self.is_no_active_claim_status
            and not self.is_polite_closing
            and not self.is_no_claim_to_appeal
        ):
            raise ValueError("missing_entity is required for action 'REQUEST_MORE_INFO'")
        return self
