"""Rebuildable, source-bound hybrid recall over World-derived documents.

The ledger remains the only factual authority.  This Module stores disposable
search material at one exact projection cursor and returns evidence candidates
with their original source refs.  Retrieval scores affect accessibility only;
they never change validity, authorize an Action, or recommend behaviour.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
import threading
from functools import lru_cache
from .associative_recall import _GENERIC_CONVERSATIONAL_NGRAMS, _text_recall_features
import hashlib
import json
import math
from operator import mul
from pathlib import Path
import sqlite3
from typing import Literal, Protocol, Self
from types import MappingProxyType
import unicodedata

from pydantic import Field, model_validator

from .fact_recall_item import FactRecallItem, HistoricalFactRecallItem
from .recall_materialization import immutable_material
from .fact_observation_value_lookup import resolve_observation_fact_value
from .prehistory_memory_source import PrehistoryMemoryReading
from .recall_model_reading import RECALL_INDEX_POLICY_VERSION, interior_recall_item
from .prehistory_story import StoryWindowRequest
from .story_episode import EpisodeWindowRequest
from .schema_core import FrozenModel, PrivacyClass
from .sqlite_coordination import configure_shared_sqlite_connection, sqlite_write_lock


# Model context and local evidence have different costs. Full immutable proof
# envelopes never enter the role's reading; charging them to its context budget
# silently discards small memories. The complete trace retains its independent
# 32 KB audit limit, including query and request, in RecallAuditTrace.
# A complete five-scene reviewed prehistory chain plus its independent source
# closures needs about 6.2 KB of CharacterInterior reading material and 13 KB
# of receipt JSON. Keep the increase bounded to six hits rather than clipping
# the final story beat under the former four-scene packing ceiling.
RECALL_MODEL_READING_MAX_BYTES = 7_000
RECALL_RESULT_MAX_BYTES = 22_000
# Only a selected, reviewed prehistory story may use this larger source-closed
# pack. The observed five-scene chain is ~10.6 KB for model reading and ~21.7
# KB for its audit result; ordinary Recall keeps the smaller budgets above.
RECALL_STORY_MODEL_READING_MAX_BYTES = 11_000
RECALL_STORY_RESULT_MAX_BYTES = 22_000
MAX_RECALL_QUERY_CHARACTERS = 1_024
_PRIVACY_RANK: dict[PrivacyClass, int] = {
    "public": 0,
    "shareable": 1,
    "personal": 2,
    "private": 3,
    "withhold": 4,
}


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def structured_recall_refs(document: RecallDocument, *, policy_version: str) -> tuple[str, ...]:
    """The same public source coordinates for ranking and protected navigation."""
    if policy_version in {"world-v2-recall-index.hybrid.15", "world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20"} and document.prehistory is not None:
        return tuple(sorted({*document.link_refs, *document.source_refs,
                             document.source_item_ref, document.source_item_ref.split(":window:")[0]}))
    if policy_version in {"world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20"} and document.source_item_ref.startswith("dialogue-episode:"):
        return tuple(sorted({*document.link_refs, document.source_item_ref}))
    return document.link_refs


@lru_cache(maxsize=16384)
def _unit_vector(values: tuple[float, ...]) -> tuple[float, ...]:
    """Cache pure arithmetic, independently of document/source eligibility."""
    magnitude = math.sqrt(sum(item ** 2 for item in values))
    if magnitude <= 0:
        return tuple(0.0 for _ in values)
    return tuple(round(item / magnitude, 12) for item in values)


class RecallCursor(FrozenModel):
    world_revision: int = Field(ge=0)
    deliberation_revision: int = Field(ge=0)
    ledger_sequence: int = Field(ge=0)


class RecallSourceBinding(FrozenModel):
    """Immutable authority closure retained by a disposable recall document."""

    source_kind: Literal[
        "committed_event",
        "execution_receipt",
        "immutable_payload",
    ]
    authority_type: str = Field(min_length=1, max_length=128)
    ref: str = Field(min_length=1, max_length=256)
    source_world_revision: int = Field(ge=0)
    immutable_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


@lru_cache(maxsize=8192)
def _binding_value(source_kind, authority_type, ref, source_world_revision, immutable_hash):
    return RecallSourceBinding(source_kind=source_kind, authority_type=authority_type,
        ref=ref, source_world_revision=source_world_revision, immutable_hash=immutable_hash)


def recall_source_binding(*, source_kind, authority_type, ref, source_world_revision, immutable_hash):
    """Reuse only immutable value construction, never source eligibility."""
    values = (source_kind, authority_type, ref, source_world_revision, immutable_hash)
    if (all(type(value) is str for value in (source_kind, authority_type, ref, immutable_hash))
            and type(source_world_revision) is int):
        return _binding_value(*values)
    # Preserve constructor validation for malformed/unhashable input as well.
    return RecallSourceBinding(source_kind=source_kind, authority_type=authority_type,
        ref=ref, source_world_revision=source_world_revision, immutable_hash=immutable_hash)


class RecallDocument(FrozenModel):
    """One rebuildable search document retaining its complete source closure."""

    document_id: str = Field(min_length=1, max_length=256)
    memory_kind: Literal["episodic", "semantic", "reflective"]
    source_item_ref: str = Field(min_length=1, max_length=256)
    source_slice: Literal[
        "recent_dialogue",
        "open_threads",
        "relevant_facts",
        "recent_experiences",
        "world_life",
        "active_memory_candidates",
        "recalled_emotional_associations",
        "private_impressions",
    ]
    source_refs: tuple[str, ...] = Field(min_length=1, max_length=32)
    source_bindings: tuple[RecallSourceBinding, ...] = Field(min_length=1, max_length=32)
    source_world_revision: int = Field(ge=1)
    text: str = Field(min_length=1, max_length=4_096)
    # Optional ontology/search metadata.  ``text`` stays the exact
    # source-bound excerpt; this field only improves accessibility for
    # indirect cues and carries no additional factual authority.
    retrieval_text: str | None = Field(
        default=None,
        min_length=1,
        max_length=4_096,
        # This metadata did not exist in historical durable recall traces.
        # Keep an absent legacy field canonically identical to an explicit
        # default so replay does not change the immutable result hash.
        exclude_if=lambda value: value is None,
    )
    actor_ref: str = Field(min_length=1, max_length=256)
    subject_refs: tuple[str, ...] = Field(min_length=1, max_length=8)
    link_refs: tuple[str, ...] = Field(default=(), max_length=32)
    occurred_from: datetime
    occurred_to: datetime | None = None
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    status: Literal[
        "active",
        "historical",
        "superseded",
        "contradicted",
        "expired",
        "released",
    ] = "active"
    privacy_class: PrivacyClass
    authority: Literal[
        "world_fact",
        "dialogue_record",
        "defeasible_interpretation",
    ] = "world_fact"
    epistemic_scope: Literal[
        "world_fact",
        "character_prehistory",
        "counterpart_report_only",
        "companion_expression_record",
        "private_interpretation",
    ] | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
    )
    interpretation_scope: Literal[
        "current_revisable_understanding",
        "remembered_understanding_not_current_belief",
        "remembered_feeling_not_current_mood",
    ] | None = Field(default=None, exclude_if=lambda value: value is None)
    prehistory: PrehistoryMemoryReading | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    accepted_fact: FactRecallItem | HistoricalFactRecallItem | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    # Parse at the read seam: the full World projection types depend on
    # Recall audit schemas, so importing them here would form a cycle.
    settled_life_json: str | None = Field(
        default=None, max_length=32_000, exclude_if=lambda value: value is None,
    )
    source_window_start: int | None = Field(default=None, ge=0, exclude_if=lambda value: value is None)
    context_only: bool = Field(default=False, exclude_if=lambda value: value is False)
    speaker_ref: str | None = Field(
        default=None,
        min_length=1,
        max_length=256,
        exclude_if=lambda value: value is None,
    )

    @model_validator(mode="after")
    def source_and_time_are_closed(self) -> Self:
        for label, refs in (
            ("source refs", self.source_refs),
            ("subject refs", self.subject_refs),
            ("link refs", self.link_refs),
        ):
            if refs != tuple(sorted(set(refs))):
                raise ValueError(f"recall {label} must be sorted and unique")
        bindings = tuple(
            sorted(
                self.source_bindings,
                key=lambda item: (
                    item.source_kind,
                    item.authority_type,
                    item.ref,
                    item.source_world_revision,
                    item.immutable_hash,
                ),
            )
        )
        if self.source_bindings != bindings or len(
            {(item.source_kind, item.ref) for item in bindings}
        ) != len(bindings):
            raise ValueError("recall source bindings must be canonical and unique")
        if self.source_refs != tuple(sorted({item.ref for item in bindings})):
            raise ValueError("recall source refs must exactly match source bindings")
        if self.source_world_revision != max(item.source_world_revision for item in bindings):
            raise ValueError("recall source revision must match its authority closure")
        times = (
            self.occurred_from,
            self.occurred_to,
            self.valid_from,
            self.valid_to,
        )
        if any(
            value is not None and (value.tzinfo is None or value.utcoffset() is None)
            for value in times
        ):
            raise ValueError("recall document times must be timezone-aware")
        if self.occurred_to is not None and self.occurred_to < self.occurred_from:
            raise ValueError("recall occurrence interval is reversed")
        if (
            self.valid_from is not None
            and self.valid_to is not None
            and self.valid_to < self.valid_from
        ):
            raise ValueError("recall validity interval is reversed")
        if (self.memory_kind == "reflective") != (self.authority == "defeasible_interpretation"):
            raise ValueError("reflective recall must remain non-factual authority")
        if self.authority == "dialogue_record":
            if self.epistemic_scope not in {
                "counterpart_report_only",
                "companion_expression_record",
            }:
                raise ValueError("dialogue recall must retain its epistemic scope")
            if self.speaker_ref is None and self.source_item_ref.startswith("dialogue-episode:"):
                # A remembered exchange has two speakers, each labelled inside
                # its exact text ("他："/"我："); both must stay in scope, and
                # his part stays a report only.
                if self.actor_ref not in self.subject_refs or len(self.subject_refs) < 2:
                    raise ValueError("conversation episode must keep both speakers in scope")
                if self.epistemic_scope != "counterpart_report_only":
                    raise ValueError("conversation episode keeps counterpart statements report-only")
            elif self.speaker_ref is None:
                raise ValueError("dialogue recall must retain its speaker")
            elif self.speaker_ref not in self.subject_refs:
                raise ValueError("dialogue recall speaker must remain in subject scope")
            if self.speaker_ref is not None and (
                self.epistemic_scope == "counterpart_report_only"
                and self.speaker_ref == self.actor_ref
            ) or self.speaker_ref is not None and (
                self.epistemic_scope == "companion_expression_record"
                and self.speaker_ref != self.actor_ref
            ):
                raise ValueError("dialogue recall speaker contradicts its epistemic scope")
        elif self.speaker_ref is not None:
            raise ValueError("non-dialogue recall cannot declare a dialogue speaker")
        elif (
            self.authority == "world_fact"
            and self.epistemic_scope not in {None, "world_fact", "character_prehistory"}
        ) or (
            self.authority == "defeasible_interpretation"
            and self.epistemic_scope not in {None, "private_interpretation"}
        ):
            raise ValueError("recall authority and epistemic scope disagree")
        if self.interpretation_scope is not None and self.authority != "defeasible_interpretation":
            raise ValueError("interpretation lifecycle cannot confer factual authority")
        if (self.interpretation_scope == "current_revisable_understanding"
                and self.status != "active"):
            raise ValueError("archived understanding cannot be marked current")
        if (self.interpretation_scope == "remembered_understanding_not_current_belief"
                and self.status == "active"):
            raise ValueError("active understanding cannot be marked archived")
        if (self.epistemic_scope == "character_prehistory") != (self.prehistory is not None):
            raise ValueError("historical recall requires its separate prehistory scope")
        if self.context_only and (
            self.prehistory is None or self.source_window_start is not None
            or not self.source_item_ref.startswith("prehistory-record:")
            or ":window:" in self.source_item_ref or len(self.text) > 1024
        ):
            raise ValueError("context-only recall requires one bounded prehistory record")
        if self.prehistory is not None:
            scope = self.prehistory
            archive_proofs = {recall_source_binding(
                source_kind="committed_event", authority_type="CharacterPrehistoryArchiveAccepted",
                ref=scope.archive_event_ref, source_world_revision=scope.archive_world_revision,
                immutable_hash=scope.archive_payload_hash,
            )}
            archive_proofs.update(recall_source_binding(
                source_kind="committed_event", authority_type="CharacterPrehistoryArchiveAccepted",
                ref=member.authority.event_ref, source_world_revision=member.authority.world_revision,
                immutable_hash=member.authority.payload_hash,
            ) for member in scope.episodes)
            if scope.story is not None:
                archive_proofs.update(recall_source_binding(
                    source_kind="committed_event", authority_type="CharacterPrehistoryArchiveAccepted",
                    ref=edge.authority.event_ref, source_world_revision=edge.authority.world_revision,
                    immutable_hash=edge.authority.payload_hash,
                ) for edge in scope.story.relations if edge.authority is not None)
            if (
                self.actor_ref != scope.actor_ref
                or self.occurred_from != scope.occurred_from
                or self.occurred_to != scope.occurred_until
                or self.memory_kind != "episodic"
                or self.status != "active"
                or self.source_slice != "active_memory_candidates"
                or len(bindings) != len(archive_proofs) + 1
                or not any(item.authority_type == "CharacterPrehistoryRecordImported"
                           and item.source_kind == "committed_event" for item in bindings)
                or not archive_proofs <= set(bindings)
            ):
                raise ValueError("historical recall changed source ownership, interval or authority")
        if self.accepted_fact is not None:
            self._require_accepted_fact_closure()
        if (
            self.source_window_start is not None
            and self.settled_life_json is None
            and self.prehistory is None
        ):
            raise ValueError("recall window requires its exact retained source")
        if self.prehistory is not None and self.source_window_start is not None:
            if (
                len(self.text) > 480
                or not self.source_item_ref.endswith(
                    f":window:{self.source_window_start}"
                )
                or self.source_slice != "active_memory_candidates"
            ):
                raise ValueError("prehistory window identity or length is invalid")
        if self.settled_life_json is not None:
            from .recalled_life_source import validate_recalled_life
            validate_recalled_life(self)
        return self

    @property
    def settled_life(self):
        if self.settled_life_json is None:
            return None
        from .world_life_context import WorldLifeContextItem
        return WorldLifeContextItem.model_validate_json(self.settled_life_json)

    def _require_accepted_fact_closure(self) -> None:
        """Bind the optional exact Fact reading without promoting its Observation."""
        fact = self.accepted_fact
        assert fact is not None
        historical = isinstance(fact, HistoricalFactRecallItem)
        expected_ref = (
            f"{fact.fact_id}:historical:{fact.accepted_fact_world_revision}"
            if historical else fact.fact_id
        )
        if (
            self.memory_kind != "semantic"
            or self.source_slice != "relevant_facts"
            or self.authority != "world_fact"
            or self.effective_epistemic_scope != "world_fact"
            or self.prehistory is not None
            or self.source_item_ref != expected_ref
            or self.subject_refs != (fact.subject_ref,)
            or self.text != fact.source_excerpt[:1_024]
            or self.privacy_class != fact.privacy_class
            or self.occurred_from != fact.occurred_at
            or self.occurred_to is not None
            or self.valid_from != (fact.valid_from if historical else fact.updated_at)
            or self.valid_to != (fact.valid_to if historical else None)
            or self.status != ("superseded" if historical else "active")
            or fact.accepted_value_binding is None
        ):
            raise ValueError("accepted Fact recall changed source, subject, status or time scope")
        if any(value.tzinfo is None or value.utcoffset() is None for value in (
            fact.occurred_at, fact.committed_at, fact.updated_at,
        )) or fact.committed_at > fact.updated_at:
            raise ValueError("accepted Fact recall times are invalid")
        expected = {
            fact.accepted_fact_event_ref: (
                fact.accepted_fact_world_revision, fact.accepted_fact_payload_hash,
            ),
            fact.observation_event_ref: (
                fact.observation_world_revision, fact.observation_event_payload_hash,
            ),
        }
        actual = {
            item.ref: (item.source_world_revision, item.immutable_hash)
            for item in self.source_bindings if item.source_kind == "committed_event"
        }
        by_ref = {item.ref: item for item in self.source_bindings}
        if (
            len(self.source_bindings) != 2 or actual != expected
            or by_ref[fact.observation_event_ref].authority_type != "ObservationRecorded"
            or by_ref[fact.accepted_fact_event_ref].authority_type not in {
                "FactCommitted", "FactCommittedV2", "FactCorrected", "FactAuthorityEvent",
                "WorldStarted",
            }
            or (by_ref[fact.accepted_fact_event_ref].authority_type == "WorldStarted"
                and fact.accepted_fact_world_revision != 1)
        ):
            raise ValueError("accepted Fact recall differs from its bound authority events")
        resolve_observation_fact_value(
            binding=fact.accepted_value_binding, source_excerpt=fact.source_excerpt,
        )

    @property
    def effective_epistemic_scope(
        self,
    ) -> Literal[
        "world_fact",
        "character_prehistory",
        "counterpart_report_only",
        "companion_expression_record",
        "private_interpretation",
    ]:
        if self.epistemic_scope is not None:
            return self.epistemic_scope
        return (
            "private_interpretation"
            if self.authority == "defeasible_interpretation"
            else "world_fact"
        )



def is_conversation_episode(document) -> bool:
    return str(getattr(document, "source_item_ref", "")).startswith("dialogue-episode:")


def automatic_attention_eligible(document) -> bool:
    """Exclude setting-only records and single bubbles from automatic attention.

    These are corpus record forms, not semantic topic/behavior filters. Every
    document remains available to an explicit character-owned Recall.
    """
    text = (getattr(document, "retrieval_text", None) or document.text or "").strip()
    if text.startswith("environment;"):
        return False
    return not (document.source_slice == "recent_dialogue" and document.authority == "dialogue_record"
                and not is_conversation_episode(document))

class RecallQuery(FrozenModel):
    # Host-selected attention scope is part of the query/cache/audit identity.
    # Absence preserves historical queries and deliberate character searches.
    automatic_attention: Literal["lived-moment-recall.1"] | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    # ``query_text`` is the compact semantic attention cue used by the dense
    # lane. ``lexical_text`` optionally retains the exact inbound wording for
    # lexical matching; historical traces omit it and therefore keep the
    # legacy one-text behaviour and hash.
    query_text: str = Field(min_length=1, max_length=MAX_RECALL_QUERY_CHARACTERS)
    lexical_text: str | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_RECALL_QUERY_CHARACTERS,
        exclude_if=lambda value: value is None,
    )
    cursor: RecallCursor
    actor_ref: str = Field(min_length=1, max_length=256)
    subject_refs: tuple[str, ...] = Field(min_length=1, max_length=8)
    viewer_privacy_ceiling: PrivacyClass
    at: datetime
    episode_window: EpisodeWindowRequest | None = Field(default=None, exclude_if=lambda v: v is None,
        description="Read returned episode navigation: overview samples sources; detail follows process order with after_record_ref pagination.")
    story_window: StoryWindowRequest | None = Field(
        default=None, exclude_if=lambda value: value is None,
        description="Continue reading one exact retained story window using returned coordinates.",
    )
    knowledge_as_of: datetime | None = Field(
        default=None, exclude_if=lambda value: value is None,
        description="Read only structured prehistory fully known by this time; excludes unqualified legacy and live sources.",
    )
    occurred_from: datetime | None = None
    occurred_to: datetime | None = None
    link_refs: tuple[str, ...] = Field(default=(), max_length=32)
    memory_kinds: tuple[Literal["episodic", "semantic", "reflective"], ...] = ()
    include_historical: bool = False
    limit: int = Field(default=6, ge=1, le=12)
    accessibility_seed: str = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def query_is_canonical(self) -> Self:
        if self.story_window is not None and self.episode_window is not None:
            raise ValueError("choose either a record window or an episode window")
        if self.subject_refs != tuple(sorted(set(self.subject_refs))):
            raise ValueError("recall query subjects must be sorted and unique")
        if self.link_refs != tuple(sorted(set(self.link_refs))):
            raise ValueError("recall query links must be sorted and unique")
        if self.memory_kinds != tuple(sorted(set(self.memory_kinds))):
            raise ValueError("recall query kinds must be sorted and unique")
        for value in (self.at, self.occurred_from, self.occurred_to, self.knowledge_as_of):
            if value is not None and (value.tzinfo is None or value.utcoffset() is None):
                raise ValueError("recall query times must be timezone-aware")
        if (
            self.occurred_from is not None
            and self.occurred_to is not None
            and self.occurred_to < self.occurred_from
        ):
            raise ValueError("recall query occurrence interval is reversed")
        if self.knowledge_as_of is not None and self.knowledge_as_of > self.at:
            raise ValueError("knowledge perspective cannot exceed the pinned present")
        return self


class RecallHit(FrozenModel):
    document: RecallDocument
    match_channels: tuple[Literal["lexical", "dense", "temporal", "structured"], ...] = Field(
        min_length=1
    )
    score_bp: int = Field(ge=0, le=10_000)
    lexical_score_bp: int = Field(ge=0, le=10_000)
    dense_score_bp: int = Field(ge=0, le=10_000)
    question_focus_score_bp: int | None = Field(default=None, ge=0, le=10_000,
        exclude_if=lambda value: value is None)
    temporal_score_bp: int = Field(ge=0, le=10_000)
    structured_score_bp: int = Field(ge=0, le=10_000)
    accessibility_offset_bp: int = Field(ge=-500, le=500)


class RecallResult(FrozenModel):
    query_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    result_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    index_version: str = Field(min_length=1, max_length=256)
    embedding_version: str = Field(min_length=1, max_length=256)
    embedding_status: Literal["unknown", "used", "degraded"] = "unknown"
    embedding_failure_code: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
    )
    index_cursor: RecallCursor
    query: RecallQuery
    hits: tuple[RecallHit, ...]


class RecallSearchDiagnostic(FrozenModel):
    """Ephemeral stage trace for offline recall qualification.

    This is deliberately absent from durable recall receipts. It separates
    corpus presence, eligibility, match admission, initial ranking, and final
    selection without changing the production result or its authority.
    """

    corpus_document_ids: tuple[str, ...]
    eligible_document_ids: tuple[str, ...]
    matched_candidate_ids: tuple[str, ...]
    ranked_candidate_ids: tuple[str, ...]
    selected_document_ids: tuple[str, ...] = Field(max_length=12)
    ranked_scores_bp: tuple[int, ...]
    reading_budget_skips: tuple[str, ...] = ()
    result_budget_skips: tuple[str, ...] = ()
    context_document_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def stages_are_ordered_subsets(self) -> Self:
        if (
            len(set(self.corpus_document_ids)) != len(self.corpus_document_ids)
            or len(set(self.eligible_document_ids)) != len(self.eligible_document_ids)
            or len(set(self.matched_candidate_ids)) != len(self.matched_candidate_ids)
            or len(set(self.ranked_candidate_ids)) != len(self.ranked_candidate_ids)
            or len(set(self.selected_document_ids)) != len(self.selected_document_ids)
            or len(set(self.context_document_ids)) != len(self.context_document_ids)
            or not set(self.eligible_document_ids) <= set(self.corpus_document_ids)
            or not set(self.matched_candidate_ids) <= set(self.eligible_document_ids)
            or set(self.ranked_candidate_ids) != set(self.matched_candidate_ids)
            or not set(self.selected_document_ids) <= (set(self.ranked_candidate_ids) | set(self.context_document_ids))
            or not set(self.context_document_ids) <= (set(self.selected_document_ids) & set(self.eligible_document_ids))
            or len(self.ranked_scores_bp) != len(self.ranked_candidate_ids)
            or any(not 0 <= score <= 10_000 for score in self.ranked_scores_bp)
            or not set(self.reading_budget_skips) <= set(self.ranked_candidate_ids)
            or not set(self.result_budget_skips) <= set(self.ranked_candidate_ids)
        ):
            raise ValueError("recall diagnostic stages are inconsistent")
        return self


@lru_cache(maxsize=16384)
def _compact_story_document(document: RecallDocument) -> RecallDocument:
    if document.prehistory is None or document.prehistory.story is None:
        return document
    from .prehistory_story import compact_story_reading

    compacted_story = compact_story_reading(document.prehistory.story)
    if compacted_story is document.prehistory.story:
        return document
    return document.model_copy(
        update={
            "prehistory": document.prehistory.model_copy(
                update={"story": compacted_story}
            )
        }
    )


class RecallRebuildReport(FrozenModel):
    mode: Literal["noop", "cursor_only", "documents_changed"]
    document_count: int = Field(ge=0)
    sqlite_changes: int = Field(ge=0)


class RecallEmbedding(Protocol):
    version: str
    dimensions: int

    def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]: ...


class RecallEmbeddingUnavailable(RuntimeError):
    """Recoverable dense-provider outage; other recall channels remain valid."""


class FeatureHashRecallEmbedding:
    """Zero-network dense feature projection used until semantic vectors exist.

    This adapter is intentionally named for what it is: a deterministic dense
    projection of lexical features, not a semantic model.  Deployments may
    inject a real embedding adapter through ``RecallEmbedding`` without
    changing index, audit, replay, or authority contracts.
    """

    version = "feature-hash-ngram.1"
    dimensions = 256
    dense_match_threshold_bp = 5_500

    def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        vectors: list[tuple[float, ...]] = []
        for text in texts:
            values = [0.0] * self.dimensions
            for feature in _lexical_features(text):
                digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=16).digest()
                bucket = int.from_bytes(digest[:8], "big") % self.dimensions
                sign = 1.0 if digest[8] & 1 else -1.0
                values[bucket] += sign
            vectors.append(tuple(values))
        return tuple(vectors)


class RecallIndex(Protocol):
    def rebuild(
        self,
        *,
        cursor: RecallCursor,
        documents: tuple[RecallDocument, ...],
    ) -> RecallRebuildReport: ...

    def search(self, query: RecallQuery) -> RecallResult: ...

    def snapshot(self) -> "RecallIndexSnapshot": ...


class _RecallIndexCore:
    def __init__(self, *, embedding: RecallEmbedding, policy_version: str | None = None) -> None:
        if not embedding.version or not 1 <= embedding.dimensions <= 4_096:
            raise ValueError("recall embedding identity or dimensions are invalid")
        self._embedding = embedding
        self._dense_match_threshold_bp = int(getattr(embedding, "dense_match_threshold_bp", 5_500))
        if not 0 <= self._dense_match_threshold_bp <= 10_000:
            raise ValueError("recall dense match threshold is invalid")
        policy_version = RECALL_INDEX_POLICY_VERSION if policy_version is None else policy_version
        if not isinstance(policy_version, str) or policy_version not in {
            RECALL_INDEX_POLICY_VERSION, "world-v2-recall-index.hybrid.14", "world-v2-recall-index.hybrid.15", "world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20",
        }:
            raise ValueError("unknown recall search policy")
        self._index_version = f"{policy_version}+embedding:{embedding.version}"
        self._last_rebuild_embedding_failure: str | None = None

    @property
    def policy_version(self) -> str:
        return self._index_version.partition("+embedding:")[0]

    def _materialize(
        self,
        *,
        cursor: RecallCursor,
        documents: tuple[RecallDocument, ...],
    ) -> tuple[tuple[RecallDocument, tuple[float, ...]], ...]:
        ordered = tuple(sorted(documents, key=lambda item: item.document_id))
        if len({item.document_id for item in ordered}) != len(ordered):
            raise ValueError("recall document identity is duplicated")
        if any(item.source_world_revision > cursor.world_revision for item in ordered):
            raise ValueError("recall document is newer than the index cursor")
        searchable = tuple(item for item in ordered if not item.context_only)
        try:
            vectors = (self._embedding.embed(
                tuple(item.retrieval_text or item.text for item in searchable)
            ) if searchable else ())
        except RecallEmbeddingUnavailable as exc:
            vectors = tuple((0.0,) * self._embedding.dimensions for _ in searchable)
            self._last_rebuild_embedding_failure = str(exc)[:128] or "embedding_unavailable"
        else:
            self._last_rebuild_embedding_failure = None
        if len(vectors) != len(searchable):
            raise ValueError("recall embedding count does not match documents")
        normalized = tuple(self._normalize_vector(value) for value in vectors)
        by_id = {item.document_id: vector for item, vector in zip(searchable, normalized, strict=True)}
        empty_vector = (0.0,) * self._embedding.dimensions
        return tuple((item, by_id.get(item.document_id, empty_vector)) for item in ordered)

    def _prepare_search(self, query, rows):
        lexical_text = query.lexical_text or query.query_text
        eligible_rows = tuple((document, position) for position, (document, _) in enumerate(rows)
                              if self._eligible(document, query))
        if self.policy_version in {"world-v2-recall-index.hybrid.15", "world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20"} and query.story_window is None:
            eligible_rows = tuple(
                (_compact_story_document(document), vector)
                for document, vector in eligible_rows
            )
        search_rows = tuple(row for row in eligible_rows if not row[0].context_only)
        # Reuse pure lexical work inside this exact eligibility snapshot; no
        # cached authority, corpus frequency or ranking survives the query.
        features_by_id = {
            document.document_id: _lexical_features(document.retrieval_text or document.text)
            for document, _ in search_rows
        }
        lexical_scores = _corpus_lexical_scores(
            lexical_text, tuple(features_by_id[document.document_id] for document, _ in search_rows),
        )
        return _SearchBasis(eligible_rows, MappingProxyType(features_by_id), lexical_scores)

    def _search(
        self,
        *,
        query: RecallQuery,
        cursor: RecallCursor,
        rows: tuple[tuple[RecallDocument, tuple[float, ...]], ...],
        diagnostics: list[RecallSearchDiagnostic] | None = None,
        preparation=None,
    ) -> RecallResult:
        if query.episode_window is not None and self.policy_version not in {"world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20"}:
            raise ValueError("episode reading requires recall policy 17")
        if query.cursor != cursor:
            raise ValueError("recall query cursor does not match the sidecar cursor")
        embedding_failure = self._last_rebuild_embedding_failure
        query_texts = (query.query_text,)
        if (self.policy_version in {"world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20"}
                and query.lexical_text is not None and query.lexical_text != query.query_text
                and any(document.prehistory is not None for document, _ in rows)):
            # The broader attention cue can contain recent dialogue and
            # impressions. Keep the exact current question as a second dense
            # entry, without discarding the role's original retrieval cue.
            query_texts += (query.lexical_text,)
        try:
            embed_query = getattr(self._embedding, "embed_query", None)
            query_vector_values = (
                tuple(embed_query(text) for text in query_texts) if callable(embed_query)
                else self._embedding.embed(query_texts)
            )
        except RecallEmbeddingUnavailable as exc:
            query_vector_values = tuple((0.0,) * self._embedding.dimensions for _ in query_texts)
            embedding_failure = str(exc)[:128] or "embedding_unavailable"
        if len(query_vector_values) != len(query_texts):
            raise ValueError("recall query embedding count is invalid")
        query_vectors = tuple(self._normalize_vector(vector) for vector in query_vector_values)
        basis = (preparation.get(self, query, rows) if preparation is not None
                 else self._prepare_search(query, rows))
        lexical_text = query.lexical_text or query.query_text
        eligible_rows = tuple((document, rows[position][1]) for document, position in basis.eligible)
        search_rows = tuple(row for row in eligible_rows if not row[0].context_only)
        features_by_id = basis.features
        lexical_scores = basis.lexical_scores
        ranked: list[tuple[int, str, RecallHit]] = []
        question_focus_scores: dict[str, int] = {}
        matched_candidate_ids: list[str] = []
        for (document, vector), lexical in zip(search_rows, lexical_scores, strict=True):
            dense = max(0, min(10_000, round(_cosine(query_vectors[0], vector) * 10_000)))
            question_focus = None
            if self.policy_version in {"world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20"} and document.prehistory is not None:
                # Without a distinct current-question vector this is exactly
                # the same dot product and rounding as dense above.
                focus = dense if len(query_vectors) == 1 else max(
                    0, min(10_000, round(_cosine(query_vectors[-1], vector) * 10_000)),
                )
                question_focus = focus if focus >= self._dense_match_threshold_bp else 0
                if focus >= self._dense_match_threshold_bp:
                    question_focus_scores[document.document_id] = focus
            structured = (10_000 if query.story_window is not None or query.episode_window is not None
                          else _structured_score(query.link_refs, self._structured_refs(document)))
            temporal = _temporal_score(query, document)
            channels: list[Literal["lexical", "dense", "temporal", "structured"]] = []
            # A remembered entity can be a two-character island inside a
            # natural sentence ("新开的咖啡馆" recalling a prior coffee
            # reaction). Query-coverage thresholds discard exactly those
            # human-like associative cues as the surrounding message grows.
            # Any real normalized n-gram overlap may enter the bounded
            # candidate set; its small score still ranks below stronger
            # lexical, dense and structured matches.
            if lexical > 0:
                channels.append("lexical")
            if dense >= self._dense_match_threshold_bp or question_focus:
                channels.append("dense")
            if structured:
                channels.append("structured")
            # Time constrains and explains an otherwise matched recollection;
            # recency alone must never retrieve unrelated material.
            if temporal and (query.occurred_from is not None or query.occurred_to is not None):
                channels.append("temporal")
            if not any(channel in channels for channel in ("lexical", "dense", "structured")):
                continue
            accessibility = _accessibility_offset(
                seed=query.accessibility_seed,
                document_id=document.document_id,
            )
            # Keep raw dense similarity in the audit, but below-threshold
            # values are not evidence in the fused ranking. Apply the integer
            # accessibility draw after rounding so it remains exactly additive.
            score = max(
                0,
                min(
                    10_000,
                    round(
                        lexical * 0.35
                        + (dense * 0.35 if dense >= self._dense_match_threshold_bp else 0)
                        + structured * 0.20
                        + temporal * 0.10
                    ) + accessibility,
                ),
            )
            hit = RecallHit(
                document=document,
                match_channels=tuple(channels),
                score_bp=score,
                lexical_score_bp=lexical,
                dense_score_bp=dense,
                question_focus_score_bp=question_focus,
                temporal_score_bp=temporal,
                structured_score_bp=structured,
                accessibility_offset_bp=accessibility,
            )
            ranked.append((score, document.document_id, hit))
            matched_candidate_ids.append(document.document_id)
        ranked.sort(key=lambda item: (-item[0], item[1]))
        ranked_candidate_ids = tuple(document_id for _, document_id, _ in ranked)
        ranked_scores_bp = tuple(score for score, _, _ in ranked)
        selected: list[RecallHit] = []
        selected_reading_bytes = 0
        selected_result_bytes = 0
        reading_budget_skips: list[str] = []
        result_budget_skips: list[str] = []

        def add_if_within_budget(hit: RecallHit) -> bool:
            nonlocal selected_reading_bytes, selected_result_bytes
            hit = self._result_hit(hit)
            if len(selected) >= query.limit:
                return False
            # Canonical compact JSON is additive: each immutable item plus
            # one comma per prior item, then the exact wrapper bytes. Reuse
            # accepted-item sizes; preserve UTF-8, escaping and check order.
            reading_bytes = len(_canonical_json(
                interior_recall_item(hit.document, index_version=self._index_version)
            ).encode("utf-8"))
            if (len(b'{"items":[]}') + selected_reading_bytes + reading_bytes + len(selected)
                    > RECALL_MODEL_READING_MAX_BYTES):
                if diagnostics is not None:
                    reading_budget_skips.append(hit.document.document_id)
                return False
            result_bytes = len(_canonical_json(hit.model_dump(mode="json")).encode("utf-8"))
            if len(b'[]') + selected_result_bytes + result_bytes + len(selected) > RECALL_RESULT_MAX_BYTES:
                if diagnostics is not None:
                    result_budget_skips.append(hit.document.document_id)
                return False
            selected.append(hit)
            selected_reading_bytes += reading_bytes
            selected_result_bytes += result_bytes
            return True

        # The first result keeps the fused ranking. Subsequent candidates
        # should add independent query evidence rather than repeat the same
        # phrase through another source lane. Source/type diversity breaks
        # ties when cues are already covered (including semantic-only recall).
        # Eligibility and both byte budgets still apply before each selection.
        query_spans = _topical_lexical_feature_spans(lexical_text)
        groups_by_id = {
            hit.document.document_id: _matched_query_groups(
                query_spans, features_by_id[hit.document.document_id],
            ) for _, _, hit in ranked
        }
        covered_spans: list[tuple[int, int]] = []
        covered_terms: set[str] = set()
        seen_kinds: set[str] = set()
        seen_slices: set[str] = set()
        seen_subjects: set[str] = set()
        remaining = list(ranked)
        # A source-bound prehistory candidate in link_refs is an explicit
        # structured Recall seed. Keep its eligible scene inside the direct
        # top-k before diversity fills every slot with stronger unrelated
        # lexical/dense hits; the ordinary linked-story closure below then
        # expands only that scene's verified active neighbors.
        story_linked_anchor = next((
            entry
            for entry in remaining
            if entry[2].document.prehistory is not None
            and set(query.link_refs).intersection(self._structured_refs(entry[2].document))
        ), None)
        if story_linked_anchor is not None:
            remaining.remove(story_linked_anchor)
            remaining.insert(0, story_linked_anchor)
        dialogue_contrast_anchor = next((
            entry
            for entry in remaining
            if entry[2].document.source_item_ref.startswith("dialogue-episode:")
            and set(query.link_refs).intersection(self._structured_refs(entry[2].document))
        ), None)
        if dialogue_contrast_anchor is not None:
            remaining.remove(dialogue_contrast_anchor)
            remaining.insert(1 if story_linked_anchor is not None else 0, dialogue_contrast_anchor)
        # A matched attempt's newer settled result can disambiguate progress.
        # Join only exact owned Plan links among already eligible/matched rows;
        # no prose-based relation, changed time filter, or larger output budget.
        families = {}
        expanded_families = set()
        if self._index_version.partition("+embedding:")[0] in {
            "world-v2-recall-index.hybrid.11",
            "world-v2-recall-index.hybrid.12",
            "world-v2-recall-index.hybrid.13",
            "world-v2-recall-index.hybrid.14", "world-v2-recall-index.hybrid.15", "world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20",
        }:
            from .life_recall_windows import attempt_family
            families = {hit.document.document_id: attempt_family(hit.document)
                        for _, _, hit in ranked}

        def novelty(hit: RecallHit) -> tuple[int, int]:
            document = hit.document
            novel_groups = [
                terms for start, end, terms in groups_by_id[document.document_id]
                if not terms & covered_terms
                and not any(start < old_end and old_start < end for old_start, old_end in covered_spans)
            ]
            # Repeated wording does not create additional independent cues.
            cue_count = len(set(novel_groups))
            axes = (int(document.memory_kind not in seen_kinds)
                    + int(document.source_slice not in seen_slices)
                    + int(bool(set(document.subject_refs) - seen_subjects)))
            return cue_count, axes

        ordered_for_selection_count = -1
        while remaining and len(selected) < query.limit:
            if selected:
                # Rejecting an oversized hit changes neither novelty nor its
                # tie breakers. Removing a candidate preserves the remaining
                # order; family promotion below also pops the promoted item.
                # Reorder only when a newly accepted hit changes coverage.
                if ordered_for_selection_count != len(selected):
                    remaining.sort(key=lambda item: (
                        -novelty(item[2])[0],
                        -(item[0] + novelty(item[2])[1] * 100),
                        -novelty(item[2])[1],
                        -item[0],
                        item[1],
                    ))
                    if dialogue_contrast_anchor is not None and dialogue_contrast_anchor in remaining:
                        remaining.remove(dialogue_contrast_anchor)
                        remaining.insert(0, dialogue_contrast_anchor)
                    ordered_for_selection_count = len(selected)
                for anchor in selected:
                    family = families.get(anchor.document.document_id)
                    if family is None or family in expanded_families:
                        continue
                    expanded_families.add(family)
                    related = [item for item in remaining
                               if families.get(item[1]) == family
                               and item[2].document.occurred_from > anchor.document.occurred_from
                               and item[2].document.source_item_ref.endswith(":authorized_attempt_result")]
                    if not related:
                        continue
                    latest = max(related, key=lambda item: (
                        item[2].document.occurred_from, item[0], item[1],
                    ))
                    remaining.remove(latest)
                    remaining.insert(0, latest)
                    break
            _, _, hit = remaining.pop(0)
            if not add_if_within_budget(hit):
                continue
            document = hit.document
            seen_kinds.add(document.memory_kind)
            seen_slices.add(document.source_slice)
            seen_subjects.update(document.subject_refs)
            for start, end, terms in groups_by_id[document.document_id]:
                covered_spans.append((start, end))
                covered_terms.update(terms)
        hits = tuple(selected)
        if (query.include_historical
                and self._index_version.partition("+embedding:")[0] in {
                    "world-v2-recall-index.hybrid.13", "world-v2-recall-index.hybrid.14", "world-v2-recall-index.hybrid.15", "world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20"}):
            hits = self._add_linked_impression_context(
                hits=hits, eligible_rows=eligible_rows, query=query,
            )
        if hits and self.policy_version in {"world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20"}:
            from .scene_recall import select_scene_context
            hits = select_scene_context(hits=hits, ranked=ranked, eligible_rows=eligible_rows,
                query=query, index_version=self._index_version, question_focus_scores=question_focus_scores)
        elif hits and any(hit.document.prehistory is not None for hit in hits):
            hits = self._add_linked_prehistory_context(
                hits=hits,
                ranked=ranked,
                eligible_rows=eligible_rows,
                query=query,
            )
        if self.policy_version in {"world-v2-recall-index.hybrid.14", "world-v2-recall-index.hybrid.15", "world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20"}:
            hits = self._with_prehistory_parent_context(
                hits=hits, eligible_rows=eligible_rows,
            )
        if query.episode_window is not None:
            from .story_episode import select_episode_page
            hits = select_episode_page(eligible_rows=eligible_rows, ranked=ranked,
                request=query.episode_window, limit=query.limit, index_version=self._index_version)
        from .lived_story import expand_lived_story_hits
        hits = expand_lived_story_hits(hits=hits, eligible_rows=eligible_rows,
            query=query, index_version=self._index_version)
        # A byte-limited view can retain coordinates of another eligible
        # scene for a later pull. This never names a hidden/forgotten/future
        # endpoint, nor supplies its unpresented text as claim evidence.
        from .prehistory_memory_source import restrict_story_reading
        perspective = query.model_copy(update={"story_window": None})
        continuation_rows = (tuple((d, v) for d, v in rows if self._eligible(d, perspective))
                             if query.story_window is not None else eligible_rows)
        visible_records = {
            document.source_item_ref.split(":window:")[0] for document, _ in continuation_rows
            if document.prehistory is not None
        }
        def restrict_hit(hit):
            document = hit.document
            if document.prehistory is None or document.prehistory.story is None:
                return hit
            reading = restrict_story_reading(document.prehistory, visible_records)
            archive_refs = {reading.archive_event_ref, *(edge.authority.event_ref
                for edge in reading.story.relations if edge.authority is not None),
                *(m.authority.event_ref for m in reading.episodes)}
            bindings = tuple(b for b in document.source_bindings
                if b.authority_type != "CharacterPrehistoryArchiveAccepted" or b.ref in archive_refs)
            return hit.model_copy(update={"document": document.model_copy(update={
                "prehistory": reading, "source_bindings": bindings,
                "source_refs": tuple(sorted(b.ref for b in bindings)),
                "source_world_revision": max(b.source_world_revision for b in bindings),
            })})
        hits = tuple(restrict_hit(hit) for hit in hits)
        if diagnostics is not None:
            diagnostics.append(RecallSearchDiagnostic(
                corpus_document_ids=tuple(document.document_id for document, _ in rows),
                eligible_document_ids=tuple(document.document_id for document, _ in eligible_rows),
                matched_candidate_ids=tuple(matched_candidate_ids),
                ranked_candidate_ids=ranked_candidate_ids,
                selected_document_ids=tuple(hit.document.document_id for hit in hits),
                ranked_scores_bp=ranked_scores_bp,
                reading_budget_skips=tuple(reading_budget_skips),
                result_budget_skips=tuple(result_budget_skips),
                context_document_ids=tuple(
                    hit.document.document_id for hit in hits
                    if hit.document.document_id not in ranked_candidate_ids
                ),
            ))
        query_hash = recall_query_hash(
            index_version=self._index_version,
            query=query,
        )
        result_hash = recall_result_hash(
            query_hash=query_hash,
            cursor=cursor,
            hit_values=[item.model_dump(mode="json") for item in hits],
        )
        return RecallResult(
            query_hash=query_hash,
            result_hash=result_hash,
            index_version=self._index_version,
            embedding_version=self._embedding.version,
            embedding_status=("degraded" if embedding_failure is not None else "used"),
            embedding_failure_code=embedding_failure,
            index_cursor=cursor,
            query=query,
            hits=hits,
        )

    @staticmethod
    def _add_linked_impression_context(
        *,
        hits: tuple[RecallHit, ...],
        eligible_rows: tuple[tuple[RecallDocument, tuple[float, ...]], ...],
        query: RecallQuery,
    ) -> tuple[RecallHit, ...]:
        """Pair a remembered belief with its source-linked later understanding.

        This is read-only association over accepted impression-source evidence. It
        does not reactivate an impression or infer a personality from prose.
        Every endpoint already passed actor, privacy, time and status filters.
        """
        if not hits or query.limit < 2:
            return hits
        documents = {
            document.source_item_ref: document for document, _ in eligible_rows
            if document.source_slice == "private_impressions"
            and document.authority == "defeasible_interpretation"
        }
        neighbors: dict[str, set[str]] = {}
        for key, document in documents.items():
            for ref in document.link_refs:
                prefix = next((p for p in ("private-impression:", "understanding-history:") if ref.startswith(p)), None)
                if prefix is None:
                    continue
                predecessor = ref.removeprefix(prefix)
                if (predecessor == key
                        or predecessor not in documents):
                    continue
                neighbors.setdefault(key, set()).add(predecessor)
                neighbors.setdefault(predecessor, set()).add(key)
        anchor = next((hit for hit in hits
                       if hit.document.source_item_ref in neighbors), None)
        if anchor is None:
            return hits
        visited = {anchor.document.source_item_ref}
        frontier = list(visited)
        while frontier:
            key = frontier.pop()
            for neighbor in sorted(neighbors.get(key, ())):
                if neighbor not in visited:
                    visited.add(neighbor)
                    frontier.append(neighbor)
        # World revision gives the actual acceptance order. first_seen is
        # deliberately inherited across consolidate, so it is not that clock.
        endpoints = sorted((documents[key] for key in visited), key=lambda d: (
            d.status in {"active", "released"}, d.source_world_revision, d.document_id,
        ), reverse=True)
        expanded: list[RecallHit] = []
        seen: set[str] = set()

        def add(hit: RecallHit) -> None:
            if hit.document.document_id in seen or len(expanded) >= min(query.limit, 6):
                return
            proposed = (*expanded, hit)
            reading_size = len(_canonical_json({"items": [
                interior_recall_item(item.document, index_version=RECALL_INDEX_POLICY_VERSION)
                for item in proposed
            ]}).encode("utf-8"))
            result_size = len(_canonical_json([
                item.model_dump(mode="json") for item in proposed
            ]).encode("utf-8"))
            if reading_size > RECALL_MODEL_READING_MAX_BYTES or result_size > RECALL_RESULT_MAX_BYTES:
                return
            expanded.append(hit)
            seen.add(hit.document.document_id)

        add(anchor)
        for document in endpoints[:1]:
            add(RecallHit(
                document=document, match_channels=("structured",), score_bp=0,
                lexical_score_bp=0, dense_score_bp=0, temporal_score_bp=0,
                structured_score_bp=10_000, accessibility_offset_bp=0,
            ))
        for hit in hits:
            add(hit)
        return tuple(expanded) if expanded else hits

    def _structured_refs(self, document: RecallDocument) -> tuple[str, ...]:
        return structured_recall_refs(document, policy_version=self.policy_version)

    def _result_hit(self, hit: RecallHit) -> RecallHit:
        if self.policy_version in {"world-v2-recall-index.hybrid.15", "world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20"} and hit.document.prehistory is not None:
            return hit.model_copy(update={"document": hit.document.model_copy(update={"retrieval_text": None})})
        return hit

    def _with_prehistory_parent_context(self, *, hits, eligible_rows):
        """Keep search order/scores; use an eligible complete record if it fits."""
        expanded = list(hits)
        selected_ids = {hit.document.document_id for hit in hits}
        # The already-qualified linked-story result can use its existing
        # larger envelope. Parent substitution inherits that envelope; it
        # never upgrades an ordinary result into a story-budget request.
        reading_size = len(_canonical_json({"items": [interior_recall_item(
            hit.document, index_version=self._index_version,
        ) for hit in hits]}).encode())
        result_size = len(_canonical_json([hit.model_dump(mode="json") for hit in hits]).encode())
        story_budget = reading_size > RECALL_MODEL_READING_MAX_BYTES or result_size > RECALL_RESULT_MAX_BYTES
        reading_budget = RECALL_STORY_MODEL_READING_MAX_BYTES if story_budget else RECALL_MODEL_READING_MAX_BYTES
        result_budget = RECALL_STORY_RESULT_MAX_BYTES if story_budget else RECALL_RESULT_MAX_BYTES
        # Spend optional completion bytes on the strongest direct query
        # evidence first, without changing the returned match order/scores.
        for index, hit in sorted(enumerate(hits), key=lambda entry: (
            -entry[1].lexical_score_bp, -entry[1].dense_score_bp, entry[0],
        )):
            child = hit.document
            if child.prehistory is None or child.source_window_start is None:
                continue
            parent = next((d for d, _ in eligible_rows if d.context_only
                and d.prehistory == child.prehistory and d.actor_ref == child.actor_ref
                and d.source_bindings == child.source_bindings
                and d.text[child.source_window_start:child.source_window_start + len(child.text)] == child.text), None)
            if parent is None:
                continue
            if parent.document_id in selected_ids:
                continue
            replacement = self._result_hit(hit.model_copy(update={"document": parent}))
            candidate = (*expanded[:index], replacement, *expanded[index + 1:])
            if (len(_canonical_json({"items": [interior_recall_item(
                item.document, index_version=self._index_version,
            ) for item in candidate]}).encode()) > reading_budget
                or len(_canonical_json([item.model_dump(mode="json") for item in candidate]).encode()) > result_budget):
                continue
            expanded[index] = replacement
            selected_ids.add(parent.document_id)
        return tuple(expanded)

    def _add_linked_prehistory_context(
        self, *,
        hits: tuple[RecallHit, ...],
        ranked: list[tuple[int, str, RecallHit]],
        eligible_rows: tuple[tuple[RecallDocument, tuple[float, ...]], ...],
        query: RecallQuery,
    ) -> tuple[RecallHit, ...]:
        """Include a bounded closure of explicitly linked, still eligible scenes.

        The accepted record graph is only a recall aid. Every added document
        must already exist in this actor's active-memory index and pass the
        same query time/privacy/status filters. The source's own accepted
        import and archive bindings stay on the document, so linked material
        cannot borrow the authority of the scene that happened to retrieve it.
        A bounded graph walk lets a selected memory carry the later parts of
        its reviewed story instead of stopping at its first one-hop neighbor.
        """
        # ``query.limit`` bounds semantic/lexical matches before this seam.
        # Once one linked prehistory story is selected, allow its bounded
        # source-closed context to reach the audit contract's six-hit ceiling.
        hit_limit = 6  # RecallAuditTrace currently allows six.

        def record_ref(document: RecallDocument) -> str | None:
            if document.prehistory is None:
                return None
            return document.source_item_ref.split(":window:", 1)[0]

        documents_by_record: dict[str, list[RecallDocument]] = {}
        neighbor_ids: dict[str, set[str]] = {}
        for document, _vector in eligible_rows:
            if document.context_only:
                continue
            current = record_ref(document)
            if current is None:
                continue
            documents_by_record.setdefault(current, []).append(document)
            for related in document.prehistory.related_record_refs:
                if related == current:
                    continue
                # Relationships are recall associations, not necessarily a
                # directed causal edge, so either endpoint can expose it.
                neighbor_ids.setdefault(current, set()).add(related)
                neighbor_ids.setdefault(related, set()).add(current)

        eligible_relations = {
            source: tuple(sorted(target for target in targets if target in documents_by_record))
            for source, targets in neighbor_ids.items()
        }
        if not any(record_ref(hit.document) in eligible_relations for hit in hits):
            return hits

        ranked_hits = {document_id: hit for _score, document_id, hit in ranked}
        ranked_position = {document_id: position for position, (_score, document_id, _hit) in enumerate(ranked)}

        def midpoint(document: RecallDocument) -> float:
            return (
                document.occurred_from.timestamp()
                + (document.occurred_to or document.occurred_from).timestamp()
            ) / 2

        def linked_hit(record_id: str) -> RecallHit:
            target_docs = documents_by_record[record_id]
            matched = [
                ranked_hits[item.document_id]
                for item in target_docs
                if item.document_id in ranked_hits
            ]
            if matched:
                matched.sort(key=lambda item: (
                    ranked_position[item.document.document_id],
                    item.document.document_id,
                ))
                return matched[0]

            # If no window independently matched, begin at the record opening.
            # Another Recall query can still locate its later windows.
            first_window = min(
                target_docs,
                key=lambda item: (
                    item.source_window_start if item.source_window_start is not None else -1,
                    item.document_id,
                ),
            )
            return RecallHit(
                document=first_window,
                match_channels=("structured",),
                score_bp=0,
                lexical_score_bp=0,
                dense_score_bp=0,
                temporal_score_bp=0,
                structured_score_bp=10_000,
                accessibility_offset_bp=0,
            )

        # A directly matched, reviewed prehistory scene is one story entry,
        # not the whole story. Reserve the bounded Recall context for its
        # eligible connected scene graph before filling remaining slots with
        # less specific direct matches from other lanes.
        story_anchor = next((
            hit for hit in hits
            if (anchor_ref := record_ref(hit.document)) is not None
            and eligible_relations.get(anchor_ref)
        ), None)
        if story_anchor is None:
            return hits

        expanded: list[RecallHit] = []

        def add_within_budget(hit: RecallHit) -> bool:
            hit = self._result_hit(hit)
            if len(expanded) >= hit_limit:
                return False
            candidate = (*expanded, hit)
            reading_size = len(_canonical_json({"items": [
                interior_recall_item(item.document, index_version=(self._index_version
                    if self.policy_version in {"world-v2-recall-index.hybrid.15", "world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20"} else "world-v2-recall-index.hybrid.12"))
                for item in candidate
            ]}).encode("utf-8"))
            result_size = len(_canonical_json([
                item.model_dump(mode="json") for item in candidate
            ]).encode("utf-8"))
            if (
                reading_size > RECALL_STORY_MODEL_READING_MAX_BYTES
                or result_size > RECALL_STORY_RESULT_MAX_BYTES
            ):
                return False
            expanded.append(hit)
            return True

        anchor_ref = record_ref(story_anchor.document)
        if anchor_ref is None or not add_within_budget(story_anchor):
            return hits
        queue: list[tuple[str, RecallHit]] = [(anchor_ref, story_anchor)]
        seen_records = {anchor_ref}
        additions = 0
        while queue and len(expanded) < hit_limit:
            anchor_ref, anchor_hit = queue.pop(0)
            anchor_time = midpoint(anchor_hit.document)

            def temporal_distance(record_id: str) -> tuple[float, int, str]:
                target_docs = documents_by_record[record_id]
                distance = min(abs(midpoint(item) - anchor_time) for item in target_docs)
                rank = min(
                    (ranked_position.get(item.document_id, len(ranked)) for item in target_docs),
                    default=len(ranked),
                )
                return distance, rank, record_id

            for target_ref in sorted(eligible_relations.get(anchor_ref, ()), key=temporal_distance):
                if target_ref in seen_records:
                    continue
                seen_records.add(target_ref)
                target_hit = linked_hit(target_ref)
                if not add_within_budget(target_hit):
                    # Adding more material can only reduce the remaining byte
                    # budget, so do not retry this target through another edge.
                    continue
                additions += 1
                queue.append((target_ref, target_hit))
                if len(expanded) >= hit_limit:
                    break

        if additions == 0:
            return hits

        story_record_ids = {
            ref for item in expanded if (ref := record_ref(item.document)) is not None
        }
        story_document_ids = {item.document.document_id for item in expanded}
        for hit in hits:
            if len(expanded) >= hit_limit:
                break
            hit_ref = record_ref(hit.document)
            if hit.document.document_id in story_document_ids or hit_ref in story_record_ids:
                continue
            if add_within_budget(hit):
                story_document_ids.add(hit.document.document_id)
        return tuple(expanded)

    def _normalize_vector(self, value: tuple[float, ...]) -> tuple[float, ...]:
        if len(value) != self._embedding.dimensions:
            raise ValueError("recall embedding dimensions do not match the adapter")
        if any(not isinstance(item, (int, float)) or not math.isfinite(item) for item in value):
            raise ValueError("recall embedding contains a non-finite value")
        values = tuple(float(item) for item in value)
        # Keep cheap local feature hashes from evicting the large BGE vectors.
        normalize = _unit_vector if len(values) >= 512 else _unit_vector.__wrapped__
        return normalize(values)

    @staticmethod
    def _eligible(document: RecallDocument, query: RecallQuery) -> bool:
        if query.automatic_attention is not None and not automatic_attention_eligible(document):
            return False
        if document.actor_ref != query.actor_ref:
            return False
        if query.episode_window is not None and (document.prehistory is None or not any(
                m.episode_ref == query.episode_window.episode_ref for m in document.prehistory.episodes)):
            return False
        story = document.prehistory.story if document.prehistory is not None else None
        if query.knowledge_as_of is not None:
            # A broad acquisition interval is definitely available only at its
            # upper bound. Current thoughts/live facts lack historical knowledge
            # provenance and cannot fill this restricted historical perspective.
            if story is None or story.known_until > query.knowledge_as_of:
                return False
        if story is not None and story.known_until > query.at:
            return False
        if query.story_window is not None:
            requested = query.story_window
            if (document.prehistory is None or document.context_only
                    or document.source_item_ref.split(":window:")[0] != requested.record_ref
                    or (document.source_window_start or 0) != requested.start):
                return False
        if not set(document.subject_refs) & set(query.subject_refs):
            return False
        if _PRIVACY_RANK[document.privacy_class] > _PRIVACY_RANK[query.viewer_privacy_ceiling]:
            return False
        if query.memory_kinds and document.memory_kind not in query.memory_kinds:
            return False
        if not query.include_historical and document.status not in {"active", "released"}:
            return False
        if (
            document.valid_from is not None
            and query.at < document.valid_from
            and not query.include_historical
        ):
            return False
        if (
            document.valid_to is not None
            and query.at >= document.valid_to
            and not query.include_historical
        ):
            return False
        if query.occurred_from is not None or query.occurred_to is not None:
            if not any(
                (query.occurred_from is None or end >= query.occurred_from)
                and (query.occurred_to is None or start <= query.occurred_to)
                for start, end in _occurrence_intervals(document)
            ):
                return False
        return True


@dataclass(frozen=True)
class _SearchBasis:
    eligible: tuple
    features: dict
    lexical_scores: tuple[int, ...]


class _SharedSearchPreparation:
    """At most four exact queries over one immutable document generation.

    No provider work runs while this lock is held. Semantic and local lanes
    keep separate vectors/results; only their common read computation is shared.
    """
    def __init__(self, documents):
        self.documents = documents
        self._cacheable = None
        self._entries = OrderedDict()
        self._lock = threading.RLock()

    def get(self, core, query, rows):
        if (len(rows) != len(self.documents)
                or any(document is not original for (document, _), original in zip(rows, self.documents))):
            raise ValueError("shared recall preparation requires identical document objects")
        key = (core.policy_version, getattr(core._eligible, "__func__", core._eligible),
               getattr(core._prepare_search, "__func__", core._prepare_search), query.model_dump_json())
        with self._lock:
            if self._cacheable is None:
                self._cacheable = all(immutable_material(d) for d in self.documents)
            if not self._cacheable or not immutable_material(query):
                return core._prepare_search(query, rows)
            if key not in self._entries:
                self._entries[key] = core._prepare_search(query, rows)
                while len(self._entries) > 4:
                    self._entries.popitem(last=False)
            self._entries.move_to_end(key)
            return self._entries[key]


class RecallIndexSnapshot:
    """Immutable process-local search view for one exact ledger cursor."""

    __slots__ = ("_core", "_cursor", "_rows", "_preparation")

    def __init__(
        self,
        *,
        core: _RecallIndexCore,
        cursor: RecallCursor,
        rows: tuple[tuple[RecallDocument, tuple[float, ...]], ...],
        _preparation=None,
    ) -> None:
        self._core = core
        self._cursor = cursor
        self._rows = rows
        self._preparation = _preparation or _SharedSearchPreparation(tuple(d for d, _ in rows))

    @property
    def policy_version(self) -> str:
        return self._core.policy_version

    @property
    def cursor(self) -> RecallCursor:
        return self._cursor

    @property
    def documents(self) -> tuple[RecallDocument, ...]:
        return tuple(document for document, _ in self._rows)

    def search(self, query: RecallQuery) -> RecallResult:
        return self._core._search(
            query=query,
            cursor=self._cursor,
            rows=self._rows, preparation=self._preparation,
        )

    def restrict_document_ids(self, document_ids: frozenset[str]) -> "RecallIndexSnapshot":
        """Search a narrower authorized corpus before ranking and byte limits.

        Keep the same pin, vectors and search policy. Query-level actor, time
        and privacy checks still apply; this cannot grant document authority.
        """
        return RecallIndexSnapshot(core=self._core, cursor=self.cursor,
            rows=tuple(row for row in self._rows if row[0].document_id in document_ids))

    def with_query_embedding(self, embedding: RecallEmbedding) -> "RecallIndexSnapshot":
        """Reuse immutable document rows with a query-only embedding adapter."""
        if embedding.dimensions != self._core._embedding.dimensions:
            raise ValueError("query embedding dimensions differ from prepared index")
        return RecallIndexSnapshot(
            core=_RecallIndexCore(embedding=embedding, policy_version=self.policy_version),
            cursor=self.cursor, rows=self._rows, _preparation=self._preparation,
        )

    def search_with_diagnostics(
        self, query: RecallQuery,
    ) -> tuple[RecallResult, RecallSearchDiagnostic]:
        """Run the exact search with an in-memory, non-replayable stage trace."""
        diagnostic: list[RecallSearchDiagnostic] = []
        result = self._core._search(
            query=query,
            cursor=self._cursor,
            rows=self._rows,
            diagnostics=diagnostic, preparation=self._preparation,
        )
        if len(diagnostic) != 1:
            raise RuntimeError("recall diagnostic capture did not produce one stage trace")
        return result, diagnostic[0]


class IncrementalSemanticRecallIndex:
    """Prepared semantic rows over exact, freshly authorized Context snapshots.

    Reuses arithmetic and text vectors only. Membership, metadata and source
    bindings always come from the supplied immutable snapshot. The persistent
    embedding adapter owns restart recovery, budget and provider identity.
    """

    def __init__(self, embedding: RecallEmbedding) -> None:
        self._embedding = embedding
        self._identity = (embedding.version, embedding.dimensions)
        self._closing = threading.Event()
        self._guard = threading.RLock()
        self._vectors: OrderedDict[str, tuple[float, ...]] = OrderedDict()
        self._snapshots: OrderedDict[RecallIndexSnapshot, RecallIndexSnapshot] = OrderedDict()
        self._prepared = 0
        self._reused = 0
        self._last_report: dict[str, object] = {"status": "unprepared"}

    def close(self) -> None:
        """Stop after the in-flight provider batch; its owner joins active calls."""
        self._closing.set()

    def health(self) -> dict[str, object]:
        # Reports are replaced atomically, never mutated after publication.
        # Monitoring must not acquire the provider/normalization lock.
        return {**self._last_report, "prepared_snapshots": self._prepared,
                "reused_snapshots": self._reused,
                "resident_vectors": len(self._vectors)}

    def _check_open(self) -> None:
        if self._closing.is_set():
            raise RecallEmbeddingUnavailable("semantic_index_closed")

    def prepare(
        self, snapshot: RecallIndexSnapshot, *, query_texts: tuple[str, ...] = (),
    ) -> tuple[RecallIndexSnapshot, tuple[tuple[float, ...], ...]]:
        with self._guard:
            self._check_open()
            if self._identity != (self._embedding.version, self._embedding.dimensions):
                raise ValueError("semantic adapter identity changed; construct a new index")
            prepared = self._snapshots.get(snapshot)
            documents = snapshot.documents
            texts = tuple(dict.fromkeys(d.retrieval_text or d.text for d in documents
                                        if not d.context_only))
            missing = tuple(t for t in texts if t not in self._vectors) if prepared is None else ()
            # Bounded batches persist completed progress in SQLite even if a
            # later batch fails. Cold small queries still use one round-trip.
            core = _RecallIndexCore(embedding=self._embedding, policy_version=snapshot.policy_version)
            self._last_report = {"status": "preparing", "cursor": snapshot.cursor.model_dump(),
                                 "documents": len(documents), "pending_texts": len(missing)}
            try:
                remaining = missing
                while len(remaining) > 64:
                    self._check_open()
                    batch, remaining = remaining[:64], remaining[64:]
                    values = self._embedding.embed(batch)
                    if len(values) != len(batch):
                        raise ValueError("semantic preparation vector count mismatch")
                    normalized = tuple(core._normalize_vector(v) for v in values)
                    self._vectors.update(zip(batch, normalized, strict=True))
                self._check_open()
                batch = (*remaining, *query_texts)
                values = self._embedding.embed(batch) if batch else ()
                if len(values) != len(batch):
                    raise ValueError("semantic preparation vector count mismatch")
                normalized = tuple(core._normalize_vector(v) for v in values[:len(remaining)])
                self._vectors.update(zip(remaining, normalized, strict=True))
                query_vectors = tuple(values[len(remaining):])
                self._check_open()
                # Validate queries too, without changing their precision before
                # the existing balanced-attention normalization is applied.
                for v in query_vectors:
                    core._normalize_vector(v)
                if prepared is None:
                    empty = (0.0,) * self._embedding.dimensions
                    rows = tuple((d, empty if d.context_only else self._vectors[d.retrieval_text or d.text])
                                 for d in sorted(documents, key=lambda d: d.document_id))
                    prepared = RecallIndexSnapshot(core=core, cursor=snapshot.cursor, rows=rows,
                                                   _preparation=snapshot._preparation)
                    self._snapshots[snapshot] = prepared
                    self._prepared += 1
                    while len(self._snapshots) > 16:
                        self._snapshots.popitem(last=False)
                else:
                    self._snapshots.move_to_end(snapshot)
                    self._reused += 1
                self._last_report = {"status": "ready", "cursor": snapshot.cursor.model_dump(),
                    "documents": len(documents), "unique_texts": len(texts),
                    "prepared_texts": len(missing), "reused_texts": len(texts) - len(missing),
                    "embedding_version": self._embedding.version, "failure_code": None}
                return prepared, query_vectors
            except Exception as exc:
                self._last_report = {"status": "degraded", "cursor": snapshot.cursor.model_dump(),
                    "documents": len(documents), "failure_code": (str(exc)[:128]
                    if isinstance(exc, RecallEmbeddingUnavailable) else type(exc).__name__)}
                raise
            finally:
                # Bound cache memory independently of model dimension while
                # keeping at least the active corpus resident so consecutive
                # turns do not FIFO-evict and re-embed hundreds of unchanged
                # documents.
                limit = min(
                    16384,
                    max(
                        4096,
                        len(texts) + 512,
                        256_000_000 // (32 * self._embedding.dimensions),
                    ),
                )
                while len(self._vectors) > limit:
                    self._vectors.popitem(last=False)


class InMemoryRecallIndex(_RecallIndexCore):
    def __init__(self, *, embedding: RecallEmbedding, policy_version: str | None = None) -> None:
        super().__init__(embedding=embedding, policy_version=policy_version)
        self._cursor: RecallCursor | None = None
        self._rows: tuple[tuple[RecallDocument, tuple[float, ...]], ...] = ()

    def rebuild(
        self,
        *,
        cursor: RecallCursor,
        documents: tuple[RecallDocument, ...],
    ) -> RecallRebuildReport:
        materialized = self._materialize(cursor=cursor, documents=documents)
        mode: Literal["noop", "cursor_only", "documents_changed"]
        if self._cursor == cursor and self._rows == materialized:
            mode = "noop"
        elif self._rows == materialized:
            mode = "cursor_only"
        else:
            mode = "documents_changed"
        self._rows = materialized
        self._cursor = cursor
        return RecallRebuildReport(
            mode=mode,
            document_count=len(materialized),
            sqlite_changes=0,
        )

    def search(self, query: RecallQuery) -> RecallResult:
        if self._cursor is None:
            raise ValueError("recall index has not been built")
        return self._search(query=query, cursor=self._cursor, rows=self._rows)

    def snapshot(self) -> RecallIndexSnapshot:
        if self._cursor is None:
            raise ValueError("recall index has not been built")
        return RecallIndexSnapshot(
            core=self,
            cursor=self._cursor,
            rows=self._rows,
        )


@dataclass(frozen=True)
class _StoredRecallRow:
    document_json: str
    vector: tuple[float, ...]
    vector_json: str
    origin: RecallDocument | None = None
    document: RecallDocument | None = None


class SQLiteRecallIndex(_RecallIndexCore):
    """Disposable SQLite adapter; deleting its rows loses no World authority."""

    def __init__(
        self,
        *,
        path: str | Path,
        world_id: str,
        embedding: RecallEmbedding,
        policy_version: str | None = None,
    ) -> None:
        super().__init__(embedding=embedding, policy_version=policy_version)
        if not world_id:
            raise ValueError("SQLite recall index requires a world")
        self._guard = threading.RLock()
        self._prepared_generation = None
        self._prepared_rows = {}
        self._prepared_snapshot = None
        self._world_id = world_id
        self._path = str(path)
        self._write_lock = sqlite_write_lock(self._path)
        self._connection = sqlite3.connect(
            self._path,
            isolation_level=None,
            check_same_thread=False,
        )
        with self._write_lock:
            configure_shared_sqlite_connection(self._connection)
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS world_v2_recall_index_heads (
                    world_id TEXT PRIMARY KEY,
                    world_revision INTEGER NOT NULL,
                    deliberation_revision INTEGER NOT NULL,
                    ledger_sequence INTEGER NOT NULL,
                    index_version TEXT NOT NULL,
                    document_set_hash TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS world_v2_recall_documents (
                    world_id TEXT NOT NULL,
                    document_id TEXT NOT NULL,
                    document_json TEXT NOT NULL,
                    embedding_json TEXT NOT NULL,
                    memory_kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    privacy_rank INTEGER NOT NULL,
                    occurred_from TEXT NOT NULL,
                    occurred_to TEXT,
                    PRIMARY KEY (world_id, document_id)
                );
                CREATE INDEX IF NOT EXISTS world_v2_recall_document_filter
                ON world_v2_recall_documents(
                    world_id, status, memory_kind, privacy_rank, occurred_from
                );
                """
            )

            self._install_generation_tracking()

    def _install_generation_tracking(self):
        # Derived-table revisions change only when this index changes. A World
        # append on another connection is not reason to reload unchanged rows.
        self._connection.execute("""CREATE TABLE IF NOT EXISTS world_v2_recall_generations (
            world_id TEXT PRIMARY KEY, revision INTEGER NOT NULL)""")
        for table in ("world_v2_recall_documents", "world_v2_recall_index_heads"):
            for operation, row in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
                extra = ("""INSERT INTO world_v2_recall_generations VALUES (OLD.world_id, 1)
                    ON CONFLICT(world_id) DO UPDATE SET revision=revision+1;"""
                    if operation == "UPDATE" else "")
                # UPDATE increments twice (old/new). This also tracks a moved
                # world_id without relying on cooperative external writers.
                self._connection.execute(f"""CREATE TRIGGER IF NOT EXISTS
                    {table}_generation_{operation.lower()} AFTER {operation} ON {table}
                    BEGIN
                        INSERT INTO world_v2_recall_generations VALUES ({row}.world_id, 1)
                        ON CONFLICT(world_id) DO UPDATE SET revision=revision+1;
                        {extra}
                    END""")

    def _generation(self):
        row = self._connection.execute(
            "SELECT revision FROM world_v2_recall_generations WHERE world_id=?", (self._world_id,),
        ).fetchone()
        return int(row[0]) if row else 0

    def _read_current(self):
        # Stamp, head and cold rows belong to ONE short SQLite read snapshot.
        self._connection.execute("BEGIN")
        try:
            generation = self._generation()
            head = self._connection.execute(
                """SELECT world_revision, deliberation_revision, ledger_sequence,
                          index_version, document_set_hash
                   FROM world_v2_recall_index_heads WHERE world_id=?""", (self._world_id,),
            ).fetchone()
            reusable = {}
            if head is not None and str(head[3]) == self._index_version:
                if self._prepared_generation == generation:
                    reusable = self._prepared_rows
                else:
                    reusable = {
                        str(document_id): _StoredRecallRow(
                            str(document_json), _decode_snapshot_vector(str(embedding_json)),
                            str(embedding_json),
                        )
                        for document_id, document_json, embedding_json in self._connection.execute(
                            """SELECT document_id, document_json, embedding_json
                               FROM world_v2_recall_documents WHERE world_id=?""", (self._world_id,),
                        ).fetchall()
                    }
            self._connection.execute("COMMIT")
            return generation, head, reusable
        except BaseException:
            self._connection.execute("ROLLBACK")
            raise

    def _publish_prepared(self, generation, entries, cursor):
        rows = tuple((entry.document or _decode_snapshot_document(entry.document_json), entry.vector)
                     for _, entry in sorted(entries.items()))
        snapshot = RecallIndexSnapshot(core=self, cursor=cursor, rows=rows)
        # Cache capacity never truncates source coverage; a large corpus keeps
        # the complete snapshot and takes the ordinary cold preparation path.
        size = sum(len(e.document_json.encode()) + len(e.vector_json.encode())
                   + 32 * len(e.vector) for e in entries.values())
        if len(entries) <= 16384 and size <= 64 * 1024 * 1024:
            self._prepared_rows = entries
            self._prepared_generation = generation
            self._prepared_snapshot = snapshot
        else:
            self._prepared_rows = {}
            self._prepared_generation = None
            self._prepared_snapshot = None
        return snapshot

    def rebuild(self, *, cursor: RecallCursor, documents: tuple[RecallDocument, ...]) -> RecallRebuildReport:
        with self._guard:
            for _ in range(3):
                result = self._rebuild_current(cursor=cursor, documents=documents)
                if result is not None:
                    return result
            raise ValueError("recall index changed during preparation")

    def _rebuild_current(self, *, cursor, documents):
        generation, head, reusable = self._read_current()
        ordered = tuple(sorted(documents, key=lambda item: item.document_id))
        if len({item.document_id for item in ordered}) != len(ordered):
            raise ValueError("recall document identity is duplicated")
        if any(item.source_world_revision > cursor.world_revision for item in ordered):
            raise ValueError("recall document is newer than the index cursor")
        document_jsons = {
            item.document_id: (
                reusable[item.document_id].document_json
                if item.document_id in reusable and reusable[item.document_id].origin is item
                else _canonical_json(item.model_dump(mode="json"))
            ) for item in ordered
        }
        fresh = tuple(
            item
            for item in ordered
            if (
                (reusable[item.document_id].document_json if item.document_id in reusable else "")
                != document_jsons[item.document_id]
                # A recoverable provider outage materializes a zero vector so
                # lexical/temporal/structured recall remains available.  Do
                # not cache that degraded vector as if it were a completed
                # semantic embedding; the next refresh gets another chance.
                or not any(reusable[item.document_id].vector)
            )
        )
        fresh_rows = {
            item.document_id: vector
            for item, vector in self._materialize(cursor=cursor, documents=fresh)
        }
        rows = tuple(
            (
                item,
                (
                    fresh_rows[item.document_id]
                    if item.document_id in fresh_rows
                    else reusable[item.document_id].vector
                ),
            )
            for item in ordered
        )
        if any(
            len(vector) != self._embedding.dimensions
            or ((document.document_id in fresh_rows or self._prepared_generation != generation)
                    and any(not math.isfinite(value) for value in vector))
            for document, vector in rows
        ):
            raise ValueError("cached recall embedding is incompatible with its adapter")
        vector_jsons = {
            document.document_id: (
                _canonical_snapshot_vector(reusable[document.document_id].vector_json)
                if document.document_id not in fresh_rows
                else _canonical_json(vector)
            )
            for document, vector in rows
        }
        # Exact canonical list encoding, without serializing every unchanged
        # float vector again or constructing a second whole-corpus object.
        hasher = hashlib.sha256()
        hasher.update(b"[")
        for ordinal, (document, _) in enumerate(rows):
            if ordinal:
                hasher.update(b",")
            hasher.update(b'{"document":')
            hasher.update(document_jsons[document.document_id].encode("utf-8"))
            hasher.update(b',"embedding":')
            hasher.update(vector_jsons[document.document_id].encode("utf-8"))
            hasher.update(b"}")
        hasher.update(b"]")
        set_hash = hasher.hexdigest()
        entries = {
            document.document_id: _StoredRecallRow(
                document_jsons[document.document_id], vector, vector_jsons[document.document_id],
                document if immutable_material(document) else None,
                # Preserve the old snapshot's schema validation, including
                # model_copy() inputs which may bypass constructor validation.
                _decode_snapshot_document(document_jsons[document.document_id]),
            ) for document, vector in rows
        }
        exact_cursor = (cursor.world_revision, cursor.deliberation_revision, cursor.ledger_sequence)
        if (head is not None and tuple(head[:3]) == exact_cursor
                and str(head[3]) == self._index_version and str(head[4]) == set_hash):
            self._publish_prepared(generation, entries, cursor)
            return RecallRebuildReport(mode="noop", document_count=len(rows), sqlite_changes=0)
        changed_ids = tuple(doc_id for doc_id, entry in entries.items()
                            if doc_id not in reusable
                            or entry.document_json != reusable[doc_id].document_json
                            or entry.vector_json != reusable[doc_id].vector_json)
        removed_ids = tuple(doc_id for doc_id in reusable if doc_id not in entries)
        changes_before = self._connection.total_changes
        with self._write_lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                if self._generation() != generation:
                    self._connection.execute("ROLLBACK")
                    return None
                # If the index version changed, no old vector was reusable;
                # clear old rows so removals are still exact.
                if head is None or str(head[3]) != self._index_version:
                    self._connection.execute("DELETE FROM world_v2_recall_documents WHERE world_id=?",
                                             (self._world_id,))
                else:
                    self._connection.executemany(
                        "DELETE FROM world_v2_recall_documents WHERE world_id=? AND document_id=?",
                        ((self._world_id, doc_id) for doc_id in removed_ids),
                    )
                self._connection.executemany(
                    """INSERT INTO world_v2_recall_documents(
                        world_id, document_id, document_json, embedding_json,
                        memory_kind, status, privacy_rank, occurred_from, occurred_to
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(world_id, document_id) DO UPDATE SET
                        document_json=excluded.document_json, embedding_json=excluded.embedding_json,
                        memory_kind=excluded.memory_kind, status=excluded.status,
                        privacy_rank=excluded.privacy_rank, occurred_from=excluded.occurred_from,
                        occurred_to=excluded.occurred_to
                    WHERE document_json != excluded.document_json OR embedding_json != excluded.embedding_json""",
                    ((self._world_id, doc_id, entries[doc_id].document_json, entries[doc_id].vector_json,
                      entries[doc_id].document.memory_kind, entries[doc_id].document.status,
                      _PRIVACY_RANK[entries[doc_id].document.privacy_class],
                      entries[doc_id].document.occurred_from.isoformat(),
                      entries[doc_id].document.occurred_to.isoformat() if entries[doc_id].document.occurred_to else None)
                     for doc_id in changed_ids),
                )
                self._connection.execute(
                    """INSERT INTO world_v2_recall_index_heads(
                        world_id, world_revision, deliberation_revision, ledger_sequence,
                        index_version, document_set_hash) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(world_id) DO UPDATE SET world_revision=excluded.world_revision,
                        deliberation_revision=excluded.deliberation_revision,
                        ledger_sequence=excluded.ledger_sequence, index_version=excluded.index_version,
                        document_set_hash=excluded.document_set_hash""",
                    (self._world_id, *exact_cursor, self._index_version, set_hash),
                )
                updated_generation = self._generation()
                self._connection.execute("COMMIT")
            except BaseException:
                self._connection.execute("ROLLBACK")
                raise
        self._publish_prepared(updated_generation, entries, cursor)
        return RecallRebuildReport(
            mode="documents_changed" if head is None or str(head[3]) != self._index_version
                or str(head[4]) != set_hash else "cursor_only",
            document_count=len(rows),
            # Retain the established diagnostic count, excluding revision metadata.
            sqlite_changes=self._connection.total_changes-changes_before-(updated_generation-generation),
        )

    def search(self, query: RecallQuery) -> RecallResult:
        return self.snapshot().search(query)

    def snapshot(self) -> RecallIndexSnapshot:
        with self._guard:
            generation, head, rows = self._read_current()
            if head is None:
                raise ValueError("recall index has not been built")
            if str(head[3]) != self._index_version:
                raise ValueError("recall index adapter version does not match stored rows")
            cursor = RecallCursor(world_revision=int(head[0]), deliberation_revision=int(head[1]),
                                  ledger_sequence=int(head[2]))
            if (self._prepared_generation == generation and self._prepared_snapshot is not None
                    and self._prepared_snapshot.cursor == cursor):
                return self._prepared_snapshot
            return self._publish_prepared(generation, rows, cursor)

    def close(self) -> None:
        self._prepared_rows = {}
        self._prepared_snapshot = None
        self._prepared_generation = None
        self._connection.close()
        close_embedding = getattr(self._embedding, "close", None)
        if callable(close_embedding):
            close_embedding()


