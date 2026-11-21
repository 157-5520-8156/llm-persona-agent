from __future__ import annotations
import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
import hashlib
import json
import re
from typing import Protocol
from ..context_capsule import ContextCapsule, ContextCapsuleCompiler
from ..context_resolver import query_from_projection
from ..ledger import LedgerPort
from ..schemas import LedgerProjection, ProjectionCursor
from .contracts import (
    CharacterAttentionContext,
    LiveCharacterAttentionContext,
    PerceptionChannelProof,
    SourceBoundAttentionContextItem,
)
_CONTEXT_SLICE_GROUPS = {
    "situation": ("current_situation", "world_life"),
    "relevant_context": (
        "relationship_slice",
        "appraisals",
        "open_threads",
        "recent_experiences",
    ),
}
INTEREST_ATTENTION_UNDERSTANDING_FACETS: frozenset[str] = frozenset(
    {
        "personal_taste",
        "shared_wishlist",
        "personal_longing",
        "counterpart_portrait",
        "open_curiosity",
        "shared_callback",
    }
)
_INTEREST_FACET_PREFIXES: tuple[str, ...] = (
    "personal_taste",
    "shared_wishlist",
    "personal_longing",
    "counterpart",
    "open_curiosity",
    "shared_callback",
)
_MAX_RELEVANT_CONTEXT_ITEMS = 64
_REGISTRY_HASH = re.compile(r"^sha256:[0-9a-f]{64}$")
PUBLIC_INFORMATION_CAPABILITY_ID_PREFIX = "capability:world-v2:public-information-read:"
def public_information_capability_id(registry_content_hash: str) -> str:
    if not _REGISTRY_HASH.fullmatch(registry_content_hash):
        raise ValueError("public information capability requires a registry sha256")
    return PUBLIC_INFORMATION_CAPABILITY_ID_PREFIX + registry_content_hash.removeprefix("sha256:")
def _canonical(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode()).hexdigest()
class LiveAttentionChannelPort(Protocol):
    async def available_channels(
        self,
        *,
        world_id: str,
        actor_ref: str,
        cursor: ProjectionCursor,
        capsule: ContextCapsule,
        observed_at: datetime,
    ) -> tuple[PerceptionChannelProof, ...]: ...
class StaticLiveAttentionChannelPort:
    def __init__(self, channels: tuple[PerceptionChannelProof, ...]) -> None:
        self._channels = tuple(
            PerceptionChannelProof.model_validate(item.model_dump(mode="python"), strict=True)
            for item in channels
        )
    async def available_channels(
        self,
        *,
        world_id: str,
        actor_ref: str,
        cursor: ProjectionCursor,
        capsule: ContextCapsule,
        observed_at: datetime,
    ) -> tuple[PerceptionChannelProof, ...]:
        del world_id, actor_ref, cursor, capsule
        del observed_at
        return self._channels
