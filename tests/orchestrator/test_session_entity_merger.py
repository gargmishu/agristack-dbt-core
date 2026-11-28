"""Unit tests for SessionEntityMerger multi-turn and post-rejection slot merging."""

from typing import Final

from src.data_models.common import ApplicationIntent, DomainEntityKey
from src.data_models.governance import ExtractedEntityPayload
from src.orchestrator.session_entity_merger import SessionEntityMerger
from src.services.persistence import LedgerPersistenceService

VALID_TOKEN: Final[str] = "b1" * 32


def test_session_entity_merger_resets_on_restart_and_merges_prior_turns() -> None:
    """Verifies explicit restart clears entities and multi-turn replies accumulate slots."""
    persistence = LedgerPersistenceService(database_url="sqlite:///:memory:")
    try:
        persistence.record_session_telemetry(
            session_id="sess-merge-1",
            tokenized_phone_hash=VALID_TOKEN,
            ingress_channel="WHATSAPP",
            session_status="PENDING",
        )
        persistence.record_extraction_attempt(
            payload_id="ext-merge-1",
            session_id="sess-merge-1",
            attempt_id=1,
            raw_unstructured_text="Sangrur",
            extraction_confidence=0.91,
            processing_state="STAGED",
            extracted_district="Sangrur",
        )
        merger = SessionEntityMerger(persistence=persistence)

        restarted, progressed = merger.merge_prior_session_entities(
            session_id="sess-merge-1",
            tokenized_citizen_id=VALID_TOKEN,
            extracted_entities=ExtractedEntityPayload(
                application_intent=ApplicationIntent.APPLY_SUBSIDY,
                ai_confidence_score=0.80,
                domain_entities={DomainEntityKey.DISTRICT: "Barnala"},
            ),
            attempt_count=2,
            raw_input_text="नया",
            session_is_tainted=False,
            is_restart_command=True,
        )
        assert progressed is False
        assert restarted.domain_entities == {}

        merged, made_progress = merger.merge_prior_session_entities(
            session_id="sess-merge-1",
            tokenized_citizen_id=VALID_TOKEN,
            extracted_entities=ExtractedEntityPayload(
                application_intent=ApplicationIntent.UNKNOWN,
                ai_confidence_score=0.50,
                domain_entities={},
            ),
            attempt_count=2,
            raw_input_text="rice",
            session_is_tainted=False,
            is_restart_command=False,
        )
        assert made_progress is True
        assert merged.domain_entities[DomainEntityKey.DISTRICT] == "Sangrur"
        assert merged.domain_entities[DomainEntityKey.CROP_NAME] == "Rice"
    finally:
        persistence.dispose()
