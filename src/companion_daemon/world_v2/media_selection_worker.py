from __future__ import annotations
import hashlib
import json
import logging
from datetime import datetime
from typing import Literal
from companion_daemon.budget import admit_image_generation, occupancy_from_media_projection
from .character_interior import CharacterInterior, InteriorOpportunity
from .character_interior.audit import recorded_character_interior_model_result
from .media_selection import MediaSelection
from .media_v2 import MobilePhotoPerformanceLanguageV1
from .image_evidence_contract import ImageEvidenceDeclaredPayload
from .plugins.media_embodiment.evidence_grounding import (
    extract_grounded_visual_evidence,
)
from .plugins.media_embodiment.performance_language import (
    candidate_capture_modes_and_visibility,
    legal_performance_options_for_candidate,
    shot_perspective_for_candidate,
    shot_perspective_label_zh,
    validate_performance_language_for_candidate,
)
from .media_selection_acceptance_runtime import (
    MediaSelectionAcceptanceError,
    MediaSelectionProposalRecorder,
)
from .media_selection_proposal import (
    MediaSelectionProposalCompiler,
    MediaSelectionProposalError,
    MediaSelectionProposalRecordedPayload,
)
from .media_selection_attempt import (
    MediaSelectionCandidateRevision,
    MediaSelectionAttemptRecordedPayload,
    media_selection_attempt_id,
)
from .errors import ConcurrencyConflict
from .event_identity import domain_idempotency_key
from .private_image_evidence_contract import RecipientScopedImageEvidenceDeclaredPayload
from .relationship_media_context import (
    PrivateTransitionEvidenceV1,
    RelationshipMediaContextResolver,
)
from .media_candidate_advisory import MediaCandidateAdvisoryCompiler
from .media_conversation_window import (
    active_declined_candidate_revisions,
    is_reask_eligible,
    photo_delivery_aftermath_facts,
)
from .media_selection_occasion import (
    compile_candidate_occasion,
    compile_lived_facts,
    safe_summary_from_lived_facts,
)
from .random_authority import RandomAuthority
from .schema_core import FrozenModel
from .schemas import ProjectionCursor, WorldEvent
class MediaSelectionRunResult(FrozenModel):
    status: Literal["proposed", "reaffirmed", "no_op", "blocked"]
    proposal_event_ref: str | None = None
    reason_code: str | None = None