def canonical_recall_document(document: RecallDocument) -> RecallDocument:
    """Use one canonical parsed object for the producer and SQLite snapshot.

    The ordinary JSON/schema round trip still runs; interning its result
    avoids retaining a second deep source/story model tree per document.
    """
    return _decode_snapshot_document(_canonical_json(document.model_dump(mode="json")))


@lru_cache(maxsize=16384)
def _decode_snapshot_document(document_json: str) -> RecallDocument:
    """Decode exact stored bytes only; rows/cursor are still read each time."""
    return RecallDocument.model_validate_json(document_json)


@lru_cache(maxsize=16384)
def _decode_snapshot_vector(embedding_json: str) -> tuple[float, ...]:
    return tuple(float(item) for item in json.loads(embedding_json))


@lru_cache(maxsize=16384)
def _canonical_snapshot_vector(embedding_json: str) -> str:
    return _canonical_json(_decode_snapshot_vector(embedding_json))


def _lexical_feature_spans(text: str) -> tuple[tuple[int, int, str], ...]:
    """The existing normalized features with their exact query coordinates."""
    normalized = unicodedata.normalize("NFKC", text).casefold()
    spans: list[tuple[int, int, str]] = []
    run_start = 0
    kind: str | None = None

    def flush(end: int) -> None:
        if kind == "cjk":
            for width in (2, 3):
                spans.extend((offset, offset + width, normalized[offset:offset + width])
                             for offset in range(run_start, end - width + 1))
        elif kind == "word" and end - run_start >= 3:
            spans.append((run_start, end, normalized[run_start:end]))

    for offset, character in enumerate(normalized):
        codepoint = ord(character)
        next_kind = (
            "cjk"
            if (
                0x3400 <= codepoint <= 0x4DBF
                or 0x4E00 <= codepoint <= 0x9FFF
                or 0x3040 <= codepoint <= 0x30FF
            )
            else "word"
            if character.isalnum()
            else None
        )
        if next_kind != kind:
            flush(offset)
            run_start, kind = offset, next_kind
    flush(len(normalized))
    return tuple(spans)


