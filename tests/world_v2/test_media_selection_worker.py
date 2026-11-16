from __future__ import annotations

import pytest
from types import SimpleNamespace
from datetime import UTC, datetime, timedelta
import json

from companion_daemon.world_v2.media_selection_worker import MediaSelectionWorker
from companion_daemon.world_v2.media_v2 import (
    CharacterMediaCandidateContract,
    MediaEvidenceSource,
    PhotoCandidate,
    character_media_contract_digest,
)
from character_interior import canonical_inner_decision

NOW = datetime(2026, 7, 16, tzinfo=UTC)

class _Interior:
    def __init__(self) -> None:
        self.calls = 0
        self.opportunities = []

    async def consider(self, opportunity):  # type: ignore[no-untyped-def]
        self.calls += 1
        self.opportunities.append(opportunity)
        manifest = opportunity.capability_manifest
        assert manifest is not None
        return canonical_inner_decision(
            opportunity,
            decision={
                "contract": "character-interior-purpose-decision.1",
                "purpose": "media_selection",
                "source_refs": list(manifest.source_refs),
                "capability_ref": manifest.capability_ref,
                "capability_payload_hash": manifest.payload_hash,
                "payload": {
                    "contract": "character-interior-media-selection-decision.1",
                    "decision": "no_op",
                },
            },
            identity=f"media-selection:{self.calls}",
        )


class _NullTokenNoOpInterior(_Interior):
    async def consider(self, opportunity):  # type: ignore[no-untyped-def]
        self.calls += 1
        self.opportunities.append(opportunity)
        manifest = opportunity.capability_manifest
        assert manifest is not None
        return canonical_inner_decision(
            opportunity,
            decision={
                "contract": "character-interior-purpose-decision.1",
                "purpose": "media_selection",
                "source_refs": list(manifest.source_refs),
                "capability_ref": manifest.capability_ref,
                "capability_payload_hash": manifest.payload_hash,
                "payload": {
                    "contract": "character-interior-media-selection-decision.1",
                    "decision": "no_op",
                    "selected_token": None,
                },
            },
            identity=f"media-selection:{self.calls}",
        )


class _InvalidInterior(_Interior):
    async def consider(self, opportunity):  # type: ignore[no-untyped-def]
        self.calls += 1
        self.opportunities.append(opportunity)
        return SimpleNamespace(
            cursor=opportunity.cursor,
            actor_ref=opportunity.actor_ref,
            opportunity_ref=opportunity.opportunity_ref,
            status="technical_failure",
            decision=None,
            author_lineage=None,
            failure_code="invalid_role_result",
        )


class _UnavailableInterior(_Interior):
    async def consider(self, opportunity):  # type: ignore[no-untyped-def]
        self.calls += 1
        self.opportunities.append(opportunity)
        return SimpleNamespace(
            cursor=opportunity.cursor,
            actor_ref=opportunity.actor_ref,
            opportunity_ref=opportunity.opportunity_ref,
            status="technical_failure",
            decision=None,
            author_lineage=None,
            failure_code="role_unavailable",
        )

class _Ledger:
    def project(self):
        return SimpleNamespace(logical_time=NOW, photo_candidates=())

class _Recorder:
    pass

