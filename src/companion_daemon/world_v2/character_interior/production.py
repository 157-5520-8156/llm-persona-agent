"""Private production composition for :class:`CharacterInterior`.

Only this package may know the historical provider Adapter shapes while they
are used as Faculty implementations.  Hosts, Runtime and the application
builder receive one ``CharacterInterior`` and cannot construct or call those
Adapters independently.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import json

from ..accepted_ledger_batch import AcceptedLedgerBatchIssuer
from ..projection_lookup import lookup_last
from ..immediate_emotion_proposal_worker import ImmediateEmotionProposalWorker
from ..relationship_acceptance_runtime import RelationshipAcceptanceRuntime
from ..relationship_proposal_compiler import RelationshipProposalCompiler
from ..aspiration_events import AspirationPlantedPayload, AspirationRevisedPayload
from ..companion_identity import CompanionIdentityFrame
from ..model_completion import ChatCompletionModel
from ..source_closure_lane import SourceClosureReselectionLane
from ..context_capsule import ContextCapsuleCompiler
from ..context_resolver import query_from_projection
from ..deliberation import ModelRouterAdapter
from ..recall_model_reading import interior_recall_item
from ..errors import ConcurrencyConflict, IdempotencyConflict
from ..expression_draft import (
    ExpressionDraftCapabilities,
    PRODUCTION_TEXT_ONLY_EXPRESSION_CAPABILITIES,
)
from ..expression_plan_acceptance import ExpressionPlanBudgetPolicy
from ..expression_reconsideration_runtime import ExpressionReconsiderationRuntime
from ..interactive_turn_budget import InteractiveTurnBudgetPolicy
from ..ledger import LedgerPort
from ..interaction_act_context_builder import (
    InteractionActContextBuilder,
    install_interaction_act_context,
)
from ..occasion import OccasionConsiderGate, occasion_spend_store_for_ledger
from ..living_state_inventory import install_living_state_context
from ..photographable_inventory import install_shareable_photos_context
from ..private_impression_events import collect_user_channel_limited_impression_ids
from ..response_expectation_view import attach_pending_expectation_advisory
from ..revisit_intention_view import attach_open_revisit_advisory
from ..private_impression_producer import (
    PrivateImpressionDrainPolicy,
    PrivateImpressionTriggerOpener,
    PrivateImpressionTriggerRuntime,
    _PrivateImpressionInteriorAuthorityHandler,
    evaluate_private_impression_drain_gate,
    record_private_impression_gate,
)
from ..plan_disruption_appraisal_trigger import PlanDisruptionAppraisalTriggerOpener
from ..perception_result_context import PerceptionResultReader
from ..proactive_action import (
    ProactiveActionRuntime,
    ProactiveDeliberationTurn,
)
from ..recall_runtime import (
    PresentedPrefetchTrace,
    RecallCoordinator,
    TrustedRecallTrace,
)
from ..recall_audit import CharacterRecallRequest
from ..recall_index import RecallCursor
from ..recall_runtime import verify_trusted_recall_trace
from .inbound_author import _InboundCharacterAuthor
from ..social_initiative import SocialInitiativeCompiler, SocialInitiativePolicy
from ..silence_appraisal_trigger import SilenceAppraisalTriggerOpener
from ..schemas import LedgerProjection, ProjectionCursor
from .authority import _DeferredInteriorAuthority
from .core import CharacterInterior
from .life_source_origin import LifeSourceOrigin
from .contracts import (
    InnerLifeSnapshot,
    InteriorOpportunity,
    InteriorStimulus,
    _InteriorContextView,
    _InteriorFacet,
    _InteriorSourceInventoryItem,
)
from .inbound_turn import InboundTurnFaculty
from .expression_reconsideration import (
    CharacterInteriorExpressionReconsiderationReviewer,
)
from .relationship_context import (
    build_relationship_context_join,
    install_relationship_authored_residues,
    install_relationship_context,
)
from .snapshot_compiler import (
    compile_inner_life_snapshot,
    source_envelopes_from_capsule,
)
from .structured_role import StructuredCharacterRoleFaculty
from .turn_store import _CharacterInteriorTurnStore
from .world_stimulus import (
    CharacterInteriorWorldStimulusRuntime,
    _WorldStimulusInteriorAuthorityHandler,
    _WorldStimulusRelationshipSignalSettlement,
)
from ..memory_understanding import MemoryUnderstandingReader


class _DeferredProjection:
    """One-shot late binding from provider composition to the ledger Capsule."""

    def __init__(self) -> None:
        self._delegate: object | None = None

    def bind(self, delegate: object) -> None:
        if self._delegate is not None:
            raise RuntimeError("CharacterInterior projection is already bound")
        if not callable(getattr(delegate, "project", None)):
            raise TypeError("CharacterInterior projection delegate must provide project")
        self._delegate = delegate

    @property
    def is_bound(self) -> bool:
        return self._delegate is not None

    async def project(
        self,
        *,
        subject: InteriorStimulus | InteriorOpportunity,
    ) -> InnerLifeSnapshot:
        if self._delegate is None:
            raise RuntimeError("CharacterInterior production projection is not bound")
        return await self._delegate.project(subject=subject)


@dataclass(frozen=True, slots=True)
class _LedgerCapsuleInteriorProjection:
    ledger: LedgerPort
    capsules: ContextCapsuleCompiler
    companion_actor_ref: str
    memory_understanding_reader: object | None = None
    _base_snapshot_cache: OrderedDict[tuple[object, ...], InnerLifeSnapshot] = field(
        default_factory=OrderedDict,
        init=False,
        repr=False,
        compare=False,
    )

    async def project(
        self,
        *,
        subject: InteriorStimulus | InteriorOpportunity,
    ) -> InnerLifeSnapshot:
        if subject.world_id != self.ledger.world_id:
            raise ValueError("character interior subject belongs to another world")
        if subject.actor_ref != self.companion_actor_ref:
            raise ValueError("character interior subject belongs to another actor")
        source_kind = (
            subject.capability_manifest.payload.get("source_kind")
            if subject.capability_manifest is not None
            else None
        )
        can_cache_base = (
            subject.purpose not in {"proactive_contact", "memory_consolidation"}
            and source_kind not in {"character_prehistory", "character_prehistory_batch"}
        )
        base_cache_key = (
            (
                subject.world_id,
                subject.actor_ref,
                subject.trigger_ref,
                subject.cursor.world_revision,
                subject.cursor.deliberation_revision,
                subject.cursor.ledger_sequence,
                subject.logical_time,
                subject.viewer_scope,
                subject.privacy_ceiling,
                subject.purpose == "world_stimulus_appraisal",
            )
            if can_cache_base
            else None
        )
        if base_cache_key is not None:
            cached_base = self._base_snapshot_cache.get(base_cache_key)
            if cached_base is not None:
                self._base_snapshot_cache.move_to_end(base_cache_key)
                return await self._bind_capability_evidence(
                    snapshot=cached_base,
                    subject=subject,
                )
        projection = (
            await asyncio.to_thread(self.ledger.project_at, subject.cursor)
            if self.ledger.blocks_event_loop
            else self.ledger.project_at(subject.cursor)
        )
        query = query_from_projection(
            projection,
            actor_ref=subject.actor_ref,
            trigger_ref=subject.trigger_ref,
        )
        compile_capsule = self.capsules.compile
        if subject.purpose == "proactive_contact" and subject.capability_manifest is not None:
            from ..proactive_action import compile_proactive_self_history_advisories

            target = subject.capability_manifest.payload.get("target_ref")
            if isinstance(target, str) and target:
                advisories = compile_proactive_self_history_advisories(
                    projection, actor_ref=subject.actor_ref, target=target
                )
                if advisories:
                    def compile_capsule(query):
                        return self.capsules.compile_for_deliberation_with_advisories(
                            query, advisories
                        ).capsule
        if (
            isinstance(subject, InteriorOpportunity)
            and subject.capability_manifest is not None
            and subject.capability_manifest.payload.get("source_kind") in {"character_prehistory", "character_prehistory_batch"}
        ):
            # Initialization deliberately retains the complete import snapshot
            # across earlier retention writes. Only the exact durable import
            # opportunity may use the bounded historical reader; an ordinary
            # stale chat/role request still fails the live-head check.
            from ..prehistory_memory_decision import initialization_opportunity
            from ..prehistory_memory_source import prehistory_memory_binding, resolve_prehistory_memory_source

            row = next((item for item in projection.prehistory_records
                        if item.accepted_event_ref == subject.trigger_ref), None)
            found = self.ledger.lookup_event_commit(subject.trigger_ref)
            if row is None or found is None:
                raise ValueError("prehistory initialization import authority is missing")
            row, archive = resolve_prehistory_memory_source(prehistory_memory_binding(row),
                records=projection.prehistory_records, archives=projection.prehistory_archives,
                committed_events=projection.committed_world_event_refs)
            _, commit = found
            imported_cursor = ProjectionCursor(world_revision=commit.world_revision,
                deliberation_revision=commit.deliberation_revision, ledger_sequence=commit.ledger_sequence)
            if subject.purpose == "prehistory_memory_batch":
                from ..prehistory_memory_batch import batch_opportunity_from_refs
                expected = batch_opportunity_from_refs(world_id=self.ledger.world_id, projection=projection,
                    source_refs=subject.source_refs, cursor=imported_cursor,
                    attempt_ordinal=subject.capability_manifest.payload["attempt_ordinal"])
            else:
                expected = initialization_opportunity(world_id=self.ledger.world_id,
                    row=row, archive=archive, cursor=imported_cursor)
            if subject != expected:
                raise ValueError("prehistory initialization must bind its exact import opportunity")
            # Returns source-bound bytes, never a new action/deliberation
            # authorization. Nested readers are restricted to this prefix.
            compile_capsule = self.capsules.compile_for_audit_recovery
        capsule = (
            await asyncio.to_thread(compile_capsule, query)
            if self.ledger.blocks_event_loop
            else compile_capsule(query)
        )
        context = json.loads(capsule.model_content_json)
        if not isinstance(context, dict):
            raise ValueError("character interior Capsule is not an object")
        context = attach_pending_expectation_advisory(
            context,
            projection,
            anchor_event_ref=subject.trigger_ref,
        )
        context = attach_open_revisit_advisory(context, projection)
        relationship_join = await build_relationship_context_join(
            ledger=self.ledger,
            projection=projection,
            actor_ref=subject.actor_ref,
            cursor=subject.cursor,
        )
        context = install_relationship_context(context, relationship_join)
        context = install_shareable_photos_context(
            context, projection, ledger=self.ledger
        )
        context = install_living_state_context(
            context,
            projection,
            pinned_appraisals=capsule.pinned_appraisals,
            user_channel_limited_impression_ids=(
                await asyncio.to_thread(
                    collect_user_channel_limited_impression_ids,
                    ledger=self.ledger,
                    projection=projection,
                )
                if self.ledger.blocks_event_loop
                else collect_user_channel_limited_impression_ids(
                    ledger=self.ledger, projection=projection
                )
            ),
        )
        context = install_relationship_authored_residues(context, projection)
        if self.memory_understanding_reader is not None:
            from ..memory_understanding import install_understanding_context
            understanding_view = await asyncio.to_thread(self.memory_understanding_reader.read, projection)
            offered=(set(item["source_ref"] for item in subject.capability_manifest.payload.get("standing_understandings", []))
                     if subject.purpose == "memory_consolidation" and subject.capability_manifest is not None else None)
            context = install_understanding_context(context, understanding_view, offered_refs=offered)
        interaction_act_join = await InteractionActContextBuilder(
            ledger=self.ledger
        ).build(
            projection=projection,
            actor_ref=subject.actor_ref,
            cursor=subject.cursor,
        )
        context = install_interaction_act_context(context, interaction_act_join)
        source_envelopes = source_envelopes_from_capsule(capsule)
        for item_ref, envelope in relationship_join.source_envelopes.items():
            existing = source_envelopes.get(item_ref)
            if existing is not None and existing != envelope:
                raise ValueError("relationship context reused a Capsule source ref")
            source_envelopes[item_ref] = dict(envelope)
        for item_ref, envelope in interaction_act_join.source_envelopes.items():
            existing = source_envelopes.get(item_ref)
            if existing is not None and existing != envelope:
                raise ValueError("interaction act context reused a Capsule source ref")
            source_envelopes[item_ref] = dict(envelope)
        snapshot = compile_inner_life_snapshot(
            context,
            source_envelopes=source_envelopes,
            life_source_origin=(
                LifeSourceOrigin.from_capsule(capsule)
                if subject.purpose == "world_stimulus_appraisal" else None
            ),
        )
        if snapshot.logical_time != subject.logical_time:
            raise ValueError("character interior Capsule logical time is stale")
        snapshot = await self._bind_projection_aspirations(
            snapshot=snapshot,
            projection=projection,
            subject=subject,
        )
        if base_cache_key is not None:
            self._base_snapshot_cache[base_cache_key] = snapshot
            self._base_snapshot_cache.move_to_end(base_cache_key)
            while len(self._base_snapshot_cache) > 16:
                self._base_snapshot_cache.popitem(last=False)
        return await self._bind_capability_evidence(
            snapshot=snapshot,
            subject=subject,
        )

    async def _bind_projection_aspirations(
        self,
        *,
        snapshot: InnerLifeSnapshot,
        projection: LedgerProjection,
        subject: InteriorStimulus | InteriorOpportunity,
    ) -> InnerLifeSnapshot:
        """Join active wishes through their latest meaning-bearing authority.

        Reinforcement advances the lifecycle revision without rewriting the
        character's direction.  The source for model-visible meaning is
        therefore the latest explicit revision, or the planting event when no
        revision exists; counters remain reducer-derived state.
        """

        privacy_rank = {
            "public": 0,
            "shareable": 1,
            "personal": 2,
            "private": 3,
            "withhold": 4,
        }
        aspirations = tuple(
            sorted(
                (
                    item
                    for item in projection.aspirations
                    if item.owner_actor_ref == subject.actor_ref
                    and item.status == "active"
                    and privacy_rank[item.privacy_class] <= privacy_rank[subject.privacy_ceiling]
                ),
                key=lambda item: (
                    item.last_revised_at or item.last_reinforced_at or item.planted_at,
                    item.aspiration_id,
                ),
                reverse=True,
            )[:8]
        )
        if not aspirations:
            return snapshot
        lookup = getattr(self.ledger, "lookup_event_commit", None)
        if not callable(lookup):
            raise ValueError("aspiration authority lookup is unavailable")
        entries: list[dict[str, object]] = []
        inventory = list(snapshot.source_inventory)
        for aspiration in aspirations:
            source_ref = aspiration.revision_event_ref or aspiration.planted_event_ref
            located = (
                await asyncio.to_thread(lookup, source_ref)
                if self.ledger.blocks_event_loop
                else lookup(source_ref)
            )
            recorded = lookup_last(projection.committed_world_event_refs, "event_id", source_ref)
            if located is None or recorded is None:
                raise ValueError("active aspiration authority is not committed")
            event, commit = located
            if (
                event.world_id != subject.world_id
                or event.event_id != source_ref
                or event.event_type not in {"AspirationPlanted", "AspirationRevised"}
                or event.event_id not in commit.event_ids
                or recorded.event_type != event.event_type
                or recorded.payload_hash != event.payload_hash
                or recorded.world_revision != commit.world_revision
                or commit.world_revision > subject.cursor.world_revision
                or commit.deliberation_revision > subject.cursor.deliberation_revision
                or commit.ledger_sequence > subject.cursor.ledger_sequence
            ):
                raise ValueError("active aspiration authority mismatches pinned prefix")
            if event.event_type == "AspirationRevised":
                revised = AspirationRevisedPayload.model_validate_json(
                    event.payload_json
                ).aspiration_after
                semantic_fields = (
                    "aspiration_id",
                    "owner_actor_ref",
                    "seed_id",
                    "origin_kind",
                    "text",
                    "privacy_class",
                    "status",
                    "planted_at",
                    "planted_event_ref",
                    "source_event_ref",
                    "tension_summary",
                    "tension_source_refs",
                    "last_revised_at",
                    "revision_event_ref",
                )
                if (
                    any(
                        getattr(revised, name) != getattr(aspiration, name)
                        for name in semantic_fields
                    )
                    or revised.revision_event_ref != source_ref
                    or aspiration.entity_revision < revised.entity_revision
                    or aspiration.reinforcement_count < revised.reinforcement_count
                ):
                    raise ValueError("active aspiration projection changed revised meaning")
            else:
                planted = AspirationPlantedPayload.model_validate_json(
                    event.payload_json
                ).aspiration
                semantic_fields = (
                    "aspiration_id",
                    "owner_actor_ref",
                    "seed_id",
                    "origin_kind",
                    "text",
                    "privacy_class",
                    "status",
                    "planted_at",
                    "planted_event_ref",
                    "source_event_ref",
                    "tension_summary",
                    "tension_source_refs",
                )
                if any(
                    getattr(planted, name) != getattr(aspiration, name) for name in semantic_fields
                ):
                    raise ValueError("active aspiration projection changed planted meaning")
            entry: dict[str, object] = {
                "aspiration_id": aspiration.aspiration_id,
                "entity_revision": aspiration.entity_revision,
                "origin_kind": aspiration.origin_kind,
                "text": aspiration.text,
                "status": aspiration.status,
                "planted_at": aspiration.planted_at.isoformat(),
                "source_event_ref": aspiration.source_event_ref,
                "planted_event_ref": aspiration.planted_event_ref,
                "privacy_class": aspiration.privacy_class,
                "reinforcement_count": aspiration.reinforcement_count,
                "source_ref": source_ref,
            }
            if aspiration.last_reinforced_at is not None:
                entry["last_reinforced_at"] = aspiration.last_reinforced_at.isoformat()
            if aspiration.last_revised_at is not None:
                entry["last_revised_at"] = aspiration.last_revised_at.isoformat()
            if aspiration.tension_summary is not None:
                entry["tension_summary"] = aspiration.tension_summary
                entry["tension_source_refs"] = list(aspiration.tension_source_refs)
            entries.append(entry)
            inventory.append(
                _InteriorSourceInventoryItem(
                    source_ref=source_ref,
                    scope="aspirations",
                    content_hash=hashlib.sha256(
                        json.dumps(
                            entry,
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        ).encode("utf-8")
                    ).hexdigest(),
                    privacy_class=aspiration.privacy_class,
                )
            )

        aspiration_refs = tuple(str(item["source_ref"]) for item in entries)
        source_refs = tuple(dict.fromkeys((*snapshot.source_refs, *aspiration_refs)))
        materials = dict(snapshot.materials)
        materials["aspirations"] = entries
        continuity_content = dict(snapshot.continuity.content)
        continuity_content["aspirations"] = entries
        continuity = _InteriorContextView.from_material(
            availability="available",
            content=continuity_content,
            source_refs=tuple(dict.fromkeys((*snapshot.continuity.source_refs, *aspiration_refs))),
        )
        facets: list[_InteriorFacet] = []
        for facet in snapshot.facet_views:
            if facet.name not in {"aspirations_conflicts", "autonomous_impulses"}:
                facets.append(facet)
                continue
            raw_keys = facet.content.get("material_keys")
            material_keys = (
                [item for item in raw_keys if isinstance(item, str)]
                if isinstance(raw_keys, list)
                else []
            )
            if "aspirations" not in material_keys:
                material_keys.append("aspirations")
            view = _InteriorContextView.from_material(
                availability="available",
                content={"material_keys": material_keys},
                source_refs=tuple(dict.fromkeys((*facet.source_refs, *aspiration_refs))),
            )
            facets.append(_InteriorFacet(name=facet.name, **view.model_dump(mode="python")))
        return InnerLifeSnapshot.create(
            availability="available",
            world_id=snapshot.world_id,
            actor_ref=snapshot.actor_ref,
            cursor=snapshot.cursor,
            logical_time=snapshot.logical_time,
            routine_background=snapshot.routine_background,
            life_source_origin=snapshot.life_source_origin,
            situation=snapshot.situation,
            continuity=continuity,
            facet_views=tuple(facets),
            materials=materials,
            source_refs=source_refs,
            source_inventory=tuple(inventory),
            viewer_scope=snapshot.viewer_scope,
            privacy_scope=snapshot.privacy_scope,
            capability_scope=snapshot.capability_scope,
            context_compiler=snapshot.context_compiler,
            snapshot_compiler=snapshot.snapshot_compiler,
            truncation=snapshot.truncation,
        )

    async def _bind_capability_evidence(
        self,
        *,
        snapshot: InnerLifeSnapshot,
        subject: InteriorStimulus | InteriorOpportunity,
    ) -> InnerLifeSnapshot:
        manifest = subject.capability_manifest
        if manifest is None:
            return snapshot
        known = set(snapshot.source_refs)
        missing = tuple(ref for ref in manifest.source_refs if ref not in known)
        if not missing:
            return snapshot
        lookup = getattr(self.ledger, "lookup_event_commit", None)
        if not callable(lookup):
            raise ValueError("capability evidence authority lookup is unavailable")
        evidence: list[dict[str, object]] = []
        inventory = list(snapshot.source_inventory)
        for source_ref in missing:
            located = (
                await asyncio.to_thread(lookup, source_ref)
                if self.ledger.blocks_event_loop
                else lookup(source_ref)
            )
            if located is None:
                raise ValueError("capability evidence is not committed")
            event, commit = located
            if event.world_id != subject.world_id:
                raise ValueError("capability evidence belongs to another world")
            if (
                commit.world_revision > subject.cursor.world_revision
                or commit.deliberation_revision > subject.cursor.deliberation_revision
                or commit.ledger_sequence > subject.cursor.ledger_sequence
            ):
                raise ValueError("capability evidence is newer than the pinned cursor")
            content_hash = str(event.payload_hash).removeprefix("sha256:")
            if len(content_hash) != 64:
                raise ValueError("capability evidence payload hash is invalid")
            evidence.append(
                {
                    "source_ref": source_ref,
                    "event_type": event.event_type,
                    "payload_hash": event.payload_hash,
                    "source_world_revision": commit.world_revision,
                }
            )
            inventory.append(
                _InteriorSourceInventoryItem(
                    source_ref=source_ref,
                    scope="capability_evidence",
                    content_hash=content_hash,
                )
            )
        materials = dict(snapshot.materials)
        materials["capability_evidence"] = evidence
        source_refs = tuple(dict.fromkeys((*snapshot.source_refs, *missing)))
        return InnerLifeSnapshot.create(
            availability="available",
            world_id=snapshot.world_id,
            actor_ref=snapshot.actor_ref,
            cursor=snapshot.cursor,
            logical_time=snapshot.logical_time,
            routine_background=snapshot.routine_background,
            life_source_origin=snapshot.life_source_origin,
            situation=snapshot.situation,
            continuity=snapshot.continuity,
            facet_views=snapshot.facet_views,
            materials=materials,
            source_refs=source_refs,
            source_inventory=tuple(inventory),
            viewer_scope=snapshot.viewer_scope,
            privacy_scope=snapshot.privacy_scope,
            capability_scope=snapshot.capability_scope,
            context_compiler=snapshot.context_compiler,
            snapshot_compiler=snapshot.snapshot_compiler,
            truncation=snapshot.truncation,
        )


@dataclass(slots=True)
class _CoordinatorRecallPort:
    coordinator: RecallCoordinator
    _prefetch_tokens: dict[str, object] = field(default_factory=dict)

    @staticmethod
    def _trace_result(
        trace: TrustedRecallTrace,
        *,
        request: object,
        trace_field: str,
    ) -> dict[str, object]:
        audit = verify_trusted_recall_trace(trace)
        items = [
            interior_recall_item(hit.document, index_version=audit.index_version)
            for hit in audit.hits
        ]
        return {
            "world_id": request.world_id,
            "actor_ref": request.actor_ref,
            "cursor": request.cursor,
            "content": {"items": items},
            "source_refs": tuple(dict.fromkeys(item["source_ref"] for item in items)),
            trace_field: json.dumps(
                trace.model_dump(mode="json"),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ),
        }

    async def prefetch(self, request: object) -> dict[str, object] | None:
        cursor = RecallCursor(
            world_revision=request.cursor.world_revision,
            deliberation_revision=request.cursor.deliberation_revision,
            ledger_sequence=request.cursor.ledger_sequence,
        )
        token = self.coordinator.scheduled_prefetch_token(
            expected_cursor=cursor,
            trigger_ref=request.trigger_ref,
        )
        if token is None:
            return None
        self._prefetch_tokens[request.inner_turn_id] = token
        trace = await self.coordinator.await_scheduled_prefetch(
            expected_cursor=cursor,
            trigger_ref=request.trigger_ref,
            timeout_seconds=request.join_seconds,
            job_token=token,
        )
        if trace is None:
            return None
        return self._trace_result(
            trace,
            request=request,
            trace_field="prefetch_trace_json",
        )

    async def recall(self, request: object) -> dict[str, object] | None:
        cursor = RecallCursor(
            world_revision=request.cursor.world_revision,
            deliberation_revision=request.cursor.deliberation_revision,
            ledger_sequence=request.cursor.ledger_sequence,
        )
        token = self.coordinator.scheduled_prefetch_token(
            expected_cursor=cursor,
            trigger_ref=request.trigger_ref,
        )
        prefetched = None
        if token is not None:
            self._prefetch_tokens[request.inner_turn_id] = token
            automatic_trace = await self.coordinator.await_scheduled_prefetch(
                expected_cursor=cursor,
                trigger_ref=request.trigger_ref,
                timeout_seconds=0,
                job_token=token,
            )
            if automatic_trace is not None:
                prefetched = self._trace_result(
                    automatic_trace,
                    request=request,
                    trace_field="prefetch_trace_json",
                )
        parameters = getattr(request, "recall_parameters", None)
        if parameters is not None:
            parameters = CharacterRecallRequest.model_validate(parameters)
            if parameters.query_text != request.query:
                raise ValueError("Recall parameters differ from the role-owned query")
        trace = await asyncio.to_thread(
            self.coordinator.recall,
            request=parameters if parameters is not None else CharacterRecallRequest(
                query_text=request.query,
                memory_kinds=(),
                limit=6,
            ),
            accessibility_seed=request.inner_turn_id,
            expected_cursor=cursor,
            trigger_ref=request.trigger_ref,
        )
        result = self._trace_result(
            trace,
            request=request,
            trace_field="recall_trace_json",
        )
        if prefetched is not None:
            result["prefetch"] = prefetched
        return result

    def record_prefetch_presentation(
        self,
        *,
        phase: str,
        model_call_id: str,
        trace_json: str,
    ) -> None:
        trace = TrustedRecallTrace.model_validate_json(trace_json)
        self.coordinator.record_prefetch_presentation(
            PresentedPrefetchTrace(
                phase=phase,
                model_call_id=model_call_id,
                trace=trace,
            )
        )

    def finish_turn(
        self,
        *,
        inner_turn_id: str,
        cursor: object,
        trigger_ref: str,
    ) -> None:
        token = self._prefetch_tokens.pop(inner_turn_id, None)
        if token is None:
            return
        recall_cursor = RecallCursor(
            world_revision=cursor.world_revision,
            deliberation_revision=cursor.deliberation_revision,
            ledger_sequence=cursor.ledger_sequence,
        )
        self.coordinator.discard_scheduled_prefetch(
            recall_cursor,
            trigger_ref=trigger_ref,
            job_token=token,
        )


@dataclass(slots=True)
class _CharacterInteriorBackgroundDriver:
    """Private scheduler implementation installed into CharacterInterior.

    It owns no character semantics: every such choice crosses the Module's
    ``consider``/``experience`` seam.  The contained workers retain only their
    durable scheduling, claim, CAS, Action and receipt authorities.
    """

    _ledger: LedgerPort
    _world_stimulus: CharacterInteriorWorldStimulusRuntime | None = None
    _silence_opener: SilenceAppraisalTriggerOpener | None = None
    _plan_disruption_opener: PlanDisruptionAppraisalTriggerOpener | None = None
    _proactive: ProactiveActionRuntime | None = None
    _reconsideration: ExpressionReconsiderationRuntime | None = None
    _private_impression_opener: PrivateImpressionTriggerOpener | None = None
    _private_impression: PrivateImpressionTriggerRuntime | None = None
    _private_impression_policy: PrivateImpressionDrainPolicy | None = None

    def is_bound_to(self, ledger: LedgerPort) -> bool:
        return self._ledger is ledger

    async def world_stimulus_retry_next_due(self):
        return await self._world_stimulus.retry_next_due() if self._world_stimulus is not None else None

    async def drain_world_stimulus_once(self) -> object | None:
        if self._world_stimulus is None:
            return None
        opened_trigger_ids: list[str] = []
        for opener in (self._silence_opener, self._plan_disruption_opener):
            if opener is None:
                continue
            try:
                trigger_id = await opener.open_once()
                if trigger_id is not None:
                    opened_trigger_ids.append(trigger_id)
            except (ConcurrencyConflict, IdempotencyConflict):
                # Both opportunities are deterministically derived again on
                # the next pass; a concurrent ledger winner is ordinary CAS.
                pass
        # A newly accepted source is routed through the source-bound L4 seam
        # before falling back to historical/recovery selection.  The seam only
        # narrows which durable trigger may be claimed; the same Interior
        # consumer, model contract and authorities still do all semantic work.
        if opened_trigger_ids:
            projection = (
                await asyncio.to_thread(self._ledger.project)
                if self._ledger.blocks_event_loop
                else self._ledger.project()
            )
            for trigger_id in opened_trigger_ids:
                process = next(
                    (
                        item
                        for item in projection.trigger_processes
                        if item.trigger_id == trigger_id
                    ),
                    None,
                )
                if process is None or process.source_evidence_ref is None:
                    raise RuntimeError("opened world stimulus lacks source evidence")
                result = await self._world_stimulus.advance_once(
                    process.source_evidence_ref
                )
                if result.status not in {"idle", "owned_elsewhere"}:
                    return result
        # The background driver routes through the unified opportunity seam;
        # the historical ``drain_one`` compatibility entry point is reserved
        # for direct runtime/replay tests and is not a production bypass.
        result = await self._world_stimulus.advance_due_once()
        return None if result.status in {"idle", "owned_elsewhere"} else result

    async def drain_reconsideration_once(self) -> object | None:
        if self._reconsideration is None:
            return None
        result = await self._reconsideration.drain_one()
        return None if result.status == "idle" else result

    async def drain_proactive_once(self) -> object | None:
        if self._proactive is None:
            return None
        result = await self._proactive.advance_due_once()
        return None if result.status in {"idle", "retry_wait"} else result

    async def drain_private_impression_once(self) -> object | None:
        if self._private_impression is None:
            return None
        # Completing a persisted paid choice spends no model call and must
        # survive disabled, idle-only, off-peak, or exhausted reflection gates.
        recovery = await self._private_impression.recover_paid_once()
        if recovery.status != "idle":
            return recovery
        policy = getattr(self, "_private_impression_policy", None)
        if policy is None:
            policy = PrivateImpressionDrainPolicy(daily_model_call_limit=0)
        if not policy.allows_model_calls:
            return None
        opener = getattr(self, "_private_impression_opener", None)
        if opener is not None:
            try:
                await opener.open_once()
            except (ConcurrencyConflict, IdempotencyConflict):
                pass
        projection = (
            await asyncio.to_thread(self._ledger.project)
            if self._ledger.blocks_event_loop
            else self._ledger.project()
        )
        decision = evaluate_private_impression_drain_gate(
            projection, policy=policy, ledger=self._ledger
        )
        if decision.action != "ask":
            if decision.action == "skip":
                record_private_impression_gate(
                    self._ledger,
                    decision,
                    now=getattr(projection, "logical_time", None),
                )
            return None
        result = await self._private_impression.advance_due_once()
        return None if result.status in {"idle", "owned_elsewhere"} else result

    async def hitch_paid_inbound_impression(
        self,
        *,
        keep_impression: bool | None,
        reflection_summary: str,
        model_result_ref: str,
        source_event,
    ) -> object | None:
        if self._private_impression is None:
            return None
        return await self._private_impression.record_paid_inbound(
            keep_impression=keep_impression,
            reflection_summary=reflection_summary,
            model_result_ref=model_result_ref,
            source_event=source_event,
        )


def _bind_production_character_interior(
    *,
    interior: CharacterInterior,
    ledger: LedgerPort,
    proactive_capsules: ContextCapsuleCompiler,
    router: ModelRouterAdapter,
    recall_coordinator: RecallCoordinator,
    batch_issuer: AcceptedLedgerBatchIssuer,
    companion_actor_ref: str,
    counterpart_actor_ref: str | None = None,
    reply_target: str,
    expression_capabilities: ExpressionDraftCapabilities,
    proactive_source_closure_model: ChatCompletionModel | None,
    visible_source_review_required: bool = False,
    background_turn_budget_policy: InteractiveTurnBudgetPolicy,
    proactive_account_id: str,
    proactive_amount_per_action: int,
    reply_recovery_policy: str,
    proactive_worker_owner: str,
    social_initiative_policy: SocialInitiativePolicy,
    private_impression_worker_owner: str,
    private_reflection_content_reader: Callable[[str], str | None],
    expression_reconsideration_owner: str,
    immediate_emotion_worker: ImmediateEmotionProposalWorker | None,
    inbound_relationship_worker=None,
    inner_state_settlement_owner: str,
    silence_appraisal_idle_seconds: int | None,
    plan_disruption_appraisal_enabled: bool,
    perception_result_reader: PerceptionResultReader | None,
    life_content_store=None,
    private_impression_daily_model_call_limit: int = 3,
    private_impression_min_interval_seconds: int = 14_400,
    private_impression_idle_after_user_seconds: int = 1_800,
    private_impression_local_timezone: str = "Asia/Shanghai",
    style_memory_store: object | None = None,
    **_unused: object,
) -> None:
    """Bind ledger authorities and private background scheduling exactly once."""

    del _unused

    projection = interior._projection  # noqa: SLF001 - same deep Module package
    if not isinstance(projection, _DeferredProjection):
        raise RuntimeError("production CharacterInterior lacks its deferred projection")
    projection.bind(
        _LedgerCapsuleInteriorProjection(
            ledger=ledger,
            capsules=proactive_capsules,
            companion_actor_ref=companion_actor_ref,
            memory_understanding_reader=(
                MemoryUnderstandingReader(ledger=ledger, content_store=life_content_store, actor_ref=companion_actor_ref)
                if life_content_store is not None else None
            ),
        )
    )
    interior._install_recall_port(  # noqa: SLF001 - same deep Module package
        _CoordinatorRecallPort(recall_coordinator)
    )
    interior._install_occasion_gate(  # noqa: SLF001 - same deep Module package
        OccasionConsiderGate(store=occasion_spend_store_for_ledger(ledger))
    )
    if style_memory_store is not None:
        inbound_faculty = interior._registry.for_purpose("inbound_turn")  # noqa: SLF001
        inbound_author = getattr(inbound_faculty, "_author", None)
        bind_style = getattr(inbound_author, "bind_style_memory_store", None)
        if callable(bind_style):
            bind_style(style_memory_store)
    health = interior.runtime_health()
    topology_evidence = health["topology_evidence"]
    if (
        not isinstance(interior._registry.primary, StructuredCharacterRoleFaculty)  # noqa: SLF001
        or health["primary_author_faculty"] != "structured-character-role"
        or health["projection_contract"] != "subject_bound"
        or health["projection_bound"] is not True
        or health["recall_bound"] is not True
        or health["automatic_prefetch_bound"] is not True
        or topology_evidence["duplicate_purpose_owner_count"] != 0
        or topology_evidence["legacy_compatibility_route_installed"] is not False
        or health["semantic_author_count"] != 1
        or topology_evidence["unverified_author_faculty_names"]
        or expression_capabilities.private_turn_state_mode != "required"
    ):
        raise RuntimeError("production CharacterInterior topology is incomplete")

    purpose_faculties = set(health["purpose_faculties"])
    identity_frame = getattr(interior, "_production_identity_frame", None)

    proactive_runtime = None
    if "proactive_contact" in purpose_faculties:
        proactive_runtime = ProactiveActionRuntime(
            ledger=ledger,
            turn=ProactiveDeliberationTurn(
                ledger=ledger,
                capsule_compiler=proactive_capsules,
                character_interior=interior,
                router=router,
                target=reply_target,
                expression_capabilities=expression_capabilities,
                identity_frame=identity_frame,
                source_closure_reviewer=None,
                report_relative_reviewer=None,
                visible_source_review_required=visible_source_review_required,
                companion_actor_ref=companion_actor_ref,
                counterpart_actor_ref=counterpart_actor_ref,
                budget_policy=background_turn_budget_policy,
            ),
            batch_issuer=batch_issuer,
            policy=ExpressionPlanBudgetPolicy(
                visible_source_review_required=visible_source_review_required,
                account_id=proactive_account_id,
                amount_limit_per_action=proactive_amount_per_action,
                actor=companion_actor_ref,
                allowed_targets=(reply_target,),
                recovery_policy=reply_recovery_policy,
                category="proactive",
            ),
            owner_id=proactive_worker_owner,
            social_initiative=SocialInitiativeCompiler(
                ledger=ledger,
                actor_ref=companion_actor_ref,
                policy=social_initiative_policy,
            ),
            immediate_emotion_worker=immediate_emotion_worker,
            inbound_relationship_worker=inbound_relationship_worker,
        )

    reconsideration_reviewer = (
        CharacterInteriorExpressionReconsiderationReviewer(
            character_interior=interior,
            ledger=ledger,
            actor_ref=companion_actor_ref,
        )
        if "expression_reconsideration" in purpose_faculties
        else None
    )
    reconsideration_runtime = (
        ExpressionReconsiderationRuntime(
            ledger=ledger,
            owner_id=expression_reconsideration_owner,
            reviewer=reconsideration_reviewer,
        )
        if reconsideration_reviewer is not None
        else None
    )

    private_opener: PrivateImpressionTriggerOpener | None = None
    private_runtime: PrivateImpressionTriggerRuntime | None = None
    authority_handlers: list[object] = []
    if "private_impression_reflection" in purpose_faculties:
        private_opener = PrivateImpressionTriggerOpener(
            ledger=ledger,
            owner_id=private_impression_worker_owner,
        )
        private_runtime = PrivateImpressionTriggerRuntime(
            ledger=ledger,
            character_interior=interior,
            companion_actor_ref=companion_actor_ref,
            identity_frame=identity_frame,
            content_reader=private_reflection_content_reader,
            life_content_store=life_content_store,
            owner_id=private_impression_worker_owner,
        )
        authority_handlers.append(_PrivateImpressionInteriorAuthorityHandler(private_runtime))

    world_stimulus_runtime: CharacterInteriorWorldStimulusRuntime | None = None
    silence_opener: SilenceAppraisalTriggerOpener | None = None
    disruption_opener: PlanDisruptionAppraisalTriggerOpener | None = None
    if "world_stimulus_appraisal" in purpose_faculties:
        if immediate_emotion_worker is None:
            raise RuntimeError(
                "world stimulus purpose requires combined Appraisal/Affect authority"
            )
        authority_handlers.append(
            _WorldStimulusInteriorAuthorityHandler(
                ledger=ledger,
                owner_id=inner_state_settlement_owner,
                perception_result_reader=perception_result_reader,
                life_content_store=life_content_store,
            )
        )
        world_stimulus_runtime = CharacterInteriorWorldStimulusRuntime(
            ledger=ledger,
            character_interior=interior,
            emotion_worker=immediate_emotion_worker,
            owner_id=inner_state_settlement_owner,
            companion_actor_ref=companion_actor_ref,
            perception_result_reader=perception_result_reader,
            life_content_store=life_content_store,
            relationship_settlement=_WorldStimulusRelationshipSignalSettlement(
                ledger=ledger,
                compiler=RelationshipProposalCompiler(ledger=ledger),
                acceptance=RelationshipAcceptanceRuntime(
                    ledger=ledger,
                    batch_issuer=batch_issuer,
                ),
                owner_id=inner_state_settlement_owner,
            ),
        )
        if silence_appraisal_idle_seconds is not None and silence_appraisal_idle_seconds > 0:
            silence_opener = SilenceAppraisalTriggerOpener(
                ledger=ledger,
                owner_id=inner_state_settlement_owner,
                idle_seconds_threshold=silence_appraisal_idle_seconds,
                actor_ref=companion_actor_ref,
                target=reply_target,
            )
        if plan_disruption_appraisal_enabled:
            disruption_opener = PlanDisruptionAppraisalTriggerOpener(
                ledger=ledger,
                owner_id=inner_state_settlement_owner,
            )

    authority = interior._authority  # noqa: SLF001 - same deep Module package
    if authority_handlers:
        if not isinstance(authority, _DeferredInteriorAuthority):
            raise RuntimeError(
                "production CharacterInterior with typed purposes lacks deferred authority"
            )
        authority.bind(tuple(authority_handlers))

    driver = _CharacterInteriorBackgroundDriver(
        _ledger=ledger,
        _world_stimulus=world_stimulus_runtime,
        _silence_opener=silence_opener,
        _plan_disruption_opener=disruption_opener,
        _proactive=proactive_runtime,
        _reconsideration=reconsideration_runtime,
        _private_impression_opener=private_opener,
        _private_impression=private_runtime,
        _private_impression_policy=PrivateImpressionDrainPolicy(
            daily_model_call_limit=private_impression_daily_model_call_limit,
            min_interval_seconds=private_impression_min_interval_seconds,
            idle_after_user_seconds=private_impression_idle_after_user_seconds,
            local_timezone=private_impression_local_timezone,
        ),
    )
    interior._install_background_driver(driver)  # noqa: SLF001 - same deep Module
    bound_health = interior.runtime_health()
    if authority_handlers and bound_health["authority_bound"] is not True:
        raise RuntimeError("production CharacterInterior typed authority is unbound")


def compose_production_character_interior(
    *,
    flash_model: ChatCompletionModel,
    thinking_model: ChatCompletionModel | None,
    source_closure_model: ChatCompletionModel | None,
    report_relative_source_closure_model: ChatCompletionModel | None,
    source_closure_reselection_lane: SourceClosureReselectionLane | None,
    expression_episode_observer_model: ChatCompletionModel | None,
    flash_model_id: str,
    thinking_model_id: str | None,
    expression_capabilities: ExpressionDraftCapabilities,
    identity_frame: CompanionIdentityFrame,
    review_claim_free_candidates: bool = True,
    whole_candidate_mode: bool = False,
    visible_source_review_model: object | None = None,
    atomic_tool_envelope_version: str = "1",
    native_slim_core: bool = False,
    inbound_context_window: bool = False,
    use_schema_references: bool = False,
    evidence_first_schema: bool = False,
    visible_source_review_version: str = "1",
    ordinary_text_review_mode: str = "blocking",
    text_shadow_observer=None,
    life_source_reviewer=None,
    background_character_model=None,
    background_turn_lease_seconds: int = 120,
    character_temperature: float | None = None,
    reference_wire: bool = False,
    reply_splitter_enabled: bool = False,
    decoupled_replyer_enabled: bool = False,
    turn_store: _CharacterInteriorTurnStore | None = None,
    turn_owner_id: str = "character-interior:production",
    **_unused: object,
) -> CharacterInterior:
    """Build and freeze every protagonist author Faculty exactly once."""

    del _unused

    if expression_capabilities.private_turn_state_mode != "required":
        raise ValueError(
            "production expression requires a final PrivateTurnState; "
            "legacy_optional is historical replay/test only"
        )

    resolved_author_temp = float(character_temperature) if character_temperature is not None else 1.3
    author = _InboundCharacterAuthor(
        temperature=resolved_author_temp,
        whole_candidate_mode=whole_candidate_mode,
        visible_source_review_model=visible_source_review_model,
        atomic_tool_envelope_version=atomic_tool_envelope_version,
        native_slim_core=native_slim_core,
        inbound_context_window=inbound_context_window,
        use_schema_references=use_schema_references,
        evidence_first_schema=evidence_first_schema,
        visible_source_review_version=visible_source_review_version,
        ordinary_text_review_mode=ordinary_text_review_mode,
        text_shadow_observer=text_shadow_observer,
        flash_model=flash_model,
        thinking_model=thinking_model,
        source_closure_model=source_closure_model,
        report_relative_source_closure_model=report_relative_source_closure_model,
        source_closure_reselection_lane=source_closure_reselection_lane,
        expression_episode_observer_model=expression_episode_observer_model,
        contextual_failsafe_model=None,
        contextual_failsafe_reviewer_model=None,
        contextual_failsafe_enabled=False,
        flash_model_id=flash_model_id,
        thinking_model_id=thinking_model_id,
        expression_capabilities=expression_capabilities,
        identity_frame=identity_frame,
        review_claim_free_candidates=review_claim_free_candidates,
        reply_splitter_enabled=reply_splitter_enabled,
        decoupled_replyer_enabled=decoupled_replyer_enabled,
        require_explicit_authored_decision_fields=True,
    )
    inbound_turn = InboundTurnFaculty(
        author=author,
    )
    from .living_frame import configured_living_frame

    character_disposition = configured_living_frame(identity_frame)
    provider_label = str(getattr(flash_model, "provider", "")).lower()
    model_label = str(flash_model_id).lower()
    is_deepseek = "deepseek" in model_label or "deepseek" in provider_label
    is_qwen = "qwen" in model_label or provider_label == "qwen"
    if is_deepseek:
        interactive_role_temp = float(character_temperature) if character_temperature is not None else 1.3
    elif is_qwen:
        interactive_role_temp = min(
            float(character_temperature) if character_temperature is not None else 1.0,
            1.0,
        )
    else:
        interactive_role_temp = 0.8
    if whole_candidate_mode:
        from .proactive_visible_review import ReviewedProactiveStructuredRoleFaculty

        role = ReviewedProactiveStructuredRoleFaculty(
            model=flash_model, model_id=flash_model_id,
            temperature=interactive_role_temp,
            character_disposition=character_disposition,
            reference_wire=reference_wire,
            life_source_reviewer=life_source_reviewer,
            reviewer=visible_source_review_model,
            visible_source_review_version=visible_source_review_version,
            ordinary_text_review_mode=ordinary_text_review_mode,
            text_shadow_observer=text_shadow_observer,
            expression_capabilities=expression_capabilities,
        )
    else:
        role = StructuredCharacterRoleFaculty(model=flash_model, model_id=flash_model_id,
                                             temperature=interactive_role_temp,
                                             character_disposition=character_disposition,
                                             life_source_reviewer=life_source_reviewer,
                                             reference_wire=reference_wire)
    faculties = (inbound_turn,)
    if background_character_model is not None:
        from .background_route import BackgroundStructuredRoleFaculty
        background_role = BackgroundStructuredRoleFaculty(
            interactive=role, background_model=background_character_model,
            character_disposition=character_disposition,
            life_source_reviewer=life_source_reviewer, reference_wire=reference_wire,
        )
        # Freeze exactly one owner per purpose before installing the registry.
        role.purposes = tuple(p for p in role.purposes if p not in background_role.purposes)
        faculties = (*faculties, background_role)
    interior = CharacterInterior(
        projection=_DeferredProjection(),
        role=role,
        faculties=faculties,
        authority=_DeferredInteriorAuthority(),
        turn_store=turn_store,
        turn_owner_id=turn_owner_id,
        turn_lease_seconds=background_turn_lease_seconds,
    )
    # Immutable composition material used only by source-closure/capsule
    # authorities after the ledger is bound.  It is not an extractable role
    # adapter and cannot author a second semantic path.
    interior._production_identity_frame = identity_frame  # type: ignore[attr-defined]  # noqa: SLF001
    return interior


def compose_fixture_character_interior(
    *,
    model: ChatCompletionModel,
    projection: object | None = None,
    recall_coordinator: RecallCoordinator | None = None,
) -> CharacterInterior:
    """Build and optionally bind the production Module topology for fixtures.

    ``projection`` and ``recall_coordinator`` are boundary fixtures, not
    alternate character authors.  Supplying them exercises the same deferred
    Capsule projection and source-bound Recall ports installed in production.
    """

    interior = compose_production_character_interior(
        flash_model=model,
        thinking_model=None,
        source_closure_model=None,
        report_relative_source_closure_model=None,
        source_closure_reselection_lane=None,
        expression_episode_observer_model=None,
        flash_model_id=str(getattr(model, "model", "fixture-character-author")),
        thinking_model_id=None,
        expression_capabilities=PRODUCTION_TEXT_ONLY_EXPRESSION_CAPABILITIES,
        identity_frame=CompanionIdentityFrame(
            companion_name="枝枝",
            counterpart_name="fixture counterpart",
            personality_frame="有自己的生活、判断和表达选择。",
        ),
    )
    if projection is not None:
        deferred = interior._projection  # noqa: SLF001 - same deep Module package
        if not isinstance(deferred, _DeferredProjection):
            raise RuntimeError("fixture CharacterInterior lacks its deferred projection")
        deferred.bind(projection)
    if recall_coordinator is not None:
        interior._install_recall_port(  # noqa: SLF001 - same deep Module package
            _CoordinatorRecallPort(recall_coordinator)
        )
    return interior


__all__: list[str] = []