_TOPICAL_LEXICAL_STOP_TERMS = _GENERIC_CONVERSATIONAL_NGRAMS | frozenset({
    "为什么", "为什", "那件", "件事", "那件事", "下午", "上午", "晚上", "昨晚", "早上",
    "心里", "没数", "突然", "么突", "么突然", "里没", "还不", "不是", "是因", "因为",
    "不肯", "好好", "不是因", "是因为", "天为", "然给", "今天为", "天为什", "什么突",
    "突然给", "心里没", "里没数", "午说", "还不是", "为你下", "下午说", "肯好", "怕你省",
    "不肯好", "肯好好", "说的", "着不", "省着不", "着不肯",
})
_GRAMMATICAL_PARTICLE_CHARS = tuple("的了吗呢吧啊呀")
_PRONOUN_BOUNDARY_CHARS = ("我", "你", "他", "她", "咱")


def _topical_lexical_feature_spans(text: str) -> tuple[tuple[int, int, str], ...]:
    raw_spans = _lexical_feature_spans(text)
    filtered = tuple(
        span for span in raw_spans
        if span[2] not in _TOPICAL_LEXICAL_STOP_TERMS
        and not any(particle in span[2] for particle in _GRAMMATICAL_PARTICLE_CHARS)
        and not (
            len(span[2]) == 2
            and (
                span[2].startswith(_PRONOUN_BOUNDARY_CHARS)
                or span[2].endswith(_PRONOUN_BOUNDARY_CHARS)
            )
        )
        and not (
            len(span[2]) == 3
            and (
                (span[2].startswith(_PRONOUN_BOUNDARY_CHARS) and span[2][1:] in _TOPICAL_LEXICAL_STOP_TERMS)
                or (span[2].endswith(_PRONOUN_BOUNDARY_CHARS) and span[2][:-1] in _TOPICAL_LEXICAL_STOP_TERMS)
            )
        )
    )
    return filtered or raw_spans