@pytest.mark.asyncio
async def test_worker_does_not_call_the_model_or_write_when_no_candidate_exists() -> None:
    interior = _Interior()
    worker = MediaSelectionWorker(
        ledger=_Ledger(), character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(), catalog_version="test.1",
        require_conversation_occasion=False,
    )
    result = await worker.select_once(logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation")
    assert result.status == "no_op"
    assert result.reason_code == "media_selection.no_available_candidates"
    assert interior.calls == 0


@pytest.mark.asyncio
async def test_worker_recovers_the_current_head_proposal_without_repeating_the_model_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = PhotoCandidate(
        candidate_id="candidate:pending", source_event_refs=("event:source",), family="life_share",
        privacy_ceiling="shareable", opened_at=NOW, expires_at=NOW.replace(hour=1),
        ecology_category="activity_result", ecology_observed_at=NOW,
        source_events=(MediaEvidenceSource(event_ref="event:source", payload_hash="a" * 64),),
    )
    interior = _Interior()
    proposal = SimpleNamespace(
        proposal_id="proposal:pending",
        candidate_id=candidate.candidate_id,
        expected_candidate_revision=candidate.entity_revision,
    )
    monkeypatch.setattr(
        "companion_daemon.world_v2.media_selection_worker.MediaSelectionProposalRecordedPayload.model_validate_json",
        lambda _payload: proposal,
    )
    projection = SimpleNamespace(
            logical_time=NOW,
            world_revision=3,
            deliberation_revision=5,
            ledger_sequence=8,
            photo_candidates=(candidate,),
            proposal_revisions=(SimpleNamespace(
                proposal_id=proposal.proposal_id,
                candidate_id=candidate.candidate_id,
                expected_candidate_revision=candidate.entity_revision,
                proposal_event_ref="event:proposal:pending",
                proposal_event_payload_hash="b" * 64,
            ),),
    )
    ledger = SimpleNamespace(
        project=lambda: projection,
        lookup_event_commit=lambda _ref: (
            SimpleNamespace(
                event_id="event:proposal:pending",
                event_type="MediaSelectionProposalRecorded",
                payload_hash="b" * 64,
                payload_json="{}",
            ),
            SimpleNamespace(world_revision=3, deliberation_revision=5, ledger_sequence=8),
        ),
    )
    worker = MediaSelectionWorker(
        ledger=ledger, character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(), catalog_version="test.1",
        require_conversation_occasion=False,
    )

    result = await worker.select_once(logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation")

    assert result.status == "proposed"
    assert result.proposal_event_ref == "event:proposal:pending"
    assert result.reason_code == "media_selection.recovered_pending_proposal"
    assert interior.calls == 0


@pytest.mark.asyncio
async def test_worker_re_deliberates_when_a_valid_pending_proposal_is_no_longer_at_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = PhotoCandidate(
        candidate_id="candidate:stale", source_event_refs=("event:source",), family="life_share",
        privacy_ceiling="shareable", opened_at=NOW, expires_at=NOW.replace(hour=1),
        ecology_category="activity_result", ecology_observed_at=NOW,
        source_events=(MediaEvidenceSource(event_ref="event:source", payload_hash="a" * 64),),
    )
    interior = _Interior()
    proposal = SimpleNamespace(
        proposal_id="proposal:stale",
        candidate_id=candidate.candidate_id,
        expected_candidate_revision=candidate.entity_revision,
    )
    monkeypatch.setattr(
        "companion_daemon.world_v2.media_selection_worker.MediaSelectionProposalRecordedPayload.model_validate_json",
        lambda _payload: proposal,
    )
    projection = SimpleNamespace(
            logical_time=NOW,
            world_revision=4,
            deliberation_revision=5,
            ledger_sequence=9,
            world_id="world:test",
            photo_candidates=(candidate,),
            proposal_revisions=(SimpleNamespace(
                proposal_id=proposal.proposal_id,
                candidate_id=candidate.candidate_id,
                expected_candidate_revision=candidate.entity_revision,
                proposal_event_ref="event:proposal:stale",
                proposal_event_payload_hash="b" * 64,
            ),),
    )
    def lookup_stale(ref):  # type: ignore[no-untyped-def]
        if ref != "event:proposal:stale":
            return None
        return (
            SimpleNamespace(
                event_id="event:proposal:stale",
                event_type="MediaSelectionProposalRecorded",
                payload_hash="b" * 64,
                payload_json="{}",
            ),
            SimpleNamespace(world_revision=3, deliberation_revision=5, ledger_sequence=8),
        )

    ledger = SimpleNamespace(
        world_id="world:test",
        project=lambda: projection,
        lookup_event_commit=lookup_stale,
    )
    worker = MediaSelectionWorker(
        ledger=ledger, character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(), catalog_version="test.1",
        require_conversation_occasion=False,
    )
    worker._random = SimpleNamespace(  # type: ignore[assignment]
        draw=lambda **_kwargs: SimpleNamespace(
            draw_id="draw:test-stale",
            selected_candidate_ref=candidate.candidate_id,
            sampler_version="test.1",
        )
    )

    result = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation"
    )

    assert result.status == "no_op"
    assert result.reason_code == "media_selection.model_declined"
    assert interior.calls == 1
    manifest = interior.opportunities[0].capability_manifest
    assert manifest is not None
    assert "draw_suggestion" not in manifest.payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model_type", "first_reason", "second_reason", "expected_status"),
    (
        (_Interior, "media_selection.model_declined", "media_selection.recovered_decline", "no_op"),
        (
            _InvalidInterior,
            "media_selection.character_interior.invalid_role_result",
            "media_selection.character_interior.invalid_role_result",
            "blocked",
        ),
    ),
)
@pytest.mark.asyncio
async def test_worker_persists_and_recovers_terminal_attempt_at_same_logical_time(
    model_type, first_reason: str, second_reason: str, expected_status: str,
) -> None:  # type: ignore[no-untyped-def]
    candidate = PhotoCandidate(
        candidate_id="candidate:decline", source_event_refs=("event:source",),
        family="life_share", privacy_ceiling="shareable", opened_at=NOW,
        expires_at=NOW.replace(hour=1), ecology_category="activity_result",
        ecology_observed_at=NOW,
        source_events=(MediaEvidenceSource(event_ref="event:source", payload_hash="a" * 64),),
    )
    projection = SimpleNamespace(
        logical_time=NOW, world_id="world:test", world_revision=3,
        deliberation_revision=0, ledger_sequence=3,
        photo_candidates=(candidate,), proposal_revisions=(),
        media_declined_candidate_revisions=(),
    )
    events = {}

    def lookup(event_id):  # type: ignore[no-untyped-def]
        return events.get(event_id)

    def commit_at_cursor(new_events, *, expected_cursor, commit_id):  # type: ignore[no-untyped-def]
        del commit_id
        assert (
            expected_cursor.world_revision,
            expected_cursor.deliberation_revision,
            expected_cursor.ledger_sequence,
        ) == (
            projection.world_revision,
            projection.deliberation_revision,
            projection.ledger_sequence,
        )
        event = new_events[0]
        if event.event_type == "RandomDrawRecorded":
            projection.world_revision += 1
        else:
            projection.deliberation_revision += 1
            payload = json.loads(event.payload_json)
            if payload.get("outcome") == "declined":
                projection.media_declined_candidate_revisions = tuple(
                    SimpleNamespace(**item) for item in payload["candidates"]
                )
        projection.ledger_sequence += 1
        commit = SimpleNamespace(
            world_revision=projection.world_revision,
            deliberation_revision=projection.deliberation_revision,
            ledger_sequence=projection.ledger_sequence,
        )
        events[event.event_id] = (event, commit)
        return commit

    ledger = SimpleNamespace(
        world_id="world:test", project=lambda: projection,
        lookup_event_commit=lookup, commit_at_cursor=commit_at_cursor,
    )
    interior = model_type()
    worker = MediaSelectionWorker(
        ledger=ledger, character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(), catalog_version="test.1",
        require_conversation_occasion=False,
    )

    first = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation"
    )
    second = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation"
    )

    assert first.status == expected_status
    assert second.status == expected_status
    assert first.reason_code == first_reason
    assert second.reason_code == second_reason
    assert interior.calls == (1 if model_type is _Interior else 2)
    if model_type is _Interior:
        terminal_event = next(
            event
            for event, _commit in events.values()
            if event.event_type == "MediaSelectionAttemptRecorded"
        )
        assert any(
            event.event_type == "MediaSelectionAttemptRecorded"
            for event, _commit in events.values()
        )
        durable_model = json.loads(terminal_event.payload_json)[
            "character_interior_model_result"
        ]
        assert durable_model["audit_contract"] == "model-result-audit.7"
        assert json.loads(durable_model["audit_json"])[
            "character_interior_lineage"
        ]["purpose"] == "media_selection"
        projection.logical_time = NOW.replace(minute=10)
        later = await worker.select_once(
            logical_time=projection.logical_time,
            actor="worker",
            trace_id="trace:later",
            correlation_id="correlation:later",
        )
        assert later.status == "no_op"
        assert later.reason_code == "media_selection.recovered_decline"
        assert interior.calls == 1
    else:
        assert not any(
            event.event_type == "MediaSelectionAttemptRecorded"
            for event, _commit in events.values()
        )