class LedgerPublicInformationChannelPort:
    def __init__(
        self,
        *,
        ledger: LedgerPort,
        accessible_source_ids: tuple[str, ...],
        registry_content_hash: str,
    ) -> None:
        source_ids = tuple(sorted(set(accessible_source_ids)))
        if not source_ids or len(source_ids) != len(accessible_source_ids):
            raise ValueError("public information channel source ids must be nonempty and unique")
        self._ledger = ledger
        self._accessible_source_ids = source_ids
        self._registry_content_hash = registry_content_hash
        self._capability_id = public_information_capability_id(registry_content_hash)
    def authority_is_available(self, *, actor_ref: str) -> bool:
        projection = self._ledger.project()
        if projection.logical_time is None:
            return False
        return (
            self._active_grant(
                projection=projection,
                actor_ref=actor_ref,
                logical_time=projection.logical_time,
            )
            is not None
        )
    async def available_channels(
        self,
        *,
        world_id: str,
        actor_ref: str,
        cursor: ProjectionCursor,
        capsule: ContextCapsule,
        observed_at: datetime,
    ) -> tuple[PerceptionChannelProof, ...]:
        del capsule
        if world_id != self._ledger.world_id:
            raise ValueError("public information channel requested another world")
        projection = self._ledger.project()
        current = ProjectionCursor(
            world_revision=projection.world_revision,
            deliberation_revision=projection.deliberation_revision,
            ledger_sequence=projection.ledger_sequence,
        )
        if current != cursor:
            raise ValueError("public information authority changed after Context was pinned")
        grant = self._active_grant(
            projection=projection,
            actor_ref=actor_ref,
            logical_time=projection.logical_time,
        )
        if grant is None:
            return ()
        values = grant.values
        return (
            PerceptionChannelProof(
                channel_ref=(
                    "channel:public-information:"
                    + self._registry_content_hash.removeprefix("sha256:")
                ),
                channel_kind="public_information_feed",
                evidence_refs=(grant.origin.event_ref,),
                accessible_source_ids=self._accessible_source_ids,
                valid_until=values.expires_at or datetime.max.replace(tzinfo=UTC),
            ),
        )
    def _active_grant(
        self, *, projection: object, actor_ref: str, logical_time: datetime
    ) -> object | None:
        matching = tuple(
            grant
            for grant in projection.capability_grants  # type: ignore[attr-defined]
            if grant.grant_id == self._capability_id
        )
        if len(matching) > 1:
            raise ValueError("public information capability identity is ambiguous")
        if not matching:
            return None
        grant = matching[0]
        values = grant.values
        if (
            values.state != "active"
            or values.capability_kind != "public_information_read"
            or values.actor_ref != actor_ref
            or tuple(values.target_scope_refs) != ("channel:public_information",)
            or "constraint:read-only" not in values.constraint_refs
            or not grant.origin.enforcement_eligible
            or values.valid_from > logical_time
            or (values.expires_at is not None and values.expires_at <= logical_time)
        ):
            return None
        return grant
def _is_interest_understanding_facet(facet: str) -> bool:
    normalized = facet.strip().casefold()
    if not normalized:
        return False
    return normalized in INTEREST_ATTENTION_UNDERSTANDING_FACETS or normalized.startswith(
        _INTEREST_FACET_PREFIXES
    )