# The associative reader and ranked index use the same normalized n-grams.
# Share one byte-bounded cache instead of retaining the same strings twice.
_lexical_features = _text_recall_features


def _matched_query_groups(
    spans: tuple[tuple[int, int, str], ...], document: frozenset[str],
) -> tuple[tuple[int, int, frozenset[str]], ...]:
    """Connected overlapping matches; adjacent independent spans stay separate."""
    groups: list[tuple[int, int, frozenset[str]]] = []
    start, end, terms = -1, -1, set()
    for left, right, term in sorted(span for span in spans if span[2] in document):
        if left >= end:
            if terms:
                groups.append((start, end, frozenset(terms)))
            start, terms = left, set()
        end = max(end, right)
        terms.add(term)
    if terms:
        groups.append((start, end, frozenset(terms)))
    return tuple(groups)


def _independent_match_terms(
    spans: tuple[tuple[int, int, str], ...], document: frozenset[str], weights: dict[str, float],
) -> frozenset[str]:
    """One rarity contribution per overlapping query span, without stopwords.

    Repeated copies of a cue also count once. The strongest term represents
    each connected overlap group; no phrase is assigned semantic importance.
    """
    return frozenset(max(terms, key=lambda term: (weights[term], len(term), term))
                     for _, _, terms in _matched_query_groups(spans, document))