@pytest.mark.asyncio
async def test_worker_persists_no_op_with_null_token_and_does_not_reask() -> None:
    candidate = PhotoCandidate(
        candidate_id="candidate:null-decline", source_event_refs=("event:source",),
        family="life_share", privacy_ceiling="shareable", opened_at=NOW,
        expires_at=NOW.replace(hour=1), ecology_category="activity_result",
        ecology_observed_at=NOW,
        source_events=(MediaEvidenceSource(event_ref="event:source", payload_hash="a" * 64),),
    )
    projection = SimpleNamespace(
        logical_time=NOW, world_id="world:test", world_revision=3,
        deliberation_revision=0, ledger_sequence=3,
        photo_candidates=(candidate,), proposal_revisions=(),
        media_declined_candidate_revisions=(),
    )
    events = {}

    def lookup(event_id):  # type: ignore[no-untyped-def]
        return events.get(event_id)

    def commit_at_cursor(new_events, *, expected_cursor, commit_id):  # type: ignore[no-untyped-def]
        del expected_cursor, commit_id
        event = new_events[0]
        if event.event_type == "RandomDrawRecorded":
            projection.world_revision += 1
        else:
            projection.deliberation_revision += 1
            payload = json.loads(event.payload_json)
            if payload.get("outcome") == "declined":
                projection.media_declined_candidate_revisions = tuple(
                    SimpleNamespace(**item) for item in payload["candidates"]
                )
        projection.ledger_sequence += 1
        commit = SimpleNamespace(
            world_revision=projection.world_revision,
            deliberation_revision=projection.deliberation_revision,
            ledger_sequence=projection.ledger_sequence,
        )
        events[event.event_id] = (event, commit)
        return commit

    ledger = SimpleNamespace(
        world_id="world:test", project=lambda: projection,
        lookup_event_commit=lookup, commit_at_cursor=commit_at_cursor,
    )
    interior = _NullTokenNoOpInterior()
    worker = MediaSelectionWorker(
        ledger=ledger, character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(), catalog_version="test.1",
        require_conversation_occasion=False,
    )

    first = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation"
    )
    projection.logical_time = NOW.replace(minute=10)
    later = await worker.select_once(
        logical_time=projection.logical_time,
        actor="worker",
        trace_id="trace:later",
        correlation_id="correlation:later",
    )

    assert first.status == "no_op"
    assert first.reason_code == "media_selection.model_declined"
    assert later.status == "no_op"
    assert later.reason_code == "media_selection.recovered_decline"
    assert interior.calls == 1
    assert any(
        event.event_type == "MediaSelectionAttemptRecorded"
        for event, _commit in events.values()
    )


