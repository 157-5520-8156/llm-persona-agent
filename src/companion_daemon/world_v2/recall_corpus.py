from __future__ import annotations
from datetime import datetime, timedelta
import hashlib
import json
from collections.abc import Iterable
from pydantic import Field
from .context_capsule import FactRecallItem, HistoricalFactRecallItem
from .fact_reducers import INSTALLED_FACT_PREDICATE_GUIDE
from .life_content import RecentExperienceContextItem
from .memory_retrieval import MemoryRetrievalItem
from .memory_understanding import UnderstandingVersion
from .prehistory_memory_source import PrehistoryMemoryReading
from .recall_index import (
    is_conversation_episode as is_conversation_episode,
    RecallCursor,
    RecallDocument,
    RecallSourceBinding, recall_source_binding, canonical_recall_document,
)
from .recent_dialogue import RecentDialogueItem
from .recall_materialization import RecallMaterialPool
from .schema_core import FrozenModel, PrivacyClass
from .schemas import (
    AffectEpisodeProjection,
    AppraisalHypothesis,
    AppraisalProjection,
    PrivateImpressionProjection,
    ThreadProjection,
)
from .world_life_context import BiographicalWorldContextItem, WorldLifeContextItem
class AffectOpeningRecallItem(FrozenModel):
    episode: AffectEpisodeProjection
    subject_refs: tuple[str, ...] = Field(min_length=1, max_length=8)
    subject_authority_refs: tuple[str, ...] = Field(min_length=1, max_length=8)
class NpcIdentityRecallItem(FrozenModel):
    npc_ref: str = Field(pattern=r"^npc:")
    descriptor: str = Field(min_length=1, max_length=4_000)
    descriptor_content_ref: str = Field(min_length=1)
    lifecycle_state: str = Field(min_length=1)
    occurred_at: datetime
    privacy_class: PrivacyClass
    bindings: tuple[RecallSourceBinding, ...] = Field(min_length=2, max_length=3)
    link_refs: tuple[str, ...] = ()
class RecallCorpusSources(FrozenModel):
    recent_dialogue: tuple[RecentDialogueItem, ...] = ()
    relevant_facts: tuple[FactRecallItem, ...] = ()
    historical_facts: tuple[HistoricalFactRecallItem, ...] = ()
    open_threads: tuple[ThreadProjection, ...] = ()
    recent_experiences: tuple[RecentExperienceContextItem, ...] = ()
    world_life: tuple[WorldLifeContextItem, ...] = ()
    active_memory_candidates: tuple[MemoryRetrievalItem, ...] = ()
    affect_openings: tuple[AffectOpeningRecallItem, ...] = ()
    appraisals: tuple[AppraisalProjection, ...] = ()
    reflection_appraisals: tuple[AppraisalProjection, ...] = ()
    memory_understandings: tuple[UnderstandingVersion, ...] = ()
    historical_memory_understandings: tuple[UnderstandingVersion, ...] = ()
    private_impressions: tuple[PrivateImpressionProjection, ...] = ()
    npc_identities: tuple[NpcIdentityRecallItem, ...] = ()
    biographical_context: tuple[BiographicalWorldContextItem, ...] = ()
    authority_bindings: tuple[RecallSourceBinding, ...] = ()
def required_recall_authority_refs(sources: RecallCorpusSources) -> frozenset[str]:
    refs: set[str] = set()
    for item in sources.recent_dialogue:
        refs.update(claim.authority_event_ref for claim in item.source_claims)
    for item in sources.relevant_facts:
        refs.update((item.accepted_fact_event_ref, item.observation_event_ref))
    for item in sources.historical_facts:
        refs.update((item.accepted_fact_event_ref, item.observation_event_ref))
    for item in sources.open_threads:
        refs.add(item.origin.accepted_event_ref)
        refs.update(ref.ref_id for ref in item.values.source_evidence_refs)
        refs.update(ref.ref_id for ref in item.values.anchor_evidence_refs)
    for item in sources.recent_experiences:
        refs.add(item.content.authority_event_ref)
        refs.add(item.content.descriptor_event_ref)
    for item in sources.world_life:
        refs.add(item.source.authority_event_ref)
        if item.content is not None:
            refs.add(item.content.descriptor_event_ref)
    for item in sources.active_memory_candidates:
        refs.update(ref for ref, _, _ in item.committed_source_claims())
    for item in sources.affect_openings:
        refs.add(item.episode.origin.accepted_event_ref)
        refs.update(ref.ref_id for ref in item.episode.evidence_refs)
        refs.update(item.subject_authority_refs)
    for item in sources.appraisals:
        refs.add(item.origin.accepted_event_ref)
        refs.update(ref.ref_id for ref in item.evidence_refs)
    for item in sources.private_impressions:
        refs.update(item.source_refs)
        if item.origin is not None:
            refs.add(item.origin.accepted_event_ref)
    refs.update(item.origin.accepted_event_ref for item in sources.reflection_appraisals)
    for item in (*sources.memory_understandings, *sources.historical_memory_understandings):
        refs.add(item.receipt_ref)
        refs.update(b.authority_event_ref for c in item.sources for b in c.values.source_bindings)
        refs.update(getattr(item, "context_source_refs", ()))
    for item in sources.npc_identities:
        refs.update(binding.ref for binding in item.bindings)
    for item in sources.biographical_context:
        refs.add(item.timeline_source_event_ref)
        refs.update(binding.authority_event_ref for binding in item.source_bindings)
        refs.update(coord.settlement_event_ref for coord in item.settled_biographical_coordinates)
        for arc in item.active_life_arcs:
            refs.add(arc.source_event_ref)
            refs.add(arc.accepted_event_ref)
            if arc.context_summary_ref is not None:
                refs.add(arc.context_summary_ref)
    return frozenset(ref for ref in refs if ref)
def select_recall_authority_bindings(
    *,
    sources: RecallCorpusSources,
    candidates: Iterable[RecallSourceBinding],
) -> tuple[RecallSourceBinding, ...]:
    required = required_recall_authority_refs(sources)
    return _canonical_bindings(tuple(binding for binding in candidates if binding.ref in required))
_EPISODE_REF_PREFIX = "dialogue-episode:"
_EPISODE_SESSION_GAP = timedelta(minutes=45)
_EPISODE_SOFT_PAUSE_GAP = timedelta(minutes=8)
_EPISODE_MAX_LINES = 24
_EPISODE_MAX_BINDINGS = 32
_EPISODE_LINE_CHARACTERS = 260
_EPISODE_MAX_CHARACTERS = 1_800
_EPISODE_MAX_UTF8_BYTES = 4_500
_RECALL_EXCERPT_CHARACTERS = 1024
_EPISODE_PRIVACY_RANK = {"public": 0, "shareable": 1, "personal": 2, "private": 3, "withhold": 4}
def _episode_line(item: RecentDialogueItem) -> str:
    text = " ".join(item.text.split())
    if len(text) > _EPISODE_LINE_CHARACTERS:
        text = text[:_EPISODE_LINE_CHARACTERS - 1] + "…"
    return ("我：" if item.speaker == "companion" else "他：") + text
def _document_id(*parts: str) -> str:
    encoded = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"recall:{hashlib.sha256(encoded.encode()).hexdigest()}"