def _corpus_lexical_scores(
    query_text: str, documents: tuple[frozenset[str], ...],
) -> tuple[int, ...]:
    """Saturating independent-cue rarity plus exact query coverage.

    Overlapping n-grams from one phrase are correlated evidence. Count the
    strongest match per overlap group, preserving full-query coverage and
    distinct separated cues. Frequencies use eligible documents only.
    """
    spans = _lexical_feature_spans(query_text)
    query = frozenset(term for _, _, term in spans)
    topical_query = frozenset(term for _, _, term in _topical_lexical_feature_spans(query_text))
    has_topical_match = any(topical_query & document for document in documents)
    frequencies = {term: sum(term in document for document in documents) for term in query}
    weights = {
        term: (
            math.log1p((len(documents) - count + 0.5) / (count + 0.5))
            * (0.1 if has_topical_match and term not in topical_query else 1.0)
        )
        for term, count in frequencies.items()
        if count
    }
    query_weight = max(1, sum(len(term) ** 2 for term in query))
    scores = []
    for document in documents:
        overlap = query & document
        independent = _independent_match_terms(spans, document, weights)
        evidence = sum(weights[term] for term in sorted(independent))
        coverage = sum(len(term) ** 2 for term in overlap) / query_weight
        scores.append(round(10_000 * max(coverage, evidence / (evidence + 1.0))))
    return tuple(scores)