@pytest.mark.asyncio
async def test_worker_structures_invalid_model_output_without_writing_a_proposal() -> None:
    candidate = PhotoCandidate(
        candidate_id="candidate:invalid-model", source_event_refs=("event:source",),
        family="life_share", privacy_ceiling="shareable", opened_at=NOW,
        expires_at=NOW.replace(hour=1), ecology_category="activity_result",
        ecology_observed_at=NOW,
        source_events=(MediaEvidenceSource(event_ref="event:source", payload_hash="a" * 64),),
    )
    interior = _InvalidInterior()
    ledger = SimpleNamespace(
        project=lambda: SimpleNamespace(
            logical_time=NOW, world_revision=3, deliberation_revision=0,
            ledger_sequence=3, photo_candidates=(candidate,), proposal_revisions=(),
        ),
    )
    worker = MediaSelectionWorker(
        ledger=ledger, character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(), catalog_version="test.1",
        require_conversation_occasion=False,
    )

    result = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation"
    )

    assert result.status == "blocked"
    assert result.reason_code == "media_selection.character_interior.invalid_role_result"
    assert interior.calls == 1


@pytest.mark.asyncio
async def test_worker_structures_retryable_model_outage_for_scheduler_isolation() -> None:
    candidate = PhotoCandidate(
        candidate_id="candidate:model-outage", source_event_refs=("event:source",),
        family="life_share", privacy_ceiling="shareable", opened_at=NOW,
        expires_at=NOW.replace(hour=1), ecology_category="activity_result",
        ecology_observed_at=NOW,
        source_events=(MediaEvidenceSource(event_ref="event:source", payload_hash="a" * 64),),
    )
    interior = _UnavailableInterior()
    worker = MediaSelectionWorker(
        ledger=SimpleNamespace(project=lambda: SimpleNamespace(
            logical_time=NOW, world_revision=3, deliberation_revision=0,
            ledger_sequence=3, photo_candidates=(candidate,), proposal_revisions=(),
        )),
        character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(), catalog_version="test.1",
        require_conversation_occasion=False,
    )

    result = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation"
    )

    assert result.status == "blocked"
    assert result.reason_code == "media_selection.character_interior.role_unavailable"
    assert interior.calls == 1


@pytest.mark.asyncio
async def test_worker_blocks_instead_of_deliberating_around_missing_pending_authority() -> None:
    candidate = PhotoCandidate(
        candidate_id="candidate:missing-authority", source_event_refs=("event:source",),
        family="life_share", privacy_ceiling="shareable", opened_at=NOW,
        expires_at=NOW.replace(hour=1), ecology_category="activity_result",
        ecology_observed_at=NOW,
        source_events=(MediaEvidenceSource(event_ref="event:source", payload_hash="a" * 64),),
    )
    interior = _Interior()
    projection = SimpleNamespace(
        logical_time=NOW, world_revision=4, deliberation_revision=5, ledger_sequence=9,
        world_id="world:test", photo_candidates=(candidate,),
        proposal_revisions=(SimpleNamespace(
            proposal_id="proposal:missing", candidate_id=candidate.candidate_id,
            expected_candidate_revision=candidate.entity_revision,
            proposal_event_ref="event:proposal:missing",
            proposal_event_payload_hash="b" * 64,
        ),),
    )
    ledger = SimpleNamespace(project=lambda: projection, lookup_event_commit=lambda _ref: None)
    worker = MediaSelectionWorker(
        ledger=ledger, character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(), catalog_version="test.1",
        require_conversation_occasion=False,
    )

    result = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation"
    )

    assert result.status == "blocked"
    assert result.reason_code == "media_selection.pending_proposal_invalid"
    assert interior.calls == 0