def _canonical_bindings(
    values: tuple[RecallSourceBinding, ...],
) -> tuple[RecallSourceBinding, ...]:
    by_identity: dict[tuple[str, str], RecallSourceBinding] = {}
    for value in values:
        key = (value.source_kind, value.ref)
        previous = by_identity.get(key)
        if previous is not None and previous != value:
            raise ValueError("recall authority has conflicting immutable bindings")
        by_identity[key] = value
    return tuple(
        sorted(
            by_identity.values(),
            key=lambda item: (
                item.source_kind,
                item.authority_type,
                item.ref,
                item.source_world_revision,
                item.immutable_hash,
            ),
        )
    )
def _subjects(*values: str) -> tuple[str, ...]:
    return tuple(sorted(set(value for value in values if value)))
_STRICTLY_DYADIC_COUNTERPART_FACETS: frozenset[str] = frozenset(
    {
        "counterpart_portrait",
        "shared_callback",
        "shared_wishlist",
        "relational_habit",
        "relational_norms",
        "open_curiosity",
        "prospective_concern",
    }
)
_STRICTLY_DYADIC_COUNTERPART_FACET_PREFIXES: tuple[str, ...] = (
    "counterpart",
    "shared_",
    "wishlist",
    "relational_",
    "curiosity",
    "prospective",
)
_DYADIC_UNDERSTANDING_SOURCE_KINDS: frozenset[str] = frozenset(
    {"observation", "dialogue", "relationship", "expression"}
)
_DYADIC_EVENT_REF_PREFIXES: tuple[str, ...] = (
    "event:obs:",
    "event:trigger:observation:",
    "event:expression:",
    "event:dialogue:",
)
def _is_strictly_dyadic_counterpart_facet(facet: str) -> bool:
    norm = str(facet or "").strip().lower()
    if not norm:
        return False
    return (
        norm in _STRICTLY_DYADIC_COUNTERPART_FACETS
        or norm.startswith(_STRICTLY_DYADIC_COUNTERPART_FACET_PREFIXES)
    )
def _understanding_subject_refs(
    item: UnderstandingVersion,
    *,
    actor_ref: str,
    counterpart_scope_refs: tuple[str, ...],
    fact_subject_by_id: dict[str, str],
    impression_subject_by_event: dict[str, str],
    candidate_excerpt_subjects: dict[str, set[str]],
    experience_participants_by_id: dict[str, tuple[str, ...]] = {},
    dialogue_event_refs: frozenset[str] = frozenset(),
) -> tuple[str, ...]:
    found: list[str] = [actor_ref]
    dyadic_candidate_sourced = False
    for subj in getattr(item, "context_subject_refs", ()) or ():
        if isinstance(subj, str) and subj:
            found.append(subj)
    for ev_ref in getattr(item, "context_source_refs", ()) or ():
        imp_subj = impression_subject_by_event.get(ev_ref)
        if imp_subj:
            found.append(imp_subj)
        elif ev_ref in dialogue_event_refs or (
            isinstance(ev_ref, str) and ev_ref.startswith(_DYADIC_EVENT_REF_PREFIXES)
        ):
            dyadic_candidate_sourced = True
    for cand in (*item.sources, *item.dependencies):
        excerpt_subjs = candidate_excerpt_subjects.get(cand.candidate_id)
        if excerpt_subjs:
            found.extend(excerpt_subjs)
        values = getattr(cand, "values", None)
        if values is None:
            continue
        direct_subj = getattr(values, "subject_ref", None)
        if isinstance(direct_subj, str) and direct_subj:
            found.append(direct_subj)
        direct_subjs = getattr(values, "subject_refs", None)
        if isinstance(direct_subjs, (list, tuple, set, frozenset)):
            found.extend(s for s in direct_subjs if isinstance(s, str) and s)
        for binding in getattr(values, "source_bindings", ()) or ():
            if binding.source_kind == "fact":
                fact_subj = fact_subject_by_id.get(binding.source_id)
                if fact_subj:
                    found.append(fact_subj)
            elif binding.source_kind == "experience":
                exp_parts = experience_participants_by_id.get(binding.source_id)
                if exp_parts:
                    found.extend(exp_parts)
                if (
                    ":counterpart-ix-" in binding.source_id
                    or ":counterpart-ix-" in binding.authority_event_ref
                ):
                    dyadic_candidate_sourced = True
            elif binding.source_kind in _DYADIC_UNDERSTANDING_SOURCE_KINDS:
                dyadic_candidate_sourced = True
    has_explicit_counterpart = any(
        r.startswith(("user:", "counterpart")) for r in found
    )
    has_npc_only = any(r.startswith("npc:") for r in found) and not has_explicit_counterpart
    if counterpart_scope_refs and (
        dyadic_candidate_sourced
        or (_is_strictly_dyadic_counterpart_facet(item.facet) and not has_npc_only)
    ):
        found.extend(counterpart_scope_refs)
    canonical = _subjects(*found)
    if len(canonical) <= 8:
        return canonical
    counterparts = [
        ref for ref in canonical if ref != actor_ref and ref.startswith(("user:", "counterpart"))
    ]
    non_counterparts = [
        ref
        for ref in canonical
        if ref != actor_ref and not ref.startswith(("user:", "counterpart"))
    ]
    others = [*counterparts, *non_counterparts][:7]
    return _subjects(actor_ref, *others)