def _cosine(left: tuple[float, ...], right: tuple[float, ...]) -> float:
    if len(left) != len(right):
        raise ValueError("recall vectors use different dimensions")
    return sum(map(mul, left, right))


def _structured_score(query_refs: tuple[str, ...], document_refs: tuple[str, ...]) -> int:
    if not query_refs or not document_refs:
        return 0
    overlap = len(set(query_refs) & set(document_refs))
    return min(10_000, round(overlap / len(set(query_refs)) * 10_000))


def _occurrence_intervals(document: RecallDocument) -> tuple[tuple[datetime, datetime], ...]:
    story = document.prehistory.story if document.prehistory is not None else None
    if story is not None:
        # Unknown source occurrence remains unknown. No substitution of the
        # later acquisition date; multiple events keep separate intervals.
        return tuple((block.occurred_from, block.occurred_until) for block in story.blocks
                     if block.occurred_from is not None)
    return ((document.occurred_from, document.occurred_to or document.occurred_from),)


def _temporal_score(query: RecallQuery, document: RecallDocument) -> int:
    intervals = tuple((start, end) for start, end in _occurrence_intervals(document)
                      if (query.occurred_from is None or end >= query.occurred_from)
                      and (query.occurred_to is None or start <= query.occurred_to))
    if not intervals:
        return 0
    start, end = max(intervals, key=lambda interval: interval[1])
    if document.prehistory is not None:
        # A historical dating window is not evidence that the remembered
        # occurrence happened at its newest possible instant. Average the
        # existing accessibility decay over that window; this is an index
        # prior, never a new occurrence date or a character decision.
        return _historical_window_accessibility(
            youngest_days=max(0.0, (query.at - end).total_seconds() / 86_400),
            oldest_days=max(0.0, (query.at - start).total_seconds() / 86_400),
        )
    distance_seconds = max(
        0.0,
        (query.at - end).total_seconds(),
    )
    # Smooth 30-day accessibility decay; validity is handled separately.
    return max(500, round(10_000 / (1 + distance_seconds / (30 * 86_400))))