@pytest.mark.asyncio
async def test_worker_asks_the_model_about_an_ordinary_character_candidate() -> None:
    source = MediaEvidenceSource(event_ref="event:declaration", payload_hash="a" * 64)
    contract = CharacterMediaCandidateContract(
        subject_ref="agent:companion", kind="mirror", allowed_capture_modes=("mirror",),
        allowed_character_visibility=("identifiable",),
        authority_digest=character_media_contract_digest(
            subject_ref="agent:companion", kind="mirror", source_events=(source,),
            allowed_capture_modes=("mirror",), allowed_character_visibility=("identifiable",),
        ),
    )
    candidate = PhotoCandidate(
        candidate_id="candidate:character", source_event_refs=(source.event_ref,), family="character_media",
        privacy_ceiling="public", opened_at=NOW, expires_at=NOW.replace(hour=1),
        ecology_category="character_media:mirror", ecology_observed_at=NOW, source_events=(source,),
        character_media_contract=contract,
    )
    interior = _Interior()
    ledger = SimpleNamespace(
        project=lambda: SimpleNamespace(
            logical_time=NOW, world_revision=3, deliberation_revision=0, ledger_sequence=3,
            photo_candidates=(candidate,), proposal_revisions=(),
        ),
    )
    worker = MediaSelectionWorker(
        ledger=ledger, character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(), catalog_version="test.1",
        require_conversation_occasion=False,
    )

    result = await worker.select_once(logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation")

    assert result.reason_code == "media_selection.model_declined"
    assert interior.calls == 1


@pytest.mark.asyncio
async def test_worker_gives_the_model_deterministic_non_authoritative_candidate_advisory() -> None:
    candidate = PhotoCandidate(
        candidate_id="candidate:advisory", source_event_refs=("event:declaration", "event:source"),
        family="life_share", privacy_ceiling="shareable", opened_at=NOW, expires_at=NOW.replace(hour=1),
        ecology_category="activity_result", ecology_observed_at=NOW,
        source_events=(
            MediaEvidenceSource(event_ref="event:declaration", payload_hash="b" * 64),
            MediaEvidenceSource(event_ref="event:source", payload_hash="a" * 64),
        ),
    )
    interior = _Interior()
    ledger = SimpleNamespace(
        project=lambda: SimpleNamespace(
            logical_time=NOW, world_revision=3, deliberation_revision=0, ledger_sequence=3,
            photo_candidates=(candidate,), proposal_revisions=(), media_opportunities=(), budget_accounts=(),
        ),
    )
    worker = MediaSelectionWorker(
        ledger=ledger, character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(), catalog_version="test.1",
        require_conversation_occasion=False,
    )

    result = await worker.select_once(logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation")

    assert result.reason_code == "media_selection.model_declined"
    opportunity = interior.opportunities[0]
    assert opportunity.purpose == "media_selection"
    assert opportunity.capability_manifest.capability_kind == "media_selection"
    choice = opportunity.capability_manifest.payload["candidates"][0]
    assert choice["advisory"] == {
        "category": "activity_result",
        "freshness_bp": 10_000,
        "novelty_bp": 10_000,
        "visual_evidence_bp": 10_000,
        "budget_state": "unconfigured",
        "advisory_score_bp": 8_750,
        "missing_signals": ["existing_media", "user_preference"],
        "mood_context": [],
    }
    assert "emotional_meaning" not in choice["advisory"]
    assert "candidate:advisory" not in opportunity.capability_manifest.payload_json
    assert choice["lived_facts"] == []
    assert "reason_to_share" not in choice
    assert "occasion" not in choice


@pytest.mark.asyncio
async def test_worker_does_not_call_the_model_when_a_generation_slot_is_closed() -> None:
    candidate = PhotoCandidate(
        candidate_id="candidate:spend-cap", source_event_refs=("event:source",),
        family="life_share", privacy_ceiling="shareable", opened_at=NOW,
        expires_at=NOW.replace(hour=1), ecology_category="activity_result",
        ecology_observed_at=NOW,
        source_events=(MediaEvidenceSource(event_ref="event:source", payload_hash="a" * 64),),
    )
    interior = _Interior()
    ledger = SimpleNamespace(
        project=lambda: SimpleNamespace(
            logical_time=NOW, world_revision=3, deliberation_revision=0,
            ledger_sequence=3, photo_candidates=(candidate,), proposal_revisions=(),
            media_previews=(SimpleNamespace(plan_id="plan:waiting"),),
            media_deliveries=(),
            media_artifacts=(),
            actions=(),
            media_delivery_approvals=(),
        ),
    )
    worker = MediaSelectionWorker(
        ledger=ledger, character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(), catalog_version="test.1",
        require_conversation_occasion=False,
    )

    result = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation"
    )

    assert result.status == "blocked"
    assert result.reason_code == "media_selection.generation_spend_cap:undelivered_preview"
    assert interior.calls == 0


def _life_candidate(*, candidate_id: str = "candidate:book") -> PhotoCandidate:
    return PhotoCandidate(
        candidate_id=candidate_id,
        source_event_refs=("event:source",),
        family="life_share",
        privacy_ceiling="shareable",
        opened_at=NOW,
        expires_at=NOW.replace(hour=3),
        ecology_category="activity_result",
        ecology_observed_at=NOW,
        source_events=(MediaEvidenceSource(event_ref="event:source", payload_hash="a" * 64),),
    )


def _base_projection(candidate: PhotoCandidate, **extra):  # type: ignore[no-untyped-def]
    projection = dict(
        logical_time=NOW,
        world_revision=3,
        deliberation_revision=0,
        ledger_sequence=3,
        photo_candidates=(candidate,),
        proposal_revisions=(),
        media_declined_candidate_revisions=(),
        message_observations=(),
        committed_world_event_refs=(),
        threads=(),
        conversation_threads=(),
        trigger_processes=(),
        expression_plan_manifests=(),
        world_occurrences=(),
        media_opportunities=(),
        budget_accounts=(),
    )
    projection.update(extra)
    return SimpleNamespace(**projection)


@pytest.mark.asyncio
async def test_worker_does_not_ask_when_conversation_is_not_adjacent() -> None:
    candidate = _life_candidate()
    interior = _Interior()
    worker = MediaSelectionWorker(
        ledger=SimpleNamespace(project=lambda: _base_projection(candidate)),
        character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(),
        catalog_version="test.1",
    )

    result = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation"
    )

    assert result.status == "no_op"
    assert result.reason_code == "media_selection.no_conversation_occasion"
    assert interior.calls == 0