def _understanding_field(item: object, key: str, default: object = None) -> object:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def collect_interest_and_lead_attention_items(
    *,
    actor_ref: str,
    capsule: ContextCapsule | None = None,
    understandings: Sequence[object] | None = None,
    limit: int = 12,
) -> tuple[SourceBoundAttentionContextItem, ...]:
    """Build non-directive, source-bound interest & counterpart-lead attention context items.

    Strictly read-only and zero-keyword: projects the character's evolving
    ``personal_taste`` / ``shared_wishlist`` / ``personal_longing`` /
    ``counterpart_portrait`` / ``open_curiosity`` / ``shared_callback``
    understandings alongside counterpart-authored ``relevant_facts`` so her
    autonomous browsing naturally resonates with her tastes and things the
    counterpart casually mentioned, without ever scripting her choice.
    """
    if limit <= 0:
        return ()
    understanding_items: list[SourceBoundAttentionContextItem] = []
    seen_refs: set[str] = set()
    if understandings:
        ordered = sorted(
            understandings,
            key=lambda entry: (
                str(_understanding_field(entry, "selected_at") or ""),
                str(
                    _understanding_field(entry, "version_ref")
                    or _understanding_field(entry, "source_ref")
                    or ""
                ),
            ),
            reverse=True,
        )
        for entry in ordered:
            status = _understanding_field(entry, "read_status") or _understanding_field(
                entry, "status"
            )
            if status not in {None, "active"}:
                continue
            privacy = str(_understanding_field(entry, "privacy_class") or "").strip().casefold()
            if privacy == "withhold":
                continue
            facet = str(_understanding_field(entry, "facet") or "").strip()
            summary = str(_understanding_field(entry, "summary") or "").strip()
            if not facet or not summary or not _is_interest_understanding_facet(facet):
                continue
            version_ref = str(
                _understanding_field(entry, "version_ref")
                or _understanding_field(entry, "source_ref")
                or ""
            ).strip()
            receipt_ref = str(_understanding_field(entry, "receipt_ref") or "").strip()
            raw_refs = tuple(
                ref
                for ref in dict.fromkeys((receipt_ref, version_ref))
                if ref and len(ref) <= 256
            )
            if not version_ref or not raw_refs:
                continue
            context_ref = f"context:interest_understanding:{version_ref}"
            if context_ref in seen_refs:
                continue
            seen_refs.add(context_ref)
            is_imagination = facet.casefold().startswith(("shared_wishlist", "personal_longing"))
            payload: dict[str, object] = {
                "authority": "non_directive_background_interest_context",
                "facet": facet,
                "summary": summary[:320],
                "source_ref": version_ref,
                "note": (
                    "个人演化中的兴趣/审美/共同畅想或好奇背景——仅作自主浏览时的参考视野，非浏览指令。"
                ),
            }
            if is_imagination:
                payload["epistemic_status"] = "imagination_or_longing_not_committed_plan"
            selected_at = _understanding_field(entry, "selected_at")
            if isinstance(selected_at, datetime):
                payload["selected_at"] = selected_at.isoformat()
            elif isinstance(selected_at, str) and selected_at.strip():
                payload["selected_at"] = selected_at.strip()
            understanding_items.append(
                SourceBoundAttentionContextItem(
                    context_ref=context_ref[:1_024],
                    context_kind="interest_understanding",
                    text=_canonical(payload),
                    source_refs=raw_refs[:32],
                )
            )

    fact_items: list[SourceBoundAttentionContextItem] = []
    if capsule is not None and getattr(capsule, "relevant_facts", None) is not None:
        for item in capsule.relevant_facts.items:
            refs = tuple(
                dict.fromkeys(
                    binding.ref
                    for binding in item.source_bindings
                    if binding.ref and len(binding.ref) <= 256
                )
            )
            if not refs:
                continue
            try:
                fact_data = json.loads(item.payload_json)
            except (TypeError, ValueError):
                continue
            if not isinstance(fact_data, dict):
                continue
            if str(fact_data.get("status") or "active") != "active":
                continue
            if str(fact_data.get("privacy_class") or "").casefold() == "withhold":
                continue
            subject_ref = str(fact_data.get("subject_ref") or "").strip()
            if not subject_ref or subject_ref.startswith("npc:"):
                continue
            is_counterpart_subject = subject_ref != actor_ref
            has_counterpart_observation = bool(
                str(fact_data.get("source_observation_id") or "").strip()
            )
            if not (is_counterpart_subject or has_counterpart_observation):
                continue
            excerpt = str(fact_data.get("source_excerpt") or "").strip()
            if not excerpt:
                continue
            context_ref = f"context:counterpart_cultural_lead:{item.item_ref}"
            if context_ref in seen_refs:
                continue
            seen_refs.add(context_ref)
            payload = {
                "authority": "non_directive_counterpart_lead",
                "fact_id": str(fact_data.get("fact_id") or item.item_ref),
                "subject_ref": subject_ref,
                "predicate_code": str(fact_data.get("predicate_code") or ""),
                "excerpt": excerpt[:240],
                "note": (
                    "对方此前在聊天中提过的事实/喜好/书影去处线索——仅为自主浏览时的背景视野，"
                    "不构成推荐指令，完全自主决定留意或略过。"
                ),
            }
            if fact_data.get("occurred_at"):
                payload["occurred_at"] = str(fact_data["occurred_at"])
            fact_items.append(
                SourceBoundAttentionContextItem(
                    context_ref=context_ref[:1_024],
                    context_kind="counterpart_cultural_lead",
                    text=_canonical(payload),
                    source_refs=refs[:32],
                )
            )

    # Interleave evolving interest understandings and counterpart leads fairly within limit.
    combined: list[SourceBoundAttentionContextItem] = []
    u_idx = 0
    f_idx = 0
    while len(combined) < limit and (u_idx < len(understanding_items) or f_idx < len(fact_items)):
        if u_idx < len(understanding_items):
            combined.append(understanding_items[u_idx])
            u_idx += 1
        if len(combined) < limit and f_idx < len(fact_items):
            combined.append(fact_items[f_idx])
            f_idx += 1
    return tuple(combined)