class RecallCorpusCompiler:
    VERSION = "world-v2-recall-corpus.14"
    def __init__(
        self,
        *,
        prehistory_parent_context: bool = False,
        situational_resonance: bool = False,
    ) -> None:
        if type(prehistory_parent_context) is not bool:
            raise ValueError("prehistory parent context flag must be boolean")
        if type(situational_resonance) is not bool:
            raise ValueError("situational resonance flag must be boolean")
        self._prehistory_parent_context = prehistory_parent_context
        self._situational_resonance = situational_resonance
        self._materials = RecallMaterialPool()
        if situational_resonance and prehistory_parent_context:
            self.VERSION = "world-v2-recall-corpus.15-situational-resonance-parent-context"
        elif situational_resonance:
            self.VERSION = "world-v2-recall-corpus.15-situational-resonance"
        elif prehistory_parent_context:
            self.VERSION = "world-v2-recall-corpus.14-parent-context"
    def compile(
        self,
        *,
        cursor: RecallCursor,
        actor_ref: str,
        subject_refs: tuple[str, ...],
        sources: RecallCorpusSources,
    ) -> tuple[RecallDocument, ...]:
        if subject_refs != tuple(sorted(set(subject_refs))) or actor_ref not in subject_refs:
            raise ValueError("recall corpus subjects must be canonical and include its actor")
        authority = {item.ref: item for item in _canonical_bindings(sources.authority_bindings)}
        documents: list[RecallDocument] = []
        episode_lines: list[tuple[RecentDialogueItem, str, tuple[RecallSourceBinding, ...]]] = []
        for item in sources.recent_dialogue:
            if item.speaker == "companion":
                speaker_ref = item.speaker_ref or actor_ref
                dialogue_subject_refs = _subjects(speaker_ref)
                epistemic_scope = "companion_expression_record"
            else:
                counterpart_refs = tuple(
                    ref for ref in subject_refs if ref != actor_ref
                )
                speaker_ref = (
                    item.speaker_ref
                    or (counterpart_refs[0] if len(counterpart_refs) == 1 else None)
                )
                dialogue_subject_refs = _subjects(
                    *((speaker_ref,) if speaker_ref is not None else counterpart_refs)
                )
                epistemic_scope = "counterpart_report_only"
            if (
                speaker_ref is None
                or not dialogue_subject_refs
                or speaker_ref not in subject_refs
            ):
                continue
            bindings = _canonical_bindings(
                tuple(
                    self._prefer_binding(
                        authority=authority,
                        fallback=recall_source_binding(
                            source_kind="committed_event",
                            authority_type=(
                                "ObservationRecorded"
                                if item.speaker == "counterpart"
                                else "ExpressionAccepted"
                            ),
                            ref=claim.authority_event_ref,
                            source_world_revision=claim.authority_world_revision,
                            immutable_hash=claim.authority_payload_hash,
                        ),
                    )
                    for claim in item.source_claims
                )
            )
            documents.append(
                self._document(
                    memory_kind="episodic",
                    source_item_ref=item.dialogue_id,
                    source_slice="recent_dialogue",
                    bindings=bindings,
                    text=item.text,
                    actor_ref=actor_ref,
                    subject_refs=dialogue_subject_refs,
                    link_refs=(
                        *item.acknowledges_observation_event_refs,
                        *(claim.authority_event_ref for claim in item.source_claims),
                    ),
                    occurred_from=item.occurred_at,
                    privacy_class=item.privacy_class,
                    authority="dialogue_record",
                    epistemic_scope=epistemic_scope,
                    speaker_ref=speaker_ref,
                )
            )
            episode_lines.append((item, speaker_ref, bindings))
        documents.extend(
            self._conversation_episode_documents(episode_lines, actor_ref=actor_ref)
        )
        facts_by_id = {item.fact_id: item for item in sources.relevant_facts}
        fact_memory_links: dict[str, set[str]] = {}
        for candidate in sources.active_memory_candidates:
            for excerpt in candidate.source_excerpts:
                if excerpt.source_kind != "fact" or excerpt.source_id not in facts_by_id:
                    continue
                fact_memory_links.setdefault(excerpt.source_id, set()).update(
                    {
                        candidate.candidate_id,
                        candidate.cue_kind,
                        f"retrieval_strength_bp:{candidate.retrieval_strength_bp}",
                        *candidate.retention_rationales,
                    }
                )
        for item in sources.relevant_facts:
            bindings = _canonical_bindings(
                (
                    self._prefer_binding(
                        authority=authority,
                        fallback=recall_source_binding(
                            source_kind="committed_event",
                            authority_type="FactCommitted",
                            ref=item.accepted_fact_event_ref,
                            source_world_revision=item.accepted_fact_world_revision,
                            immutable_hash=item.accepted_fact_payload_hash,
                        ),
                    ),
                    self._prefer_binding(
                        authority=authority,
                        fallback=recall_source_binding(
                            source_kind="committed_event",
                            authority_type="ObservationRecorded",
                            ref=item.observation_event_ref,
                            source_world_revision=item.observation_world_revision,
                            immutable_hash=item.observation_event_payload_hash,
                        ),
                    ),
                )
            )
            documents.append(
                self._document(
                    memory_kind="semantic",
                    source_item_ref=item.fact_id,
                    source_slice="relevant_facts",
                    bindings=bindings,
                    text=item.source_excerpt,
                    retrieval_text=(
                        "Exact source statement: "
                        f"{item.source_excerpt}\n"
                        "Semantic fact slot: "
                        f"{INSTALLED_FACT_PREDICATE_GUIDE[item.predicate_code]}"
                        if item.predicate_code in INSTALLED_FACT_PREDICATE_GUIDE
                        else None
                    ),
                    actor_ref=actor_ref,
                    subject_refs=_subjects(item.subject_ref),
                    link_refs=(
                        item.predicate_code,
                        item.source_observation_id,
                        *fact_memory_links.get(item.fact_id, ()),
                    ),
                    occurred_from=item.occurred_at,
                    valid_from=item.updated_at,
                    privacy_class=item.privacy_class,
                    accepted_fact=item if item.accepted_value_binding is not None else None,
                )
            )
        for item in sources.historical_facts:
            bindings = _canonical_bindings(
                (
                    self._prefer_binding(
                        authority=authority,
                        fallback=recall_source_binding(
                            source_kind="committed_event",
                            authority_type="FactAuthorityEvent",
                            ref=item.accepted_fact_event_ref,
                            source_world_revision=item.accepted_fact_world_revision,
                            immutable_hash=item.accepted_fact_payload_hash,
                        ),
                    ),
                    self._prefer_binding(
                        authority=authority,
                        fallback=recall_source_binding(
                            source_kind="committed_event",
                            authority_type="ObservationRecorded",
                            ref=item.observation_event_ref,
                            source_world_revision=item.observation_world_revision,
                            immutable_hash=item.observation_event_payload_hash,
                        ),
                    ),
                )
            )
            documents.append(
                self._document(
                    memory_kind="semantic",
                    source_item_ref=(
                        f"{item.fact_id}:historical:{item.accepted_fact_world_revision}"
                    ),
                    source_slice="relevant_facts",
                    bindings=bindings,
                    text=item.source_excerpt,
                    retrieval_text=(
                        "Exact historical source statement: "
                        f"{item.source_excerpt}\n"
                        "Semantic fact slot: "
                        f"{INSTALLED_FACT_PREDICATE_GUIDE[item.predicate_code]}"
                        if item.predicate_code in INSTALLED_FACT_PREDICATE_GUIDE
                        else None
                    ),
                    actor_ref=actor_ref,
                    subject_refs=_subjects(item.subject_ref),
                    link_refs=(item.fact_id, item.predicate_code, item.source_observation_id),
                    occurred_from=item.occurred_at,
                    valid_from=item.valid_from,
                    valid_to=item.valid_to,
                    status="superseded",
                    privacy_class=item.privacy_class,
                    accepted_fact=item if item.accepted_value_binding is not None else None,
                )
            )
        historical_documents: dict[str, RecallDocument] = {}
        for candidate in sources.active_memory_candidates:
            for excerpt in candidate.source_excerpts:
                historical = excerpt.prehistory
                if historical is None or historical.actor_ref != actor_ref:
                    continue
                bindings = (
                    recall_source_binding(
                        source_kind="committed_event", authority_type="CharacterPrehistoryRecordImported",
                        ref=excerpt.authority_event_ref, source_world_revision=excerpt.authority_world_revision,
                        immutable_hash=excerpt.authority_payload_hash,
                    ),
                    recall_source_binding(
                        source_kind="committed_event", authority_type="CharacterPrehistoryArchiveAccepted",
                        ref=historical.archive_event_ref, source_world_revision=historical.archive_world_revision,
                        immutable_hash=historical.archive_payload_hash,
                    ),
                )
                bindings = tuple(dict.fromkeys((*bindings, *(recall_source_binding(
                    source_kind="committed_event", authority_type="CharacterPrehistoryArchiveAccepted",
                    ref=member.authority.event_ref, source_world_revision=member.authority.world_revision,
                    immutable_hash=member.authority.payload_hash,
                ) for member in historical.episodes))))
                if historical.story is not None:
                    bindings = tuple(dict.fromkeys((*bindings, *(recall_source_binding(
                        source_kind="committed_event", authority_type="CharacterPrehistoryArchiveAccepted",
                        ref=edge.authority.event_ref, source_world_revision=edge.authority.world_revision,
                        immutable_hash=edge.authority.payload_hash,
                    ) for edge in historical.story.relations if edge.authority is not None))))
                if not all(authority.get(binding.ref) == binding for binding in bindings):
                    continue
                assert excerpt.text is not None
                from .prehistory_memory_source import prehistory_record_content_hash as prehistory_record_digest
                source_record = excerpt._recall_source_record
                full_text = excerpt.text
                if (
                    source_record is not None
                    and source_record.record_id == excerpt.source_id
                    and prehistory_record_digest(source_record) == excerpt.source_values_hash
                ):
                    full_text = source_record.statement
                windowed = len(full_text) > len(excerpt.text)
                starts = range(0, len(full_text), 416) if windowed else (0,)
                if self._prehistory_parent_context and windowed and len(full_text) <= 1024:
                    starts = (*starts, None)
                for start in starts:
                    text = full_text if start is None else full_text[start : start + 480]
                    if not text:
                        continue
                    window_ref = f"{excerpt.source_id}:window:{start}" if windowed and start is not None else excerpt.source_id
                    pre_meta_parts: list[str] = []
                    if historical.entities:
                        pre_meta_parts.extend(entity.label for entity in historical.entities)
                    if self._situational_resonance:
                        if candidate.cue_kind:
                            pre_meta_parts.append(f"cue:{candidate.cue_kind}")
                        if candidate.retention_rationales:
                            pre_meta_parts.extend(candidate.retention_rationales)
                    document = self._document(
                        memory_kind="episodic", source_item_ref=window_ref,
                        source_slice="active_memory_candidates", bindings=bindings,
                        text=text,
                        retrieval_text=(
                            text + "\n" + "\n".join(pre_meta_parts)
                            if pre_meta_parts
                            else None
                        ),
                        actor_ref=actor_ref, subject_refs=(actor_ref,),
                        link_refs=(candidate.candidate_id,), occurred_from=historical.occurred_from,
                        occurred_to=historical.occurred_until, status="active",
                        privacy_class=candidate.privacy_ceiling, epistemic_scope="character_prehistory",
                        prehistory=historical,
                        source_window_start=start if windowed else None,
                        context_only=start is None,
                    )
                    previous = historical_documents.get(document.document_id)
                    if previous is not None:
                        if previous.model_dump(exclude={"link_refs", "privacy_class"}) != document.model_dump(
                            exclude={"link_refs", "privacy_class"},
                        ):
                            raise ValueError("prehistory recall contains conflicting readings of one source")
                        privacy_order = ("public", "shareable", "personal", "private", "withhold")
                        document = document.model_copy(update={
                            "link_refs": tuple(sorted(set(previous.link_refs) | set(document.link_refs))),
                            "privacy_class": max((previous.privacy_class, document.privacy_class), key=privacy_order.index),
                        })
                    historical_documents[document.document_id] = document
        documents.extend(historical_documents.values())
        experiences_by_id = {item.experience_id: item for item in sources.recent_experiences}
        experience_memory_links: dict[str, set[str]] = {}
        for candidate in sources.active_memory_candidates:
            for excerpt in candidate.source_excerpts:
                experience = experiences_by_id.get(excerpt.source_id)
                if (
                    excerpt.source_kind != "experience"
                    or experience is None
                    or excerpt.source_entity_revision != experience.entity_revision
                    or excerpt.authority_event_ref
                    != experience.content.authority_event_ref
                    or excerpt.authority_world_revision
                    != experience.content.authority_world_revision
                    or excerpt.authority_payload_hash
                    != experience.content.authority_payload_hash
                    or excerpt.excerpt_ref != experience.content.content_ref
                    or excerpt.excerpt_payload_hash
                    != experience.content.content_payload_hash
                ):
                    continue
                experience_memory_links.setdefault(excerpt.source_id, set()).update(
                    {
                        candidate.candidate_id,
                        candidate.cue_kind,
                        f"retrieval_strength_bp:{candidate.retrieval_strength_bp}",
                        *candidate.retention_rationales,
                    }
                )
        experience_cues_by_id: dict[str, tuple[str, ...]] = {}
        for candidate in sources.active_memory_candidates:
            for excerpt in candidate.source_excerpts:
                if excerpt.source_kind == "experience" and excerpt.source_id in experiences_by_id:
                    cues = [candidate.cue_kind, *candidate.retention_rationales]
                    experience_cues_by_id[excerpt.source_id] = tuple(dict.fromkeys(
                        [*experience_cues_by_id.get(excerpt.source_id, ()), *(c for c in cues if c)]
                    ))
        response_by_content_ref: dict[str, str] = {}
        for item in sources.recent_experiences:
            if actor_ref not in item.values.participant_refs:
                continue
            if (
                self._situational_resonance
                and item.content.character_response is not None
                and item.content.character_response.response_text
                and item.content.privacy_class != "withhold"
            ):
                response_by_content_ref[item.content.content_ref] = (
                    item.content.character_response.response_text[:320]
                )
            bindings = _canonical_bindings(
                (
                    self._prefer_exact_binding(
                        authority=authority,
                        fallback=recall_source_binding(
                            source_kind="committed_event",
                            authority_type="ExperienceCommitted",
                            ref=item.content.authority_event_ref,
                            source_world_revision=item.content.authority_world_revision,
                            immutable_hash=item.content.authority_payload_hash,
                        ),
                    ),
                    self._prefer_exact_binding(
                        authority=authority,
                        fallback=recall_source_binding(
                            source_kind="committed_event",
                            authority_type="LifeContentRecorded",
                            ref=item.content.descriptor_event_ref,
                            source_world_revision=item.content.descriptor_world_revision,
                            immutable_hash=item.content.descriptor_payload_hash,
                        ),
                    ),
                )
            )
            if item.content.character_response is not None:
                reading = item.content.character_response
                if reading.response_text:
                    exp_retrieval: str | None = None
                    if self._situational_resonance:
                        wc = item.content.world_consequence
                        scene_bits: list[str] = [reading.response_text]
                        if wc is not None:
                            if wc.environment and wc.environment.text:
                                scene_bits.append(wc.environment.text[:320])
                            if wc.authorized_attempt_result and wc.authorized_attempt_result.text:
                                scene_bits.append(wc.authorized_attempt_result.text[:320])
                        cues = experience_cues_by_id.get(item.experience_id, ())
                        if cues:
                            scene_bits.append(" ".join(cues))
                        if len(scene_bits) > 1:
                            exp_retrieval = "\n".join(scene_bits)
                    documents.append(self._document(
                        memory_kind="reflective", source_item_ref=item.experience_id,
                        source_slice="private_impressions", bindings=bindings,
                        text=reading.response_text,
                        retrieval_text=exp_retrieval,
                        actor_ref=actor_ref,
                        subject_refs=_subjects(actor_ref),
                        link_refs=tuple(sorted(experience_memory_links.get(item.experience_id, ()))),
                        occurred_from=item.values.occurred_from,
                        occurred_to=item.values.occurred_to,
                        privacy_class=item.content.privacy_class,
                        authority="defeasible_interpretation",
                        epistemic_scope="private_interpretation",
                        interpretation_scope="remembered_feeling_not_current_mood",
                    ))
                continue
            assert item.content.text is not None
            cues = experience_cues_by_id.get(item.experience_id, ())
            documents.append(
                self._document(
                    memory_kind="episodic",
                    source_item_ref=item.experience_id,
                    source_slice="recent_experiences",
                    bindings=bindings,
                    text=item.content.text,
                    retrieval_text=(
                        f"{item.content.text}\n{' '.join(cues)}"
                        if self._situational_resonance and cues
                        else None
                    ),
                    actor_ref=actor_ref,
                    subject_refs=_subjects(*item.values.participant_refs),
                    link_refs=tuple(
                        sorted(experience_memory_links.get(item.experience_id, ()))
                    ),
                    occurred_from=item.values.occurred_from,
                    occurred_to=item.values.occurred_to,
                    privacy_class=item.content.privacy_class,
                )
            )
        for item in sources.world_life:
            if actor_ref not in item.participant_refs or item.content is None:
                continue
            bindings = _canonical_bindings(
                (
                    recall_source_binding(
                        source_kind="committed_event",
                        authority_type="WorldOccurrenceSettled",
                        ref=item.source.authority_event_ref,
                        source_world_revision=item.source.authority_world_revision,
                        immutable_hash=item.source.authority_payload_hash,
                    ),
                    recall_source_binding(
                        source_kind="committed_event",
                        authority_type="LifeContentRecorded",
                        ref=item.content.descriptor_event_ref,
                        source_world_revision=item.content.descriptor_world_revision,
                        immutable_hash=item.content.descriptor_payload_hash,
                    ),
                )
            )
            paired_feeling = (
                (
                    item.content.character_response.response_text[:320]
                    if item.content.character_response is not None
                    and item.content.character_response.response_text
                    else response_by_content_ref.get(item.content.content_ref)
                )
                if self._situational_resonance
                else None
            )
            if item.content.world_consequence is not None:
                from .life_recall_windows import life_recall_windows
                attempt = item.content.world_consequence.authorized_attempt_result
                binding = attempt.execution_binding if attempt else None
                links = (item.result_id,)
                if binding is not None and binding.source_kind == "activity_execution":
                    links += (binding.plan_id, binding.source_event_ref)
                for field, start, text, carrier, retrieval_text in life_recall_windows(
                    item,
                ):
                    enriched_retrieval = (
                        f"{retrieval_text}\n当时感受：{paired_feeling}"
                        if paired_feeling and retrieval_text
                        else retrieval_text
                    )
                    documents.append(self._document(
                        memory_kind="episodic", source_item_ref=item.occurrence_id + ":" + field,
                        source_slice="world_life", bindings=bindings, text=text,
                        retrieval_text=enriched_retrieval,
                        actor_ref=actor_ref, subject_refs=_subjects(*item.participant_refs),
                        link_refs=links, occurred_from=item.settled_at,
                        privacy_class=item.privacy_class, settled_life=carrier,
                        source_window_start=start,
                    ))
                continue
            assert item.content.text is not None
            documents.append(
                self._document(
                    memory_kind="episodic",
                    source_item_ref=item.occurrence_id,
                    source_slice="world_life",
                    bindings=bindings,
                    text=item.content.text,
                    retrieval_text=(
                        f"{item.content.text}\n当时感受：{paired_feeling}"
                        if paired_feeling
                        else None
                    ),
                    actor_ref=actor_ref,
                    subject_refs=_subjects(*item.participant_refs),
                    link_refs=(item.location_ref, item.result_id),
                    occurred_from=item.settled_at,
                    privacy_class=item.privacy_class,
                )
            )
        for item in sources.npc_identities:
            bindings = _canonical_bindings(item.bindings)
            if not all(authority.get(binding.ref) == binding for binding in bindings):
                continue
            documents.append(
                self._document(
                    memory_kind="semantic",
                    source_item_ref=item.npc_ref,
                    source_slice="world_life",
                    bindings=bindings,
                    text=item.descriptor,
                    retrieval_text=(
                        f"Known person {item.npc_ref}: {item.descriptor}\n"
                        f"Lifecycle: {item.lifecycle_state}"
                    ),
                    actor_ref=actor_ref,
                    subject_refs=_subjects(actor_ref, item.npc_ref),
                    link_refs=(
                        item.descriptor_content_ref,
                        f"lifecycle:{item.lifecycle_state}",
                        *item.link_refs,
                    ),
                    occurred_from=item.occurred_at,
                    privacy_class=item.privacy_class,
                )
            )
        for item in sources.biographical_context:
            item_bindings_by_ref = {
                binding.authority_event_ref: self._prefer_exact_binding(
                    authority=authority,
                    fallback=recall_source_binding(
                        source_kind="committed_event",
                        authority_type="WorldEventCommitted",
                        ref=binding.authority_event_ref,
                        source_world_revision=binding.authority_world_revision,
                        immutable_hash=binding.authority_payload_hash,
                    ),
                )
                for binding in item.source_bindings
            }
            for coord in item.settled_biographical_coordinates:
                coord_refs = {item.timeline_source_event_ref, coord.settlement_event_ref}
                coord_bindings = self._bindings_for_refs(coord_refs, authority)
                if coord_bindings is None:
                    matched = [
                        item_bindings_by_ref[ref]
                        for ref in sorted(coord_refs)
                        if ref in item_bindings_by_ref
                    ]
                    if len(matched) == len(coord_refs):
                        coord_bindings = _canonical_bindings(tuple(matched))
                if not coord_bindings:
                    continue
                documents.append(
                    self._document(
                        memory_kind="semantic",
                        source_item_ref=coord.coordinate_ref,
                        source_slice="world_life",
                        bindings=coord_bindings,
                        text=coord.summary,
                        retrieval_text=(
                            f"{coord.summary}\nTags: {', '.join(coord.context_tags)}"
                        ),
                        actor_ref=actor_ref,
                        subject_refs=_subjects(actor_ref),
                        link_refs=(item.biography_id, *coord.context_tags),
                        occurred_from=item.logical_at,
                        privacy_class=coord.privacy_class,
                    )
                )
            for arc in item.active_life_arcs:
                if not arc.context_summary:
                    continue
                arc_refs = {arc.source_event_ref, arc.accepted_event_ref}
                arc_bindings = self._bindings_for_refs(arc_refs, authority)
                if arc_bindings is None:
                    matched = [
                        item_bindings_by_ref[ref]
                        for ref in sorted(arc_refs)
                        if ref in item_bindings_by_ref
                    ]
                    if len(matched) == len(arc_refs):
                        arc_bindings = _canonical_bindings(tuple(matched))
                if not arc_bindings:
                    continue
                documents.append(
                    self._document(
                        memory_kind="semantic",
                        source_item_ref=arc.arc_id,
                        source_slice="world_life",
                        bindings=arc_bindings,
                        text=arc.context_summary,
                        retrieval_text=(
                            f"{arc.context_summary}\nTags: {', '.join(arc.context_tags)}"
                            if arc.context_tags
                            else arc.context_summary
                        ),
                        actor_ref=actor_ref,
                        subject_refs=_subjects(actor_ref),
                        link_refs=(
                            item.biography_id,
                            f"arc_kind:{arc.arc_kind}",
                            *arc.context_tags,
                        ),
                        occurred_from=arc.started_at,
                        occurred_to=arc.ends_at,
                        privacy_class=item.privacy_class,
                    )
                )
        dialogue_by_ref: dict[str, RecentDialogueItem] = {}
        for item in sources.recent_dialogue:
            dialogue_by_ref[item.dialogue_id] = item
            for claim in item.source_claims:
                dialogue_by_ref[claim.authority_event_ref] = item
        for item in sources.open_threads:
            anchors = tuple(
                dialogue_by_ref[ref.ref_id]
                for ref in item.values.anchor_evidence_refs
                if ref.ref_id in dialogue_by_ref
            )
            if not anchors:
                continue
            refs = {
                item.origin.accepted_event_ref,
                *(ref.ref_id for ref in item.values.source_evidence_refs),
                *(
                    claim.authority_event_ref
                    for anchor in anchors
                    for claim in anchor.source_claims
                ),
            }
            bindings = self._bindings_for_refs(refs, authority)
            if bindings is None:
                continue
            documents.append(
                self._document(
                    memory_kind="episodic",
                    source_item_ref=item.thread_id,
                    source_slice="open_threads",
                    bindings=bindings,
                    text="\n".join(anchor.text for anchor in anchors),
                    actor_ref=actor_ref,
                    subject_refs=_subjects(item.values.subject_ref),
                    link_refs=(
                        item.thread_id,
                        item.values.conversation_ref,
                        item.values.resolution_contract_ref,
                    ),
                    occurred_from=item.opened_at,
                    occurred_to=item.updated_at,
                    valid_from=item.opened_at,
                    valid_to=item.values.expires_at,
                    status=(
                        "active"
                        if item.values.status == "open"
                        else "expired"
                        if item.values.status == "expired"
                        else "superseded"
                    ),
                    privacy_class=item.values.privacy_class,
                )
            )
        meanings: dict[str, tuple[AppraisalProjection, AppraisalHypothesis]] = {}
        for appraisal in (*sources.appraisals, *sources.reflection_appraisals):
            for hypothesis in appraisal.hypotheses:
                meanings[f"appraisal:{appraisal.appraisal_id}:{hypothesis.hypothesis_id}"] = (
                    appraisal,
                    hypothesis,
                )
        for item in sources.affect_openings:
            episode = item.episode
            if not set(item.subject_refs).issubset(subject_refs):
                continue
            refs = {
                episode.origin.accepted_event_ref,
                *(ref.ref_id for ref in episode.evidence_refs),
                *item.subject_authority_refs,
            }
            if len(refs) > 16:
                continue
            bindings = self._bindings_for_refs(refs, authority)
            if bindings is None:
                continue
            appraisal_links = tuple(
                sorted(
                    {
                        f"appraisal:{meaning.appraisal_id}:{meaning.hypothesis_id}"
                        for component in episode.components
                        for meaning in component.appraisal_refs
                    }
                )
            )[:31]
            dimensions = " | ".join(
                f"{component.dimension}={component.intensity_bp}bp"
                for component in sorted(
                    episode.components,
                    key=lambda component: (
                        component.dimension,
                        component.component_id,
                    ),
                )
            )
            affect_meanings = (
                [
                    meanings[link][1].meaning
                    for link in appraisal_links
                    if link in meanings and meanings[link][1].meaning
                ]
                if self._situational_resonance
                else []
            )
            documents.append(
                self._document(
                    memory_kind="reflective",
                    source_item_ref=f"affect-opening:{episode.episode_id}",
                    source_slice="recalled_emotional_associations",
                    bindings=bindings,
                    text="Emotional episode at opening — " + dimensions,
                    retrieval_text=(
                        f"Emotional episode at opening — {dimensions}\n"
                        + " | ".join(affect_meanings)
                        if affect_meanings
                        else None
                    ),
                    actor_ref=actor_ref,
                    subject_refs=_subjects(actor_ref, *item.subject_refs),
                    link_refs=(
                        episode.episode_id,
                        *appraisal_links,
                    ),
                    occurred_from=episode.opened_at,
                    occurred_to=episode.updated_at,
                    status="historical",
                    privacy_class="withhold",
                    authority="defeasible_interpretation",
                    interpretation_scope="remembered_feeling_not_current_mood",
                )
            )
        for item in sources.appraisals:
            refs = {
                item.origin.accepted_event_ref,
                *(ref.ref_id for ref in item.evidence_refs),
            }
            if len(refs) > 16:
                continue
            bindings = self._bindings_for_refs(refs, authority)
            if bindings is None:
                continue
            text = "Remembered private interpretation — " + " | ".join(
                " / ".join(
                    (
                        hypothesis.meaning,
                        hypothesis.attribution,
                        hypothesis.controllability,
                        hypothesis.severity,
                    )
                )
                for hypothesis in item.hypotheses
            )
            documents.append(
                self._document(
                    memory_kind="reflective",
                    source_item_ref=item.appraisal_id,
                    source_slice="recalled_emotional_associations",
                    bindings=bindings,
                    text=text,
                    actor_ref=actor_ref,
                    subject_refs=_subjects(actor_ref, item.subject_ref),
                    link_refs=tuple(
                        (
                            item.source_cluster_ref,
                            *(
                                f"appraisal:{item.appraisal_id}:{hypothesis.hypothesis_id}"
                                for hypothesis in item.hypotheses
                            ),
                        )
                    ),
                    occurred_from=item.accepted_at,
                    status=item.status,
                    privacy_class="withhold",
                    authority="defeasible_interpretation",
                )
            )
        impression_ids_by_event = {
            item.origin.accepted_event_ref: item.impression_id
            for item in sources.private_impressions if item.origin is not None
        }
        for item in sources.private_impressions:
            resolved = tuple(meanings[ref] for ref in item.interpretation_refs if ref in meanings)
            if len(resolved) != len(item.interpretation_refs):
                continue
            refs = {
                *item.source_refs,
                *(appraisal.origin.accepted_event_ref for appraisal, _ in resolved),
                *((item.origin.accepted_event_ref,) if item.origin is not None else ()),
            }
            bindings = self._bindings_for_refs(refs, authority)
            if bindings is None:
                continue
            text = item.reflection_summary or "\n".join(
                " ".join(
                    (
                        hypothesis.meaning,
                        hypothesis.attribution,
                        hypothesis.controllability,
                        hypothesis.severity,
                        f"weight_bp={hypothesis.weight_bp}",
                    )
                )
                for _, hypothesis in resolved
            )
            documents.append(
                self._document(
                    memory_kind="reflective",
                    source_item_ref=item.impression_id,
                    source_slice="private_impressions",
                    bindings=bindings,
                    text=text,
                    actor_ref=actor_ref,
                    subject_refs=_subjects(item.subject_ref),
                    link_refs=(
                        *item.interpretation_refs, item.expiry_condition,
                        f"private-impression:{item.impression_id}",
                        *(f"private-impression:{impression_ids_by_event[ref]}"
                          for ref in item.source_refs if ref in impression_ids_by_event),
                    ),
                    occurred_from=item.last_supported,
                    occurred_to=item.last_supported,
                    valid_from=item.last_supported,
                    status=item.status,
                    privacy_class="private",
                    authority="defeasible_interpretation",
                    interpretation_scope=(
                        "current_revisable_understanding" if item.status == "active"
                        else "remembered_understanding_not_current_belief"
                    ),
                )
            )
        counterpart_scope_refs = tuple(
            ref for ref in subject_refs
            if ref != actor_ref and ref.startswith(("user:", "counterpart"))
        ) or tuple(
            ref for ref in subject_refs
            if ref != actor_ref and not ref.startswith("npc:")
        )
        fact_subject_by_id = {
            f.fact_id: f.subject_ref
            for f in (*sources.relevant_facts, *sources.historical_facts)
        }
        impression_subject_by_event = {
            imp.origin.accepted_event_ref: imp.subject_ref
            for imp in sources.private_impressions
            if imp.origin is not None
        }
        candidate_excerpt_subjects: dict[str, set[str]] = {}
        for active_cand in sources.active_memory_candidates:
            subjs: set[str] = set()
            for excerpt in active_cand.source_excerpts:
                if excerpt.subject_ref:
                    subjs.add(excerpt.subject_ref)
                if excerpt.speaker_ref:
                    subjs.add(excerpt.speaker_ref)
            if subjs:
                candidate_excerpt_subjects[active_cand.candidate_id] = subjs
        experience_participants_by_id = {
            exp.experience_id: tuple(exp.values.participant_refs)
            for exp in sources.recent_experiences
        }
        dialogue_event_refs = frozenset(
            claim.authority_event_ref
            for dlg in sources.recent_dialogue
            for claim in dlg.source_claims
        )
        for item in (*sources.memory_understandings, *sources.historical_memory_understandings):
            if item.actor_ref != actor_ref:
                continue
            ctx_source_refs = getattr(item, "context_source_refs", ()) or ()
            refs = {
                item.receipt_ref,
                *(b.authority_event_ref for c in item.sources for b in c.values.source_bindings),
                *ctx_source_refs,
            }
            bindings = self._bindings_for_refs(refs, authority)
            if bindings is None or len(bindings) > 32:
                continue
            mu_subjects = _understanding_subject_refs(
                item,
                actor_ref=actor_ref,
                counterpart_scope_refs=counterpart_scope_refs,
                fact_subject_by_id=fact_subject_by_id,
                impression_subject_by_event=impression_subject_by_event,
                candidate_excerpt_subjects=candidate_excerpt_subjects,
                experience_participants_by_id=experience_participants_by_id,
                dialogue_event_refs=dialogue_event_refs,
            )
            documents.append(self._document(
                memory_kind="reflective", source_item_ref=item.version_ref, source_slice="private_impressions",
                bindings=bindings, text=item.summary, retrieval_text=item.facet + "\n" + item.summary,
                actor_ref=actor_ref, subject_refs=mu_subjects,
                link_refs=(*tuple(c.candidate_id for c in item.sources),
                           "understanding-history:" + item.version_ref,
                           *("understanding-history:" + ref for ref in item.predecessor_refs)),
                occurred_from=item.selected_at, status=item.read_status,
                valid_from=item.selected_at, privacy_class="private", authority="defeasible_interpretation",
                interpretation_scope=("current_revisable_understanding" if item.read_status == "active"
                                      else "remembered_understanding_not_current_belief"),
            ))
        from .lived_story import connect_readable_documents
        documents = connect_readable_documents(documents, world_life=sources.world_life, actor_ref=actor_ref)
        ordered = tuple(sorted(documents, key=lambda item: item.document_id))
        if len({item.document_id for item in ordered}) != len(ordered):
            raise ValueError("recall corpus contains duplicate document identities")
        if any(item.source_world_revision > cursor.world_revision for item in ordered):
            raise ValueError("recall corpus contains future source authority")
        return ordered
    @staticmethod
    def _bindings_for_refs(
        refs: set[str],
        authority: dict[str, RecallSourceBinding],
    ) -> tuple[RecallSourceBinding, ...] | None:
        if not refs or not refs.issubset(authority):
            return None
        return _canonical_bindings(tuple(authority[ref] for ref in refs))
    @staticmethod
    def _prefer_binding(
        *,
        authority: dict[str, RecallSourceBinding],
        fallback: RecallSourceBinding,
    ) -> RecallSourceBinding:
        exact = authority.get(fallback.ref)
        if exact is None:
            return fallback
        if (
            exact.source_world_revision != fallback.source_world_revision
            or exact.immutable_hash != fallback.immutable_hash
        ):
            raise ValueError("recall source disagrees with committed event authority")
        return exact
    @classmethod
    def _prefer_exact_binding(
        cls,
        *,
        authority: dict[str, RecallSourceBinding],
        fallback: RecallSourceBinding,
    ) -> RecallSourceBinding:
        binding = cls._prefer_binding(authority=authority, fallback=fallback)
        if (
            binding.source_kind != fallback.source_kind
            or binding.authority_type != fallback.authority_type
        ):
            raise ValueError("recall source has the wrong authority type")
        return binding
    def _conversation_episode_documents(
        self,
        lines: list[tuple[RecentDialogueItem, str, tuple[RecallSourceBinding, ...]]],
        *,
        actor_ref: str,
    ) -> list[RecallDocument]:
        ordered = sorted(lines, key=lambda row: (row[0].occurred_at, row[0].sequence, row[0].dialogue_id))
        episode_max_lines = _EPISODE_MAX_LINES
        episode_max_bindings = _EPISODE_MAX_BINDINGS
        episode_max_chars = _EPISODE_MAX_CHARACTERS
        episode_max_utf8_bytes = _EPISODE_MAX_UTF8_BYTES
        header = "一段聊天："
        header_chars = len(header)
        header_bytes = len(header.encode("utf-8"))

        def _window_metrics(
            rows: list[tuple[RecentDialogueItem, str, tuple[RecallSourceBinding, ...]]],
        ) -> tuple[set[tuple[str, str]], int, int]:
            w_bound: set[tuple[str, str]] = set()
            w_chars = header_chars
            w_bytes = header_bytes
            for w_item, _w_ref, w_bindings in rows:
                w_line = _episode_line(w_item)
                w_bound.update((b.source_kind, b.ref) for b in w_bindings)
                w_chars += 1 + len(w_line)
                w_bytes += 1 + len(w_line.encode("utf-8"))
            return w_bound, w_chars, w_bytes

        def _best_internal_pause_split(
            rows: list[tuple[RecentDialogueItem, str, tuple[RecallSourceBinding, ...]]],
            incoming: tuple[RecentDialogueItem, str, tuple[RecallSourceBinding, ...]],
        ) -> int | None:
            min_prefix = max(6, len(rows) // 2)
            best_idx: int | None = None
            best_gap = _EPISODE_SOFT_PAUSE_GAP
            for idx in range(min_prefix, len(rows)):
                pause = rows[idx][0].occurred_at - rows[idx - 1][0].occurred_at
                if pause < _EPISODE_SOFT_PAUSE_GAP:
                    continue
                prefix = rows[:idx]
                suffix = [*rows[idx:], incoming]
                if not any(r[0].speaker == "counterpart" for r in prefix):
                    continue
                if not any(r[0].speaker == "counterpart" for r in suffix):
                    continue
                s_bound, s_chars, s_bytes = _window_metrics(suffix)
                if (
                    len(suffix) > episode_max_lines
                    or len(s_bound) > episode_max_bindings
                    or s_chars > episode_max_chars
                    or s_bytes > episode_max_utf8_bytes
                ):
                    continue
                # Prefer the largest internal pause; tie-break by counterpart-starting suffix then later index.
                is_better = (
                    best_idx is None
                    or pause > best_gap
                    or (
                        pause == best_gap
                        and rows[idx][0].speaker == "counterpart"
                        and rows[best_idx][0].speaker != "counterpart"
                    )
                )
                if is_better:
                    best_idx = idx
                    best_gap = pause
            return best_idx

        windows: list[tuple[str, list[tuple[RecentDialogueItem, str, tuple[RecallSourceBinding, ...]]]]] = []
        first_new_id = ""
        last_counterpart = None
        current: list[tuple[RecentDialogueItem, str, tuple[RecallSourceBinding, ...]]] = []
        bound: set[tuple[str, str]] = set()
        characters = header_chars
        utf8_bytes = header_bytes
        for row in ordered:
            item, _speaker_ref, row_bindings = row
            identities = {(binding.source_kind, binding.ref) for binding in row_bindings}
            line_text = _episode_line(item)
            line_chars = 1 + len(line_text)
            line_bytes = 1 + len(line_text.encode("utf-8"))
            gap = (
                item.occurred_at - current[-1][0].occurred_at
                if current else _EPISODE_SESSION_GAP
            )
            hits_hard_ceiling = bool(
                current
                and (
                    len(current) >= episode_max_lines
                    or len(bound | identities) > episode_max_bindings
                    or characters + line_chars > episode_max_chars
                    or utf8_bytes + line_bytes > episode_max_utf8_bytes
                )
            )
            if current and (gap >= _EPISODE_SESSION_GAP or hits_hard_ceiling):
                if gap >= _EPISODE_SESSION_GAP:
                    windows.append((first_new_id, current))
                    last_counterpart = None
                    current = []
                    bound = set()
                    characters = header_chars
                    utf8_bytes = header_bytes
                    first_new_id = item.dialogue_id
                else:
                    split_idx = _best_internal_pause_split(current, row)
                    if split_idx is not None:
                        windows.append((first_new_id, current[:split_idx]))
                        current = list(current[split_idx:])
                        first_new_id = current[0][0].dialogue_id
                        bound, characters, utf8_bytes = _window_metrics(current)
                    else:
                        windows.append((first_new_id, current))
                        carry = last_counterpart if item.speaker != "counterpart" else None
                        if carry is not None:
                            candidate_seed = [carry, row]
                            seed_bound, seed_chars, seed_bytes = _window_metrics(candidate_seed)
                            if (
                                len(seed_bound) <= episode_max_bindings
                                and seed_chars <= episode_max_chars
                                and seed_bytes <= episode_max_utf8_bytes
                            ):
                                current = [carry]
                            else:
                                current = []
                        else:
                            current = []
                        bound, characters, utf8_bytes = _window_metrics(current)
                        first_new_id = item.dialogue_id
            if not current:
                first_new_id = item.dialogue_id
            current.append(row)
            if item.speaker == "counterpart":
                last_counterpart = row
            characters += line_chars
            utf8_bytes += line_bytes
            bound |= identities
        if current:
            windows.append((first_new_id, current))
        documents: list[RecallDocument] = []
        for first_new_id, window in windows:
            if not any(item.speaker == "counterpart" for item, _r, _b in window):
                continue
            if not any(
                any(ch.isalnum() or "\u4e00" <= ch <= "\u9fff" for ch in item.text)
                for item, _r, _b in window
            ):
                continue
            body = "一段聊天：\n" + "\n".join(_episode_line(item) for item, _ref, _bindings in window)
            first, last = window[0][0], window[-1][0]
            privacy = max(
                (item.privacy_class for item, _ref, _b in window),
                key=lambda value: _EPISODE_PRIVACY_RANK.get(value, 3),
            )
            documents.append(
                self._document(
                    memory_kind="episodic",
                    source_item_ref=_EPISODE_REF_PREFIX + first_new_id[:200],
                    source_slice="recent_dialogue",
                    bindings=tuple(binding for _i, _r, row_bindings in window for binding in row_bindings),
                    text=body,
                    max_text_characters=episode_max_chars,
                    actor_ref=actor_ref,
                    subject_refs=_subjects(actor_ref, *(speaker_ref for _i, speaker_ref, _b in window)),
                    link_refs=tuple(dict.fromkeys(
                        claim.authority_event_ref
                        for item, _r, _b in window
                        for claim in item.source_claims
                    ))[:32],
                    occurred_from=first.occurred_at,
                    occurred_to=last.occurred_at,
                    privacy_class=privacy,
                    authority="dialogue_record",
                    epistemic_scope="counterpart_report_only",
                )
            )
        return documents
    def _document(
        self, *,
        memory_kind: str,
        source_item_ref: str,
        source_slice: str,
        bindings: tuple[RecallSourceBinding, ...],
        text: str,
        max_text_characters: int = _RECALL_EXCERPT_CHARACTERS,
        retrieval_text: str | None = None,
        actor_ref: str,
        subject_refs: tuple[str, ...],
        link_refs: tuple[str, ...] = (),
        occurred_from,
        occurred_to=None,
        valid_from=None,
        valid_to=None,
        status: str = "active",
        privacy_class: str,
        authority: str = "world_fact",
        epistemic_scope: str | None = None,
        interpretation_scope: str | None = None,
        speaker_ref: str | None = None,
        prehistory: PrehistoryMemoryReading | None = None,
        accepted_fact: FactRecallItem | HistoricalFactRecallItem | None = None,
        settled_life: WorldLifeContextItem | None = None,
        source_window_start: int | None = None,
        context_only: bool = False,
    ) -> RecallDocument:
        inputs = tuple((name, value) for name, value in locals().items() if name != "self")
        return self._materials.materialize(
            (actor_ref, source_slice, source_item_ref, source_window_start), inputs,
            lambda: self._build_document(**dict(inputs)),
        )
    @staticmethod
    def _build_document(
        *, memory_kind, source_item_ref, source_slice, bindings, text, max_text_characters, retrieval_text,
        actor_ref, subject_refs, link_refs, occurred_from, occurred_to, valid_from,
        valid_to, status, privacy_class, authority, epistemic_scope, interpretation_scope,
        speaker_ref, prehistory, accepted_fact, settled_life, source_window_start, context_only,
    ):
        canonical = _canonical_bindings(bindings)
        return canonical_recall_document(RecallDocument(
            document_id=_document_id(
                source_slice,
                source_item_ref,
                *(item.ref for item in canonical),
                *((f"window:{source_window_start}",) if source_window_start is not None else ()),
            ),
            memory_kind=memory_kind,
            source_item_ref=source_item_ref,
            source_slice=source_slice,
            source_refs=tuple(sorted({item.ref for item in canonical})),
            source_bindings=canonical,
            context_only=context_only,
            source_world_revision=max(item.source_world_revision for item in canonical),
            text=text[:max_text_characters],
            retrieval_text=(retrieval_text[:4_096] if retrieval_text is not None and not context_only else None),
            actor_ref=actor_ref,
            subject_refs=_subjects(*subject_refs),
            link_refs=_subjects(*link_refs),
            occurred_from=occurred_from,
            occurred_to=occurred_to,
            valid_from=valid_from,
            valid_to=valid_to,
            status=status,
            privacy_class=privacy_class,
            authority=authority,
            epistemic_scope=(
                epistemic_scope
                or (
                    "private_interpretation"
                    if authority == "defeasible_interpretation"
                    else "world_fact"
                )
            ),
            speaker_ref=speaker_ref,
            interpretation_scope=interpretation_scope,
            prehistory=prehistory,
            accepted_fact=accepted_fact,
            settled_life_json=settled_life.model_dump_json() if settled_life is not None else None,
            source_window_start=source_window_start,
        ))
__all__ = [
    "AffectOpeningRecallItem",
    "NpcIdentityRecallItem",
    "RecallCorpusCompiler",
    "RecallCorpusSources",
    "required_recall_authority_refs",
    "select_recall_authority_bindings",
]