@pytest.mark.asyncio
async def test_spend_cap_still_blocks_before_a_live_conversation_occasion() -> None:
    candidate = _life_candidate()
    interior = _Interior()
    worker = MediaSelectionWorker(
        ledger=SimpleNamespace(
            project=lambda: _base_projection(
                candidate,
                media_previews=(SimpleNamespace(plan_id="plan:waiting"),),
                media_deliveries=(),
                media_artifacts=(),
                actions=(),
                media_delivery_approvals=(),
                message_observations=(
                    SimpleNamespace(actor="user:geoff", source_event_id="event:inbound"),
                ),
                committed_world_event_refs=(
                    SimpleNamespace(
                        event_id="event:inbound",
                        event_type="ObservationRecorded",
                        logical_time=NOW,
                        payload_hash="c" * 64,
                        world_revision=1,
                    ),
                ),
            )
        ),
        character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(),
        catalog_version="test.1",
    )

    result = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation"
    )

    assert result.status == "blocked"
    assert result.reason_code == "media_selection.generation_spend_cap:undelivered_preview"
    assert interior.calls == 0


@pytest.mark.asyncio
async def test_worker_asks_when_conversation_is_live_and_the_candidate_is_fresh() -> None:
    candidate = _life_candidate()
    interior = _Interior()
    worker = MediaSelectionWorker(
        ledger=SimpleNamespace(
            project=lambda: _base_projection(
                candidate,
                message_observations=(
                    SimpleNamespace(actor="user:geoff", source_event_id="event:inbound"),
                ),
                committed_world_event_refs=(
                    SimpleNamespace(
                        event_id="event:inbound",
                        event_type="ObservationRecorded",
                        logical_time=NOW,
                        payload_hash="c" * 64,
                        world_revision=1,
                    ),
                ),
            )
        ),
        character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(),
        catalog_version="test.1",
    )

    result = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation"
    )

    assert result.reason_code == "media_selection.model_declined"
    assert interior.calls == 1
    payload = interior.opportunities[0].capability_manifest.payload
    assert "occasion" not in payload
    assert "occasion" not in payload["candidates"][0]
    assert payload["candidates"][0]["lived_facts"] == []


@pytest.mark.asyncio
async def test_worker_asks_on_qq_coalesced_observation_ids() -> None:
    candidate = _life_candidate()
    source_event_id = (
        "qq:2759284998:qq-coalesced:ae28c68882abe5cb0c3652f549e92ca8104040c9265872cd1e868c9278874f2d"
    )
    interior = _Interior()
    worker = MediaSelectionWorker(
        ledger=SimpleNamespace(
            project=lambda: _base_projection(
                candidate,
                message_observations=(
                    SimpleNamespace(
                        actor="user:geoff",
                        source_event_id=source_event_id,
                        observation_id="observation:" + source_event_id,
                    ),
                ),
                committed_world_event_refs=(
                    SimpleNamespace(
                        event_id="event:trigger:observation:platform:qq:" + source_event_id,
                        event_type="ObservationRecorded",
                        logical_time=NOW,
                        payload_hash="c" * 64,
                        world_revision=1,
                    ),
                ),
            )
        ),
        character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(),
        catalog_version="test.1",
    )

    result = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation"
    )

    assert result.reason_code == "media_selection.model_declined"
    assert interior.calls == 1


@pytest.mark.asyncio
async def test_worker_asks_when_she_already_wrote_media_request() -> None:
    candidate = _life_candidate()
    interior = _Interior()
    worker = MediaSelectionWorker(
        ledger=SimpleNamespace(
            project=lambda: _base_projection(
                candidate,
                trigger_processes=(
                    SimpleNamespace(
                        process_kind="media_request",
                        state="open",
                        source_evidence_ref="event:expression-accepted",
                    ),
                ),
            )
        ),
        character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(),
        catalog_version="test.1",
    )

    result = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation"
    )

    assert result.reason_code == "media_selection.model_declined"
    assert interior.calls == 1
    facts = interior.opportunities[0].capability_manifest.payload["candidates"][0]["lived_facts"]
    assert any(item.get("kind") == "her_media_request" for item in facts)


@pytest.mark.asyncio
async def test_worker_asks_when_an_open_thread_shares_candidate_sources() -> None:
    candidate = _life_candidate()
    interior = _Interior()
    worker = MediaSelectionWorker(
        ledger=SimpleNamespace(
            project=lambda: _base_projection(
                candidate,
                conversation_threads=(
                    SimpleNamespace(
                        thread_id="thread:book",
                        kind="topic_open",
                        status="open",
                        source_refs=("event:source",),
                    ),
                ),
            )
        ),
        character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(),
        catalog_version="test.1",
    )

    result = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation"
    )

    assert result.reason_code == "media_selection.model_declined"
    assert interior.calls == 1
    facts = interior.opportunities[0].capability_manifest.payload["candidates"][0]["lived_facts"]
    assert any(item.get("kind") == "open_thread" for item in facts)
    assert all(isinstance(item.get("source_ref"), str) and item["source_ref"] for item in facts)


@pytest.mark.asyncio
async def test_worker_does_not_reask_a_declined_revision_just_because_conversation_is_live() -> None:
    candidate = _life_candidate(candidate_id="candidate:declined-live")
    interior = _Interior()
    worker = MediaSelectionWorker(
        ledger=SimpleNamespace(
            project=lambda: _base_projection(
                candidate,
                media_declined_candidate_revisions=(
                    SimpleNamespace(
                        candidate_id=candidate.candidate_id,
                        entity_revision=candidate.entity_revision,
                    ),
                ),
                message_observations=(
                    SimpleNamespace(actor="user:geoff", source_event_id="event:inbound"),
                ),
                committed_world_event_refs=(
                    SimpleNamespace(
                        event_id="event:inbound",
                        event_type="ObservationRecorded",
                        logical_time=NOW,
                        payload_hash="c" * 64,
                        world_revision=1,
                    ),
                ),
            )
        ),
        character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(),
        catalog_version="test.1",
    )

    result = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation"
    )

    assert result.status == "no_op"
    assert result.reason_code == "media_selection.recovered_decline"
    assert interior.calls == 0