class CapsuleBackedLiveAttentionContextPort:
    def __init__(
        self,
        *,
        ledger: LedgerPort,
        capsule_compiler: ContextCapsuleCompiler,
        channel_port: LiveAttentionChannelPort,
        understanding_reader: object | None = None,
    ) -> None:
        self._ledger = ledger
        self._capsule_compiler = capsule_compiler
        self._channel_port = channel_port
        self._understanding_reader = understanding_reader
        self._auto_understanding_readers: dict[str, object] = {}
    def cursor_is_current(
        self,
        *,
        world_id: str,
        cursor: ProjectionCursor,
    ) -> bool:
        if world_id != self._ledger.world_id:
            raise ValueError("live attention Context requested another world")
        projection = self._ledger.project()
        return (
            projection.world_revision == cursor.world_revision
            and projection.deliberation_revision == cursor.deliberation_revision
            and projection.ledger_sequence == cursor.ledger_sequence
        )
    def _read_active_understandings(
        self,
        *,
        projection: LedgerProjection,
        actor_ref: str,
    ) -> tuple[object, ...]:
        reader = self._understanding_reader
        if reader is None:
            reader = self._auto_understanding_readers.get(actor_ref)
            if reader is None:
                resolver = getattr(self._capsule_compiler, "_resolver", None)
                content_store = getattr(resolver, "_life_content_store", None)
                if content_store is not None:
                    from ..memory_understanding import MemoryUnderstandingReader

                    reader = MemoryUnderstandingReader(
                        ledger=self._ledger,
                        content_store=content_store,
                        actor_ref=actor_ref,
                    )
                    self._auto_understanding_readers[actor_ref] = reader
        if reader is None:
            return ()
        try:
            snapshot = reader.read(projection)  # type: ignore[attr-defined]
        except Exception:
            return ()
        active = getattr(snapshot, "active", ())
        return tuple(active) if active else ()
    async def freeze_attention_context(
        self,
        *,
        world_id: str,
        actor_ref: str,
        observed_at: datetime,
    ) -> LiveCharacterAttentionContext:
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise ValueError("live attention observation time must be timezone-aware")
        if world_id != self._ledger.world_id:
            raise ValueError("live attention Context requested another world")
        projection, capsule = await self._compile_at_current_cursor(
            actor_ref=actor_ref,
            observed_at=observed_at,
        )
        if projection.logical_time is None:
            raise ValueError("live attention requires established World logical time")
        cursor = ProjectionCursor(
            world_revision=projection.world_revision,
            deliberation_revision=projection.deliberation_revision,
            ledger_sequence=projection.ledger_sequence,
        )
        channels = await self._channel_port.available_channels(
            world_id=world_id,
            actor_ref=actor_ref,
            cursor=cursor,
            capsule=capsule,
            observed_at=observed_at,
        )
        if any(item.valid_until <= projection.logical_time for item in channels):
            raise ValueError("live attention Context contains an expired channel")
        committed_event_refs = {item.event_id for item in projection.committed_world_event_refs}
        for channel in channels:
            missing = tuple(ref for ref in channel.evidence_refs if ref not in committed_event_refs)
            if missing:
                raise ValueError(
                    "live attention channel evidence is absent from the pinned World cursor"
                )
        situation = self._items(capsule, "situation")
        base_relevant = self._items(capsule, "relevant_context")
        active_understandings = self._read_active_understandings(
            projection=projection,
            actor_ref=actor_ref,
        )
        interest_items = collect_interest_and_lead_attention_items(
            actor_ref=actor_ref,
            capsule=capsule,
            understandings=active_understandings,
            limit=12,
        )
        used_refs = {item.context_ref for item in (*situation, *base_relevant)}
        merged_relevant = list(base_relevant)
        for extra in interest_items:
            if len(merged_relevant) >= _MAX_RELEVANT_CONTEXT_ITEMS:
                break
            if extra.context_ref in used_refs:
                continue
            used_refs.add(extra.context_ref)
            merged_relevant.append(extra)
        relevant_context = tuple(merged_relevant)
        return LiveCharacterAttentionContext(
            world_id=world_id,
            actor_ref=actor_ref,
            pinned_world_cursor=cursor,
            world_logical_time=projection.logical_time,
            situation=situation,
            relevant_context=relevant_context,
            available_channels=channels,
        )
    async def _compile_at_current_cursor(
        self, *, actor_ref: str, observed_at: datetime
    ) -> tuple[LedgerProjection, ContextCapsule]:
        def compile_pinned() -> tuple[LedgerProjection, ContextCapsule]:
            projection = self._ledger.project()
            cursor = ProjectionCursor(
                world_revision=projection.world_revision,
                deliberation_revision=projection.deliberation_revision,
                ledger_sequence=projection.ledger_sequence,
            )
            trigger_ref = "external-attention-context:" + _digest(
                {
                    "cursor": cursor.model_dump(mode="json"),
                    "actor_ref": actor_ref,
                    "observed_at": observed_at.isoformat(),
                }
            )
            capsule = self._capsule_compiler.compile(
                query_from_projection(
                    projection,
                    actor_ref=actor_ref,
                    trigger_ref=trigger_ref,
                )
            )
            return projection, capsule
        if self._ledger.blocks_event_loop:
            return await asyncio.to_thread(compile_pinned)
        return compile_pinned()
    @staticmethod
    def _items(capsule: ContextCapsule, group: str) -> tuple[SourceBoundAttentionContextItem, ...]:
        compiled: list[SourceBoundAttentionContextItem] = []
        for slice_name in _CONTEXT_SLICE_GROUPS[group]:
            capsule_slice = getattr(capsule, slice_name)
            for item in capsule_slice.items:
                refs = tuple(dict.fromkeys(binding.ref for binding in item.source_bindings))
                if not refs or any(len(ref) > 256 for ref in refs):
                    raise ValueError("live attention Context has an unusable source binding")
                compiled.append(
                    SourceBoundAttentionContextItem(
                        context_ref=f"context:{slice_name}:{item.item_ref}",
                        context_kind=slice_name,
                        text=item.payload_json,
                        source_refs=refs,
                    )
                )
        return tuple(compiled)