def _historical_window_accessibility(*, youngest_days: float, oldest_days: float) -> int:
    """Uniform window average of max(500, 10000 / (1 + age / 30)).

    The uniform prior expresses absent finer timing information, not a claim
    about when the event occurred. Point dates retain the previous policy.
    log1p of the interval width avoids subtracting nearly equal logarithms.
    """
    young, old = youngest_days / 30, oldest_days / 30
    width = old - young
    if width <= 1e-9:
        return max(500, round(10_000 / (1 + young)))
    # The existing curve reaches its 500 floor at age 570 days (19 units).
    curved_width = min(old, 19.0) - min(young, 19.0)
    area = 10_000 * math.log1p(curved_width / (1 + min(young, 19.0)))
    area += 500 * max(0.0, old - max(young, 19.0))
    return max(500, min(10_000, round(area / width)))


def _accessibility_offset(*, seed: str, document_id: str) -> int:
    raw = hashlib.sha256(
        _canonical_json(
            {
                "contract": "recall-accessibility-draw.1",
                "seed": seed,
                "document_id": document_id,
            }
        ).encode("utf-8")
    ).digest()
    return int.from_bytes(raw[:2], "big") % 401 - 200


def recall_query_hash(*, index_version: str, query: RecallQuery) -> str:
    return _digest(
        {
            "contract": "world-v2-recall-query.1",
            "index_version": index_version,
            "query": query.model_dump(mode="json"),
        }
    )


def recall_result_hash(
    *,
    query_hash: str,
    cursor: RecallCursor,
    hit_values: list[dict[str, object]],
) -> str:
    return _digest(
        {
            "query_hash": query_hash,
            "cursor": cursor.model_dump(mode="json"),
            "hits": hit_values,
        }
    )


__all__ = [
    "InMemoryRecallIndex",
    "RECALL_INDEX_POLICY_VERSION",
    "RECALL_RESULT_MAX_BYTES",
    "RECALL_MODEL_READING_MAX_BYTES",
    "RecallCursor",
    "RecallDocument",
    "RecallEmbedding",
    "RecallEmbeddingUnavailable",
    "RecallHit",
    "RecallIndexSnapshot",
    "RecallQuery",
    "RecallResult",
    "RecallSearchDiagnostic",
    "SQLiteRecallIndex",
    "recall_query_hash",
    "recall_result_hash",
]