@pytest.mark.asyncio
async def test_declined_candidate_reopens_after_cooldown_or_her_media_request() -> None:
    declined_at = NOW
    later = NOW + timedelta(hours=5)
    candidate = PhotoCandidate(
        candidate_id="candidate:declined-cooldown",
        source_event_refs=("event:source",),
        family="life_share",
        privacy_ceiling="shareable",
        opened_at=NOW,
        expires_at=later + timedelta(hours=4),
        ecology_category="activity_result",
        ecology_observed_at=NOW,
        source_events=(MediaEvidenceSource(event_ref="event:source", payload_hash="a" * 64),),
    )

    class _CooldownedWorker(_Interior):
        pass

    declined_entry = (
        SimpleNamespace(
            candidate_id=candidate.candidate_id,
            entity_revision=candidate.entity_revision,
        ),
    )
    attempt_ref = SimpleNamespace(
        event_id="event:attempt:decline",
        event_type="MediaSelectionAttemptRecorded",
        logical_time=declined_at,
        payload_hash="d" * 64,
        world_revision=2,
    )
    inbound_ref = SimpleNamespace(
        event_id="event:inbound",
        event_type="ObservationRecorded",
        logical_time=later,
        payload_hash="c" * 64,
        world_revision=3,
    )
    interior_after_cooldown = _CooldownedWorker()
    worker_after_cooldown = MediaSelectionWorker(
        ledger=SimpleNamespace(
            project=lambda: _base_projection(
                candidate,
                logical_time=later,
                media_declined_candidate_revisions=declined_entry,
                message_observations=(
                    SimpleNamespace(actor="user:geoff", source_event_id="event:inbound"),
                ),
                committed_world_event_refs=(attempt_ref, inbound_ref),
            )
        ),
        character_interior=interior_after_cooldown,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(),
        catalog_version="test.1",
    )
    res_cooldown = await worker_after_cooldown.select_once(
        logical_time=later, actor="worker", trace_id="trace", correlation_id="correlation"
    )
    assert res_cooldown.status == "no_op"
    assert res_cooldown.reason_code == "media_selection.model_declined"
    assert interior_after_cooldown.calls == 1

    interior_her_request = _CooldownedWorker()
    worker_her_request = MediaSelectionWorker(
        ledger=SimpleNamespace(
            project=lambda: _base_projection(
                candidate,
                logical_time=declined_at + timedelta(minutes=10),
                media_declined_candidate_revisions=declined_entry,
                trigger_processes=(
                    SimpleNamespace(
                        process_kind="media_request",
                        state="pending",
                        source_evidence_ref="event:source",
                    ),
                ),
                committed_world_event_refs=(attempt_ref,),
            )
        ),
        character_interior=interior_her_request,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(),
        catalog_version="test.1",
    )
    res_req = await worker_her_request.select_once(
        logical_time=declined_at + timedelta(minutes=10),
        actor="worker",
        trace_id="trace",
        correlation_id="correlation",
    )
    assert res_req.status == "no_op"
    assert res_req.reason_code == "media_selection.model_declined"
    assert interior_her_request.calls == 1


