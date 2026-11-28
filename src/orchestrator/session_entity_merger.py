"""Multi-Turn Session Entity Merger & Post-Rejection Targeted Correction Engine.

Carries forward valid citizen domain slots across progressive conversational turns,
resets state cleanly on explicit restart commands, resolves bare 1-2 word slot replies
(e.g., '104/2', 'rice', 'Sangrur'), and preserves valid fields from a citizen's latest
rejected claim when they submit a targeted correction.

See: decisions/step3.3_layer4_orchestrator_brain.md
See: decisions/step4.3_three_gate_governance_and_conversational_loops.md
"""

from __future__ import annotations

from typing import Final

from src.data_models.common import (
    ApplicationIntent,
    DomainEntities,
    DomainEntityKey,
)
from src.data_models.governance import ExtractedEntityPayload
from src.services.ai.vernacular_entity_parser import VernacularEntityParser
from src.services.persistence import LedgerPersistenceService

__all__ = [
    "MANDATORY_SUBSIDY_ENTITIES",
    "SessionEntityMerger",
]

MANDATORY_SUBSIDY_ENTITIES: Final[tuple[DomainEntityKey, ...]] = (
    DomainEntityKey.DISTRICT,
    DomainEntityKey.CROP_NAME,
    DomainEntityKey.SURVEY_NUMBER,
)

_MERGED_TURN_CONFIDENCE_FLOOR: Final[float] = 0.91
_CORRECTABLE_REJECTION_FAILED_SLOTS: Final[dict[str, frozenset[DomainEntityKey]]] = {
    "LAND_RECORD_NOT_FOUND": frozenset({DomainEntityKey.DISTRICT, DomainEntityKey.SURVEY_NUMBER}),
    "INELIGIBLE_CROP_TYPE": frozenset({DomainEntityKey.CROP_NAME}),
    "POLICY_EXCLUSION": frozenset({DomainEntityKey.DISTRICT, DomainEntityKey.CROP_NAME}),
}