class CapsuleBackedShadowAttentionContextPort:
    def __init__(
        self,
        *,
        ledger: LedgerPort,
        capsule_compiler: ContextCapsuleCompiler,
        channel_port: LiveAttentionChannelPort,
        understanding_reader: object | None = None,
    ) -> None:
        self._live_reader = CapsuleBackedLiveAttentionContextPort(
            ledger=ledger,
            capsule_compiler=capsule_compiler,
            channel_port=channel_port,
            understanding_reader=understanding_reader,
        )
    async def freeze_attention_context(
        self,
        *,
        world_id: str,
        actor_ref: str,
        observed_at: datetime,
    ) -> CharacterAttentionContext:
        live = await self._live_reader.freeze_attention_context(
            world_id=world_id,
            actor_ref=actor_ref,
            observed_at=observed_at,
        )
        return CharacterAttentionContext(
            world_id=live.world_id,
            actor_ref=live.actor_ref,
            pinned_world_cursor="projection-cursor:"
            + _canonical(live.pinned_world_cursor.model_dump(mode="json")),
            world_logical_time=live.world_logical_time,
            situation=live.situation,
            relevant_context=live.relevant_context,
            available_channels=live.available_channels,
        )
__all__ = [
    "CapsuleBackedLiveAttentionContextPort",
    "CapsuleBackedShadowAttentionContextPort",
    "INTEREST_ATTENTION_UNDERSTANDING_FACETS",
    "LedgerPublicInformationChannelPort",
    "LiveAttentionChannelPort",
    "PUBLIC_INFORMATION_CAPABILITY_ID_PREFIX",
    "StaticLiveAttentionChannelPort",
    "collect_interest_and_lead_attention_items",
    "public_information_capability_id",
]