@pytest.mark.asyncio
async def test_live_declared_display_does_not_hide_p1_life_share_candidates() -> None:
    import hashlib
    from companion_daemon.world_v2.image_evidence_contract import CharacterMediaEvidenceV1
    from companion_daemon.world_v2.private_image_evidence_contract import (
        RecipientScopedImageEvidenceDeclaredPayload,
        RecipientScopedImageEvidenceV1,
    )

    p1 = _life_candidate(candidate_id="candidate:p1-market")
    src_payload_json = json.dumps({"activity": "wind_down"})
    src_hash = hashlib.sha256(src_payload_json.encode("utf-8")).hexdigest()
    p3_activity = SimpleNamespace(
        event_id="event:p3-source",
        event_type="ActivityCompleted",
        logical_time=NOW,
        payload_hash=src_hash,
        payload_json=src_payload_json,
        world_revision=1,
    )
    decl_payload_json = json.dumps(
        RecipientScopedImageEvidenceDeclaredPayload(
            source_event_ref=p3_activity.event_id,
            source_event_payload_hash=p3_activity.payload_hash,
            source_event_type="ActivityCompleted",
            source_privacy_ceiling="private",
            recipient_ref="user:geoff",
            image_evidence=RecipientScopedImageEvidenceV1(
                visibility="private",
                activity={
                    "id": "activity:wind-down",
                    "kind": "wind_down",
                    "private_transition": True,
                },
                character_media=CharacterMediaEvidenceV1(
                    character_ref="agent:companion",
                    present=True,
                    capture_capabilities=("character_front_camera",),
                ),
            ),
            declared_at=NOW,
        ).model_dump(mode="json")
    )
    decl_hash = hashlib.sha256(decl_payload_json.encode("utf-8")).hexdigest()
    p3_decl = SimpleNamespace(
        event_id="event:p3-decl",
        event_type="RecipientScopedImageEvidenceDeclared",
        logical_time=NOW,
        payload_hash=decl_hash,
        payload_json=decl_payload_json,
        world_revision=2,
    )
    p3_sources = tuple(
        sorted(
            (
                MediaEvidenceSource(
                    event_ref=p3_activity.event_id, payload_hash=p3_activity.payload_hash
                ),
                MediaEvidenceSource(
                    event_ref=p3_decl.event_id, payload_hash=p3_decl.payload_hash
                ),
            ),
            key=lambda item: item.event_ref,
        )
    )
    contract = CharacterMediaCandidateContract(
        subject_ref="agent:companion",
        kind="selfie",
        allowed_capture_modes=("character_front_camera",),
        allowed_character_visibility=("identifiable",),
        authority_digest=character_media_contract_digest(
            subject_ref="agent:companion",
            kind="selfie",
            source_events=p3_sources,
            allowed_capture_modes=("character_front_camera",),
            allowed_character_visibility=("identifiable",),
        ),
    )
    p3 = PhotoCandidate(
        candidate_id="candidate:p3-private",
        source_event_refs=tuple(sorted((p3_activity.event_id, p3_decl.event_id))),
        family="character_media",
        privacy_ceiling="private",
        opened_at=NOW,
        expires_at=NOW.replace(hour=3),
        ecology_category="settled_outcome",
        ecology_observed_at=NOW,
        source_events=p3_sources,
        character_media_contract=contract,
    )
    display_payload_json = json.dumps({
        "source_event_ref": "event:inbound",
        "source_event_payload_hash": "c" * 64,
        "source_event_type": "ObservationRecorded",
        "recipient_ref": "user:geoff",
        "media_intent": "sexual_suggestive",
        "kind": "recipient_directed",
        "declared_at": NOW.isoformat(),
    })
    display_event = SimpleNamespace(
        event_id="event:display:1",
        event_type="DeclaredDisplayRecorded",
        logical_time=NOW,
        payload_hash=hashlib.sha256(display_payload_json.encode("utf-8")).hexdigest(),
        payload_json=display_payload_json,
        world_revision=2,
    )
    events_by_id = {
        p3_activity.event_id: (p3_activity, SimpleNamespace()),
        p3_decl.event_id: (p3_decl, SimpleNamespace()),
        display_event.event_id: (display_event, SimpleNamespace()),
    }

    def lookup(event_id: str):  # type: ignore[no-untyped-def]
        return events_by_id.get(event_id)

    interior = _Interior()
    projection = SimpleNamespace(
        logical_time=NOW,
        world_revision=3,
        deliberation_revision=0,
        ledger_sequence=3,
        photo_candidates=(p1, p3),
        proposal_revisions=(),
        media_declined_candidate_revisions=(),
        message_observations=(
            SimpleNamespace(actor="user:geoff", source_event_id="event:inbound"),
        ),
        committed_world_event_refs=(
            p3_activity,
            p3_decl,
            display_event,
            SimpleNamespace(
                event_id="event:inbound",
                event_type="ObservationRecorded",
                logical_time=NOW,
                payload_hash="c" * 64,
                world_revision=1,
            ),
        ),
        threads=(),
        conversation_threads=(),
        trigger_processes=(),
        expression_plan_manifests=(),
        world_occurrences=(),
        media_opportunities=(),
        budget_accounts=(),
        visible_physical_states=(),
        relationship_states=(
            SimpleNamespace(
                relationship_id="rel:geoff",
                entity_revision=1,
                subject_ref="user:geoff",
                stage="close_friend",
                policy_digest="a" * 64,
                origin=None,
            ),
        ),
    )

    class _FakeLedger:
        world_id = "world:test"

        def project(self):  # type: ignore[no-untyped-def]
            return projection

        def lookup_event_commit(self, event_id: str):  # type: ignore[no-untyped-def]
            return lookup(event_id)

        def commit_at_cursor(self, new_events, *, expected_cursor, commit_id):  # type: ignore[no-untyped-def]
            del expected_cursor, commit_id
            event = new_events[0]
            if event.event_type == "RandomDrawRecorded":
                projection.world_revision += 1
            else:
                projection.deliberation_revision += 1
            projection.ledger_sequence += 1
            commit = SimpleNamespace(
                world_revision=projection.world_revision,
                deliberation_revision=projection.deliberation_revision,
                ledger_sequence=projection.ledger_sequence,
            )
            events_by_id[event.event_id] = (event, commit)
            return commit

    worker = MediaSelectionWorker(
        ledger=_FakeLedger(),
        character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(),
        catalog_version="test.1",
    )
    res = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="trace", correlation_id="correlation"
    )
    assert res.status == "no_op", res
    assert interior.calls == 1
    manifest_payload = json.loads(interior.opportunities[0].capability_manifest.payload_json)
    presented_sources = {
        ref for item in manifest_payload["candidates"] for ref in item["source_refs"]
    }
    assert "event:source" in presented_sources
    assert p3_decl.event_id in presented_sources