class MediaSelectionWorker:
    def __init__(
        self,
        *,
        ledger,
        character_interior: CharacterInterior,
        character_actor_ref: str,
        proposal_recorder: MediaSelectionProposalRecorder,
        catalog_version: str,
        source: str = "world-v2:media-selection",
        candidate_material_reader=None,
        require_conversation_occasion: bool = True,
    ) -> None:  # type: ignore[no-untyped-def]
        if not character_actor_ref:
            raise ValueError("media selection requires a character actor")
        self._ledger = ledger
        self._interior = character_interior
        self._character_actor_ref = character_actor_ref
        self._recorder = proposal_recorder
        self._compiler, self._source = MediaSelectionProposalCompiler(catalog_version=catalog_version), source
        self._advisory = MediaCandidateAdvisoryCompiler()
        self._random = RandomAuthority(ledger=ledger)
        self._relationship_context_resolver = RelationshipMediaContextResolver()
        self._candidate_material_reader = candidate_material_reader
        self._require_conversation_occasion = require_conversation_occasion
    async def select_once(self, *, logical_time: datetime, actor: str, trace_id: str, correlation_id: str) -> MediaSelectionRunResult:
        projection = self._ledger.project()
        if projection.logical_time != logical_time:
            return MediaSelectionRunResult(status="blocked", reason_code="media_selection.logical_time_not_current")
        open_candidates = tuple(
            item
            for item in projection.photo_candidates
            if (
                (
                    item.status == "available"
                    and item.opened_at is not None
                    and item.expires_at is not None
                    and item.expires_at > logical_time
                    and item.source_events
                )
                or is_reask_eligible(
                    projection, candidate=item, logical_time=logical_time
                )
            )
        )
        declined_revisions = active_declined_candidate_revisions(
            projection,
            logical_time=logical_time,
            ledger=self._ledger,
        )
        eligible = tuple(
            item
            for item in open_candidates
            if (item.candidate_id, item.entity_revision) not in declined_revisions
        )
        pending = {
            (item.candidate_id, item.expected_candidate_revision): item
            for item in getattr(projection, "proposal_revisions", ())
            if getattr(item, "candidate_id", None) is not None
            and getattr(item, "expected_candidate_revision", None) is not None
            and getattr(item, "proposal_event_ref", None) is not None
        }
        selections = {
            item.candidate_id: selection
            for item in eligible
            if self._candidate_has_photographable_scene(candidate=item)
            and (selection := self._derive_selection(projection=projection, candidate=item)) is not None
        }
        selectable = tuple(item for item in eligible if item.candidate_id in selections)
        recoverable: list[str] = []
        invalid_pending = False
        lookup = getattr(self._ledger, "lookup_event_commit", None)
        for item in eligible:
            key = (item.candidate_id, item.entity_revision)
            revision = pending.get(key)
            if item.candidate_id not in selections or revision is None:
                continue
            located = lookup(revision.proposal_event_ref) if callable(lookup) else None
            if located is None:
                invalid_pending = True
                continue
            event, commit = located
            try:
                proposal = MediaSelectionProposalRecordedPayload.model_validate_json(
                    event.payload_json
                )
            except ValueError:
                invalid_pending = True
                continue
            authority_matches = (
                event.event_type == "MediaSelectionProposalRecorded"
                and event.payload_hash == revision.proposal_event_payload_hash
                and proposal.proposal_id == revision.proposal_id
                and proposal.candidate_id == item.candidate_id
                and proposal.expected_candidate_revision == item.entity_revision
            )
            if not authority_matches:
                invalid_pending = True
                continue
            if (
                commit.world_revision == projection.world_revision
                and commit.deliberation_revision == projection.deliberation_revision
                and commit.ledger_sequence == projection.ledger_sequence
            ):
                recoverable.append(event.event_id)
        if recoverable:
            return MediaSelectionRunResult(
                status="proposed",
                proposal_event_ref=sorted(recoverable)[0],
                reason_code="media_selection.recovered_pending_proposal",
            )
        if invalid_pending:
            return MediaSelectionRunResult(
                status="blocked", reason_code="media_selection.pending_proposal_invalid"
            )
        bounded_candidates = []
        bounded_source_refs: set[str] = set()
        for item in sorted(selectable, key=lambda value: value.candidate_id):
            candidate_sources = {source.event_ref for source in item.source_events}
            if len(bounded_source_refs | candidate_sources) > 64:
                continue
            bounded_candidates.append(item)
            bounded_source_refs.update(candidate_sources)
            if len(bounded_candidates) == 32:
                break
        candidates = tuple(bounded_candidates)
        if not candidates:
            return MediaSelectionRunResult(
                status="no_op",
                reason_code=(
                    "media_selection.recovered_decline"
                    if open_candidates and not eligible
                    else "media_selection.no_available_candidates"
                ),
            )
        spend = admit_image_generation(
            occupancy=occupancy_from_media_projection(
                projection, logical_time=logical_time
            ),
            logical_time=logical_time,
        )
        if not spend.allowed:
            reask_only = tuple(
                item
                for item in candidates
                if is_reask_eligible(
                    projection, candidate=item, logical_time=logical_time
                )
            )
            if not reask_only:
                return MediaSelectionRunResult(
                    status="blocked",
                    reason_code="media_selection.generation_spend_cap:" + spend.reason,
                )
            candidates = reask_only
        if self._require_conversation_occasion:
            occasioned = tuple(
                item
                for item in candidates
                if compile_candidate_occasion(
                    projection=projection,
                    candidate=item,
                    logical_time=logical_time,
                    character_actor_ref=self._character_actor_ref,
                )
                is not None
            )
            if not occasioned:
                return MediaSelectionRunResult(
                    status="no_op",
                    reason_code="media_selection.no_conversation_occasion",
                )
            candidates = occasioned
        durable_lookup = callable(getattr(self._ledger, "lookup_event_commit", None))
        world_id = getattr(self._ledger, "world_id", getattr(projection, "world_id", None))
        if durable_lookup and world_id is None:
            return MediaSelectionRunResult(
                status="blocked", reason_code="media_selection.ledger_identity_unavailable"
            )
        candidate_revisions = tuple(
            MediaSelectionCandidateRevision(
                candidate_id=item.candidate_id, entity_revision=item.entity_revision,
            )
            for item in candidates
        )
        attempt_id = media_selection_attempt_id(
            world_id=world_id or "embedded-nondurable", logical_time=logical_time,
            candidates=candidate_revisions,
        )
        attempt_event_id = "event:media-selection-attempt:" + attempt_id
        prior_terminal = (
            self._ledger.lookup_event_commit(attempt_event_id)
            if durable_lookup
            else None
        )
        if prior_terminal is not None:
            event, _commit = prior_terminal
            try:
                terminal = MediaSelectionAttemptRecordedPayload.model_validate_json(
                    event.payload_json
                )
            except ValueError:
                return MediaSelectionRunResult(
                    status="blocked",
                    reason_code="media_selection.decline_audit_invalid",
                )
            expected = tuple(
                MediaSelectionCandidateRevision(
                    candidate_id=item.candidate_id,
                    entity_revision=item.entity_revision,
                )
                for item in candidates
            )
            if (
                event.event_type != "MediaSelectionAttemptRecorded"
                or terminal.attempt_id != attempt_id
                or terminal.candidates != expected
            ):
                return MediaSelectionRunResult(
                    status="blocked",
                    reason_code="media_selection.decline_audit_invalid",
                )
            return MediaSelectionRunResult(
                status="no_op" if terminal.outcome == "declined" else "blocked",
                reason_code=(
                    "media_selection.recovered_decline"
                    if terminal.outcome == "declined"
                    else terminal.failure_code
                ),
            )
        cursor = ProjectionCursor(world_revision=projection.world_revision, deliberation_revision=projection.deliberation_revision, ledger_sequence=projection.ledger_sequence)
        tokens = {"media-candidate:" + hashlib.sha256(item.candidate_id.encode()).hexdigest(): item for item in candidates}
        ordered_tokens = sorted(tokens)
        attempt_causation_id: str | None = None
        if durable_lookup:
            try:
                draw = self._random.draw(
                attempt_id=attempt_id,
                candidate_refs=tuple(item.candidate_id for item in candidates),
                catalog_version="media-selection-random.1", logical_time=logical_time,
                actor=actor, trace_id=trace_id, correlation_id=correlation_id,
                )
            except ConcurrencyConflict:
                return MediaSelectionRunResult(
                    status="blocked", reason_code="media_selection.cursor_stale"
                )
            attention_token = next(
                token
                for token, item in tokens.items()
                if item.candidate_id == draw.selected_candidate_ref
            )
            ordered_tokens = [
                attention_token,
                *(token for token in ordered_tokens if token != attention_token),
            ]
            attempt_causation_id = "event:random-draw:" + draw.draw_id
            projection = self._ledger.project()
            cursor = ProjectionCursor(
                world_revision=projection.world_revision,
                deliberation_revision=projection.deliberation_revision,
                ledger_sequence=projection.ledger_sequence,
            )
        candidate_facts = {
            item.candidate_id: compile_lived_facts(
                projection=projection,
                candidate=item,
                ledger=self._ledger,
                material_reader=self._candidate_material_reader,
                character_actor_ref=self._character_actor_ref,
            )
            for item in candidates
        }
        recent_aftermath = photo_delivery_aftermath_facts(
            projection,
            logical_time=logical_time,
            ledger=self._ledger,
            character_actor_ref=self._character_actor_ref,
            limit=2,
        )
        manifest_candidates = []
        for token in ordered_tokens:
            cand = tokens[token]
            facts = candidate_facts[cand.candidate_id]
            modes, visibilities = candidate_capture_modes_and_visibility(cand)
            perspective = shot_perspective_for_candidate(cand)
            env_slice = next(
                (
                    fact.get("environment")
                    for fact in facts
                    if fact.get("kind") == "image_evidence"
                    and isinstance(fact.get("environment"), dict)
                ),
                None,
            )
            is_private = selections[cand.candidate_id].media_privacy_ceiling == "intimate"
            manifest_candidates.append(
                {
                    "token": token,
                    "entity_revision": cand.entity_revision,
                    "family": cand.family,
                    "capture_modes": list(modes),
                    "character_visibility": list(visibilities),
                    "shot_perspective": perspective,
                    "shot_perspective_zh": shot_perspective_label_zh(perspective),
                    "accompanied_by_text": any(
                        fact.get("kind") == "her_media_request" for fact in facts
                    ),
                    "safe_summary": safe_summary_from_lived_facts(facts, candidate=cand),
                    "lived_facts": list(facts),
                    "performance_language_options": legal_performance_options_for_candidate(
                        cand,
                        environment=env_slice,
                        is_private_recipient=is_private,
                    ),
                    "advisory": self._advisory.compile(
                        projection=projection,
                        candidate=cand,
                        ledger=self._ledger,
                    ).model_material(),
                    "source_refs": [source.event_ref for source in cand.source_events],
                }
            )
        manifest_payload: dict[str, object] = {
            "contract": "media-selection-capability.1",
            "candidates": manifest_candidates,
        }
        if recent_aftermath:
            manifest_payload["recent_photo_aftermath"] = list(recent_aftermath)
        payload_json = json.dumps(
            manifest_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        source_refs = tuple(
            dict.fromkeys(
                (
                    *(
                        source.event_ref
                        for item in candidates
                        for source in item.source_events
                    ),
                    *(
                        str(fact["source_ref"])
                        for item in candidates
                        for fact in candidate_facts[item.candidate_id]
                        if isinstance(fact.get("source_ref"), str) and fact["source_ref"]
                    ),
                    *(
                        str(item["source_ref"])
                        for item in recent_aftermath
                        if isinstance(item.get("source_ref"), str) and item["source_ref"]
                    ),
                )
            )
        )
        opportunity = InteriorOpportunity(
            inner_turn_ref=attempt_id,
            world_id=world_id or "embedded-nondurable",
            actor_ref=self._character_actor_ref,
            trigger_ref=attempt_causation_id or source_refs[0],
            cursor=cursor,
            logical_time=logical_time,
            purpose="media_selection",
            source_refs=source_refs[:32],
            capability_manifest={
                "contract": "character-interior-capability-manifest.1",
                "capability_ref": "capability:" + attempt_id,
                "capability_kind": "media_selection",
                "payload_json": payload_json,
                "payload_hash": "sha256:"
                + hashlib.sha256(payload_json.encode("utf-8")).hexdigest(),
                "source_refs": source_refs[:256],
            },
            opportunity_ref="opportunity:" + attempt_id,
        )
        try:
            interior_decision = await self._interior.consider(opportunity)
        except Exception:
            return MediaSelectionRunResult(
                status="blocked",
                reason_code="media_selection.character_interior_unavailable",
            )
        if (
            interior_decision.cursor != cursor
            or interior_decision.actor_ref != self._character_actor_ref
            or interior_decision.opportunity_ref != opportunity.opportunity_ref
        ):
            return MediaSelectionRunResult(
                status="blocked",
                reason_code="media_selection.character_decision_binding_mismatch",
            )
        if interior_decision.status == "technical_failure":
            return MediaSelectionRunResult(
                status="blocked",
                reason_code=(
                    "media_selection.character_interior."
                    + (interior_decision.failure_code or "technical_failure")
                ),
            )
        if interior_decision.status != "decided" or interior_decision.decision is None:
            return MediaSelectionRunResult(
                status="blocked",
                reason_code="media_selection.invalid_character_decision",
            )
        value = interior_decision.decision
        lineage = interior_decision.author_lineage
        if lineage is None:
            return MediaSelectionRunResult(
                status="blocked",
                reason_code="media_selection.character_lineage_unavailable",
            )
        manifest = opportunity.capability_manifest
        assert manifest is not None
        if (
            set(value)
            != {
                "contract",
                "purpose",
                "source_refs",
                "capability_ref",
                "capability_payload_hash",
                "payload",
            }
            or value.get("contract") != "character-interior-purpose-decision.1"
            or value.get("purpose") != "media_selection"
            or value.get("capability_ref") != manifest.capability_ref
            or value.get("capability_payload_hash") != manifest.payload_hash
        ):
            return MediaSelectionRunResult(
                status="blocked",
                reason_code="media_selection.invalid_character_decision",
            )
        decision_source_refs = value.get("source_refs")
        if (
            not isinstance(decision_source_refs, list)
            or not decision_source_refs
            or any(not isinstance(ref, str) or not ref for ref in decision_source_refs)
            or len(decision_source_refs) != len(set(decision_source_refs))
        ):
            return MediaSelectionRunResult(
                status="blocked",
                reason_code="media_selection.character_source_closure_invalid",
            )
        payload = value.get("payload")
        if not isinstance(payload, dict):
            return MediaSelectionRunResult(
                status="blocked",
                reason_code="media_selection.invalid_character_decision",
            )
        model_result_audit = recorded_character_interior_model_result(
            interior_decision,
            purpose="media_selection",
            subject_ref=interior_decision.opportunity_ref,
            trigger_ref=opportunity.trigger_ref,
            capability_ref=manifest.capability_ref,
            route_tier="flash",
            route_reason_code="media_selection.character_choice",
            router_version="character-interior-media-selection.1",
            proposal_hash=self._decision_hash(value),
        )
        if (
            payload.get("contract")
            == "character-interior-media-selection-decision.1"
            and payload.get("decision") == "no_op"
            and payload.get("selected_token") is None
            and payload.get("performance_language") is None
            and set(payload) <= {"contract", "decision", "selected_token", "performance_language"}
        ):
            normalized_output_hash = self._decision_hash(value)
            if durable_lookup and callable(getattr(self._ledger, "commit_at_cursor", None)):
                assert attempt_causation_id is not None
                return self._record_terminal_attempt(
                    cursor=cursor, candidates=candidates, attempt_id=attempt_id,
                    event_id=attempt_event_id, logical_time=logical_time,
                    actor=actor, trace_id=trace_id, correlation_id=correlation_id,
                    outcome="declined", model=lineage.model_id,
                    raw_output_hash=lineage.response_hash,
                    normalized_output_hash=normalized_output_hash,
                    failure_code=None,
                    causation_id=attempt_causation_id,
                    character_interior_model_result=model_result_audit,
                )
            return MediaSelectionRunResult(status="no_op", reason_code="media_selection.model_declined")
        token = payload.get("selected_token")
        if (
            not (
                {"contract", "decision", "selected_token"}
                <= set(payload)
                <= {"contract", "decision", "selected_token", "performance_language"}
            )
            or payload.get("contract")
            != "character-interior-media-selection-decision.1"
            or payload.get("decision") != "select"
            or not isinstance(token, str)
            or token not in tokens
        ):
            return MediaSelectionRunResult(
                status="blocked",
                reason_code="media_selection.invalid_character_decision",
            )
        candidate = tokens[token]
        if set(source.event_ref for source in candidate.source_events) - set(
            decision_source_refs
        ):
            return MediaSelectionRunResult(
                status="blocked",
                reason_code="media_selection.character_source_closure_invalid",
            )
        chosen_selection = selections[candidate.candidate_id]
        raw_perf = payload.get("performance_language")
        if raw_perf is not None:
            try:
                normalized_perf = validate_performance_language_for_candidate(
                    raw_perf,
                    candidate=candidate,
                    is_private_recipient=(chosen_selection.media_privacy_ceiling == "intimate"),
                )
                perf_model = MobilePhotoPerformanceLanguageV1(**normalized_perf)
                chosen_selection = chosen_selection.model_copy(
                    update={"performance_language": perf_model}
                )
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "media_selection dropping malformed optional performance_language candidate=%s err=%s",
                    candidate.candidate_id,
                    exc,
                )
        persisted = self._record_selection_proposal(
            projection=projection,
            candidate=candidate,
            selection=chosen_selection,
            actor=actor,
            created_at=logical_time,
            trace_id=trace_id,
            correlation_id=correlation_id,
            model=lineage.model_id,
            raw_output_hash=lineage.response_hash,
            normalized_output_hash=self._decision_hash(value),
            character_interior_model_result=model_result_audit,
        )
        if persisted is None:
            return MediaSelectionRunResult(
                status="blocked", reason_code="media_selection.cursor_stale"
            )
        recorded, projection, candidate = persisted
        if is_reask_eligible(
            projection, candidate=candidate, logical_time=projection.logical_time
        ):
            return MediaSelectionRunResult(
                status="reaffirmed",
                proposal_event_ref=recorded.proposal_event_ref,
                reason_code="media_selection.conversation_window_reaffirmed",
            )
        return MediaSelectionRunResult(status="proposed", proposal_event_ref=recorded.proposal_event_ref)
    def _record_selection_proposal(
        self,
        *,
        projection,
        candidate,
        selection: MediaSelection,
        actor: str,
        created_at: datetime,
        trace_id: str,
        correlation_id: str,
        model: str,
        raw_output_hash: str,
        normalized_output_hash: str,
        character_interior_model_result,
    ):  # type: ignore[no-untyped-def]
        for _attempt in range(3):
            cursor = ProjectionCursor(
                world_revision=projection.world_revision,
                deliberation_revision=projection.deliberation_revision,
                ledger_sequence=projection.ledger_sequence,
            )
            try:
                proposal = self._compiler.compile(
                    projection=projection,
                    selection=selection,
                    model=model,
                    raw_output_hash=raw_output_hash,
                    normalized_output_hash=normalized_output_hash,
                    character_interior_model_result=character_interior_model_result,
                )
                recorded = self._recorder.record(
                    cursor=cursor,
                    proposal=proposal,
                    actor=actor,
                    source=self._source,
                    created_at=created_at,
                    trace_id=trace_id,
                    correlation_id=correlation_id,
                )
            except ConcurrencyConflict:
                pass
            except (MediaSelectionProposalError, MediaSelectionAcceptanceError):
                return None
            else:
                return recorded, projection, candidate
            current = self._reselectable_candidate(
                candidate_id=candidate.candidate_id,
                expected_revision=candidate.entity_revision,
            )
            if current is None:
                return None
            projection, candidate, selection = current
        return None
    def _reselectable_candidate(self, *, candidate_id: str, expected_revision: int):  # type: ignore[no-untyped-def]
        projection = self._ledger.project()
        if projection.logical_time is None:
            return None
        candidate = next(
            (
                item
                for item in projection.photo_candidates
                if item.candidate_id == candidate_id
                and item.entity_revision == expected_revision
            ),
            None,
        )
        if candidate is None:
            return None
        if (candidate_id, expected_revision) in active_declined_candidate_revisions(
            projection,
            logical_time=getattr(projection, "logical_time", None),
            ledger=self._ledger,
        ):
            return None
        if any(
            getattr(item, "candidate_id", None) == candidate_id
            and getattr(item, "expected_candidate_revision", None) == expected_revision
            for item in getattr(projection, "proposal_revisions", ())
        ):
            return None
        selection = self._derive_selection(projection=projection, candidate=candidate)
        if selection is None:
            return None
        return projection, candidate, selection
    def _candidate_has_photographable_scene(self, *, candidate) -> bool:  # type: ignore[no-untyped-def]
        lookup = getattr(self._ledger, "lookup_event_commit", None)
        if not callable(lookup):
            return True
        saw_declaration = False
        any_photographable = False
        for source in getattr(candidate, "source_events", ()) or ():
            located = lookup(source.event_ref)
            if located is None or located[0].payload_hash != source.payload_hash:
                continue
            event = located[0]
            if getattr(event, "event_type", None) != "ImageEvidenceDeclared":
                continue
            try:
                parsed = ImageEvidenceDeclaredPayload.model_validate_json(event.payload_json)
            except ValueError:
                continue
            saw_declaration = True
            grounded = extract_grounded_visual_evidence(
                parsed.image_evidence.planner_payload(),
                fallback_visibility=parsed.image_evidence.visibility,
            )
            if grounded.photographable:
                any_photographable = True
        return True if not saw_declaration else any_photographable
    def _candidate_safe_summary(self, *, projection, candidate) -> str:
        return safe_summary_from_lived_facts(
            compile_lived_facts(
                projection=projection,
                candidate=candidate,
                ledger=self._ledger,
                material_reader=self._candidate_material_reader,
                character_actor_ref=self._character_actor_ref,
            ),
            candidate=candidate,
        )
    @staticmethod
    def _decision_hash(value: dict[str, object]) -> str:
        normalized = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return "sha256:" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    def _record_terminal_attempt(
        self, *, cursor: ProjectionCursor, candidates, attempt_id: str,
        event_id: str, logical_time: datetime, actor: str, trace_id: str,
        correlation_id: str, outcome: Literal["declined", "invalid"], model: str,
        raw_output_hash: str, normalized_output_hash: str | None,
        failure_code: str | None, causation_id: str,
        character_interior_model_result,
    ) -> MediaSelectionRunResult:  # type: ignore[no-untyped-def]
        payload = MediaSelectionAttemptRecordedPayload(
            attempt_id=attempt_id,
            candidates=tuple(
                MediaSelectionCandidateRevision(
                    candidate_id=item.candidate_id,
                    entity_revision=item.entity_revision,
                )
                for item in candidates
            ),
            outcome=outcome, model=model, raw_output_hash=raw_output_hash,
            normalized_output_hash=normalized_output_hash, failure_code=failure_code,
            character_interior_model_result=character_interior_model_result,
        )
        event_payload = payload.model_dump(mode="json")
        event = WorldEvent.from_payload(
            schema_version="world-v2.1", event_id=event_id,
            event_type="MediaSelectionAttemptRecorded", world_id=self._ledger.world_id,
            logical_time=logical_time, created_at=logical_time, actor=actor,
            source=self._source, trace_id=trace_id,
            causation_id=causation_id,
            correlation_id=correlation_id,
            idempotency_key=domain_idempotency_key(
                event_type="MediaSelectionAttemptRecorded",
                world_id=self._ledger.world_id, payload=event_payload,
            ) or "media-selection-attempt:" + attempt_id,
            payload=event_payload,
        )
        committed = False
        for _attempt in range(3):
            try:
                self._ledger.commit_at_cursor(
                    (event,), expected_cursor=cursor,
                    commit_id="commit:media-selection-attempt:" + attempt_id,
                )
            except ConcurrencyConflict:
                refreshed = self._ledger.project()
                if refreshed.logical_time != logical_time:
                    break
                cursor = ProjectionCursor(
                    world_revision=refreshed.world_revision,
                    deliberation_revision=refreshed.deliberation_revision,
                    ledger_sequence=refreshed.ledger_sequence,
                )
                continue
            committed = True
            break
        if not committed:
            return MediaSelectionRunResult(
                status="blocked", reason_code="media_selection.cursor_stale"
            )
        return MediaSelectionRunResult(
            status="no_op" if outcome == "declined" else "blocked",
            reason_code="media_selection.model_declined" if outcome == "declined" else failure_code,
        )
    def _derive_selection(self, *, projection, candidate) -> MediaSelection | None:  # type: ignore[no-untyped-def]
        if candidate.family != "character_media":
            return MediaSelection(candidate_id=candidate.candidate_id, family=candidate.family)
        if not self._recipient_scoped_private_candidate(candidate=candidate):
            return MediaSelection(candidate_id=candidate.candidate_id, family=candidate.family)
        contract = candidate.character_media_contract
        if contract is None or projection.logical_time is None:
            return None
        declarations: list[tuple[RecipientScopedImageEvidenceDeclaredPayload, object]] = []
        for source in candidate.source_events:
            located = self._ledger.lookup_event_commit(source.event_ref)
            if located is None or located[0].payload_hash != source.payload_hash:
                return None
            event, _commit = located
            if event.event_type != "RecipientScopedImageEvidenceDeclared":
                continue
            try:
                declaration = RecipientScopedImageEvidenceDeclaredPayload.model_validate_json(event.payload_json)
            except ValueError:
                return None
            if (
                declaration.source_privacy_ceiling in {"personal", "private"}
                and declaration.image_evidence.character_media is not None
                and declaration.image_evidence.character_media.character_ref == contract.subject_ref
            ):
                declarations.append((declaration, event))
        if len(declarations) != 1:
            return None
        declaration, declaration_event = declarations[0]
        recipient_ref = declaration.recipient_ref
        transition = self._private_transition(
            declaration=declaration, declaration_event=declaration_event,
            valid_until=candidate.expires_at,
        )
        context = self._relationship_context_resolver.resolve(
            projection=projection, character_ref=contract.subject_ref,
            recipient_ref=recipient_ref, at_logical_time=projection.logical_time,
            basis_kind=("private_transition" if transition is not None else "embodied_state"),
            private_transition=transition,
        ).context
        if context is None:
            return None
        charge_ceiling = (
            "charged"
            if context.audience.relationship_stage in {"ambiguous", "lover"}
            else "subtle"
        )
        return MediaSelection(
            candidate_id=candidate.candidate_id, family="character_media", media_privacy_ceiling="intimate",
            expression_charge_ceiling=charge_ceiling, recipient_ref=recipient_ref,
            private_expression_basis_ref=context.private_expression_basis.basis_id,
        )
    def _recipient_scoped_private_candidate(self, *, candidate) -> bool:  # type: ignore[no-untyped-def]
        if candidate.privacy_ceiling not in {"personal", "private"}:
            return False
        for source in candidate.source_events:
            located = self._ledger.lookup_event_commit(source.event_ref)
            if located is None or located[0].payload_hash != source.payload_hash:
                continue
            if located[0].event_type == "RecipientScopedImageEvidenceDeclared":
                return True
        return False
    @staticmethod
    def _private_transition(*, declaration, declaration_event, valid_until):  # type: ignore[no-untyped-def]
        activity = declaration.image_evidence.activity
        if (
            not isinstance(activity, dict)
            or activity.get("private_transition") is not True
            or not isinstance(activity.get("id"), str)
            or not isinstance(activity.get("kind"), str)
            or valid_until is None
        ):
            return None
        return PrivateTransitionEvidenceV1(
            declaration_event_ref=declaration_event.event_id,
            declaration_event_payload_hash=declaration_event.payload_hash,
            recipient_ref=declaration.recipient_ref, activity_id=activity["id"],
            activity_kind=activity["kind"], valid_until=valid_until,
        )
__all__ = ["MediaSelectionRunResult", "MediaSelectionWorker"]