class SessionEntityMerger:
    """Stateless coordinator merging multi-turn and post-rejection citizen slot inputs."""

    def __init__(self, persistence: LedgerPersistenceService | None = None) -> None:
        """Initializes the session entity merger with optional relational ledger access."""
        self._persistence = persistence

    def merge_prior_session_entities(  # noqa: PLR0913
        self,
        *,
        session_id: str,
        tokenized_citizen_id: str,
        extracted_entities: ExtractedEntityPayload,
        attempt_count: int,
        raw_input_text: str,
        session_is_tainted: bool,
        is_restart_command: bool = False,
    ) -> tuple[ExtractedEntityPayload, bool]:
        """Merges prior session or rejected-claim entities, handling restarts and bare slots."""
        if extracted_entities.is_adversarial_attempt or session_is_tainted:
            return extracted_entities, False

        if is_restart_command and not extracted_entities.is_structured_menu_bypass:
            fresh_payload = ExtractedEntityPayload(
                application_intent=ApplicationIntent.APPLY_SUBSIDY,
                ai_confidence_score=max(
                    extracted_entities.ai_confidence_score,
                    _MERGED_TURN_CONFIDENCE_FLOOR,
                ),
                domain_entities={},
                is_adversarial_attempt=False,
                is_structured_menu_bypass=False,
                resolved_transcript=extracted_entities.resolved_transcript,
            )
            return fresh_payload, False

        has_stateful_history = attempt_count > 1 and self._persistence is not None
        if not has_stateful_history and not extracted_entities.is_structured_menu_bypass:
            corrected_payload = self._merge_rejected_claim_correction(
                tokenized_citizen_id=tokenized_citizen_id,
                extracted_entities=extracted_entities,
                raw_input_text=raw_input_text,
            )
            if corrected_payload is not None:
                return corrected_payload, True

        has_current_mandatory_entity = any(
            bool(str(extracted_entities.domain_entities.get(key, "")).strip())
            for key in MANDATORY_SUBSIDY_ENTITIES
        )
        prior_entities = (
            self._persistence.fetch_prior_session_entities(session_id)
            if has_stateful_history and self._persistence is not None
            else {}
        )

        merged_domain_entities: DomainEntities = dict(extracted_entities.domain_entities)
        made_entity_progress = attempt_count <= 1 and has_current_mandatory_entity
        for carry_key in MANDATORY_SUBSIDY_ENTITIES:
            current_value = str(extracted_entities.domain_entities.get(carry_key, "")).strip()
            prior_value = prior_entities.get(carry_key.value, "").strip()
            if has_stateful_history and current_value and not prior_value:
                made_entity_progress = True
            elif prior_value and not current_value:
                merged_domain_entities[carry_key] = prior_value

        allowed_slot_intents = (
            (
                ApplicationIntent.APPLY_SUBSIDY,
                ApplicationIntent.UNKNOWN,
                ApplicationIntent.UPDATE_CROP_DETAILS,
            )
            if has_stateful_history
            else (ApplicationIntent.APPLY_SUBSIDY,)
        )
        can_fill_pending_slot = (
            not has_current_mandatory_entity
            and not extracted_entities.is_structured_menu_bypass
            and extracted_entities.application_intent in allowed_slot_intents
        )
        if can_fill_pending_slot and self._apply_pending_slot_reply(
            merged_domain_entities=merged_domain_entities,
            raw_input_text=raw_input_text,
        ):
            made_entity_progress = attempt_count <= 1 or has_stateful_history

        if merged_domain_entities == extracted_entities.domain_entities:
            return extracted_entities, made_entity_progress

        resolved_intent = extracted_entities.application_intent
        if resolved_intent in (ApplicationIntent.UNKNOWN, ApplicationIntent.UPDATE_CROP_DETAILS):
            resolved_intent = ApplicationIntent.APPLY_SUBSIDY

        merged_payload = ExtractedEntityPayload(
            application_intent=resolved_intent,
            ai_confidence_score=max(
                extracted_entities.ai_confidence_score,
                _MERGED_TURN_CONFIDENCE_FLOOR,
            ),
            domain_entities=merged_domain_entities,
            is_adversarial_attempt=False,
            is_structured_menu_bypass=extracted_entities.is_structured_menu_bypass,
        )
        return merged_payload, made_entity_progress

    # -------------------------------------------------------------------------
    # Private Helpers (Strictly at Bottom)
    # -------------------------------------------------------------------------

    def _merge_rejected_claim_correction(
        self,
        *,
        tokenized_citizen_id: str,
        extracted_entities: ExtractedEntityPayload,
        raw_input_text: str,
    ) -> ExtractedEntityPayload | None:
        """Carries forward valid fields from a citizen's latest rejected claim on partial retry."""
        if self._persistence is None or extracted_entities.application_intent not in (
            ApplicationIntent.APPLY_SUBSIDY,
            ApplicationIntent.UNKNOWN,
            ApplicationIntent.UPDATE_CROP_DETAILS,
        ):
            return None

        latest_claim = self._persistence.fetch_latest_citizen_claim(tokenized_citizen_id)
        if (
            latest_claim is None
            or str(latest_claim.get("application_status", "")).upper() != "REJECTED"
        ):
            return None

        raw_metadata = latest_claim.get("governance_metadata")
        if not isinstance(raw_metadata, dict):
            return None
        rejection_reason = str(raw_metadata.get("rejection_reason", "")).strip().upper()
        failed_slots = _CORRECTABLE_REJECTION_FAILED_SLOTS.get(rejection_reason)
        if failed_slots is None:
            return None

        prior_slots: DomainEntities = {}
        for metadata_key, entity_key in (
            ("verified_district", DomainEntityKey.DISTRICT),
            ("verified_crop_name", DomainEntityKey.CROP_NAME),
            ("verified_survey_number", DomainEntityKey.SURVEY_NUMBER),
        ):
            stored_value = raw_metadata.get(metadata_key)
            if stored_value is not None and str(stored_value).strip():
                prior_slots[entity_key] = str(stored_value).strip()
        if not prior_slots:
            return None

        return self._build_corrected_claim_payload(
            extracted_entities=extracted_entities,
            prior_slots=prior_slots,
            failed_slots=failed_slots,
            raw_input_text=raw_input_text,
        )

    @classmethod
    def _build_corrected_claim_payload(
        cls,
        *,
        extracted_entities: ExtractedEntityPayload,
        prior_slots: DomainEntities,
        failed_slots: frozenset[DomainEntityKey],
        raw_input_text: str,
    ) -> ExtractedEntityPayload | None:
        """Combines targeted single/two-field citizen corrections with saved rejected-claim data."""
        supplied: DomainEntities = {
            key: str(extracted_entities.domain_entities[key]).strip()
            for key in MANDATORY_SUBSIDY_ENTITIES
            if key in extracted_entities.domain_entities
            and str(extracted_entities.domain_entities[key]).strip()
        }
        if not supplied and raw_input_text:
            if (
                VernacularEntityParser.is_unknown_entity_reply(raw_input_text)
                and DomainEntityKey.SURVEY_NUMBER in failed_slots
            ):
                preserved: DomainEntities = {
                    key: value
                    for key, value in prior_slots.items()
                    if key != DomainEntityKey.SURVEY_NUMBER
                }
                if preserved:
                    return ExtractedEntityPayload(
                        application_intent=ApplicationIntent.APPLY_SUBSIDY,
                        ai_confidence_score=_MERGED_TURN_CONFIDENCE_FLOOR,
                        domain_entities=preserved,
                        is_adversarial_attempt=False,
                        is_structured_menu_bypass=False,
                    )
            bare_slot = cls._resolve_bare_correction_slot(
                raw_input_text=raw_input_text,
                failed_slots=failed_slots,
            )
            if bare_slot is not None:
                supplied[bare_slot[0]] = bare_slot[1]

        if not supplied or len(supplied) >= len(MANDATORY_SUBSIDY_ENTITIES):
            return None

        merged_entities: DomainEntities = dict(extracted_entities.domain_entities)
        merged_entities.update(supplied)
        carry_failed_slots = len(supplied) == 1
        for key, prior_value in prior_slots.items():
            if key in merged_entities:
                continue
            if carry_failed_slots or key not in failed_slots:
                merged_entities[key] = prior_value

        return ExtractedEntityPayload(
            application_intent=ApplicationIntent.APPLY_SUBSIDY,
            ai_confidence_score=max(
                extracted_entities.ai_confidence_score,
                _MERGED_TURN_CONFIDENCE_FLOOR,
            ),
            domain_entities=merged_entities,
            is_adversarial_attempt=False,
            is_structured_menu_bypass=False,
        )

    @staticmethod
    def _resolve_bare_correction_slot(
        *,
        raw_input_text: str,
        failed_slots: frozenset[DomainEntityKey],
    ) -> tuple[DomainEntityKey, str] | None:
        """Resolves a bare 1-2 word reply (e.g. '104/2', 'rice', 'Sangrur') to its target slot."""
        if not VernacularEntityParser.is_bare_nominal_reply(raw_input_text):
            return None
        candidate_order: list[DomainEntityKey] = [
            DomainEntityKey.SURVEY_NUMBER,
            DomainEntityKey.CROP_NAME,
        ]
        if DomainEntityKey.DISTRICT in failed_slots:
            candidate_order.append(DomainEntityKey.DISTRICT)
        for target_key in candidate_order:
            resolved = VernacularEntityParser.resolve_pending_slot_reply(
                raw_input_text,
                expected_entity=target_key,
            )
            if resolved is not None:
                return target_key, resolved
        return None

    @staticmethod
    def _apply_pending_slot_reply(
        merged_domain_entities: DomainEntities,
        raw_input_text: str,
    ) -> bool:
        """Fills the first unfilled mandatory slot when the citizen sent a bare nominal reply."""
        if not raw_input_text:
            return False
        for mandatory_key in MANDATORY_SUBSIDY_ENTITIES:
            if str(merged_domain_entities.get(mandatory_key, "")).strip():
                continue
            resolved_value = VernacularEntityParser.resolve_pending_slot_reply(
                raw_input_text,
                expected_entity=mandatory_key,
            )
            if resolved_value is not None:
                merged_domain_entities[mandatory_key] = resolved_value
                return True
            return False
        return False
